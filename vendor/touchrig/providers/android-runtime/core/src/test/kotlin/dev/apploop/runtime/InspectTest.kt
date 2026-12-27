package dev.apploop.runtime

import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

private fun refused(code: String, work: () -> Unit) {
    val error = runCatching(work).exceptionOrNull()
    check(error is InspectError && error.code == code) { "expected $code, got $error" }
}

private fun redacted(json: String) = Redaction.json(json.toByteArray()).decodeToString()

fun testRedaction() {
    check(listOf("pass_word", "X-Api-Key", "Set-Cookie", "OTP", "userOTP", "otp_code").all(Redaction::sensitive))
    check(listOf("hotpath", "laptop", "name").none(Redaction::sensitive))
    check(
        Redaction.url("https://u:p@h.test/a?token=abc&q=1#access_token=z") ==
            "https://h.test/a?token=[REDACTED]&q=1#access_token=[REDACTED]",
    )
    check(
        redacted("""{"token":"abc\"d","x":1,"cookie":{"a":[1,""") ==
            """{"token":"[REDACTED]","x":1,"cookie":"[REDACTED]"""",
    )
    check(
        redacted("""{"a":{"api-key":"s","list":[{"Secret":{"x":"s"}}]},"b":2}""") ==
            """{"a":{"api-key":"[REDACTED]","list":[{"Secret":"[REDACTED]"}]},"b":2}""",
    )
    check(redacted("""{"to\u006Ben":"s"}""") == """{"to\u006Ben":"[REDACTED]"}""")
    check(Redaction.form("user=a&to%6Ben=s&flag") == "user=a&to%6Ben=[REDACTED]&flag")
    check(
        Redaction.value(mapOf("password" to "s", "ok" to 1, "otpCode" to "3", "hotpath" to "kept")) ==
            mapOf("password" to "[REDACTED]", "ok" to 1, "otpCode" to "[REDACTED]", "hotpath" to "kept"),
    )
    check(Redaction.value("""{"access_token":"s","n":1}""") == """{"access_token":"[REDACTED]","n":1}""")
    check(Redaction.value(Float.NaN) == null)

    PushLog.record(mapOf("aps" to mapOf("alert" to "hi"), "session_token" to "s"))
    PushLog.record(mapOf("big" to List(5) { "x".repeat(4096) }))
    val received = PushLog.received()
    val first = received[received.size - 2]["userInfo"] as Map<*, *>
    check(first["session_token"] == "[REDACTED]" && first["aps"] != null)
    check(received.last()["userInfo"] == mapOf("truncated" to true))
    repeat(60) { PushLog.record(mapOf("n" to it)) }
    check(PushLog.received().size == 50)

    check(ProcStat.parse("12 (a ) b) S 1 2 3 4 5 6 7 8 9 10 70 30 0 0") == ProcStat("a ) b", 70, 30))
    check(ProcStat.parse("junk") == null)

    check(InspectQuery.parse("process", emptyMap<String, Any>()) == InspectQuery.Process)
    check(InspectQuery.parse("screen", mapOf("views" to 1)) == null)
    check(InspectQuery.parse("storage", mapOf("path" to "a", "offset" to 1.0)) == null)
    check(InspectQuery.parse("storage", mapOf("key" to "lab/x", "path" to "a")) == null)
    check(InspectQuery.parse("database", mapOf("path" to "a", "sql" to "s", "limit" to 201)) == null)
    check(InspectQuery.parse("network", mapOf("seq" to 1, "after" to 0)) == null)
    check(InspectQuery.parse("push", mapOf("x" to 1)) == null)
    check(InspectQuery.parse("other", emptyMap<String, Any>()) == null)
}

fun testSqlGuard() {
    val good = listOf(
        "SELECT 1", "select * from notes;", "SELECT 1;; -- tail", "  /* c */ WITH a AS (SELECT 1) SELECT * FROM a",
        "VALUES (1),(2)", "EXPLAIN QUERY PLAN SELECT 1", "SELECT ';' , 'main.x', \"a;b\", [c;d] FROM t",
        "SELECT main, temp FROM t", "SELECT t.main FROM t WHERE x = 'it''s; DROP'",
        "PRAGMA table_info(accounts)", "pragma table_xinfo('accounts')", "PRAGMA user_version",
        "SELECT * FROM pragma_table_info('accounts')", "SELECT 1 /* unterminated",
    )
    for (sql in good) check(SqlGuard.allows(sql)) { "should allow $sql" }
    val bad = listOf(
        "", " ; ", "DELETE FROM notes", "SELECT 1; DELETE FROM notes", "SELECT 1; SELECT 2", "ATTACH 'x' AS y",
        "\"SELECT\" 1", "SELECT * FROM main.accounts", "SELECT * FROM MAIN . accounts",
        "SELECT * FROM \"main\".accounts", "SELECT * FROM 'main'.accounts", "SELECT * FROM `Main`.accounts",
        "SELECT * FROM [main].accounts", "SELECT * FROM main/**/.accounts", "SELECT * FROM main -- x\n.accounts",
        "SELECT * FROM temp.accounts", "SELECT * FROM \uFEFFmain.accounts", "SELECT * FROM main\uFEFF.accounts",
        "SELECT 'open", "SELECT \u0000", "PRAGMA journal_mode = DELETE", "PRAGMA journal_mode(DELETE)",
        "PRAGMA user_version=1", "PRAGMA writable_schema", "PRAGMA main.table_info(t)", "PRAGMA wal_checkpoint",
        "SELECT * FROM pragma_wal_checkpoint", "SELECT load_extension('x')", "SELECT * FROM sqlite_dbpage",
        "SELECT fts3_tokenizer ('a')", "-- SELECT\nDROP TABLE notes", "BEGIN",
    )
    for (sql in bad) check(!SqlGuard.allows(sql)) { "should refuse $sql" }

    check(SqlGuard.hidingView("notes", listOf("id", "title")) == null)
    check(
        SqlGuard.hidingView("accounts", listOf("id", "authToken")) ==
            "CREATE TEMP VIEW \"accounts\" AS SELECT \"id\", NULL AS \"authToken\" FROM main.\"accounts\"",
    )
    check(SqlGuard.tempView("CREATE VIEW v(a) AS SELECT 1") == "CREATE TEMP VIEW v(a) AS SELECT 1")
    check(SqlGuard.tempView("CREATE VIEW v AS SELECT * FROM \"main\".accounts") == null)
}

fun testNetworkLog() {
    val ring = NetworkLog()
    for (index in 1..205) {
        ring.begin("GET", "http://127.0.0.1/$index", emptyMap()).requestBody(ByteArray(70_000) { 97 })
    }
    val page = ring.list(0, 100)
    check(page["dropped"] == 5L && page["truncated"] == true && page["nextAfter"] == 105L)
    check(page["enabled"] == false)
    check(ring.detail(6)["requestBody"] == null) { "oldest bodies go first" }
    val newest = ring.detail(205)["requestBody"] as Map<*, *>
    check((newest["content"] as String).length == NetworkLog.MAX_BODY && newest["truncated"] == true)
    refused("INSPECT_NOT_FOUND") { ring.detail(1) }

    val call = ring.begin(
        "POST", "https://h.test/a?token=abc",
        mapOf("Authorization" to "s", "Content-Type" to "multipart/form-data; boundary=b"),
    )
    call.requestBody(
        "--b\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nsynthetic\r\n--b--\r\n".toByteArray(),
    )
    call.response(200, mapOf("Set-Cookie" to "s", "Location" to "/x?secret=1"), "application/json; charset=utf-8")
    call.responseBody("""{"refresh_token":"s"}""".toByteArray())
    call.finish()
    call.fail(IllegalStateException("late"))
    val detail = ring.detail(206)
    check(detail["url"] == "https://h.test/a?token=[REDACTED]" && detail["state"] == "finished")
    check(detail["mime"] == "application/json" && detail["error"] == null)
    check((detail["requestHeaders"] as Map<*, *>)["Authorization"] == "[REDACTED]")
    check((detail["responseHeaders"] as Map<*, *>)["Set-Cookie"] == "[REDACTED]")
    check((detail["responseHeaders"] as Map<*, *>)["Location"] == "/x?secret=[REDACTED]")
    check("synthetic" !in (detail["requestBody"] as Map<*, *>)["content"] as String)
    check((detail["responseBody"] as Map<*, *>)["content"] == """{"refresh_token":"[REDACTED]"}""")
    val failed = ring.begin("GET", "http://h", emptyMap())
    failed.fail(java.io.IOException("unexpected end on http://h/?token=abc"))
    check("abc" !in ring.detail(207)["error"] as String)

    NetworkLog.recording = false
    val before = NetworkLog.shared.list(0, 100)["requests"] as List<*>
    NetworkLog.begin("GET", "http://h").finish()
    check((NetworkLog.shared.list(0, 100)["requests"] as List<*>).size == before.size)
}

fun testInspectFiles() {
    val home = Files.createTempDirectory("apploop-inspect").toFile()
    val outside = Files.createTempDirectory("apploop-outside").toFile()
    try {
        fun put(path: String, data: ByteArray) = File(home, path).also {
            it.parentFile!!.mkdirs()
            it.writeBytes(data)
        }
        put("files/lab.json", """{"name":"Demo","token":"synthetic"}""".toByteArray())
        put("files/AppLoopRuntime/stream.json", "key".toByteArray())
        put("shared_prefs/lab.xml", "<map>synthetic</map>".toByteArray())
        put("databases/lab.db", "SQLite format 3\u0000rest".toByteArray())
        put("databases/lab.db-wal", "synthetic".toByteArray())
        put("files/wide.txt", "é".repeat(100).toByteArray())
        put("lib/hidden", ByteArray(1))
        File(outside, "secret").writeText("x")
        Files.createSymbolicLink(File(home, "files/escape").toPath(), File(outside, "secret").toPath())
        Files.createSymbolicLink(File(home, "files/out").toPath(), outside.toPath())
        val files = InspectFiles(home)

        check(
            files.list(1000).entries.map { it.path } ==
                listOf("files/lab.json", "files/wide.txt", "databases/lab.db", "databases/lab.db-wal", "shared_prefs/lab.xml"),
        )
        check(files.list(1).truncated)
        for (bad in listOf("/etc/hosts", "../x", "files/../../x", "files/escape", "files/out/secret", "lib/hidden",
            "files/AppLoopRuntime/stream.json")) {
            refused("INVALID_ARGUMENTS") { files.read(bad, 0, 10) }
        }
        refused("INSPECT_NOT_FOUND") { files.read("files/none", 0, 10) }
        for (raw in listOf("shared_prefs/lab.xml", "databases/lab.db", "databases/lab.db-wal")) {
            check(files.read(raw, 0, 100)["content"] == "[REDACTED]") { raw }
        }
        val whole = """{"name":"Demo","token":"[REDACTED]"}"""
        check(files.read("files/lab.json", 0, 100)["content"] == whole)
        // A window cannot split a key away from its value.
        val window = files.read("files/lab.json", 20, 100)
        check(window["content"] == whole.substring(20) && window["next"] == null)
        val wide = files.read("files/wide.txt", 0, 3)
        check(wide["content"] == "é" && wide["next"] == 2L && wide["encoding"] == "utf8")
        check(files.isDatabase(File(home, "databases/lab.db")) && !files.isDatabase(File(home, "files/lab.json")))
    } finally {
        home.deleteRecursively()
        outside.deleteRecursively()
    }
}

private fun inspectFrame(id: String, kind: String, params: Map<String, Any?> = emptyMap()) =
    mapOf("type" to "inspect", "id" to id, "kind" to kind, "params" to params)

fun testInspectFrames() {
    val fixtures = TestJson()
    val process = RuntimeStreamProcess()
    val held = LinkedBlockingQueue<(Result<Map<String, Any?>>) -> Unit>()
    val release = CountDownLatch(1)
    val handler = InspectHandler { query, respond ->
        when (query) {
            // Never answers on its own, like a stuck main thread.
            is InspectQuery.Screen -> held.add(respond)
            // Never returns, like a hung system call.
            InspectQuery.Databases -> release.await()
            InspectQuery.Storage -> respond(Result.success(mapOf("files" to List(50_000) { "file-$it" })))
            InspectQuery.Push -> error("synthetic")
            is InspectQuery.Preference -> throw InspectError.notFound()
            else -> respond(Result.success(mapOf("uptimeMs" to 1)))
        }
    }
    val loopback = InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1))
    ServerSocket(0, 8, loopback).use { server ->
        server.soTimeout = 10_000
        val config = RuntimeStreamConfig(server.localPort, SESSION_SECRET)
        RuntimeStreamClient(
            config, process, APP_ID, PID, RuntimeKit(), fixtures, { it.run() }, inspector = handler,
        ).use { client ->
            client.start()
            var serial = 0
            fun next() = "%032x".format(++serial)
            fun Peer.ask(kind: String, params: Map<String, Any?> = emptyMap()) =
                next().also { send(inspectFrame(it, kind, params)) }
            fun Peer.open() {
                challenge(read())
                check(field(readSkippingHeartbeats(), "type") == "state")
            }
            fun Peer.expect(id: String, code: String) {
                val line = readSkippingHeartbeats()
                check(field(line, "id") == id && field(line, "code") == code) { line }
            }
            fun Peer.answered(id: String) = readSkippingHeartbeats().also {
                check(field(it, "type") == "inspection" && field(it, "id") == id) { it }
            }
            Peer(server.accept(), fixtures).use { peer ->
                peer.open()
                check(peer.answered(peer.ask("process")).contains("\"result\":{\"uptimeMs\":1}"))
                peer.expect(peer.ask("process", mapOf("x" to 1)), "INVALID_ARGUMENTS")
                peer.expect(peer.ask("nothing"), "INVALID_ARGUMENTS")
                peer.expect(peer.ask("push"), "INSPECT_FAILED")
                peer.expect(peer.ask("storage", mapOf("key" to "a/b")), "INSPECT_NOT_FOUND")
                val large = peer.answered(peer.ask("storage"))
                check(large.toByteArray().size <= 399_999 && large.contains("\"truncated\":true"))

                // Four hung reads fill the slots; the fifth is refused at once.
                val stuck = listOf(peer.ask("screen"), peer.ask("screen"), peer.ask("database"), peer.ask("database"))
                val started = System.nanoTime()
                peer.expect(peer.ask("process"), "INSPECT_FAILED")
                check(System.nanoTime() - started < 2_000_000_000)
                val tick = peer.heartbeat()
                check(peer.heartbeat() >= tick)
                val expired = List(4) { peer.readSkippingHeartbeats() }
                check(expired.map { field(it, "id") }.toSet() == stuck.toSet())
                check(expired.all { field(it, "code") == "INSPECT_FAILED" })
                peer.answered(peer.ask("process"))
                // A late answer is dropped.
                held.poll(1, TimeUnit.SECONDS)!!(Result.success(mapOf("late" to 1)))
                Thread.sleep(200)
                peer.answered(peer.ask("process"))
                held.clear()
                peer.ask("screen")
                peer.write("x".repeat(RuntimeKit.MAX_REQUEST_BYTES + 1))
                check(peer.readOrEof() == null)
            }
            Peer(server.accept(), fixtures).use { peer ->
                peer.open()
                // An answer that arrives after a reconnect belongs to the old connection.
                held.poll(1, TimeUnit.SECONDS)!!(Result.success(mapOf("late" to 1)))
                Thread.sleep(200)
                peer.answered(peer.ask("process"))
            }
        }
        // A client built without a handler disconnects, as older releases do.
        RuntimeStreamClient(config, process, APP_ID, PID, RuntimeKit(), fixtures, { it.run() }).use { client ->
            client.start()
            Peer(server.accept(), fixtures).use { peer ->
                peer.challenge(peer.read())
                peer.readSkippingHeartbeats()
                peer.send(inspectFrame("f".repeat(32), "process"))
                check(generateSequence(peer::readOrEof).all { it.contains("heartbeat") })
            }
        }
    }
    release.countDown()
}
