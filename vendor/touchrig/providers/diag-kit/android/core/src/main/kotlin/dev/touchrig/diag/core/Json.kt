package dev.touchrig.diag.core

/** Minimal JSON writer and strict reader, so the core has no dependencies. */
object Json {
    fun write(value: Any?): String = StringBuilder().also { append(it, value) }.toString()

    private fun append(out: StringBuilder, value: Any?) {
        when (value) {
            null -> out.append("null")
            is Boolean, is Int, is Long -> out.append(value)
            is Map<*, *> -> {
                out.append('{')
                value.entries.forEachIndexed { index, entry ->
                    if (index > 0) out.append(',')
                    string(out, entry.key.toString())
                    out.append(':')
                    append(out, entry.value)
                }
                out.append('}')
            }
            is List<*> -> {
                out.append('[')
                value.forEachIndexed { index, item ->
                    if (index > 0) out.append(',')
                    append(out, item)
                }
                out.append(']')
            }
            is Number -> {
                val number = value.toDouble()
                if (number.isNaN() || number.isInfinite()) out.append("null") else out.append(value)
            }
            else -> string(out, value.toString())
        }
    }

    private fun string(out: StringBuilder, text: String) {
        out.append('"')
        for (char in text) {
            when {
                char == '"' -> out.append("\\\"")
                char == '\\' -> out.append("\\\\")
                char == '\n' -> out.append("\\n")
                char == '\r' -> out.append("\\r")
                char == '\t' -> out.append("\\t")
                char < ' ' || char == '\u2028' || char == '\u2029' || char.isSurrogate() ->
                    out.append("\\u").append(char.code.toString(16).padStart(4, '0'))
                else -> out.append(char)
            }
        }
        out.append('"')
    }

    /** Returns the parsed object, or null if the text is not exactly one well formed object. */
    fun parseObject(text: String): Map<String, Any?>? = try {
        val reader = Reader(text)
        val value = reader.value(0)
        reader.space()
        @Suppress("UNCHECKED_CAST")
        if (reader.done()) value as? Map<String, Any?> else null
    } catch (_: IllegalArgumentException) {
        null
    } catch (_: IndexOutOfBoundsException) {
        null
    }

    private class Reader(private val text: String) {
        private var at = 0

        fun done() = at >= text.length

        fun space() {
            while (at < text.length && text[at] in " \t\r\n") at++
        }

        fun value(depth: Int): Any? {
            require(depth < 16)
            space()
            return when (text[at]) {
                '{' -> map(depth)
                '[' -> list(depth)
                '"' -> string()
                else -> literal()
            }
        }

        private fun map(depth: Int): Map<String, Any?> {
            at++
            val map = LinkedHashMap<String, Any?>()
            space()
            if (text[at] == '}') {
                at++
                return map
            }
            while (true) {
                space()
                require(text[at] == '"')
                val key = string()
                space()
                require(text[at++] == ':')
                map[key] = value(depth + 1)
                space()
                val next = text[at++]
                if (next == '}') return map
                require(next == ',')
            }
        }

        private fun list(depth: Int): List<Any?> {
            at++
            val list = ArrayList<Any?>()
            space()
            if (text[at] == ']') {
                at++
                return list
            }
            while (true) {
                list.add(value(depth + 1))
                space()
                val next = text[at++]
                if (next == ']') return list
                require(next == ',')
            }
        }

        private fun literal(): Any? {
            val start = at
            while (at < text.length && text[at] !in ",}] \t\r\n") at++
            return when (val word = text.substring(start, at)) {
                "null" -> null
                "true" -> true
                "false" -> false
                else -> word.toLongOrNull() ?: requireNotNull(word.toDoubleOrNull())
            }
        }

        private fun string(): String {
            at++
            val out = StringBuilder()
            while (true) {
                val char = text[at++]
                if (char == '"') return out.toString()
                if (char != '\\') {
                    out.append(char)
                    continue
                }
                when (val escape = text[at++]) {
                    'n' -> out.append('\n')
                    'r' -> out.append('\r')
                    't' -> out.append('\t')
                    'b' -> out.append('\b')
                    'f' -> out.append('\u000c')
                    'u' -> {
                        out.append(text.substring(at, at + 4).toInt(16).toChar())
                        at += 4
                    }
                    '"', '\\', '/' -> out.append(escape)
                    else -> throw IllegalArgumentException()
                }
            }
        }
    }
}
