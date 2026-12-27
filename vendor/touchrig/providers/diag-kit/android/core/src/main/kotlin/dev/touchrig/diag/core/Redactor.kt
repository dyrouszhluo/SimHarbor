package dev.touchrig.diag.core

object Redactor {
    const val MASK = "[REDACTED]"
    const val MAX_MESSAGE = 1024
    const val MAX_VALUE = 256
    const val MAX_NAME = 64
    const val MAX_FIELDS = 16

    /** Regular expressions only ever see this much text. */
    private const val SCAN_LIMIT = 8192

    private val sensitive = listOf("password", "token", "secret", "cookie", "authorization", "email", "phone")
    private val urlQuery = Regex("""(?<![A-Za-z0-9+.\-])([A-Za-z][A-Za-z0-9+.\-]{0,30}://[^\s?#"'<>]*\?)[^\s#"'<>]+""")
    private val bearer = Regex("""(?i)\b(bearer)\s+[A-Za-z0-9._~+/=\-]+""")
    private val jwt = Regex("""eyJ[A-Za-z0-9_\-]{2,}+\.[A-Za-z0-9_\-]{2,}+\.[A-Za-z0-9_\-]*+""")
    private val email = Regex("""(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]++@[A-Za-z0-9\-]++(?:\.[A-Za-z0-9\-]++)+""")

    fun text(value: String, limit: Int = MAX_MESSAGE): String {
        var out = if (value.length > SCAN_LIMIT) value.substring(0, SCAN_LIMIT) else value
        if (out.contains("://")) out = urlQuery.replace(out) { it.groupValues[1] + MASK }
        if (out.contains("bearer", ignoreCase = true)) out = bearer.replace(out) { it.groupValues[1] + " " + MASK }
        if (out.contains("eyJ")) out = jwt.replace(out, MASK)
        if (out.contains('@')) out = email.replace(out, MASK)
        return truncate(out, limit)
    }

    fun fields(fields: Map<String, Any?>): Map<String, Any> {
        val out = LinkedHashMap<String, Any>()
        for ((key, value) in fields) {
            if (out.size >= MAX_FIELDS) break
            if (value == null) continue
            out[text(key, MAX_NAME)] = when {
                sensitive.any { key.contains(it, ignoreCase = true) } -> MASK
                value is Int || value is Long || value is Boolean -> value
                value is Short || value is Byte -> (value as Number).toInt()
                else -> text(value.toString(), MAX_VALUE)
            }
        }
        return out
    }

    /** Truncates without splitting a surrogate pair. */
    fun truncate(value: String, limit: Int): String {
        if (value.length <= limit) return value
        val end = if (value[limit - 1].isHighSurrogate()) limit - 1 else limit
        return value.substring(0, end)
    }
}
