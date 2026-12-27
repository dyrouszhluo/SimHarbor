package dev.apploop.runtime

import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.util.Base64

/** Why an inspection was refused; [code] goes to the host. */
class InspectError(val code: String) : Exception(code) {
    companion object {
        fun arguments() = InspectError("INVALID_ARGUMENTS")
        fun unavailable() = InspectError("INSPECT_UNAVAILABLE")
        fun notFound() = InspectError("INSPECT_NOT_FOUND")
        fun failed() = InspectError("INSPECT_FAILED")
        fun tooLarge() = InspectError("INSPECT_TOO_LARGE")
    }
}

/** One accepted kind and params of an "inspect" frame. */
sealed class InspectQuery {
    object Process : InspectQuery()
    data class Screen(val views: Boolean) : InspectQuery()
    object Storage : InspectQuery()
    data class Preference(val key: String) : InspectQuery()
    data class FilePart(val path: String, val offset: Long, val limit: Int) : InspectQuery()
    object Databases : InspectQuery()
    data class Tables(val path: String) : InspectQuery()
    data class Sql(val path: String, val sql: String, val limit: Int) : InspectQuery()
    data class Requests(val after: Long, val limit: Int) : InspectQuery()
    data class RequestDetail(val seq: Long) : InspectQuery()
    object Push : InspectQuery()

    companion object {
        /** Null when the kind or params are not accepted. */
        fun parse(kind: String, params: Map<*, *>): InspectQuery? {
            val keys = params.keys
            fun int(key: String, range: LongRange, fallback: Long? = null): Long? {
                if (key !in keys) return fallback
                val value = params[key]
                return if (value is Int || value is Long) (value as Number).toLong().takeIf { it in range } else null
            }
            fun string(key: String) = (params[key] as? String)?.takeIf { it.isNotEmpty() && '\u0000' !in it }
            return when (kind) {
                "process" -> Process.takeIf { keys.isEmpty() }
                "push" -> Push.takeIf { keys.isEmpty() }
                "screen" -> when {
                    keys.isEmpty() -> Screen(false)
                    keys == setOf("views") -> (params["views"] as? Boolean)?.let(::Screen)
                    else -> null
                }
                "storage" -> when {
                    keys.isEmpty() -> Storage
                    keys == setOf("key") -> (params["key"] as? String)?.let(::Preference)
                    setOf("path", "offset", "limit").containsAll(keys) -> {
                        val path = string("path")
                        val offset = int("offset", 0L..Int.MAX_VALUE, 0)
                        val limit = int("limit", 1L..65_536, 16_384)
                        if (path == null || offset == null || limit == null) null
                        else FilePart(path, offset, limit.toInt())
                    }
                    else -> null
                }
                "database" -> {
                    val path = string("path")
                    when {
                        keys.isEmpty() -> Databases
                        path == null -> null
                        keys == setOf("path") -> Tables(path)
                        setOf("path", "sql", "limit").containsAll(keys) -> {
                            val sql = string("sql")
                            val limit = int("limit", 1L..200, 50)
                            if (sql == null || limit == null) null else Sql(path, sql, limit.toInt())
                        }
                        else -> null
                    }
                }
                "network" -> if (keys == setOf("seq")) {
                    int("seq", 0L..Long.MAX_VALUE)?.let(::RequestDetail)
                } else if (setOf("after", "limit").containsAll(keys)) {
                    val after = int("after", 0L..Long.MAX_VALUE, 0)
                    val limit = int("limit", 1L..100, 50)
                    if (after == null || limit == null) null else Requests(after, limit.toInt())
                } else {
                    null
                }
                else -> null
            }
        }
    }
}

/**
 * Answers one query. Called off the owning thread; call [respond] once, from any thread. A failure
 * that is not an [InspectError] is reported as INSPECT_FAILED.
 */
fun interface InspectHandler {
    fun inspect(query: InspectQuery, respond: (Result<Map<String, Any?>>) -> Unit)
}

internal object InspectContent {
    /** UTF-8 when possible, holding back a character split by the chunk end (the third value, in bytes). */
    fun encode(data: ByteArray, more: Boolean): Triple<String, String, Int> {
        if (0.toByte() !in data) {
            for (held in 0..(if (more) 3 else 0)) {
                if (held >= data.size && held != 0) break
                try {
                    val text = Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(data, 0, data.size - held))
                    return Triple("utf8", text.toString(), held)
                } catch (_: CharacterCodingException) {
                    // Try again without the last byte.
                }
            }
        }
        return Triple("base64", Base64.getEncoder().encodeToString(data), 0)
    }

    private val lists = listOf(
        "files", "defaults", "databases", "tables", "requests", "delivered", "pending", "received", "rows", "controllers",
    )

    /** Halve the largest list (or body) of an oversized result and mark it cut. Null when nothing is left to cut. */
    fun shrink(result: Map<String, Any?>): Map<String, Any?>? {
        val copy = LinkedHashMap(result)
        val views = result["views"] as? Map<*, *>
        val nodes = views?.get("nodes") as? List<*>
        if (views != null && nodes != null && nodes.size > 1) {
            copy["views"] = views + mapOf("nodes" to nodes.take(nodes.size / 2), "truncated" to true)
            return copy
        }
        val largest = lists.mapNotNull { key -> (result[key] as? List<*>)?.let { key to it } }
            .maxByOrNull { it.second.size }
        if (largest != null && largest.second.isNotEmpty()) {
            val (key, list) = largest
            val kept = list.size / 2
            // Newest pushes are last.
            copy[key] = if (key == "received") list.takeLast(kept) else list.take(kept)
            copy["truncated"] = true
            if (key == "requests") {
                if (kept == 0) return null
                copy["nextAfter"] = (list[kept - 1] as? Map<*, *>)?.get("seq") ?: return null
            }
            return copy
        }
        var cut = false
        for (key in listOf("requestBody", "responseBody")) {
            val body = result[key] as? Map<*, *> ?: continue
            val content = body["content"] as? String ?: continue
            if (content.length <= 512) continue
            var half = content.length / 2
            if (body["encoding"] == "base64") half = half / 4 * 4
            else if (content[half - 1].isHighSurrogate()) half--
            copy[key] = body + mapOf("content" to content.substring(0, half), "truncated" to true)
            cut = true
        }
        return copy.takeIf { cut }
    }
}

/** utime, stime (in clock ticks) and name from a /proc stat line. */
data class ProcStat(val name: String, val userTicks: Long, val systemTicks: Long) {
    companion object {
        /** Names may contain spaces and parentheses, so fields are counted after the last ')'. */
        fun parse(line: String): ProcStat? {
            val open = line.indexOf('(')
            val close = line.lastIndexOf(')')
            if (open < 0 || close < open) return null
            val fields = line.substring(close + 1).trim().split(' ')
            val user = fields.getOrNull(11)?.toLongOrNull() ?: return null
            val system = fields.getOrNull(12)?.toLongOrNull() ?: return null
            return ProcStat(line.substring(open + 1, close), user, system)
        }
    }
}

/** Payloads the app reported receiving: the newest 50, redacted before they are stored. */
object PushLog {
    private val received = ArrayDeque<Map<String, Any?>>()

    fun record(data: Map<String, Any?>) {
        var value = Redaction.value(data, limit = 4096)
        if (weight(value) > 8192) value = mapOf("truncated" to true)
        val row = mapOf("atMs" to RuntimeClock.sinceStartMs(), "userInfo" to value)
        synchronized(received) {
            received.addLast(row)
            if (received.size > 50) received.removeFirst()
        }
    }

    fun received(): List<Map<String, Any?>> = synchronized(received) { received.toList() }

    private fun weight(value: Any?): Int = when (value) {
        is String -> value.toByteArray().size + 2
        is Map<*, *> -> value.entries.sumOf { weight(it.key) + weight(it.value) + 2 } + 2
        is List<*> -> value.sumOf { weight(it) + 1 } + 2
        else -> value.toString().length
    }
}
