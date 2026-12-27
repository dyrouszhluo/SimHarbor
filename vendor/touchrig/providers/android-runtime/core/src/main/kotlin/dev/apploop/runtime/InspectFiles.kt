package dev.apploop.runtime

import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.attribute.BasicFileAttributes

/** Storage reads inside the app's data directory. Symbolic links are neither listed nor followed out. */
class InspectFiles(private val home: File) {
    class Entry(val path: String, val bytes: Long, val modifiedMs: Long, val file: File)

    class Listing(val entries: List<Entry>, val truncated: Boolean)

    fun list(limit: Int, roots: List<String> = ROOTS, matching: (File) -> Boolean = { true }): Listing {
        val result = ArrayList<Entry>()
        var visited = 0
        fun walk(directory: File, path: String, depth: Int): Boolean {
            for (name in directory.list()?.sorted().orEmpty()) {
                if (++visited > 20_000 || depth > 32) return false
                val relative = "$path/$name"
                if (relative == PRIVATE) continue
                val file = File(directory, name)
                val info = attributes(file) ?: continue
                if (info.isDirectory) {
                    if (!walk(file, relative, depth + 1)) return false
                } else if (info.isRegularFile && matching(file)) {
                    if (result.size == limit) return false
                    result.add(Entry(relative, info.size(), info.lastModifiedTime().toMillis(), file))
                }
            }
            return true
        }
        var complete = true
        for (root in roots) {
            val directory = File(home, root)
            if (attributes(directory)?.isDirectory == true && !walk(directory, root, 0)) complete = false
        }
        return Listing(result, !complete)
    }

    private fun attributes(file: File): BasicFileAttributes? = try {
        Files.readAttributes(file.toPath(), BasicFileAttributes::class.java, LinkOption.NOFOLLOW_LINKS)
    } catch (_: IOException) {
        null
    }

    /** The real file for a data-relative path that stays inside an allowed root. */
    fun resolve(path: String): File {
        if (path.startsWith("/") || '\u0000' in path || ".." in path.split('/')) throw InspectError.arguments()
        val base: File
        val target: File
        try {
            base = home.toPath().toRealPath().toFile()
            target = File(base, path).toPath().toRealPath().toFile()
        } catch (_: IOException) {
            throw InspectError.notFound()
        }
        val inside = ROOTS.any { target.path.startsWith("${base.path}/$it/") }
        if (!inside || target.path.startsWith("${base.path}/$PRIVATE/")) throw InspectError.arguments()
        if (!target.isFile) throw InspectError.notFound()
        return target
    }

    fun read(path: String, offset: Long, limit: Int): Map<String, Any?> {
        val target = resolve(path)
        val preferences = target.path.startsWith("${home.toPath().toRealPath()}/shared_prefs/")
        RandomAccessFile(target, "r").use { handle ->
            val size = handle.length()
            fun part(from: Long, count: Int): ByteArray {
                if (from >= size) return ByteArray(0)
                handle.seek(from)
                val data = ByteArray(minOf(count.toLong(), size - from).toInt())
                handle.readFully(data)
                return data
            }
            val head = part(0, 16)
            val opaque = preferences || head.contentEquals(SQLITE_MAGIC) ||
                listOf("-wal", "-shm", "-journal", ".preferences_pb").any { target.name.endsWith(it) }
            val named = (path.split('/') + target.name).any(Redaction::sensitive)
            // The redacted form of the whole file, so offsets stay consistent. Null for large files.
            val whole = when {
                // Raw preferences, databases and journals cannot be redacted; use keys and the database kind.
                opaque || named -> Redaction.MARK.toByteArray()
                size <= WHOLE -> Redaction.json(part(0, WHOLE.toInt()))
                head.firstOrNull() == '{'.code.toByte() || head.firstOrNull() == '['.code.toByte() ->
                    Redaction.MARK.toByteArray()
                else -> null
            }
            val total = whole?.size?.toLong() ?: size
            val raw = if (whole == null) {
                part(offset, limit)
            } else {
                val from = minOf(offset, total).toInt()
                whole.copyOfRange(from, minOf(from + limit.toLong(), total).toInt())
            }
            val shown = if (whole == null) Redaction.json(raw) else raw
            var (encoding, content, held) = InspectContent.encode(shown, offset + raw.size < total)
            // Heavily escaped text would not fit in one line.
            if (encoding == "utf8" && content.sumOf { if (it.code < 32) 6.toInt() else 1 } > 300_000) {
                encoding = "base64"
                content = java.util.Base64.getEncoder().encodeToString(shown)
                held = 0
            }
            val next = offset + raw.size - held
            return linkedMapOf(
                "path" to path, "bytes" to total, "offset" to offset, "encoding" to encoding,
                "content" to content, "next" to next.takeIf { it < total },
            )
        }
    }

    fun isDatabase(file: File): Boolean = try {
        RandomAccessFile(file, "r").use { handle ->
            val head = ByteArray(SQLITE_MAGIC.size)
            handle.length() >= head.size && run {
                handle.readFully(head)
                head.contentEquals(SQLITE_MAGIC)
            }
        }
    } catch (_: IOException) {
        false
    }

    companion object {
        val ROOTS = listOf("files", "databases", "cache", "no_backup", "shared_prefs")
        /** The bridge's own directory holds the stream key. */
        private const val PRIVATE = "files/AppLoopRuntime"
        private const val WHOLE = 4L shl 20
        private val SQLITE_MAGIC = "SQLite format 3\u0000".toByteArray()
    }
}
