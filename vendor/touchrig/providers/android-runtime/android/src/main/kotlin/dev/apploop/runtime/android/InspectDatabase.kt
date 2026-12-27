package dev.apploop.runtime.android

import android.database.Cursor
import android.database.DatabaseErrorHandler
import android.database.sqlite.SQLiteDatabase
import android.os.CancellationSignal
import android.os.Handler
import android.os.HandlerThread
import dev.apploop.runtime.InspectError
import dev.apploop.runtime.InspectFiles
import dev.apploop.runtime.Redaction
import dev.apploop.runtime.SqlGuard

/** Read-only SQLite access on a connection of its own. */
internal class InspectDatabase(private val files: InspectFiles) {
    private val clock by lazy { Handler(HandlerThread("AppLoopRuntime-sql").apply { start() }.looper) }

    fun list(): Map<String, Any?> {
        val found = files.list(50, listOf("databases", "files", "no_backup"), files::isDatabase)
        return mapOf(
            "databases" to found.entries.map { mapOf("path" to it.path, "bytes" to it.bytes) },
            "truncated" to found.truncated,
        )
    }

    private fun <T> open(path: String, work: (SQLiteDatabase, CancellationSignal) -> T): T {
        val target = files.resolve(path)
        if (!files.isDatabase(target)) throw InspectError.arguments()
        val db = SQLiteDatabase.openDatabase(
            target.path, null, SQLiteDatabase.OPEN_READONLY or SQLiteDatabase.NO_LOCALIZED_COLLATORS,
            // The default handler deletes a corrupt database.
            DatabaseErrorHandler { },
        )
        val signal = CancellationSignal()
        val expire = Runnable { signal.cancel() }
        clock.postDelayed(expire, 1_000)
        return try {
            work(db, signal)
        } finally {
            clock.removeCallbacks(expire)
            db.close()
        }
    }

    private fun <T> SQLiteDatabase.rows(sql: String, signal: CancellationSignal, row: (Cursor) -> T): List<T> =
        rawQuery(sql, null, signal).use { cursor ->
            val result = ArrayList<T>()
            while (cursor.moveToNext()) result.add(row(cursor))
            result
        }

    fun tables(path: String): Map<String, Any?> = open(path) { db, signal ->
        val found = db.rows(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' " +
                "AND name NOT LIKE 'sqlite~_%' ESCAPE '~' ORDER BY name LIMIT 201",
            signal,
        ) { it.getString(0) to it.getString(1) }
        val tables = found.take(200).map { (name, sql) ->
            val count = try {
                db.rows("SELECT count(*) FROM ${SqlGuard.quote(name)}", signal) { it.getLong(0) }.firstOrNull()
            } catch (_: RuntimeException) {
                null
            }
            mapOf("name" to name, "sql" to sql?.take(4096), "rows" to count)
        }
        mapOf("path" to path, "tables" to tables, "truncated" to (found.size > 200))
    }

    /** Shadow every table with sensitive columns, and every view, in the temp schema. */
    private fun hide(db: SQLiteDatabase, signal: CancellationSignal) {
        val objects = db.rows(
            "SELECT type, name, sql FROM sqlite_master WHERE type IN ('table', 'view')", signal,
        ) { Triple(it.getString(0), it.getString(1), it.getString(2).orEmpty()) }
        for ((type, name, sql) in objects) {
            if (name.startsWith("sqlite_", ignoreCase = true)) continue
            val statement = if (type == "view") {
                SqlGuard.tempView(sql)
            } else {
                val columns = try {
                    db.rawQuery("SELECT * FROM main.${SqlGuard.quote(name)} LIMIT 0", null, signal)
                        .use { it.columnNames.toList() }
                } catch (_: RuntimeException) {
                    db.execSQL(SqlGuard.emptyView(name))
                    continue
                }
                SqlGuard.hidingView(name, columns) ?: continue
            }
            // What cannot be shadowed faithfully reads as empty.
            try {
                db.execSQL(statement ?: SqlGuard.emptyView(name))
            } catch (_: RuntimeException) {
                db.execSQL(SqlGuard.emptyView(name))
            }
        }
    }

    fun query(path: String, sql: String, limit: Int): Map<String, Any?> = open(path) { db, signal ->
        if (!SqlGuard.allows(sql)) throw InspectError.arguments()
        // Pragmas return no stored values, and should describe the real tables.
        if (!sql.trimStart().startsWith("pragma", ignoreCase = true)) hide(db, signal)
        // The statement is compiled here; errors found while stepping surface below.
        val cursor = try {
            db.rawQuery(sql, null, signal).also { it.columnNames }
        } catch (_: android.database.sqlite.SQLiteException) {
            throw InspectError.arguments()
        }
        cursor.use {
            val columns = cursor.columnNames.toList()
            val hidden = columns.map(Redaction::sensitive)
            val rows = ArrayList<List<Any?>>()
            var cost = 0
            var truncated = false
            while (cursor.moveToNext()) {
                if (rows.size == limit || cost > 300_000) {
                    truncated = true
                    break
                }
                val row = columns.indices.map { column ->
                    if (hidden[column]) Redaction.MARK else when (cursor.getType(column)) {
                        Cursor.FIELD_TYPE_INTEGER -> cursor.getLong(column)
                        Cursor.FIELD_TYPE_FLOAT -> cursor.getDouble(column).takeIf { it.isFinite() }
                        Cursor.FIELD_TYPE_STRING -> Redaction.text(cursor.getString(column)).take(4096)
                        Cursor.FIELD_TYPE_BLOB -> mapOf("blobBytes" to cursor.getBlob(column).size)
                        else -> null
                    }
                }
                cost += row.sumOf { value -> (value as? String)?.length ?: 16 }
                rows.add(row)
            }
            mapOf("path" to path, "columns" to columns, "rows" to rows, "truncated" to truncated)
        }
    }
}
