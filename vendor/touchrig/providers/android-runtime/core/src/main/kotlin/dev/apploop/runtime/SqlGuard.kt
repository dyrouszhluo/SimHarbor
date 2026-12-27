package dev.apploop.runtime

/**
 * Android exposes no SQLite authorizer, so a query is checked by its tokens before it runs: one read
 * statement that cannot name the schema behind the views that hide sensitive columns.
 */
object SqlGuard {
    private val starts = setOf("select", "with", "values", "explain", "pragma")
    private val readPragmas = setOf(
        "table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo", "foreign_key_list",
    )
    private val valuePragmas = setOf(
        "user_version", "schema_version", "application_id", "journal_mode", "page_count", "page_size",
        "freelist_count", "encoding", "database_list", "data_version",
    )
    private val banned = setOf("load_extension", "fts3_tokenizer", "sqlite_dbpage", "sqlite_dbdata", "sqlite_dbptr")

    private class Token(val text: String, val word: Boolean, val quoted: Boolean)

    /** Comments are dropped. Null for anything this cannot read the way SQLite does. */
    private fun tokens(sql: String): List<Token>? {
        val result = ArrayList<Token>()
        var at = 0
        // SQLite takes every non-ASCII character as part of a name.
        fun part(c: Char) = c.isLetterOrDigit() || c == '_' || c == '$' || c.code > 127
        while (at < sql.length) {
            val c = sql[at]
            when {
                // Some SQLite releases read a byte order mark as space.
                c == '\u0000' -> return null
                c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\u000C' -> at++
                sql.startsWith("--", at) -> at = sql.indexOf('\n', at).let { if (it < 0) sql.length else it + 1 }
                sql.startsWith("/*", at) -> at = sql.indexOf("*/", at + 2).let { if (it < 0) sql.length else it + 2 }
                c == '\'' || c == '"' || c == '`' || c == '[' -> {
                    val close = if (c == '[') ']' else c
                    val text = StringBuilder()
                    at++
                    while (true) {
                        if (at >= sql.length) return null
                        if (sql[at] == close) {
                            // A doubled quote stands for itself, except inside brackets.
                            if (close != ']' && at + 1 < sql.length && sql[at + 1] == close) at++ else break
                        }
                        text.append(sql[at++])
                    }
                    at++
                    result.add(Token(text.toString(), word = true, quoted = true))
                }
                c == '\uFEFF' -> return null
                part(c) -> {
                    val start = at
                    while (at < sql.length && part(sql[at]) && sql[at] != '\uFEFF') at++
                    result.add(Token(sql.substring(start, at), word = true, quoted = false))
                }
                else -> {
                    result.add(Token(c.toString(), word = false, quoted = false))
                    at++
                }
            }
        }
        return result
    }

    private fun Token.symbol(value: String) = !word && text == value

    private fun qualifies(tokens: List<Token>, names: Set<String>) = tokens.indices.any {
        tokens[it].word && tokens[it].text.lowercase() in names && tokens.getOrNull(it + 1)?.symbol(".") == true
    }

    /** True when a stored view names the main schema, or cannot be read. */
    fun namesMain(sql: String): Boolean = tokens(sql)?.let { qualifies(it, setOf("main")) } ?: true

    fun allows(sql: String): Boolean {
        val all = tokens(sql) ?: return false
        var end = all.size
        while (end > 0 && all[end - 1].symbol(";")) end--
        val tokens = all.subList(0, end)
        val first = tokens.firstOrNull() ?: return false
        if (first.quoted || first.text.lowercase() !in starts || tokens.any { it.symbol(";") }) return false
        if (qualifies(tokens, setOf("main", "temp"))) return false
        for (token in tokens) {
            if (!token.word) continue
            val name = token.text.lowercase()
            if (name in banned) return false
            // Table-valued forms of pragmas follow the same list.
            if (name.startsWith("pragma_") && name.removePrefix("pragma_").let {
                    it !in readPragmas && it !in valuePragmas
                }
            ) {
                return false
            }
        }
        return first.text.lowercase() != "pragma" || pragma(tokens.drop(1))
    }

    /** `name` for a value, `name(argument)` for a listing. */
    private fun pragma(rest: List<Token>): Boolean {
        val name = rest.firstOrNull()?.takeIf { it.word }?.text?.lowercase() ?: return false
        if (rest.size == 1) return name in readPragmas || name in valuePragmas
        return name in readPragmas && rest.size == 4 && rest[1].symbol("(") && rest[2].word && rest[3].symbol(")")
    }

    fun quote(name: String): String = "\"" + name.replace("\"", "\"\"") + "\""

    /** The view that shadows [table] with its sensitive columns reading NULL, or null when it has none. */
    fun hidingView(table: String, columns: List<String>): String? {
        if (columns.none(Redaction::sensitive)) return null
        val list = columns.joinToString {
            if (Redaction.sensitive(it)) "NULL AS ${quote(it)}" else quote(it)
        }
        return "CREATE TEMP VIEW ${quote(table)} AS SELECT $list FROM main.${quote(table)}"
    }

    fun emptyView(name: String): String = "CREATE TEMP VIEW ${quote(name)} AS SELECT NULL AS hidden WHERE 0"

    private val createView = Regex("""^\s*CREATE\s+VIEW\b""", RegexOption.IGNORE_CASE)

    /** The stored view recreated in the temp schema, so it reads through the hiding views. */
    fun tempView(sql: String): String? =
        if (namesMain(sql) || !createView.containsMatchIn(sql)) null else createView.replace(sql, "CREATE TEMP VIEW")
}
