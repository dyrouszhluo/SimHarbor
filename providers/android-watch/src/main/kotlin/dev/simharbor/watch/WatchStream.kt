package dev.simharbor.watch

import java.io.File
import java.util.concurrent.ArrayBlockingQueue
import kotlin.concurrent.thread
import kotlin.math.round

internal fun validRegion(r: List<Double>): Boolean =
    r.size == 4 && r.all { it in 0.0..1.0 } && r[2] > 0 && r[3] > 0 &&
        r[0] + r[2] <= 1 && r[1] + r[3] <= 1

/** Ownership of the arrays transfers to the writer at offer(). */
internal class Snapshot(val nanos: Long, size: Int, val missed: Int = 0) {
    val nodes = arrayOfNulls<FloatArray>(size)
    val goals = arrayOfNulls<FloatArray>(size)
}

/** Single UI producer, single writer. The last queue slot is reserved for stop. */
internal class WatchStream(
    private val file: File,
    private val id: String,
    private val names: List<String>,
    private val region: List<Double>?,
    val afterTraversal: Boolean = false,
    private val ended: (WatchStream) -> Unit,
) {
    private val queue = ArrayBlockingQueue<Snapshot>(33)
    private val stop = Snapshot(0, 0)
    private var reason = "limit"
    var samples = 0
        private set
    @Volatile var written = 0
        private set
    @Volatile var failed = false
        private set
    @Volatile var done = false
        private set

    fun start() {
        thread(name = "AnimationWatch") {
            try {
                val tmp = File.createTempFile("watch-", ".tmp", file.parentFile)
                try {
                    write(tmp)
                    if (written > 0) check(tmp.renameTo(file))
                } finally {
                    tmp.delete()
                }
            } catch (_: Exception) {
                failed = true
            } finally {
                done = true
                ended(this)
            }
        }
    }

    /** False means stop immediately with reason limit. Never wait for disk or for queue space. */
    fun offer(frame: Snapshot): Boolean {
        if (done || samples >= 2000 || queue.remainingCapacity() <= 1 || !queue.offer(frame)) return false
        samples++
        return samples < 2000
    }

    fun finish(end: String) {
        reason = end
        check(queue.offer(stop))
    }

    private fun write(tmp: File) {
        val encoder = DeltaEncoder(names)
        tmp.bufferedWriter(Charsets.US_ASCII).use { out ->
            // The caller validates id, names and end codes as restricted ASCII tokens.
            val header = buildString {
                append("""{"version":2,"recordingId":"$id","targets":""")
                append(names.joinToString(",", "[", "]") { "\"$it\"" })
                if (region != null) append(",\"region\":").append(region)
                if (afterTraversal) append(",\"phase\":\"afterTraversal\"")
                append(",\"frames\":[")
            }
            out.write(header)
            var bytes = header.length
            var start = 0L
            var end = "limit"
            while (true) {
                val frame = queue.take()
                if (frame === stop) {
                    end = reason
                    break
                }
                if (written == 0) start = frame.nanos
                val row = encoder.encode(written, (frame.nanos - start) / 1e6, frame)
                // ASCII throughout. Reserve the comma and the short footer.
                if (bytes + row.length + 96 > 2 * 1024 * 1024) break
                if (written > 0) out.write(",")
                out.write(row)
                bytes += row.length + 1
                written++
            }
            out.write("""],"startUptimeMs":${start / 1e6},"reason":"$end"}""")
        }
    }
}

private class DeltaEncoder(private val names: List<String>) {
    private val nodes = arrayOfNulls<LongArray>(names.size)
    private val goals = arrayOfNulls<LongArray>(names.size)

    private fun quantize(values: FloatArray?): LongArray? {
        if (values == null || values.size != 6 || values.any { it !in -1e7f..1e7f } ||
            values[2] < 0 || values[3] < 0 || values[4] !in 0f..1f) return null
        return LongArray(6) { round(values[it] * 1000.0).toLong() }
    }

    private fun geometry(value: LongArray) = value.joinToString(",", "[", "]") {
        if (it % 1000L == 0L) (it / 1000L).toString() else (it / 1000.0).toString()
    }

    fun encode(i: Int, t: Double, frame: Snapshot): String {
        val full = i == 0 || (i + 1) % 30 == 0
        val changed = mutableListOf<String>()
        val endpoints = mutableListOf<String>()
        val removed = mutableListOf<String>()
        for ((index, name) in names.withIndex()) {
            val node = quantize(frame.nodes[index])
            val goal = if (node == null) null else quantize(frame.goals[index])
            if (node == null) {
                if (nodes[index] != null) removed.add("\"$name\"")
            } else if (full || !node.contentEquals(nodes[index]) || !goal.contentEquals(goals[index])) {
                changed.add("\"$name\":${geometry(node)}")
                if (goal != null) endpoints.add("\"$name\":${geometry(goal)}")
            }
            nodes[index] = node
            goals[index] = goal
        }
        return buildString {
            append("""{"i":$i,"t":$t""")
            if (frame.missed > 0) append(",\"missed\":").append(frame.missed)
            if (full) append(",\"full\":true")
            if (full || changed.isNotEmpty()) append(",\"nodes\":").append(changed.joinToString(",", "{", "}"))
            if (endpoints.isNotEmpty()) append(",\"goals\":").append(endpoints.joinToString(",", "{", "}"))
            if (removed.isNotEmpty()) append(",\"remove\":").append(removed.joinToString(",", "[", "]"))
            append('}')
        }
    }
}
