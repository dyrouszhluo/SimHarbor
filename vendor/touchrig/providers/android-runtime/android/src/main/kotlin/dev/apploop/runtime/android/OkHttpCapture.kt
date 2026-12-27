package dev.apploop.runtime.android

import dev.apploop.runtime.NetworkLog
import okhttp3.Interceptor
import okhttp3.MediaType
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.Response
import okhttp3.ResponseBody
import okio.Buffer
import okio.BufferedSource
import okio.ForwardingSource
import okio.Source
import okio.buffer

/**
 * Records OkHttp traffic for `inspect network`. This is the only file that refers to OkHttp: it is left out
 * of apps that do not use it.
 */
object NetworkCapture {
    /** Add with `OkHttpClient.Builder.addInterceptor`. It records nothing while no Debug bridge is active. */
    fun okHttpInterceptor(): Interceptor {
        NetworkLog.shared.enable()
        return CaptureInterceptor
    }
}

private object CaptureInterceptor : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val call = if (NetworkLog.recording) quietly { begin(request) } else null
        if (call == null) return chain.proceed(request)
        val response = try {
            chain.proceed(request)
        } catch (error: Throwable) {
            quietly { if (chain.call().isCanceled()) call.cancel() else call.fail(error) }
            throw error
        }
        return quietly { observe(chain, response, call) } ?: response
    }

    private inline fun <T> quietly(work: () -> T): T? = try {
        work()
    } catch (_: Throwable) {
        null
    }

    private fun begin(request: Request): NetworkLog.Call {
        val headers = request.headers
        val fields = linkedMapOf<String, String>()
        for (i in 0 until headers.size) {
            val name = headers.name(i)
            fields[name] = fields[name]?.let { "$it, ${headers.value(i)}" } ?: headers.value(i)
        }
        val body = request.body
        // OkHttp adds Content-Type after application interceptors.
        body?.let { quietly { it.contentType() } }?.let { fields["Content-Type"] = it.toString() }
        val call = NetworkLog.begin(request.method, request.url.toString(), fields)
        if (body != null) quietly { copy(body, call) }
        return call
    }

    /** Only a small body that can be written again is copied. */
    private fun copy(body: RequestBody, call: NetworkLog.Call) {
        val length = body.contentLength()
        // Both checks are missing before OkHttp 3.14.
        val once = try {
            body.isDuplex() || body.isOneShot()
        } catch (_: NoSuchMethodError) {
            false
        }
        if (once || length !in 0..NetworkLog.MAX_BODY.toLong()) {
            call.requestSize(length.takeIf { it >= 0 })
            return
        }
        val buffer = Buffer()
        body.writeTo(buffer)
        call.requestBody(buffer.readByteArray())
    }

    private fun observe(chain: Interceptor.Chain, response: Response, call: NetworkLog.Call): Response {
        val headers = response.headers
        val fields = linkedMapOf<String, String>()
        for (i in 0 until headers.size) {
            val name = headers.name(i)
            fields[name] = fields[name]?.let { "$it, ${headers.value(i)}" } ?: headers.value(i)
        }
        val body = response.body
        call.response(response.code, fields, headers["Content-Type"])
        // An upgraded connection has no body to follow, and an empty one may never be read.
        if (body == null || response.code == 101 || response.code == 204 || response.code == 304 ||
            response.request.method == "HEAD" || body.contentLength() == 0L
        ) {
            call.finish()
            return response
        }
        return response.newBuilder().body(Observed(body, chain, call)).build()
    }
}

/** Copies bytes as the app reads them; nothing is read ahead. */
private class Observed(
    private val body: ResponseBody,
    private val chain: Interceptor.Chain,
    private val call: NetworkLog.Call,
) : ResponseBody() {
    private val source: BufferedSource by lazy { tap(body.source()).buffer() }
    private var copied = 0

    override fun contentType(): MediaType? = body.contentType()

    override fun contentLength(): Long = body.contentLength()

    override fun source(): BufferedSource = source

    private fun tap(delegate: Source) = object : ForwardingSource(delegate) {
        override fun read(sink: Buffer, byteCount: Long): Long {
            val count = try {
                super.read(sink, byteCount)
            } catch (error: Throwable) {
                end(error)
                throw error
            }
            if (count < 0) end(null) else record(sink, count)
            return count
        }

        override fun close() {
            end(null)
            super.close()
        }
    }

    private fun record(sink: Buffer, count: Long) {
        try {
            val kept = minOf(count, (NetworkLog.MAX_BODY - copied).toLong())
            val chunk = Buffer()
            sink.copyTo(chunk, sink.size - count, kept)
            copied += kept.toInt()
            call.responseBody(chunk.readByteArray(), count)
        } catch (_: Throwable) {
            // Bookkeeping never disturbs the app's read.
        }
    }

    private fun end(error: Throwable?) {
        try {
            if (chain.call().isCanceled()) call.cancel()
            else if (error != null) call.fail(error)
            else call.finish()
        } catch (_: Throwable) {
            // Bookkeeping never disturbs the app's read.
        }
    }
}
