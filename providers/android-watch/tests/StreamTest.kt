package dev.simharbor.watch

import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

private val region = listOf(.25, .5, .75, .5)
private val id = "abcdef0123456789abcdef0123456789"
private fun sample(i: Int, size: Int = 1) = Snapshot(1_000_000_000L + i * 10_000_000L, size)
private fun point(x: Float = 1f) = floatArrayOf(x, 2f, 3f, 4f, .5f, 6f)

fun main(args: Array<String>) {
    check(validRegion(region))
    check(!validRegion(listOf(.25, .5, .76, .5)))
    check(!validRegion(listOf(.25, .5, 0.0, .5)))
    check(!validRegion(listOf(Double.NaN, .5, .75, .5)))
    check(!validRegion(emptyList()))
    val dir = File(args.single())
    fun record(name: String, targets: List<String>, body: (WatchStream) -> Unit) {
        val done = CountDownLatch(1)
        val result = File(dir, "$name.json")
        val stream = WatchStream(result, id, targets, region, name == "late") { done.countDown() }
        if (name != "backlog") stream.start()
        body(stream)
        if (name == "backlog") stream.start()
        check(done.await(10, TimeUnit.SECONDS) && !stream.failed)
        check(result.exists() == (name != "empty"))
        check(dir.listFiles()!!.none { it.extension == "tmp" })
    }
    record("empty", listOf("box")) { it.finish("stopped") }
    record("late", listOf("native", "replica")) { stream ->
        val frame = sample(0, 2)
        frame.nodes[0] = point(1f)
        frame.nodes[1] = point(2f)
        check(stream.offer(frame))
        stream.finish("stopped")
    }
    record("delta", listOf("box")) { stream ->
        for (i in 0..60) {
            val frame = if (i == 10) Snapshot(1_100_000_000L, 1, missed = 2) else sample(i)
            if (i !in 5..6 && i != 29) frame.nodes[0] = point(if (i == 1) 1.0001f else 1f)
            if (i == 2 || i == 3 || i == 59) frame.goals[0] = point(5f)
            check(stream.offer(frame))
            while (stream.written < i + 1 && !stream.done) Thread.sleep(1)
            check(!File(dir, "delta.json").exists())
        }
        stream.finish("stopped")
    }
    record("backlog", listOf("box")) { stream ->
        repeat(32) { check(stream.offer(sample(it))) }
        check(!stream.offer(sample(32)))
        stream.finish("limit")
    }
    record("count", listOf("box")) { stream ->
        for (i in 0 until 2000) {
            if (i % 20 == 0) while (stream.written < i && !stream.done) Thread.sleep(1)
            check(stream.offer(sample(i)) == (i < 1999))
        }
        stream.finish("limit")
    }
    record("bytes", List(8) { "n".repeat(63) + it }) { stream ->
        for (i in 0 until 2000) {
            if (i % 20 == 0) while (stream.written < i && !stream.done) Thread.sleep(1)
            if (stream.done) break
            val frame = sample(i, 8)
            repeat(8) {
                frame.nodes[it] = point(i.toFloat())
                frame.goals[it] = point(5f)
            }
            if (!stream.offer(frame)) break
        }
        check(stream.done && stream.written in 1..1999)
    }
}
