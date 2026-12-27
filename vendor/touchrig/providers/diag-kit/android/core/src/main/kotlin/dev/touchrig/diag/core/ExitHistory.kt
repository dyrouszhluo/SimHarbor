package dev.touchrig.diag.core

import java.io.File
import java.io.IOException
import java.io.RandomAccessFile

data class Launch(
    val pid: Int,
    val launchId: String,
    val startedAt: Long,
    val version: String?,
    val build: String?,
    val os: String?,
)

enum class ExitKind { ANR, NATIVE_CRASH }

/** A platform process exit record. [trace] is only read for ANR exits that are new. */
class ProcessExit(
    val pid: Int,
    val timestamp: Long,
    val kind: ExitKind,
    val signal: Int,
    val description: String?,
    val trace: () -> String?,
)

/** Remembers which process ran which launch, and turns new exit records into reports exactly once. */
class ExitHistory(root: File, private val reports: ReportStore) {
    private val state = File(root, "state")
    private val launchFile = File(state, "launches.tsv")
    private val seenFile = File(state, "seen.txt")

    fun record(launch: Launch) = locked {
        val line = listOf(launch.pid, launch.launchId, launch.startedAt, clean(launch.version), clean(launch.build), clean(launch.os))
            .joinToString("\t")
        launchFile.writeText((readLines(launchFile) + line).takeLast(MAX_LAUNCHES).joinToString("\n", postfix = "\n"))
    }

    fun launches(): List<Launch> = readLines(launchFile).mapNotNull { line ->
        val parts = line.split('\t')
        if (parts.size != 6 || !Ids.isValid(parts[1])) return@mapNotNull null
        Launch(
            parts[0].toIntOrNull() ?: return@mapNotNull null, parts[1],
            parts[2].toLongOrNull() ?: return@mapNotNull null,
            parts[3].ifEmpty { null }, parts[4].ifEmpty { null }, parts[5].ifEmpty { null },
        )
    }

    fun process(exits: List<ProcessExit>, appId: String, deviceModel: String?, inAppPrefixes: List<String>) = locked {
        val launches = launches()
        val seen = LinkedHashSet(readLines(seenFile))
        for (exit in exits.sortedBy { it.timestamp }) {
            val key = "${exit.timestamp}:${exit.pid}"
            if (key in seen) continue
            // Exits of processes that never started diagnostics have no launch id and are skipped.
            val launch = launches.filter { it.pid == exit.pid && it.startedAt <= exit.timestamp }
                .maxByOrNull { it.startedAt } ?: continue
            val anr = exit.kind == ExitKind.ANR
            val frames = if (anr) {
                try {
                    exit.trace()?.let { AnrTrace.mainThread(it, exit.pid, inAppPrefixes) }
                } catch (_: Exception) {
                    null
                }
            } else {
                null
            }
            val written = reports.write(
                Report.build(
                    id = Ids.from("exit:$key"),
                    kind = if (anr) "anr" else "crash",
                    capturedAt = exit.timestamp,
                    launchId = launch.launchId,
                    app = AppInfo(appId, launch.version, launch.build),
                    os = launch.os,
                    deviceModel = deviceModel,
                    type = if (anr) "ANR" else "NativeCrash",
                    signal = if (anr) null else signalName(exit.signal),
                    reason = exit.description,
                    thread = if (frames != null) "main" else null,
                    frames = frames.orEmpty(),
                ),
            )
            if (written) seen.add(key)
        }
        seenFile.writeText(seen.toList().takeLast(MAX_SEEN).joinToString("\n", postfix = "\n"))
    }

    private fun clean(value: String?) = value.orEmpty().replace('\t', ' ').replace('\n', ' ')

    private fun readLines(file: File): List<String> = try {
        if (file.isFile && file.length() <= 64 * 1024) file.readText().split('\n').filter { it.isNotBlank() } else emptyList()
    } catch (_: IOException) {
        emptyList()
    }

    private fun locked(block: () -> Unit): Unit = synchronized(processLock) {
        try {
            state.mkdirs()
            RandomAccessFile(File(state, "lock"), "rw").use { file ->
                file.channel.lock().use { block() }
            }
        } catch (_: IOException) {
        }
    }

    companion object {
        private val processLock = Any()
        private const val MAX_LAUNCHES = 32
        private const val MAX_SEEN = 128

        fun signalName(number: Int): String? = when (number) {
            4 -> "SIGILL"
            5 -> "SIGTRAP"
            6 -> "SIGABRT"
            7 -> "SIGBUS"
            8 -> "SIGFPE"
            9 -> "SIGKILL"
            11 -> "SIGSEGV"
            31 -> "SIGSYS"
            else -> null
        }
    }
}
