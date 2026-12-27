package dev.apploop.runtime.android

import dev.apploop.runtime.NetworkLog
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.zip.GZIPOutputStream
import kotlin.concurrent.thread
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okio.BufferedSink

/** Not RequestBody.create: from Kotlin that needs a companion OkHttp 3 does not have. */
private fun body(text: String) = object : RequestBody() {
    override fun contentType() = null
    override fun contentLength() = text.length.toLong()
    override fun writeTo(sink: BufferedSink) {
        sink.writeUtf8(text)
    }
}

private val delivered = CountDownLatch(1)
private val cancelSeen = CountDownLatch(1)

private fun InputStream.line(): String = buildString {
    while (true) {
        val byte = read()
        if (byte < 0 || byte == 10) break
        if (byte != 13) append(byte.toChar())
    }
}

private fun OutputStream.send(text: String) {
    write(text.toByteArray())
    flush()
}

private fun serve(socket: Socket) = socket.use {
    val input = socket.getInputStream()
    val output = socket.getOutputStream()
    val path = input.line().split(' ')[1]
    var length = 0
    while (true) {
        val header = input.line()
        if (header.isEmpty()) break
        if (header.startsWith("Content-Length:", true)) length = header.substringAfter(':').trim().toInt()
    }
    repeat(length) { input.read() }
    fun reply(body: ByteArray, extra: String = "") {
        output.send("HTTP/1.1 200 OK\r\nContent-Length: ${body.size}\r\nConnection: close\r\n$extra\r\n")
        output.write(body)
        output.flush()
    }
    when (path.substringBefore('?')) {
        "/json" -> reply("""{"token":"synthetic","n":1}""".toByteArray(), "Content-Type: application/json\r\n")
        "/gzip" -> {
            val packed = ByteArrayOutputStream()
            GZIPOutputStream(packed).use { it.write("plain text ".repeat(20_000).toByteArray()) }
            reply(packed.toByteArray(), "Content-Encoding: gzip\r\nContent-Type: text/plain\r\n")
        }
        "/stream", "/forever" -> {
            output.send("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\ndata: 1\n")
            if (path == "/stream") {
                // The rest is only sent once the app has read the first event.
                check(delivered.await(5, TimeUnit.SECONDS)) { "the response was read ahead" }
                output.send("data: 2\n")
            } else {
                cancelSeen.await(5, TimeUnit.SECONDS)
            }
        }
        "/short" -> output.send("HTTP/1.1 200 OK\r\nContent-Length: 100\r\nConnection: close\r\n\r\nabc")
        "/upgrade" -> output.send("HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: x\r\n\r\n")
        else -> reply(ByteArray(0))
    }
}

@Suppress("UNCHECKED_CAST")
private fun rows() = NetworkLog.shared.list(0, 100)["requests"] as List<Map<String, Any?>>

private fun last(): Map<String, Any?> = NetworkLog.shared.detail(rows().last()["seq"] as Long)

private fun content(row: Map<String, Any?>, key: String) = (row[key] as Map<*, *>)["content"] as String

fun main() {
    val server = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
    thread(isDaemon = true) {
        while (true) {
            val socket = server.accept()
            thread(isDaemon = true) { runCatching { serve(socket) } }
        }
    }
    val base = "http://127.0.0.1:${server.localPort}"
    val client = OkHttpClient.Builder().addInterceptor(NetworkCapture.okHttpInterceptor()).build()
    fun get(path: String) = client.newCall(Request.Builder().url(base + path).build())

    NetworkLog.recording = false
    get("/json").execute().use { check(it.body!!.string().contains("synthetic")) }
    check(rows().isEmpty() && NetworkLog.shared.list(0, 1)["enabled"] == true)
    NetworkLog.recording = true

    val post = Request.Builder().url("$base/json?token=abc").header("Authorization", "synthetic")
        .post(body("""{"password":"synthetic"}""")).build()
    client.newCall(post).execute().use { check(it.body!!.string() == """{"token":"synthetic","n":1}""") }
    var row = last()
    check(row["state"] == "finished" && row["status"] == 200 && row["method"] == "POST") { row }
    check((row["url"] as String).endsWith("/json?token=[REDACTED]") && row["mime"] == "application/json")
    check(row["requestBytes"] == 24L && row["responseBytes"] == 27L) { row }
    check(content(row, "requestBody") == """{"password":"[REDACTED]"}""")
    check(content(row, "responseBody") == """{"token":"[REDACTED]","n":1}""")
    check((row["requestHeaders"] as Map<*, *>)["Authorization"] == "[REDACTED]")

    get("/gzip").execute().use { check(it.body!!.string() == "plain text ".repeat(20_000)) }
    row = last()
    check(row["responseBytes"] == 220_000L) { row }
    check(content(row, "responseBody").startsWith("plain text plain"))
    check((row["responseBody"] as Map<*, *>)["truncated"] == true)

    get("/stream").execute().use {
        val source = it.body!!.source()
        check(source.readUtf8Line() == "data: 1")
        check(last()["state"] == "running" && last()["responseBytes"] == 8L)
        delivered.countDown()
        check(source.readUtf8Line() == "data: 2")
        check(source.readUtf8Line() == null)
    }
    check(last()["state"] == "finished" && last()["responseBytes"] == 16L)

    val forever = get("/forever")
    forever.execute().use {
        val source = it.body!!.source()
        check(source.readUtf8Line() == "data: 1")
        forever.cancel()
        check(runCatching { source.readUtf8Line() }.exceptionOrNull() is IOException)
    }
    cancelSeen.countDown()
    check(last()["state"] == "cancelled") { last() }

    // Closing before the end is a finished request.
    get("/json").execute().close()
    check(last()["state"] == "finished" && last()["responseBytes"] == 0L)

    get("/short").execute().use { check(runCatching { it.body!!.string() }.exceptionOrNull() is IOException) }
    check(last()["state"] == "failed" && last()["error"] != null) { last() }

    val refused = Request.Builder().url("http://127.0.0.1:9/lab?token=abc").build()
    check(runCatching { client.newCall(refused).execute() }.exceptionOrNull() is IOException)
    check(last()["state"] == "failed" && "ConnectException" in last()["error"] as String) { last() }

    get("/empty").execute()
    check(last()["state"] == "finished") { "an unread empty body still finishes" }

    get("/upgrade").execute().use { check(it.code == 101) }
    check(last()["status"] == 101 && last()["state"] == "finished")

    val large = body("x".repeat(70_000))
    client.newCall(Request.Builder().url("$base/empty").post(large).build()).execute().close()
    check(last()["requestBytes"] == 70_000L && last()["requestBody"] == null)

    println("OkHttpCaptureTest: all checks passed on ${OkHttpClient::class.java.protectionDomain.codeSource.location.path.substringAfterLast('/')}.")
    client.dispatcher.executorService.shutdownNow()
    client.connectionPool.evictAll()
}
