package dev.touchrig.diag.core

import java.io.File
import java.io.FileOutputStream
import java.io.IOException

enum class DiagLevel { DEBUG, INFO, WARNING, ERROR }

data class Limits(
    val fileBytes: Long = 256L * 1024,
    val totalBytes: Long = 2L * 1024 * 1024,
    val maxAgeMillis: Long = 7L * 24 * 60 * 60 * 1000,
    val reports: Int = 20,
    val reportBytes: Int = 512 * 1024,
    val reportLogLines: Int = 200,
)

/** Rolling JSON lines files of one launch. All methods are thread safe; they never throw on I/O. */
class LogStore(
    root: File,
    private val launchId: String,
    private val limits: Limits = Limits(),
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val directory = File(root, "logs")
    private var index = 1
    private var size = 0L
    private var prepared = false

    @Synchronized
    fun append(line: String) {
        val bytes = (line + "\n").toByteArray()
        if (bytes.size > limits.fileBytes) return
        try {
            directory.mkdirs()
            if (!prepared) {
                prune()
                prepared = true
            }
            if (size > 0 && size + bytes.size > limits.fileBytes) {
                index++
                size = 0
                prune()
            }
            FileOutputStream(current(), true).use { it.write(bytes) }
            size += bytes.size
        } catch (_: IOException) {
        } catch (_: SecurityException) {
        }
    }

    private fun current() = File(directory, "%s-%04d.jsonl".format(java.util.Locale.ROOT, launchId, index))

    /** Deletes expired files, then the oldest until there is room for one full file. */
    @Synchronized
    fun prune() {
        val current = current()
        var files = (directory.listFiles() ?: return).filter { it.isFile && it.name.endsWith(".jsonl") }
        val cutoff = clock() - limits.maxAgeMillis
        files.filter { it != current && it.lastModified() < cutoff }.forEach { it.delete() }
        files = files.filter { it.exists() }.sortedWith(compareBy<File> { it.lastModified() }.thenBy { it.name })
        var total = files.sumOf { it.length() }
        for (file in files) {
            if (total <= limits.totalBytes - limits.fileBytes) break
            if (file == current) continue
            val length = file.length()
            if (file.delete()) total -= length
        }
    }

    companion object {
        /** The last well formed lines written by a launch, oldest first. Damaged lines are skipped. */
        fun tail(root: File, launchId: String, maxLines: Int): List<Map<String, Any?>> {
            if (!Ids.isValid(launchId)) return emptyList()
            val files = File(root, "logs").listFiles()
                ?.filter { it.isFile && it.name.startsWith("$launchId-") && it.name.endsWith(".jsonl") }
                ?.sortedByDescending { it.name }
                ?: return emptyList()
            val newestFirst = ArrayList<Map<String, Any?>>()
            for (file in files) {
                if (newestFirst.size >= maxLines) break
                val lines = try {
                    if (file.length() > Limits().fileBytes * 2) continue
                    file.readText().split('\n')
                } catch (_: IOException) {
                    continue
                }
                for (line in lines.asReversed()) {
                    if (newestFirst.size >= maxLines) break
                    if (line.isEmpty()) continue
                    val parsed = Json.parseObject(line) ?: continue
                    if (parsed["launchId"] == launchId) newestFirst.add(parsed)
                }
            }
            return newestFirst.asReversed()
        }
    }
}
