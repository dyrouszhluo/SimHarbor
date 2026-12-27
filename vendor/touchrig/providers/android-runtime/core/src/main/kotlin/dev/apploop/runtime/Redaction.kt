package dev.apploop.runtime

import java.net.URLDecoder
import java.util.Base64
import java.util.Date

/** Everything leaving the app goes through these. Same names and rules as the iOS kit. */
object Redaction {
    const val MARK = "[REDACTED]"
    private val words = listOf(
        "password", "passwd", "secret", "token", "authorization", "cookie", "credential",
        "apikey", "privatekey", "sessionkey",
    )
    private val camel = Regex("([a-z])([A-Z])")
    private val acronym = Regex("([A-Z]+)([A-Z][a-z])")
    private val link = Regex("""https?://[^\s"'<>]+""")

    fun sensitive(name: String): Boolean {
        val plain = name.lowercase().filter { it != '-' && it != '_' }
        if (words.any { it in plain }) return true
        if ("otp" !in plain) return false
        // "otp" only as a word: split at punctuation, digits and camel case.
        val split = name.replace(camel, "$1 $2").replace(acronym, "$1 $2")
        return "otp" in split.lowercase().split(Regex("""[^\p{L}]+"""))
    }

    /** Replaces the values of sensitive keys in JSON text. Works on truncated and line-delimited JSON too. */
    fun json(data: ByteArray): ByteArray {
        val size = data.size
        val result = java.io.ByteArrayOutputStream()
        var copied = 0
        var index = 0
        val quote = '"'.code.toByte()
        val slash = '\\'.code.toByte()
        fun space(at: Int) = data[at].toInt().let { it == 9 || it == 10 || it == 13 || it == 32 }
        fun closing(start: Int): Int {
            var at = start + 1
            while (at < size && data[at] != 10.toByte()) {
                if (data[at] == slash) {
                    at += 2
                    continue
                }
                if (data[at] == quote) return at
                at++
            }
            return -1
        }
        while (index < size) {
            val close = if (data[index] == quote) closing(index) else -1
            if (close < 0) {
                index++
                continue
            }
            var after = close + 1
            while (after < size && space(after)) after++
            if (after >= size || data[after] != ':'.code.toByte()) {
                index = close + 1
                continue
            }
            val key = unescape(String(data, index + 1, close - index - 1, Charsets.UTF_8))
            after++
            while (after < size && space(after)) after++
            if (!sensitive(key)) {
                index = after
                continue
            }
            // Skip the whole value: a string, a scalar, or a balanced object or array.
            var at = after
            var depth = 0
            while (at < size) {
                val byte = data[at].toInt().toChar()
                if (byte == '"') {
                    var end = at + 1
                    while (end < size && data[end] != quote) end += if (data[end] == slash) 2 else 1
                    at = end + 1
                    if (depth == 0) break
                    continue
                }
                if (byte == '{' || byte == '[') {
                    depth++
                } else if (byte == '}' || byte == ']') {
                    if (depth == 0) break
                    depth--
                    if (depth == 0) {
                        at++
                        break
                    }
                } else if (depth == 0 && (byte == ',' || byte == '\n')) {
                    break
                }
                at++
            }
            at = minOf(at, size)
            result.write(data, copied, after - copied)
            result.write("\"$MARK\"".toByteArray())
            copied = at
            index = at
        }
        if (copied == 0) return data
        result.write(data, copied, size - copied)
        return result.toByteArray()
    }

    private fun unescape(key: String): String {
        if ('\\' !in key) return key
        return Regex("""\\(u[0-9a-fA-F]{4}|.)""").replace(key) {
            val escape = it.groupValues[1]
            if (escape.length == 5) escape.substring(1).toInt(16).toChar().toString() else escape
        }
    }

    fun text(value: String): String =
        if (value.startsWith("http://") || value.startsWith("https://")) url(value)
        else json(value.toByteArray()).decodeToString()

    /** Redacts URLs found inside free text such as an error message. */
    internal fun links(value: String): String = link.replace(value) { url(it.value) }

    fun form(value: String): String = value.split('&').joinToString("&") { item ->
        val name = item.substringBefore('=')
        val plain = try {
            URLDecoder.decode(name, "UTF-8")
        } catch (_: IllegalArgumentException) {
            name
        }
        if (name.length < item.length && sensitive(plain)) "$name=$MARK" else item
    }

    /** Query items, fragment items and user information. */
    fun url(value: String): String {
        val hash = value.indexOf('#')
        val fragment = if (hash < 0) null else value.substring(hash + 1)
        var head = if (hash < 0) value else value.substring(0, hash)
        val mark = head.indexOf('?')
        val query = if (mark < 0) null else head.substring(mark + 1)
        if (mark >= 0) head = head.substring(0, mark)
        val start = head.indexOf("//")
        if (start >= 0) {
            val end = head.indexOf('/', start + 2).let { if (it < 0) head.length else it }
            val at = head.lastIndexOf('@', end - 1)
            if (at >= start + 2) head = head.removeRange(start + 2, at + 1)
        }
        return head + (query?.let { "?" + form(it) } ?: "") + (fragment?.let { "#" + form(it) } ?: "")
    }

    /** A JSON-safe, redacted, bounded copy of a preference value or notification payload. */
    fun value(raw: Any?, limit: Int = 65_536): Any? {
        var nodes = 0
        fun walk(item: Any?, depth: Int): Any? {
            // The host accepts at most 32 levels.
            if (++nodes > 20_000 || depth > 30) return null
            return when (item) {
                is String -> text(item).take(limit)
                is Boolean, is Int, is Long, is Short, is Byte -> item
                is Float -> if (item.isFinite()) item.toDouble() else null
                is Double -> if (item.isFinite()) item else null
                is Date -> item.toInstant().toString()
                is ByteArray -> bytes(item, limit)
                is Map<*, *> -> item.entries.associate { (key, child) ->
                    val name = key.toString()
                    name.take(256) to if (sensitive(name)) MARK else walk(child, depth + 1)
                }
                is Iterable<*> -> item.take(5000).map { walk(it, depth + 1) }
                is Array<*> -> item.take(5000).map { walk(it, depth + 1) }
                else -> null
            }
        }
        return walk(raw, 0)
    }

    private fun bytes(data: ByteArray, limit: Int): Any {
        val first = data.take(256).firstOrNull { it.toInt() !in listOf(9, 10, 13, 32) }?.toInt()?.toChar()
        if (first == '{' || first == '[') return json(data).decodeToString().take(limit)
        return if (data.size <= 16_384) Base64.getEncoder().encodeToString(data) else mapOf("dataBytes" to data.size)
    }
}
