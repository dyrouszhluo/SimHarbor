package dev.touchrig.diag.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.concurrent.CountDownLatch
import kotlin.concurrent.thread

class CoreTest {
    @get:Rule
    val folder = TemporaryFolder()

    private val launch = "a".repeat(32)

    private fun logger(root: File, worker: SerialWorker = SerialWorker(100_000)) =
        Logger(LogStore(root, launch), worker, launch) to worker

    private fun logFiles(root: File) = File(root, "logs").listFiles()!!.sortedBy { it.name }

    private fun report(id: String, capturedAt: Long = 1000) = Report.build(
        id, "error", capturedAt, launch, AppInfo("com.example.app", "1", "2"), "15", "Pixel", "java.lang.Error",
        null, "mail a@b.com", "main", emptyList(),
    )

    @Test
    fun redactsKeysAndText() {
        val fields = Redactor.fields(
            mapOf("authToken" to "x", "USER_EMAIL" to 1, "count" to 3, "ok" to true, "ratio" to 1.5, "none" to null, "note" to "Bearer abc.def"),
        )
        assertEquals(Redactor.MASK, fields["authToken"])
        assertEquals(Redactor.MASK, fields["USER_EMAIL"])
        assertEquals(3, fields["count"])
        assertEquals(true, fields["ok"])
        assertEquals("1.5", fields["ratio"])
        assertFalse("none" in fields)
        assertEquals("Bearer [REDACTED]", fields["note"])
        val text = Redactor.text("to a.b+c@ex-ample.co.uk at https://h.example/p?k=1&s=2#f jwt eyJhbGci.eyJzdWIi.sig done")
        assertEquals("to [REDACTED] at https://h.example/p?[REDACTED]#f jwt [REDACTED] done", text)
    }

    @Test
    fun appliesLengthAndCountLimits() {
        assertEquals(1024, Redactor.text("x".repeat(5000)).length)
        assertEquals(1023, Redactor.text("x".repeat(1023) + "\uD83D\uDE00").length)
        val fields = Redactor.fields((1..30).associate { "k$it" to "v".repeat(400) })
        assertEquals(16, fields.size)
        assertTrue(fields.values.all { (it as String).length == 256 })
        val started = System.nanoTime()
        Redactor.text("a".repeat(8000) + "@" + "eyJ".repeat(100))
        assertTrue(System.nanoTime() - started < 2_000_000_000)
    }

    @Test
    fun jsonRoundTripsAndRejectsDamage() {
        val value = mapOf("s" to "a\"\\\n\u0001\uD83D\uDE00", "n" to 5L, "b" to false, "z" to null, "l" to listOf(1L, mapOf<String, Any?>()))
        assertEquals(value, Json.parseObject(Json.write(value)))
        for (bad in listOf("", "{", "{\"a\":}", "{\"a\":1}x", "[1]", "{\"a\":\"\\q\"}", "[".repeat(100))) assertNull(bad, Json.parseObject(bad))
    }

    @Test
    fun rollsFilesWithinTotalAndExpiresOldOnes() {
        val root = folder.root
        File(root, "logs").mkdirs()
        val stale = File(root, "logs/${"b".repeat(32)}-0001.jsonl").apply {
            writeText("{}\n")
            setLastModified(System.currentTimeMillis() - 8L * 24 * 3600 * 1000)
        }
        val store = LogStore(root, launch, Limits(fileBytes = 1000, totalBytes = 4000))
        repeat(500) { store.append("x".repeat(99)) }
        assertFalse(stale.exists())
        assertTrue(logFiles(root).all { it.length() <= 1000 })
        assertTrue(logFiles(root).sumOf { it.length() } <= 4000)
        assertEquals("$launch-0050.jsonl", logFiles(root).last().name)
    }

    @Test
    fun concurrentWritersKeepOrderedSequence() {
        val (logger, worker) = logger(folder.root)
        (1..8).map { n -> thread { repeat(200) { logger.log(DiagLevel.INFO, "t$n", "m$it") } } }.forEach { it.join() }
        assertTrue(worker.flush(10_000))
        val lines = logFiles(folder.root).flatMap { it.readLines() }.map { Json.parseObject(it)!! }
        assertEquals((1L..1600L).toList(), lines.map { it["seq"] })
    }

    @Test
    fun fullBacklogDropsLinesButNeverErrors() {
        val worker = SerialWorker(2)
        val started = CountDownLatch(1)
        val gate = CountDownLatch(1)
        worker.submit { { started.countDown(); gate.await() } }
        started.await()
        val (logger, _) = logger(folder.root, worker)
        repeat(10) { logger.log(DiagLevel.INFO, "m", "info") }
        logger.log(DiagLevel.ERROR, "m", "boom")
        gate.countDown()
        assertTrue(worker.flush(5000))
        val lines = logFiles(folder.root).flatMap { it.readLines() }
        assertEquals(3, lines.size)
        assertTrue(lines.last().contains("boom"))
    }

    @Test
    fun reportCarriesRedactedTailAndSkipsDamagedLines() {
        val root = folder.root
        val (logger, worker) = logger(root)
        repeat(300) { logger.log(DiagLevel.INFO, "m", "line $it") }
        logger.event("tap", mapOf("phone" to "123"))
        worker.flush(5000)
        logFiles(root).last().appendText("not json\n{\"launchId\":\"$launch\"\n\u0000\u0000")
        val store = ReportStore(root)
        assertTrue(store.write(report("c".repeat(32))))
        val written = Json.parseObject(File(root, "reports/${"c".repeat(32)}.json").readText())!!
        val logs = written["logs"] as List<*>
        assertEquals(200, logs.size)
        assertEquals("event", (logs.last() as Map<*, *>)["kind"])
        assertEquals("mail [REDACTED]", (written["exception"] as Map<*, *>)["reason"])
        assertFalse(store.write(report("../evil")))
    }

    @Test
    fun limitsReportCountAndSize() {
        val store = ReportStore(folder.root, Limits(reports = 3))
        val now = System.currentTimeMillis()
        repeat(5) { assertTrue(store.write(report(Ids.from("$it"), now + it * 2000))) }
        assertEquals((2..4).map { Ids.from("$it") + ".json" }.sorted(), File(folder.root, "reports").list()!!.sorted())
        val logs = (1..200).map { mapOf("message" to "y".repeat(1000)) }
        val text = Report.encode(report("d".repeat(32)), logs, 50_000)!!
        assertTrue(text.toByteArray().size <= 50_000)
        assertTrue((Json.parseObject(text)!!["logs"] as List<*>).isNotEmpty())
    }

    private val dump = """
        |----- pid 11 at 2026-12-22 10:00:00 -----
        |"main" prio=5 tid=1 Native
        |  at com.other.Wrong.run(Wrong.java:1)
        |
        |----- end 11 -----
        |----- pid 42 at 2026-12-22 10:00:00 -----
        |Cmd line: com.example.app
        |"Signal Catcher" daemon prio=10 tid=4 Runnable
        |  at com.example.app.No.no(No.java:9)
        |
        |"main" prio=5 tid=1 Sleeping
        |  | group="main" sCount=1
        |  native: #00 pc 000000000004f0e4  /apex/com.android.runtime/lib64/bionic/libc.so (syscall+28) (BuildId: ab)
        |  at java.lang.Thread.sleep(Native method)
        |  - sleeping on <0x0123> (a java.lang.Object)
        |  at com.example.app.Main.block(Main.kt:12)
        |  at android.os.Looper.loop(Looper.java:300)
        |
        |"other" prio=5 tid=2 Waiting
        |----- end 42 -----
    """.trimMargin()

    @Test
    fun parsesAnrMainThread() {
        val frames = AnrTrace.mainThread(dump, 42, listOf("com.example.app"))!!
        assertEquals(listOf("java.lang.Thread.sleep", "com.example.app.Main.block", "android.os.Looper.loop"), frames.map { it.symbol })
        assertEquals(listOf(false, true, false), frames.map { it.inApp })
        assertEquals("Main.kt", frames[1].file)
        assertEquals(12, frames[1].line)
        assertNull(frames[0].file)
        assertNull(AnrTrace.mainThread(dump, 7, emptyList()))
        assertNull(AnrTrace.mainThread("garbage", 42, emptyList()))
        val native = AnrTrace.mainThread("\"main\" prio=5\n  native: #00 pc 0010  /data/app/x/lib/libgame.so (spin+4)\n", 42, emptyList())!!
        assertEquals(Frame("spin", image = "libgame.so", offset = 16, inApp = true), native.single())
    }

    @Test
    fun obfuscatedStacksFallBackToNonPlatformFrames() {
        val frames = Stacks.markInApp(listOf(Frame("a.b.c"), Frame("android.os.Handler.x")), listOf("com.example.app"))
        assertEquals(listOf(true, false), frames.map { it.inApp })
        val cause = IllegalStateException("root")
        assertEquals(cause, Stacks.rootCause(RuntimeException(RuntimeException(cause))))
    }

    @Test
    fun exitRecordsBecomeReportsOnce() {
        val root = folder.root
        val history = ExitHistory(root, ReportStore(root))
        val old = "e".repeat(32)
        history.record(Launch(42, old, 100, "1.0", "7", "15"))
        history.record(Launch(42, "f".repeat(32), 5000, "2.0", "8", "15"))
        var reads = 0
        val exits = listOf(
            ProcessExit(42, 200, ExitKind.ANR, 0, "Input dispatching timed out") { reads++; dump },
            ProcessExit(42, 300, ExitKind.NATIVE_CRASH, 11, null) { error("not read") },
            ProcessExit(99, 300, ExitKind.ANR, 0, null) { null },
        )
        repeat(2) { ExitHistory(root, ReportStore(root)).process(exits, "com.example.app", "Pixel", listOf("com.example.app")) }
        assertEquals(1, reads)
        val reports = File(root, "reports").listFiles()!!.map { Json.parseObject(it.readText())!! }.sortedBy { it["capturedAt"] as Long }
        assertEquals(listOf("anr", "crash"), reports.map { it["kind"] })
        assertTrue(reports.all { it["launchId"] == old && (it["app"] as Map<*, *>)["version"] == "1.0" })
        assertEquals(3, (reports[0]["frames"] as List<*>).size)
        assertEquals("SIGSEGV", (reports[1]["exception"] as Map<*, *>)["signal"])
        assertNull(reports[1]["thread"])
    }

    @Test
    fun damagedStateFilesAreIgnored() {
        val root = folder.root
        File(root, "state").mkdirs()
        File(root, "state/launches.tsv").writeText("junk\n\u0000\u0001\n1\tshort\t2\t\t\t\n")
        File(root, "state/seen.txt").writeText("\u0000garbage")
        val history = ExitHistory(root, ReportStore(root))
        assertTrue(history.launches().isEmpty())
        history.record(Launch(1, launch, 1, null, null, null))
        assertEquals(1, history.launches().size)
        File(root, "logs").writeText("a file where a folder belongs")
        LogStore(root, launch).append("x")
        assertTrue(LogStore.tail(root, launch, 10).isEmpty())
    }
}
