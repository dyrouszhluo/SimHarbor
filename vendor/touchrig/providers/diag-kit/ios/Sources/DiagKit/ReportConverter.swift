import Foundation

/// Turns a raw KSCrash report into the DiagKit contract. Pure; every input field is optional.
enum ReportConverter {
    static func convert(_ raw: [String: Any], logs: (String) -> [[String: Any]]) -> [String: Any]? {
        guard let crash = raw["crash"] as? [String: Any],
              let launchId = (raw["user"] as? [String: Any])?["launchId"] as? String, diagIsID(launchId),
              let header = raw["report"] as? [String: Any]
        else { return nil }

        let system = raw["system"] as? [String: Any] ?? [:]
        let error = crash["error"] as? [String: Any] ?? [:]
        let threads = (crash["threads"] as? [Any])?.compactMap { $0 as? [String: Any] } ?? []
        guard let thread = threads.first(where: { $0["crashed"] as? Bool == true })
                ?? crash["crashed_thread"] as? [String: Any]
        else { return nil }
        let images = (raw["binary_images"] as? [Any])?.compactMap { $0 as? [String: Any] } ?? []
        let contents = (thread["backtrace"] as? [String: Any])?["contents"] as? [Any] ?? []

        let rawID = (header["id"] as? String)?.replacingOccurrences(of: "-", with: "").lowercased() ?? ""
        let appRoot = bundleRoot(system["CFBundleExecutablePath"] as? String)
        let mach = error["mach"] as? [String: Any]
        let signal = error["signal"] as? [String: Any]
        let nsException = error["nsexception"] as? [String: Any]
        let cppException = error["cpp_exception"] as? [String: Any]

        let type = [nsException?["name"], cppException?["name"], mach?["exception_name"], error["type"]]
            .lazy.compactMap { $0 as? String }.first
        // Swift runtime traps leave their message in the image's crash info.
        let reason = [error["reason"], nsException?["reason"]].lazy.compactMap { $0 as? String }.first
            ?? images.lazy.compactMap { $0["crash_info_message"] as? String }.first

        let machine = system["machine"] as? String
        let model = system["model"] as? String
        let threadName: String
        if int(thread["index"]) == 0 {
            threadName = "main"
        } else {
            threadName = thread["name"] as? String ?? thread["dispatch_queue"] as? String
                ?? "thread-\(int(thread["index"]) ?? -1)"
        }

        return report(
            id: diagIsID(rawID) ? rawID : diagNewID(),
            kind: "crash",
            capturedAt: milliseconds(header["timestamp"]) ?? diagNow(),
            launchId: launchId,
            app: app(id: system["CFBundleIdentifier"] as? String,
                     version: system["CFBundleShortVersionString"] as? String,
                     build: system["CFBundleVersion"] as? String),
            os: system["system_version"] as? String,
            deviceModel: machine?.contains(",") == true ? machine : (model?.contains(",") == true ? model : machine),
            exceptionType: type,
            signal: signal?["name"] as? String,
            reason: reason?.trimmingCharacters(in: .whitespacesAndNewlines),
            thread: threadName,
            frames: contents.prefix(DiagLimits.frames).compactMap { entry in
                (entry as? [String: Any]).flatMap { frame($0, images: images, appRoot: appRoot) }
            },
            logs: logs(launchId))
    }

    static func report(id: String, kind: String, capturedAt: Int, launchId: String, app: [String: Any],
                       os: String?, deviceModel: String?, exceptionType: String?, signal: String?,
                       reason: String?, thread: String, frames: [[String: Any]],
                       logs: [[String: Any]]) -> [String: Any] {
        [
            "version": 1, "id": id, "platform": "ios", "kind": kind, "capturedAt": capturedAt,
            "launchId": launchId, "app": app, "os": orNull(os), "deviceModel": orNull(deviceModel),
            "exception": [
                "type": orNull(exceptionType.map { Redaction.text($0, limit: DiagLimits.fieldValue) }),
                "signal": orNull(signal),
                "reason": orNull(reason.map { Redaction.text($0) }),
            ],
            "thread": Redaction.text(thread, limit: DiagLimits.name),
            "frames": Array(frames.prefix(DiagLimits.frames)),
            "logs": Array(logs.suffix(DiagLimits.reportLogLines)),
        ]
    }

    static func app(id: String?, version: String?, build: String?) -> [String: Any] {
        ["id": orNull(id), "version": orNull(version), "build": orNull(build)]
    }

    static func orNull(_ value: Any?) -> Any { value ?? NSNull() }

    /// The directory holding the app's own binaries, with a trailing slash.
    static func bundleRoot(_ executablePath: String?) -> String? {
        guard let path = executablePath, !path.isEmpty else { return nil }
        if let range = path.range(of: ".app/", options: .backwards) { return String(path[..<range.upperBound]) }
        return (path as NSString).deletingLastPathComponent + "/"
    }

    static func frameEntry(image: String?, uuid: String?, arch: String?, offset: Int?,
                           symbol: String?, inApp: Bool) -> [String: Any] {
        [
            "image": orNull(image), "uuid": orNull(uuid), "arch": orNull(arch), "offset": orNull(offset),
            "symbol": orNull(symbol.map { Redaction.truncate($0, DiagLimits.message) }),
            "file": NSNull(), "line": NSNull(), "inApp": inApp,
        ]
    }

    private static func frame(_ raw: [String: Any], images: [[String: Any]], appRoot: String?) -> [String: Any]? {
        guard let address = uint(raw["instruction_addr"]) else { return nil }
        let base = uint(raw["object_addr"])
        let image = images.first { base != nil && uint($0["image_addr"]) == base }
            ?? images.first {
                guard let start = uint($0["image_addr"]), let size = uint($0["image_size"]) else { return false }
                return address >= start && address - start < size
            }
        let path = image?["name"] as? String
        let inApp = path.map { p in appRoot.map(p.hasPrefix) ?? false } ?? false
        var offset: Int?
        if let start = uint(image?["image_addr"]), address >= start { offset = Int(exactly: address - start) }
        let symbol = raw["symbol_name"] as? String
        return frameEntry(
            image: (path ?? raw["object_name"] as? String).map { ($0 as NSString).lastPathComponent },
            uuid: image?["uuid"] as? String,
            arch: image.flatMap { arch(cpuType: int($0["cpu_type"]), subtype: int($0["cpu_subtype"])) },
            offset: offset,
            // App frames are symbolicated on the host from the dSYM; the on-device guess can be wrong.
            symbol: inApp || symbol == "<redacted>" ? nil : symbol,
            inApp: inApp)
    }

    static func arch(cpuType: Int?, subtype: Int?) -> String? {
        switch cpuType {
        case 0x0100_000C: return (subtype ?? 0) & 0x00FF_FFFF == 2 ? "arm64e" : "arm64"
        case 0x0100_0007: return "x86_64"
        case 0x0200_000C: return "arm64_32"
        default: return nil
        }
    }

    private static func number(_ value: Any?) -> NSNumber? { value as? NSNumber }
    private static func int(_ value: Any?) -> Int? { number(value)?.intValue }
    private static func uint(_ value: Any?) -> UInt64? { number(value)?.uint64Value }

    /// KSCrash writes microseconds since 1970, or an RFC 3339 string.
    static func milliseconds(_ value: Any?) -> Int? {
        if let number = number(value) {
            let raw = number.int64Value
            guard raw > 0 else { return nil }
            if raw > 100_000_000_000_000 { return Int(raw / 1000) }
            if raw > 100_000_000_000 { return Int(raw) }
            return Int(raw * 1000)
        }
        guard let text = value as? String else { return nil }
        let formatter = ISO8601DateFormatter()
        for options: ISO8601DateFormatter.Options in [[.withInternetDateTime, .withFractionalSeconds], [.withInternetDateTime]] {
            formatter.formatOptions = options
            if let date = formatter.date(from: text) { return Int((date.timeIntervalSince1970 * 1000).rounded()) }
        }
        return nil
    }
}
