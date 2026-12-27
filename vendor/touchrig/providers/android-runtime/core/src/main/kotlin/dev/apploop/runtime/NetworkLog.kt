package dev.apploop.runtime

import java.io.ByteArrayOutputStream

/**
 * A bounded ring of captured requests, safe from any thread. Apps whose HTTP client is not OkHttp can
 * record with [NetworkLog.begin]; nothing is recorded while no Debug bridge is active.
 */
class NetworkLog internal constructor() {
    companion object {
        const val MAX_ROWS = 200
        const val MAX_BODY = 65_536
        const val MAX_BODIES = 4 shl 20

        val shared = NetworkLog()

        /** Set by the platform bridge. */
        @Volatile var recording = false

        /** Records one request. Report its progress on the returned [Call]. */
        fun begin(method: String, url: String, headers: Map<String, String> = emptyMap()): Call {
            shared.enable()
            return if (recording) shared.begin(method, url, headers) else Call(shared, null)
        }
    }

    /** One request. Every method is safe from any thread and never throws; the first end state wins. */
    class Call internal constructor(private val log: NetworkLog, private val row: Row?) {
        fun requestBody(bytes: ByteArray, size: Long = bytes.size.toLong()) = update {
            requestBytes = size
            requestBody = if (bytes.isEmpty()) null else bytes.copyOf(minOf(bytes.size, MAX_BODY))
            requestCut = size > (requestBody?.size ?: 0)
        }

        /** The size of a request body that was not copied, or null when unknown. */
        fun requestSize(size: Long?) = update { requestBytes = size }

        fun response(status: Int, headers: Map<String, String> = emptyMap(), mime: String? = null) {
            val safe = headers(headers)
            update {
                this.status = status
                this.mime = mime?.substringBefore(';')?.trim()?.take(128)
                responseHeaders = safe
            }
        }

        /** The next part of the response body. [bytes] may be a prefix of a part of [size] bytes. */
        fun responseBody(bytes: ByteArray, size: Long = bytes.size.toLong()) = update {
            // A body dropped for space stays dropped.
            val held = responseBody?.size() ?: 0
            val room = if (responseBytes == held.toLong()) MAX_BODY - held else 0
            responseBytes += size
            val kept = minOf(room, bytes.size)
            if (kept > 0) (responseBody ?: ByteArrayOutputStream().also { responseBody = it }).write(bytes, 0, kept)
            if (size > kept) responseCut = true
        }

        fun finish() = end("finished", null)

        fun fail(error: Throwable) = end(
            "failed",
            Redaction.links("${error.javaClass.simpleName}: ${error.message.orEmpty()}").take(200),
        )

        fun cancel() = end("cancelled", null)

        private fun end(state: String, error: String?) = update {
            if (this.state == "running") {
                this.state = state
                this.error = error
                durationMs = (System.nanoTime() - started) / 1_000_000
            }
        }

        private fun update(change: Row.() -> Unit) {
            row?.let { log.update(it, change) }
        }
    }

    internal class Row(val seq: Long, val method: String, val url: String, val requestHeaders: Map<String, String>) {
        val startedMs = RuntimeClock.sinceStartMs()
        val started = System.nanoTime()
        var status: Int? = null
        var durationMs: Long? = null
        var requestBytes: Long? = 0
        var responseBytes = 0L
        var mime: String? = null
        var error: String? = null
        var state = "running"
        var responseHeaders: Map<String, String> = emptyMap()
        var requestBody: ByteArray? = null
        var requestCut = false
        var responseBody: ByteArrayOutputStream? = null
        var responseCut = false
        var evicted = false
        val held get() = (requestBody?.size ?: 0) + (responseBody?.size() ?: 0)
    }

    private val rows = ArrayDeque<Row>()
    private var sequence = 0L
    private var dropped = 0L
    private var bodies = 0
    private var enabled = false

    fun enable() = synchronized(this) { enabled = true }

    internal fun begin(method: String, url: String, headers: Map<String, String>): Call {
        val safeUrl = Redaction.url(url).take(2048)
        val safe = headers(headers)
        return synchronized(this) {
            val row = Row(++sequence, method.take(16), safeUrl, safe)
            rows.addLast(row)
            if (rows.size > MAX_ROWS) {
                val old = rows.removeFirst()
                old.evicted = true
                bodies -= old.held
                dropped++
            }
            Call(this, row)
        }
    }

    private fun update(row: Row, change: Row.() -> Unit) = synchronized(this) {
        if (row.evicted) return@synchronized
        val before = row.held
        row.change()
        bodies += row.held - before
        for (old in rows) {
            if (bodies <= MAX_BODIES) break
            bodies -= old.held
            old.requestBody = null
            old.responseBody = null
        }
    }

    private fun summary(row: Row): Map<String, Any?> = linkedMapOf(
        "seq" to row.seq, "method" to row.method, "url" to row.url, "status" to row.status,
        "startedMs" to row.startedMs, "durationMs" to row.durationMs, "requestBytes" to row.requestBytes,
        "responseBytes" to row.responseBytes, "mime" to row.mime, "error" to row.error, "state" to row.state,
    )

    fun list(after: Long, limit: Int): Map<String, Any?> = synchronized(this) {
        val newer = rows.filter { it.seq > after }
        val page = newer.take(limit)
        val result = linkedMapOf<String, Any?>(
            "enabled" to enabled, "requests" to page.map(::summary), "dropped" to dropped,
            "nextAfter" to (page.lastOrNull()?.seq ?: after),
        )
        if (newer.size > limit) result["truncated"] = true
        result
    }

    fun detail(seq: Long): Map<String, Any?> = synchronized(this) {
        val row = rows.firstOrNull { it.seq == seq } ?: throw InspectError.notFound()
        LinkedHashMap(summary(row)).apply {
            put("requestHeaders", row.requestHeaders)
            put("responseHeaders", row.responseHeaders)
            put("requestBody", body(row.requestBody, row.requestHeaders, row.requestCut))
            put("responseBody", body(row.responseBody?.toByteArray(), row.responseHeaders, row.responseCut))
        }
    }
}

/** Milliseconds since the app process started. The platform bridge supplies the real start. */
object RuntimeClock {
    private val loaded = System.nanoTime()

    @Volatile var sinceStartMs: () -> Long = { (System.nanoTime() - loaded) / 1_000_000 }
}

private fun headers(fields: Map<String, String>): Map<String, String> =
    fields.entries.sortedBy { it.key }.take(100).associate { (name, value) ->
        val safe = when {
            Redaction.sensitive(name) -> Redaction.MARK
            name.lowercase() in listOf("location", "content-location", "referer") -> Redaction.url(value)
            else -> value
        }
        name.take(128) to safe.take(2048)
    }

private fun body(data: ByteArray?, headers: Map<String, String>, cut: Boolean): Map<String, Any?>? {
    if (data == null) return null
    val type = headers.entries.firstOrNull { it.key.equals("content-type", true) }?.value.orEmpty()
    var safe = Redaction.json(data)
    if (type.contains("x-www-form-urlencoded", true)) {
        safe = Redaction.form(safe.decodeToString()).toByteArray()
    } else if (type.contains("multipart/", true)) {
        safe = multipart(safe, type)
    }
    val kept = safe.copyOf(minOf(safe.size, NetworkLog.MAX_BODY))
    val truncated = cut || kept.size < safe.size
    val (encoding, content) = InspectContent.encode(kept, truncated)
    return mapOf("encoding" to encoding, "content" to content, "truncated" to truncated)
}

/** Replaces the content of parts whose field name is sensitive. */
private fun multipart(data: ByteArray, type: String): ByteArray {
    val hidden = Redaction.MARK.toByteArray()
    val at = type.indexOf("boundary=", ignoreCase = true)
    if (at < 0) return hidden
    val boundary = type.substring(at + 9).substringBefore(';').trim('"', ' ')
    if (boundary.isEmpty()) return hidden
    // Latin-1 maps every byte to one character and back.
    val parts = String(data, Charsets.ISO_8859_1).split("--$boundary").map { part ->
        val split = part.indexOf("\r\n\r\n")
        if (split < 0) return@map part
        val head = part.substring(0, split)
        val name = Regex("""name="?([^";\r\n]*)""").find(head)?.groupValues?.get(1)
        if (name == null || !Redaction.sensitive(name)) part else "$head\r\n\r\n${Redaction.MARK}\r\n"
    }
    return parts.joinToString("--$boundary").toByteArray(Charsets.ISO_8859_1)
}
