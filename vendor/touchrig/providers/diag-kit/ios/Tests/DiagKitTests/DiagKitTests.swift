import XCTest
@testable import DiagKit

final class DiagKitTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("diag-\(diagNewID())")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    private func object(_ url: URL) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    private func fixture() throws -> [String: Any] {
        try object(XCTUnwrap(Bundle.module.url(forResource: "kscrash-nsexception", withExtension: "json",
                                               subdirectory: "Fixtures")))
    }

    // MARK: redaction and limits

    func testRedaction() {
        let jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln"
        let out = Redaction.text("""
            mail a.b+c@example.co.uk auth Bearer abc.def-123= jwt \(jwt) \
            GET https://api.example.com/v1/x?user=1&key=2#frag and /login?code=9
            """)
        for leaked in ["a.b+c", "abc.def", "eyJ", "user=1", "code=9"] {
            XCTAssertFalse(out.contains(leaked), out)
        }
        XCTAssertTrue(out.contains("https://api.example.com/v1/x?[REDACTED]#frag"), out)
        XCTAssertEqual(Redaction.text("really? yes"), "really? yes")
    }

    func testSensitiveKeysAndFieldLimits() {
        var fields: [String: DiagValue] = [
            "Password": "x", "accessToken": "y", "clientSecret": 1, "Cookie": "c",
            "Authorization": "a", "userEmail": "e", "phoneNumber": 5550100, "a_long": .string(String(repeating: "z", count: 900)),
        ]
        for i in 0..<20 { fields["k\(i)"] = .int(i) }
        let out = Redaction.fields(fields)
        XCTAssertEqual(out.count, 16)
        for key in ["Password", "Authorization", "Cookie", "accessToken", "clientSecret"] {
            XCTAssertEqual(out[key] as? String, "[REDACTED]", key)
        }
        XCTAssertEqual((out["a_long"] as? String)?.count, 256)
        XCTAssertEqual(Redaction.text(String(repeating: "😀", count: 2000)).utf16.count, 1024)
    }

    // MARK: rolling store

    func testRollingAndTotalLimit() throws {
        let store = LogStore(directory: root, launchId: diagNewID(), fileLimit: 1000, totalLimit: 3000)
        for i in 0..<300 { store.append(Data("{\"seq\":\(i),\"pad\":\"\(String(repeating: "x", count: 60))\"}".utf8)) }
        let files = DiagFiles.list(root, suffix: ".jsonl")
        XCTAssertGreaterThan(files.count, 1)
        XCTAssertLessThanOrEqual(files.reduce(0) { $0 + $1.size }, 3000)
        XCTAssertTrue(files.allSatisfy { $0.size <= 1000 })
    }

    func testAgeAndReportCount() throws {
        let old = root.appendingPathComponent("\(diagNewID())-0001.jsonl")
        try Data("{}\n".utf8).write(to: old)
        try FileManager.default.setAttributes(
            [.modificationDate: Date(timeIntervalSinceNow: -8 * 86400)], ofItemAtPath: old.path)
        LogStore(directory: root, launchId: diagNewID()).prune()
        XCTAssertFalse(FileManager.default.fileExists(atPath: old.path))

        let reports = ReportStore(directory: root.appendingPathComponent("reports"))
        for _ in 0..<25 { try reports.write(["id": diagNewID(), "logs": []]) }
        XCTAssertEqual(DiagFiles.list(reports.directory, suffix: ".json").count, 20)
    }

    func testReportSizeLimitTrimsOldestLogs() throws {
        let logs = (0..<200).map { ["seq": $0, "message": String(repeating: "m", count: 8000)] as [String: Any] }
        let url = try ReportStore(directory: root).write(["id": diagNewID(), "logs": logs])
        XCTAssertLessThanOrEqual(try Data(contentsOf: url).count, 512 * 1024)
        let kept = try XCTUnwrap(object(url)["logs"] as? [[String: Any]])
        XCTAssertEqual(kept.last?["seq"] as? Int, 199)
    }

    func testTailSkipsTornLineAndOtherLaunches() throws {
        let id = diagNewID()
        let store = LogStore(directory: root, launchId: id, fileLimit: 2000)
        for i in 0..<250 { store.append(Data("{\"seq\":\(i)}".utf8)) }
        LogStore(directory: root, launchId: diagNewID()).append(Data("{\"seq\":999}".utf8))
        let last = try XCTUnwrap(DiagFiles.list(root, suffix: ".jsonl")
            .filter { $0.url.lastPathComponent.hasPrefix(id) }
            .map(\.url).max { $0.lastPathComponent < $1.lastPathComponent })
        let handle = try FileHandle(forWritingTo: last)
        try handle.seekToEnd()
        try handle.write(contentsOf: Data("{\"seq\":2".utf8))
        let tail = LogStore.tail(directory: root, launchId: id)
        XCTAssertEqual(tail.count, 200)
        XCTAssertEqual(tail.first?["seq"] as? Int, 50)
        XCTAssertEqual(tail.last?["seq"] as? Int, 249)
    }

    // MARK: engine

    func testConcurrentLogging() throws {
        let engine = try DiagEngine(root: root)
        DispatchQueue.concurrentPerform(iterations: 1000) { i in
            engine.write(kind: "log", level: i % 100 == 0 ? .error : .info, module: "m", message: "n\(i)",
                         fields: ["i": .int(i)], traceId: nil)
        }
        engine.flush()
        let lines = LogStore.tail(directory: root.appendingPathComponent("logs"), launchId: engine.launchId, count: 2000)
        XCTAssertEqual(lines.compactMap { $0["seq"] as? Int }, Array(1...1000))
        XCTAssertTrue(lines[0]["traceId"] is NSNull)
    }

    func testLinesAboveDebugAreOnDiskWhenTheCallReturns() throws {
        let engine = try DiagEngine(root: root)
        let gate = DispatchSemaphore(value: 0)
        // A busy writer: without waiting, a crash right after the call would lose the line.
        engine.async { _ = gate.wait(timeout: .now() + 0.2) }
        engine.write(kind: "log", level: .info, module: "m", message: "before crash", fields: [:], traceId: nil)
        let lines = LogStore.tail(directory: root.appendingPathComponent("logs"), launchId: engine.launchId)
        XCTAssertEqual(lines.map { $0["message"] as? String }, ["before crash"])
    }

    func testNonFatalErrorReportIsRateLimited() throws {
        let engine = try DiagEngine(root: root)
        let addresses = Thread.callStackReturnAddresses
        for _ in 0..<5 { engine.record(type: "E", reason: "x@y.example.com", addresses: addresses, isMain: true) }
        engine.flush()
        let files = DiagFiles.list(root.appendingPathComponent("reports"), suffix: ".json")
        XCTAssertEqual(files.count, 1)
        let report = try object(files[0].url)
        XCTAssertEqual(report["kind"] as? String, "error")
        XCTAssertEqual((report["exception"] as? [String: Any])?["reason"] as? String, "[REDACTED]")
        let frames = try XCTUnwrap(report["frames"] as? [[String: Any]])
        XCTAssertNotNil(frames.first?["uuid"] as? String)
        XCTAssertNotNil(frames.first?["offset"] as? Int)
    }

    // MARK: conversion

    func testConversionOfKSCrashReport() throws {
        let raw = try fixture()
        let report = try XCTUnwrap(ReportConverter.convert(raw) { [["launchId": $0]] })
        XCTAssertEqual(report["kind"] as? String, "crash")
        XCTAssertTrue(diagIsID(report["id"] as! String))
        XCTAssertEqual(report["launchId"] as? String, (raw["user"] as? [String: Any])?["launchId"] as? String)
        XCTAssertEqual(report["thread"] as? String, "main")
        XCTAssertEqual((report["app"] as? [String: Any])?["id"] as? String, "com.example.app")
        XCTAssertEqual((report["app"] as? [String: Any])?["build"] as? String, "42")
        XCTAssertGreaterThan(report["capturedAt"] as! Int, 1_700_000_000_000)
        let exception = try XCTUnwrap(report["exception"] as? [String: Any])
        XCTAssertEqual(exception["type"] as? String, "NSInvalidArgumentException")
        XCTAssertEqual(exception["signal"] as? String, "SIGABRT")
        XCTAssertEqual(exception["reason"] as? String, "bad value for [REDACTED]")
        let frames = try XCTUnwrap(report["frames"] as? [[String: Any]])
        XCTAssertTrue((1...64).contains(frames.count))
        let own = try XCTUnwrap(frames.first { $0["inApp"] as? Bool == true })
        XCTAssertEqual(own["image"] as? String, "DiagKitCrashHelper")
        XCTAssertNotNil(own["uuid"] as? String)
        XCTAssertGreaterThan(own["offset"] as! Int, 0)
        XCTAssertTrue(own["symbol"] is NSNull)
        XCTAssertNotNil(own["arch"] as? String)
        XCTAssertEqual((report["logs"] as? [Any])?.count, 1)
    }

    func testMalformedReportsAreRejectedWithoutCrashing() {
        let id = diagNewID()
        let inputs: [[String: Any]] = [
            [:],
            ["crash": "x", "user": 1, "report": []],
            ["crash": ["threads": "x"], "user": ["launchId": id], "report": [:]],
            ["crash": ["threads": [["crashed": true]]], "user": ["launchId": "../../etc"], "report": [:]],
        ]
        for input in inputs { XCTAssertNil(ReportConverter.convert(input) { _ in [] }) }
        let hostile: [String: Any] = [
            "crash": ["error": ["reason": 5, "mach": []],
                      "threads": [NSNull(), ["crashed": true, "index": "a",
                                             "backtrace": ["contents": [1, ["instruction_addr": "x"],
                                                                        ["instruction_addr": -1, "object_addr": 5]]]]]],
            "binary_images": [3, ["image_addr": UInt64.max, "image_size": 1, "name": 2]],
            "user": ["launchId": id], "report": ["id": 9, "timestamp": "nonsense"], "system": "x",
        ]
        XCTAssertNotNil(ReportConverter.convert(hostile) { _ in [] })
    }

    // MARK: real crashes

    #if os(macOS)
    private func runHelper(_ mode: String) throws -> (status: Int32, launchId: String) {
        let helper = Bundle(for: Self.self).bundleURL.deletingLastPathComponent()
            .appendingPathComponent("DiagKitCrashHelper")
        let process = Process()
        process.executableURL = helper
        process.arguments = [root.path, mode]
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        try process.run()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(decoding: data.prefix(32), as: UTF8.self))
    }

    func testRealCrashesAreConvertedOnRelaunch() throws {
        for (mode, type) in [("abort", "EXC_CRASH"), ("exception", "NSInvalidArgumentException"), ("trap", "EXC_BREAKPOINT")] {
            try? FileManager.default.removeItem(at: root)
            let crashed = try runHelper(mode)
            XCTAssertNotEqual(crashed.status, 0, mode)
            XCTAssertTrue(diagIsID(crashed.launchId), mode)
            let directory = root.appendingPathComponent("reports")
            XCTAssertEqual(DiagFiles.list(directory, suffix: ".json").count, 0, mode)

            XCTAssertEqual(try runHelper("recover").status, 0, mode)
            let files = DiagFiles.list(directory, suffix: ".json")
            XCTAssertEqual(files.count, 1, mode)
            let report = try object(XCTUnwrap(files.first).url)
            XCTAssertEqual(report["launchId"] as? String, crashed.launchId, mode)
            XCTAssertEqual((report["exception"] as? [String: Any])?["type"] as? String, type, mode)
            let frames = try XCTUnwrap(report["frames"] as? [[String: Any]])
            XCTAssertTrue(frames.contains { $0["inApp"] as? Bool == true && $0["offset"] is Int }, mode)
            let logs = try XCTUnwrap(report["logs"] as? [[String: Any]])
            XCTAssertEqual(logs.map { $0["message"] as? String },
                           ["before crash", "tapped", "about to crash for [REDACTED]"], mode)
            XCTAssertEqual((logs.first?["fields"] as? [String: Any])?["password"] as? String, "[REDACTED]")

            if mode == "trap" {
                let reason = (report["exception"] as? [String: Any])?["reason"] as? String
                XCTAssertTrue(reason?.hasSuffix("Fatal error: swift trap") == true, reason ?? "nil")
                XCTAssertGreaterThanOrEqual(frames.filter { $0["inApp"] as? Bool == true }.count, 2)
            }

            // Consumed: a third launch adds nothing.
            XCTAssertEqual(try runHelper("recover").status, 0, mode)
            XCTAssertEqual(DiagFiles.list(directory, suffix: ".json").count, 1, mode)
        }
    }

    func testCorruptedStoredReportIsDiscarded() throws {
        XCTAssertNotEqual(try runHelper("abort").status, 0)
        let store = root.appendingPathComponent("kscrash")
        let raw = try XCTUnwrap(FileManager.default.enumerator(at: store, includingPropertiesForKeys: nil)?
            .compactMap { $0 as? URL }
            .first { $0.pathExtension == "json" && $0.deletingLastPathComponent().lastPathComponent == "Reports" })
        try Data("{\"report\":{".utf8).write(to: raw)
        for _ in 0..<2 { XCTAssertEqual(try runHelper("recover").status, 0) }
        XCTAssertFalse(FileManager.default.fileExists(atPath: raw.path))
    }
    #endif
}
