package dev.touchrig.diag.core

import java.io.File
import java.io.FileOutputStream
import java.io.IOException

class ReportStore(private val root: File, private val limits: Limits = Limits()) {
    private val directory = File(root, "reports")

    /** Adds the launch's latest logs and writes atomically. Returns true if the report is on disk. */
    @Synchronized
    fun write(report: Map<String, Any?>): Boolean {
        val id = report["id"] as? String ?: return false
        val launchId = report["launchId"] as? String ?: return false
        if (!Ids.isValid(id) || !Ids.isValid(launchId)) return false
        val target = File(directory, "$id.json")
        if (target.exists()) return true
        val text = Report.encode(report, LogStore.tail(root, launchId, limits.reportLogLines), limits.reportBytes)
            ?: return false
        val temporary = File(directory, ".$id.tmp")
        return try {
            directory.mkdirs()
            FileOutputStream(temporary).use {
                it.write(text.toByteArray())
                it.fd.sync()
            }
            (report["capturedAt"] as? Number)?.let { temporary.setLastModified(it.toLong()) }
            val renamed = temporary.renameTo(target)
            if (!renamed) temporary.delete()
            prune()
            renamed
        } catch (_: IOException) {
            temporary.delete()
            false
        } catch (_: SecurityException) {
            false
        }
    }

    private fun prune() {
        val files = directory.listFiles()?.filter { it.isFile && it.name.endsWith(".json") } ?: return
        files.sortedWith(compareByDescending<File> { it.lastModified() }.thenByDescending { it.name })
            .drop(limits.reports)
            .forEach { it.delete() }
    }
}
