#if DEBUG
import Foundation
import os
import SQLite3
#if canImport(UIKit)
import UIKit
#endif
#if canImport(UIKit) && canImport(UserNotifications)
import UserNotifications
#endif

enum InspectQuery: Sendable {
    case process
    case screen(views: Bool)
    case storage
    case defaultsValue(String)
    case file(path: String, offset: Int, limit: Int)
    case databases
    case tables(String)
    case query(path: String, sql: String, limit: Int)
    case requests(after: Int, limit: Int)
    case requestDetail(Int)
    case push
}

/// A validated "inspect" frame. A nil query means the kind or params are not accepted.
struct InspectRequest: Sendable {
    let id: String
    let kind: String
    let query: InspectQuery?

    init?(_ line: Data) {
        guard let object = RuntimeWire.object(line), Set(object.keys) == ["type", "id", "kind", "params"],
              object["type"] as? String == "inspect", let id = RuntimeWire.lowerHex(object["id"], length: 32),
              let kind = object["kind"] as? String, let params = object["params"] as? [String: Any] else { return nil }
        self.id = id
        self.kind = kind
        query = Self.query(kind, params)
    }

    private static func query(_ kind: String, _ params: [String: Any]) -> InspectQuery? {
        let keys = Set(params.keys)
        func int(_ key: String, _ range: ClosedRange<Int>, _ fallback: Int? = nil) -> Int? {
            guard let raw = params[key] else { return fallback }
            guard let number = raw as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
                  let value = raw as? Int, range.contains(value) else { return nil }
            return value
        }
        func string(_ key: String) -> String? {
            (params[key] as? String).flatMap { $0.isEmpty || $0.utf8.contains(0) ? nil : $0 }
        }
        switch kind {
        case "process": return keys.isEmpty ? .process : nil
        case "push": return keys.isEmpty ? .push : nil
        case "screen":
            if keys.isEmpty { return .screen(views: false) }
            guard keys == ["views"], let number = params["views"] as? NSNumber,
                  CFGetTypeID(number) == CFBooleanGetTypeID() else { return nil }
            return .screen(views: number.boolValue)
        case "storage":
            if keys.isEmpty { return .storage }
            if keys == ["key"], let key = params["key"] as? String { return .defaultsValue(key) }
            guard keys.isSubset(of: ["path", "offset", "limit"]), let path = string("path"),
                  let offset = int("offset", 0...Int(Int32.max), 0),
                  let limit = int("limit", 1...65_536, 16_384) else { return nil }
            return .file(path: path, offset: offset, limit: limit)
        case "database":
            if keys.isEmpty { return .databases }
            guard let path = string("path") else { return nil }
            if keys == ["path"] { return .tables(path) }
            guard keys.isSubset(of: ["path", "sql", "limit"]), let sql = string("sql"),
                  let limit = int("limit", 1...200, 50) else { return nil }
            return .query(path: path, sql: sql, limit: limit)
        case "network":
            if keys == ["seq"] { return int("seq", 0...Int.max).map { .requestDetail($0) } }
            guard keys.isSubset(of: ["after", "limit"]), let after = int("after", 0...Int.max, 0),
                  let limit = int("limit", 1...100, 50) else { return nil }
            return .requests(after: after, limit: limit)
        default: return nil
        }
    }
}

struct InspectError: Error {
    let code: String
    static let arguments = InspectError(code: "INVALID_ARGUMENTS")
    static let unavailable = InspectError(code: "INSPECT_UNAVAILABLE")
    static let notFound = InspectError(code: "INSPECT_NOT_FOUND")
    static let failed = InspectError(code: "INSPECT_FAILED")
    static let tooLarge = InspectError(code: "INSPECT_TOO_LARGE")
}

/// Where storage and database reads look.
struct InspectContext: Sendable {
    var home: String
    var domain: String
    static var app: InspectContext {
        InspectContext(home: NSHomeDirectory(), domain: Bundle.main.bundleIdentifier ?? "")
    }
}

/// Everything leaving the app goes through these.
enum Redaction {
    static let mark = "[REDACTED]"
    private static let words = ["password", "passwd", "secret", "token", "authorization", "cookie", "credential",
                                "apikey", "privatekey", "sessionkey"]

    static func sensitive(_ name: String) -> Bool {
        let plain = name.lowercased().filter { $0 != "-" && $0 != "_" }
        if words.contains(where: plain.contains) { return true }
        guard plain.contains("otp") else { return false }
        // "otp" only as a word: split at punctuation, digits and camel case.
        let split = name
            .replacingOccurrences(of: #"([a-z])([A-Z])"#, with: "$1 $2", options: .regularExpression)
            .replacingOccurrences(of: #"([A-Z]+)([A-Z][a-z])"#, with: "$1 $2", options: .regularExpression)
        return split.lowercased().split(whereSeparator: { !$0.isLetter }).contains("otp")
    }

    /// Replaces the values of sensitive keys in JSON text. Works on truncated and line-delimited JSON too.
    static func json(_ data: Data) -> Data {
        let bytes = [UInt8](data)
        var result: [UInt8] = []
        var copied = 0
        var index = 0
        func skipString(_ start: Int) -> Int? {
            var at = start + 1
            while at < bytes.count, bytes[at] != 10 {
                if bytes[at] == 92 { at += 2; continue }
                if bytes[at] == 34 { return at }
                at += 1
            }
            return nil
        }
        func skipSpace(_ at: inout Int) {
            while at < bytes.count, [9, 10, 13, 32].contains(bytes[at]) { at += 1 }
        }
        while index < bytes.count {
            guard bytes[index] == 34, let close = skipString(index) else { index += 1; continue }
            var after = close + 1
            skipSpace(&after)
            guard after < bytes.count, bytes[after] == 58 else { index = close + 1; continue }
            var key = String(decoding: bytes[(index + 1)..<close], as: UTF8.self)
            if key.contains("\\"), let decoded = try? JSONSerialization.jsonObject(
                with: Data(bytes[index...close]), options: .fragmentsAllowed) as? String {
                key = decoded
            }
            after += 1
            skipSpace(&after)
            guard sensitive(key) else { index = after; continue }
            // Skip the whole value: a string, a scalar, or a balanced object or array.
            var at = after
            var depth = 0
            while at < bytes.count {
                let byte = bytes[at]
                if byte == 34 {
                    var quote = at + 1
                    while quote < bytes.count, bytes[quote] != 34 { quote += bytes[quote] == 92 ? 2 : 1 }
                    at = quote + 1
                    if depth == 0 { break }
                    continue
                }
                if byte == 123 || byte == 91 {
                    depth += 1
                } else if byte == 125 || byte == 93 {
                    if depth == 0 { break }
                    depth -= 1
                    if depth == 0 { at += 1; break }
                } else if depth == 0, byte == 44 || byte == 10 {
                    break
                }
                at += 1
            }
            at = min(at, bytes.count)
            result += bytes[copied..<after]
            result += Array("\"\(mark)\"".utf8)
            copied = at
            index = at
        }
        if copied == 0 { return data }
        result += bytes[copied...]
        return Data(result)
    }

    static func text(_ value: String) -> String {
        if value.hasPrefix("http://") || value.hasPrefix("https://") { return url(value) }
        return String(decoding: json(Data(value.utf8)), as: UTF8.self)
    }

    static func form(_ value: String) -> String {
        value.split(separator: "&", omittingEmptySubsequences: false).map { item -> String in
            let name = item.prefix { $0 != "=" }
            let plain = name.replacingOccurrences(of: "+", with: " ")
            guard name.count < item.count, sensitive(plain.removingPercentEncoding ?? plain) else {
                return String(item)
            }
            return "\(name)=\(mark)"
        }.joined(separator: "&")
    }

    /// Query items, fragment items and user information.
    static func url(_ value: String) -> String {
        guard var parts = URLComponents(string: value) else {
            let plain = value.prefix { $0 != "?" && $0 != "#" }
            return plain.count == value.count ? value : plain + "?" + mark
        }
        let query = parts.percentEncodedQuery.map(form)
        let fragment = parts.percentEncodedFragment.map(form)
        parts.user = nil
        parts.password = nil
        parts.query = nil
        parts.fragment = nil
        var result = parts.string ?? mark
        if let query { result += "?" + query }
        if let fragment { result += "#" + fragment }
        return result
    }

    /// A JSON-safe, redacted, bounded copy of a property list or notification payload.
    static func value(_ raw: Any, limit: Int = 65_536) -> Any {
        var nodes = 0
        func walk(_ raw: Any, _ depth: Int) -> Any {
            nodes += 1
            // The host accepts at most 32 levels.
            if nodes > 20_000 || depth > 30 { return NSNull() }
            switch raw {
            case let string as String:
                return String(text(string).prefix(limit))
            case let number as NSNumber:
                return CFGetTypeID(number) == CFBooleanGetTypeID() || number.doubleValue.isFinite ? number : NSNull()
            case let date as Date:
                return ISO8601DateFormatter().string(from: date)
            case let data as Data:
                if let parsed = structured(data) { return walk(parsed, depth + 1) }
                return data.count <= 16_384 ? data.base64EncodedString() : ["dataBytes": data.count]
            case let object as [AnyHashable: Any]:
                // A keyed archive keeps its strings in a flat list that no key name describes.
                if object["$archiver"] != nil { return mark }
                var result: [String: Any] = [:]
                for (key, item) in object {
                    let name = String(describing: key.base)
                    result[String(name.prefix(256))] = sensitive(name) ? mark : walk(item, depth + 1)
                }
                return result
            case let list as [Any]:
                return list.prefix(5000).map { walk($0, depth + 1) }
            default:
                return NSNull()
            }
        }
        return walk(raw, 0)
    }

    /// JSON objects and arrays, or XML and binary property lists.
    static func structured(_ data: Data) -> Any? {
        if isPropertyList(data) { return try? PropertyListSerialization.propertyList(from: data, format: nil) }
        let first = String(decoding: data.prefix(256), as: UTF8.self).first { !$0.isWhitespace }
        guard first == "{" || first == "[" else { return nil }
        return try? JSONSerialization.jsonObject(with: data)
    }

    static func isPropertyList(_ data: Data) -> Bool {
        let head = String(decoding: data.prefix(256), as: UTF8.self)
        return head.hasPrefix("bplist00") || head.contains("<!DOCTYPE plist") || head.contains("<plist")
    }
}

enum AppInspector {
    static let lineLimit = 399_999
    private static let queue = DispatchQueue(label: "dev.apploop.inspect", qos: .utility, attributes: .concurrent)
    private static let mainThread = OSAllocatedUnfairLock<thread_act_t>(initialState: 0)
    private static let received = OSAllocatedUnfairLock<[(at: Int, userInfo: Data)]>(initialState: [])

    static let processStart: Date = {
        var info = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.stride
        var mib = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
        guard sysctl(&mib, 4, &info, &size, nil, 0) == 0 else { return Date() }
        let start = info.kp_proc.p_un.__p_starttime
        return Date(timeIntervalSince1970: Double(start.tv_sec) + Double(start.tv_usec) / 1e6)
    }()

    static func sinceStart() -> Int { max(0, Int(Date().timeIntervalSince(processStart) * 1000)) }

    static func noteMainThread() {
        let port = pthread_mach_thread_np(pthread_self())
        mainThread.withLock { $0 = port }
    }

    /// Answers once, off the caller's thread. Only UIKit reads run on the main actor.
    static func run(_ request: InspectRequest, respond: @escaping @Sendable (Data?) -> Void) {
        queue.async {
            guard let query = request.query else { return respond(failure(request, .arguments)) }
            switch query {
            case .screen(let views):
                #if canImport(UIKit)
                DispatchQueue.main.async {
                    MainActor.assumeIsolated { respond(answer(request) { try screen(views: views) }) }
                }
                #else
                _ = views
                respond(failure(request, .unavailable))
                #endif
            case .push:
                push(request, respond: respond)
            default:
                respond(answer(request) { try read(query, .app) })
            }
        }
    }

    private static func read(_ query: InspectQuery, _ context: InspectContext) throws -> [String: Any] {
        switch query {
        case .process: return try processInfo()
        case .storage: return storage(context)
        case .defaultsValue(let key): return try defaultsValue(key, context)
        case .file(let path, let offset, let limit):
            return try file(path, offset: offset, limit: limit, context)
        case .databases: return InspectDatabase.list(context)
        case .tables(let path): return try InspectDatabase.tables(path, context)
        case .query(let path, let sql, let limit):
            return try InspectDatabase.query(path, sql: sql, limit: limit, context)
        case .requests(let after, let limit): return NetworkLog.shared.list(after: after, limit: limit)
        case .requestDetail(let seq): return try NetworkLog.shared.detail(seq)
        case .screen, .push: throw InspectError.failed
        }
    }

    private static func failure(_ request: InspectRequest, _ error: InspectError) -> Data? {
        RuntimeWire.errorReply(request.id, code: error.code)
    }

    private static func answer(_ request: InspectRequest, _ body: () throws -> [String: Any]) -> Data? {
        do {
            var result = try body()
            while true {
                let envelope: [String: Any] = [
                    "type": "inspection", "id": request.id, "kind": request.kind, "result": result
                ]
                guard JSONSerialization.isValidJSONObject(envelope) else { throw InspectError.failed }
                if let frame = RuntimeWire.frame(envelope, limit: lineLimit) { return frame }
                guard shrink(&result) else { throw InspectError.tooLarge }
            }
        } catch {
            return failure(request, error as? InspectError ?? .failed)
        }
    }

    /// Halve the largest list (or body) of an oversized result and mark it cut.
    private static func shrink(_ result: inout [String: Any]) -> Bool {
        if var views = result["views"] as? [String: Any], let nodes = views["nodes"] as? [Any], nodes.count > 1 {
            views["nodes"] = Array(nodes.prefix(nodes.count / 2))
            views["truncated"] = true
            result["views"] = views
            return true
        }
        let lists = ["files", "defaults", "databases", "tables", "requests", "delivered", "pending", "received",
                     "rows", "controllers"]
        let largest = lists.compactMap { key in (result[key] as? [Any]).map { (key: key, list: $0) } }
            .max { $0.list.count < $1.list.count }
        if let largest, !largest.list.isEmpty {
            let kept = largest.list.count / 2
            // Newest pushes are last.
            result[largest.key] = Array(largest.key == "received" ? largest.list.suffix(kept) : largest.list.prefix(kept))
            result["truncated"] = true
            if largest.key == "requests" {
                guard kept > 0, let last = (largest.list[kept - 1] as? [String: Any])?["seq"] else { return false }
                result["nextAfter"] = last
            }
            return true
        }
        var cut = false
        for key in ["requestBody", "responseBody"] {
            guard var body = result[key] as? [String: Any], let content = body["content"] as? String,
                  content.utf8.count > 1024 else { continue }
            let half = content.unicodeScalars.prefix(content.unicodeScalars.count / 2)
            var kept = String(String.UnicodeScalarView(half))
            if body["encoding"] as? String == "base64" { kept = String(kept.prefix(kept.count / 4 * 4)) }
            body["content"] = kept
            body["truncated"] = true
            result[key] = body
            cut = true
        }
        return cut
    }

    // MARK: process

    private static func processInfo() throws -> [String: Any] {
        var vm = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let status = withUnsafeMutablePointer(to: &vm) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        var usage = rusage()
        guard status == KERN_SUCCESS, getrusage(RUSAGE_SELF, &usage) == 0 else { throw InspectError.failed }
        var list: thread_act_array_t?
        var total = mach_msg_type_number_t(0)
        guard task_threads(mach_task_self_, &list, &total) == KERN_SUCCESS, let list else {
            throw InspectError.failed
        }
        defer {
            for index in 0..<Int(total) { mach_port_deallocate(mach_task_self_, list[index]) }
            vm_deallocate(mach_task_self_, vm_address_t(UInt(bitPattern: list)),
                          vm_size_t(Int(total) * MemoryLayout<thread_act_t>.stride))
        }
        let main = mainThread.withLock { $0 }
        var threads: [(name: String?, percent: Double)] = []
        for index in 0..<Int(total) {
            var info = thread_extended_info_data_t()
            var size = mach_msg_type_number_t(
                MemoryLayout<thread_extended_info_data_t>.size / MemoryLayout<natural_t>.size)
            let read = withUnsafeMutablePointer(to: &info) {
                $0.withMemoryRebound(to: integer_t.self, capacity: Int(size)) {
                    thread_info(list[index], thread_flavor_t(THREAD_EXTENDED_INFO), $0, &size)
                }
            }
            guard read == KERN_SUCCESS else { continue }
            var name = withUnsafeBytes(of: info.pth_name) {
                String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self)
            }
            if name.isEmpty && list[index] == main { name = "main" }
            let percent = info.pth_flags & TH_FLAGS_IDLE != 0 ? 0 : Double(info.pth_cpu_usage) / Double(TH_USAGE_SCALE) * 100
            threads.append((name.isEmpty ? nil : name, percent))
        }
        func round(_ value: Double) -> Double { (value * 10).rounded() / 10 }
        func milliseconds(_ time: timeval) -> Int { Int(time.tv_sec) * 1000 + Int(time.tv_usec) / 1000 }
        let process = ProcessInfo.processInfo
        let thermal: String
        switch process.thermalState {
        case .nominal: thermal = "nominal"
        case .fair: thermal = "fair"
        case .serious: thermal = "serious"
        case .critical: thermal = "critical"
        @unknown default: thermal = "critical"
        }
        return [
            "uptimeMs": sinceStart(),
            "memory": ["footprintBytes": Int(vm.phys_footprint), "peakFootprintBytes": Int(vm.ledger_phys_footprint_peak),
                       "residentBytes": Int(vm.resident_size)],
            "cpu": ["percent": round(threads.reduce(0) { $0 + $1.percent }),
                    "userMs": milliseconds(usage.ru_utime), "systemMs": milliseconds(usage.ru_stime),
                    "threadCount": Int(total),
                    "threads": threads.sorted { $0.percent > $1.percent }.prefix(10).map {
                        ["name": $0.name as Any? ?? NSNull(), "percent": round($0.percent)]
                    }],
            "thermal": thermal,
            "lowPower": process.isLowPowerModeEnabled
        ]
    }

    // MARK: storage

    private static func typeName(_ value: Any) -> String {
        switch value {
        case let number as NSNumber:
            if CFGetTypeID(number) == CFBooleanGetTypeID() { return "bool" }
            return CFNumberIsFloatType(number) ? "double" : "int"
        case is String: return "string"
        case is Data: return "data"
        case is Date: return "date"
        case is [Any]: return "array"
        default: return "dictionary"
        }
    }

    private static func storage(_ context: InspectContext) -> [String: Any] {
        let domain = UserDefaults.standard.persistentDomain(forName: context.domain) ?? [:]
        let defaults: [[String: Any]] = domain.keys.sorted().prefix(500).map { key in
            let value = domain[key]!
            let bytes = (value as? String)?.utf8.count ?? (value as? Data)?.count
                ?? (try? PropertyListSerialization.data(fromPropertyList: [value], format: .binary, options: 0))?.count
            return ["key": String(key.prefix(512)), "type": typeName(value), "bytes": bytes as Any? ?? NSNull()]
        }
        let files = files(context, limit: 1000)
        return [
            "defaults": defaults,
            "files": files.list.map { ["path": $0.path, "bytes": $0.bytes, "modifiedMs": $0.modifiedMs] },
            "urlCache": ["memoryBytes": URLCache.shared.currentMemoryUsage, "diskBytes": URLCache.shared.currentDiskUsage],
            "cookies": HTTPCookieStorage.shared.cookies?.count ?? 0,
            "truncated": domain.count > 500 || files.truncated
        ]
    }

    /// Regular files under Documents, Library and tmp. Symbolic links are neither listed nor followed.
    static func files(
        _ context: InspectContext, limit: Int, matching: (String) -> Bool = { _ in true }
    ) -> (list: [(path: String, bytes: Int, modifiedMs: Int)], truncated: Bool) {
        var result: [(path: String, bytes: Int, modifiedMs: Int)] = []
        var visited = 0
        let manager = FileManager.default
        for root in ["Documents", "Library", "tmp"] {
            let base = context.home + "/" + root
            guard (try? manager.attributesOfItem(atPath: base))?[.type] as? FileAttributeType == .typeDirectory,
                  let walk = manager.enumerator(atPath: base) else { continue }
            while let name = walk.nextObject() as? String {
                visited += 1
                if visited > 20_000 { return (result, true) }
                guard let attributes = walk.fileAttributes,
                      attributes[.type] as? FileAttributeType == .typeRegular else { continue }
                let path = root + "/" + name
                guard matching(context.home + "/" + path) else { continue }
                if result.count == limit { return (result, true) }
                let modified = (attributes[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0
                result.append((path, (attributes[.size] as? NSNumber)?.intValue ?? 0, Int(modified * 1000)))
            }
        }
        return (result, false)
    }

    /// The real path of a container-relative file that stays inside Documents, Library or tmp.
    static func resolve(_ path: String, _ context: InspectContext) throws -> String {
        let parts = path.split(separator: "/")
        guard !path.hasPrefix("/"), !path.hasPrefix("~"), !parts.contains("..") else { throw InspectError.arguments }
        func real(_ value: String) -> String? {
            guard let pointer = realpath(value, nil) else { return nil }
            defer { free(pointer) }
            return String(cString: pointer)
        }
        guard let home = real(context.home), let target = real(home + "/" + path) else { throw InspectError.notFound }
        guard ["Documents", "Library", "tmp"].contains(where: { target.hasPrefix("\(home)/\($0)/") }) else {
            throw InspectError.arguments
        }
        var info = stat()
        guard lstat(target, &info) == 0, info.st_mode & S_IFMT == S_IFREG else { throw InspectError.notFound }
        return target
    }

    private static func defaultsValue(_ key: String, _ context: InspectContext) throws -> [String: Any] {
        guard let value = UserDefaults.standard.persistentDomain(forName: context.domain)?[key] else {
            throw InspectError.notFound
        }
        return ["key": key, "type": typeName(value),
                "value": Redaction.sensitive(key) ? Redaction.mark : Redaction.value(value)]
    }

    private static func file(
        _ path: String, offset: Int, limit: Int, _ context: InspectContext
    ) throws -> [String: Any] {
        let target = try resolve(path, context)
        guard let handle = FileHandle(forReadingAtPath: target) else { throw InspectError.failed }
        defer { try? handle.close() }
        let size = Int(try handle.seekToEnd())
        try handle.seek(toOffset: 0)
        let head = try handle.read(upToCount: 16) ?? Data()
        let opaque = head.starts(with: Data("SQLite format 3\0".utf8))
            || ["-wal", "-journal", "-shm", ".binarycookies"].contains { target.hasSuffix($0) }
        let named = (path.split(separator: "/") + target.split(separator: "/").suffix(1))
            .contains { Redaction.sensitive(String($0)) }
        // The redacted form of the whole file, so offsets stay consistent. Nil for large files.
        var whole: Data?
        // Raw database, journal and cookie bytes cannot be redacted; use the database kind.
        if opaque || named {
            whole = Data(Redaction.mark.utf8)
        } else if size <= 4 << 20 {
            try handle.seek(toOffset: 0)
            let data = try handle.read(upToCount: 4 << 20) ?? Data()
            if Redaction.isPropertyList(data), let plist = Redaction.structured(data) {
                whole = try JSONSerialization.data(withJSONObject: Redaction.value(plist),
                                                   options: [.sortedKeys, .fragmentsAllowed])
            } else {
                whole = Redaction.json(data)
            }
        } else if head.starts(with: Data("bplist00".utf8)) || head.first == 123 || head.first == 91 {
            whole = Data(Redaction.mark.utf8)
        }
        let total = whole?.count ?? size
        let raw: Data
        if let whole {
            raw = Data(whole.dropFirst(offset).prefix(limit))
        } else {
            try handle.seek(toOffset: UInt64(offset))
            raw = try handle.read(upToCount: limit) ?? Data()
        }
        let shown = whole == nil ? Redaction.json(raw) : raw
        var (encoding, content, held) = encode(shown, more: offset + raw.count < total)
        // Heavily escaped text would not fit in one line.
        if encoding == "utf8", content.unicodeScalars.reduce(0, { $0 + ($1.value < 32 ? 6 : 1) }) > 300_000 {
            (encoding, content, held) = ("base64", shown.base64EncodedString(), 0)
        }
        let next = offset + raw.count - held
        return ["path": path, "bytes": total, "offset": offset, "encoding": encoding, "content": content,
                "next": next < total ? next : NSNull() as Any]
    }

    /// UTF-8 when possible, holding back a character split by the chunk end (`held` bytes).
    static func encode(_ data: Data, more: Bool) -> (encoding: String, content: String, held: Int) {
        if !data.contains(0) {
            for held in 0...(more ? 3 : 0) where held < data.count || held == 0 {
                if let text = String(data: data.dropLast(held), encoding: .utf8) { return ("utf8", text, held) }
            }
        }
        return ("base64", data.base64EncodedString(), 0)
    }

    // MARK: screen

    #if canImport(UIKit)
    @MainActor
    private static func screen(views: Bool) throws -> [String: Any] {
        let windows = RuntimeViewTree.appWindows()
        let window = windows.first { $0.isKeyWindow } ?? windows.first
        var controllers: [[String: Any]] = []
        var truncated = false
        var seen = Set<ObjectIdentifier>()
        func visit(_ controller: UIViewController, parent: Int?, relation: String, depth: Int) {
            guard seen.insert(ObjectIdentifier(controller)).inserted else { return }
            guard controllers.count < 200, depth < 100 else {
                truncated = true
                return
            }
            let index = controllers.count
            let title = controller.title ?? controller.navigationItem.title
            controllers.append([
                "index": index, "parent": parent as Any? ?? NSNull(),
                "class": RuntimeViewTree.className(type(of: controller)),
                "title": title.map { RuntimeViewTree.text($0, limit: 120) } as Any? ?? NSNull(),
                "relation": relation, "visible": controller.viewIfLoaded?.window != nil
            ])
            for child in controller.children { visit(child, parent: index, relation: "child", depth: depth + 1) }
            if let presented = controller.presentedViewController, presented.presentingViewController === controller {
                visit(presented, parent: index, relation: "presented", depth: depth + 1)
            }
        }
        for item in windows {
            if let root = item.rootViewController { visit(root, parent: nil, relation: "root", depth: 0) }
        }
        var top = window?.rootViewController
        for _ in 0..<100 {
            guard let current = top else { break }
            let next: UIViewController?
            if let presented = current.presentedViewController, !presented.isBeingDismissed {
                next = presented
            } else if let navigation = current as? UINavigationController {
                next = navigation.visibleViewController
            } else if let tabs = current as? UITabBarController {
                next = tabs.selectedViewController
            } else {
                next = nil
            }
            guard let next, next !== current else { break }
            top = next
        }
        var responder: String?
        var remaining = 5000
        func find(_ view: UIView) {
            guard responder == nil, remaining > 0 else { return }
            remaining -= 1
            if view.isFirstResponder { responder = RuntimeViewTree.className(type(of: view)) }
            view.subviews.forEach(find)
        }
        windows.forEach(find)
        let orientation: String?
        switch window?.windowScene?.interfaceOrientation {
        case .portrait: orientation = "portrait"
        case .portraitUpsideDown: orientation = "portraitUpsideDown"
        case .landscapeLeft: orientation = "landscapeLeft"
        case .landscapeRight: orientation = "landscapeRight"
        default: orientation = nil
        }
        let traits = window?.traitCollection
        var result: [String: Any] = [
            "top": top.map { RuntimeViewTree.className(type(of: $0)) } as Any? ?? NSNull(),
            "controllers": controllers,
            "firstResponder": responder as Any? ?? NSNull(),
            "style": traits.map { $0.userInterfaceStyle == .dark ? "dark" : "light" } as Any? ?? NSNull(),
            "textSize": traits?.preferredContentSizeCategory.rawValue as Any? ?? NSNull(),
            "orientation": orientation as Any? ?? NSNull(),
            "size": window.map { [Double($0.screen.bounds.width), Double($0.screen.bounds.height)] } as Any? ?? NSNull()
        ]
        if truncated { result["truncated"] = true }
        if views { result["views"] = RuntimeViewTree.captureApp() as Any? ?? NSNull() }
        return result
    }
    #endif

    // MARK: push

    /// Keeps the newest 50 payloads, redacted before they are stored.
    static func recordPush(_ userInfo: [AnyHashable: Any]) {
        let data = payload(userInfo)
        let at = sinceStart()
        received.withLock {
            $0.append((at, data))
            if $0.count > 50 { $0.removeFirst() }
        }
    }

    static func receivedPushes() -> [[String: Any]] {
        received.withLock { $0 }.map {
            ["atMs": $0.at, "userInfo": (try? JSONSerialization.jsonObject(with: $0.userInfo)) ?? NSNull()]
        }
    }

    private static func payload(_ userInfo: [AnyHashable: Any]) -> Data {
        let value = Redaction.value(userInfo, limit: 4096)
        if let data = try? JSONSerialization.data(withJSONObject: value), data.count <= 8192 { return data }
        return Data(#"{"truncated":true}"#.utf8)
    }

    /// The notification service can take minutes to answer on a new simulator, so each part is asked for on its own
    /// and whatever is missing after three seconds is reported as null.
    private static func push(_ request: InspectRequest, respond: @escaping @Sendable (Data?) -> Void) {
        #if canImport(UIKit) && canImport(UserNotifications)
        let parts = OSAllocatedUnfairLock(initialState: PushParts())
        let finish: @Sendable () -> Void = {
            guard let known = parts.withLock({ $0.take() }) else { return }
            queue.async {
                respond(answer(request) {
                    var result: [String: Any] = [
                        "authorization": known.authorization ?? NSNull(), "registered": known.registered ?? NSNull(),
                        "delivered": try known.delivered.map { try JSONSerialization.jsonObject(with: $0) } ?? NSNull(),
                        "pending": try known.pending.map { try JSONSerialization.jsonObject(with: $0) } ?? NSNull(),
                        "received": receivedPushes()
                    ]
                    if known.cut { result["truncated"] = true }
                    return result
                })
            }
        }
        let store: @Sendable (@Sendable (inout PushParts) -> Void) -> Void = { change in
            if parts.withLock({ change(&$0); return $0.complete }) { finish() }
        }
        // Cold Simulator startup can block even the first service lookup. Arm the partial
        // response before that lookup, inside RuntimeBridge's four-second inspection budget.
        DispatchQueue.global().asyncAfter(deadline: .now() + 3, execute: finish)
        let center = UNUserNotificationCenter.current()
        center.getNotificationSettings { settings in
            let status: String
            switch settings.authorizationStatus {
            case .notDetermined: status = "notDetermined"
            case .denied: status = "denied"
            case .authorized: status = "authorized"
            case .provisional: status = "provisional"
            case .ephemeral: status = "ephemeral"
            @unknown default: status = "notDetermined"
            }
            store { $0.authorization = status }
            // This property waits for the notification service on the main thread, so read it only once the service
            // has answered: asking earlier could freeze the app.
            DispatchQueue.main.async {
                let registered = MainActor.assumeIsolated { UIApplication.shared.isRegisteredForRemoteNotifications }
                store { $0.registered = registered }
            }
        }
        center.getDeliveredNotifications { notifications in
            let rows = encoded(notifications.map(\.request)), cut = notifications.count > 50
            store { $0.delivered = rows; $0.cut = $0.cut || cut }
        }
        center.getPendingNotificationRequests { requests in
            let rows = encoded(requests), cut = requests.count > 50
            store { $0.pending = rows; $0.cut = $0.cut || cut }
        }
        #else
        respond(failure(request, .unavailable))
        #endif
    }

    private struct PushParts: Sendable {
        var authorization: String?
        var registered: Bool?
        var delivered: Data?
        var pending: Data?
        var cut = false
        private var taken = false

        var complete: Bool { authorization != nil && registered != nil && delivered != nil && pending != nil }

        /// The first caller gets the parts; the deadline and the last answer may both ask.
        mutating func take() -> PushParts? {
            if taken { return nil }
            taken = true
            return self
        }
    }

    #if canImport(UIKit) && canImport(UserNotifications)
    private static func encoded(_ requests: [UNNotificationRequest]) -> Data {
        let rows: [[String: Any]] = requests.prefix(50).map {
            ["id": String($0.identifier.prefix(256)),
             "title": String(Redaction.text($0.content.title).prefix(500)),
             "body": String(Redaction.text($0.content.body).prefix(1000)),
             "userInfo": (try? JSONSerialization.jsonObject(with: payload($0.content.userInfo))) ?? NSNull()]
        }
        return (try? JSONSerialization.data(withJSONObject: rows)) ?? Data("[]".utf8)
    }
    #endif
}

/// Read-only SQLite access.
enum InspectDatabase {
    private static let magic = Data("SQLite format 3\0".utf8)
    private static let readPragmas: Set<String> = [
        "table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo", "foreign_key_list"
    ]
    private static let valuePragmas: Set<String> = [
        "user_version", "schema_version", "application_id", "journal_mode", "page_count", "page_size",
        "freelist_count", "encoding", "database_list", "data_version"
    ]

    private static func isDatabase(_ path: String) -> Bool {
        guard let handle = FileHandle(forReadingAtPath: path) else { return false }
        defer { try? handle.close() }
        return (try? handle.read(upToCount: magic.count)) == magic
    }

    static func list(_ context: InspectContext) -> [String: Any] {
        let found = AppInspector.files(context, limit: 50, matching: isDatabase)
        return ["databases": found.list.map { ["path": $0.path, "bytes": $0.bytes] }, "truncated": found.truncated]
    }

    private final class Deadline {
        let time = DispatchTime.now() + 1
    }

    private static func open<T>(
        _ path: String, _ context: InspectContext, _ body: (OpaquePointer) throws -> T
    ) throws -> T {
        let target = try AppInspector.resolve(path, context)
        guard isDatabase(target) else { throw InspectError.arguments }
        var handle: OpaquePointer?
        let status = sqlite3_open_v2(target, &handle, SQLITE_OPEN_READONLY | SQLITE_OPEN_FULLMUTEX, nil)
        defer { sqlite3_close_v2(handle) }
        guard status == SQLITE_OK, let db = handle else { throw InspectError.failed }
        sqlite3_busy_timeout(db, 200)
        sqlite3_limit(db, SQLITE_LIMIT_LENGTH, 1 << 20)
        sqlite3_limit(db, SQLITE_LIMIT_ATTACHED, 0)
        // Deny by default. Sensitive columns read as NULL, so aliases and expressions cannot reveal them.
        sqlite3_set_authorizer(db, { _, action, first, second, _, _ in
            let one = first.map { String(cString: $0).lowercased() } ?? ""
            let two = second.map { String(cString: $0) }
            switch action {
            case SQLITE_SELECT, SQLITE_RECURSIVE: return SQLITE_OK
            case SQLITE_READ: return Redaction.sensitive(two ?? "") ? SQLITE_IGNORE : SQLITE_OK
            case SQLITE_FUNCTION:
                return ["load_extension", "fts3_tokenizer"].contains(two?.lowercased() ?? "") ? SQLITE_DENY : SQLITE_OK
            case SQLITE_PRAGMA:
                return InspectDatabase.readPragmas.contains(one) || (two == nil && InspectDatabase.valuePragmas.contains(one)) ? SQLITE_OK : SQLITE_DENY
            default: return SQLITE_DENY
            }
        }, nil)
        let deadline = Deadline()
        sqlite3_progress_handler(db, 1000, { pointer in
            DispatchTime.now() >= Unmanaged<Deadline>.fromOpaque(pointer!).takeUnretainedValue().time ? 1 : 0
        }, Unmanaged.passUnretained(deadline).toOpaque())
        return try withExtendedLifetime(deadline) { try body(db) }
    }

    /// Exactly one read-only statement; trailing space and comments are allowed.
    private static func prepare(_ db: OpaquePointer, _ sql: String) throws -> OpaquePointer {
        try sql.withCString { start in
            var statement: OpaquePointer?
            var tail: UnsafePointer<CChar>?
            guard sqlite3_prepare_v2(db, start, -1, &statement, &tail) == SQLITE_OK, let statement else {
                sqlite3_finalize(statement)
                throw InspectError.arguments
            }
            var extra: OpaquePointer?
            let status = tail.map { sqlite3_prepare_v2(db, $0, -1, &extra, nil) } ?? SQLITE_OK
            let another = status != SQLITE_OK || extra != nil
            sqlite3_finalize(extra)
            guard !another, sqlite3_stmt_readonly(statement) != 0 else {
                sqlite3_finalize(statement)
                throw InspectError.arguments
            }
            return statement
        }
    }

    private static func string(_ statement: OpaquePointer, _ column: Int32) -> String {
        guard let pointer = sqlite3_column_text(statement, column) else { return "" }
        return String(decoding: UnsafeBufferPointer(start: pointer, count: Int(sqlite3_column_bytes(statement, column))),
                      as: UTF8.self)
    }

    static func tables(_ path: String, _ context: InspectContext) throws -> [String: Any] {
        try open(path, context) { db in
            let statement = try prepare(db, "SELECT name, sql FROM sqlite_master WHERE type = 'table' "
                + "AND name NOT LIKE 'sqlite~_%' ESCAPE '~' ORDER BY name LIMIT 201")
            defer { sqlite3_finalize(statement) }
            var found: [(String, String)] = []
            var status = sqlite3_step(statement)
            while status == SQLITE_ROW {
                found.append((string(statement, 0), string(statement, 1)))
                status = sqlite3_step(statement)
            }
            guard status == SQLITE_DONE else { throw InspectError.failed }
            let tables: [[String: Any]] = found.prefix(200).map { name, sql in
                var rows: Any = NSNull()
                let quoted = name.replacingOccurrences(of: "\"", with: "\"\"")
                if let count = try? prepare(db, "SELECT count(*) FROM \"\(quoted)\"") {
                    if sqlite3_step(count) == SQLITE_ROW { rows = sqlite3_column_int64(count, 0) }
                    sqlite3_finalize(count)
                }
                return ["name": name, "sql": String(sql.prefix(4096)), "rows": rows]
            }
            return ["path": path, "tables": tables, "truncated": found.count > 200]
        }
    }

    static func query(_ path: String, sql: String, limit: Int, _ context: InspectContext) throws -> [String: Any] {
        try open(path, context) { db in
            let statement = try prepare(db, sql)
            defer { sqlite3_finalize(statement) }
            let count = sqlite3_column_count(statement)
            let columns = (0..<count).map { String(cString: sqlite3_column_name(statement, $0)) }
            let hidden = columns.map(Redaction.sensitive)
            var rows: [[Any]] = []
            var cost = 0
            var truncated = false
            var status = sqlite3_step(statement)
            while status == SQLITE_ROW {
                if rows.count == limit || cost > 300_000 {
                    truncated = true
                    break
                }
                let row: [Any] = (0..<count).map { column -> Any in
                    if hidden[Int(column)] { return Redaction.mark }
                    switch sqlite3_column_type(statement, column) {
                    case SQLITE_INTEGER: return sqlite3_column_int64(statement, column)
                    case SQLITE_FLOAT:
                        let value = sqlite3_column_double(statement, column)
                        return value.isFinite ? value : NSNull()
                    case SQLITE_TEXT:
                        return String(Redaction.text(string(statement, column)).prefix(4096))
                    case SQLITE_BLOB: return ["blobBytes": Int(sqlite3_column_bytes(statement, column))]
                    default: return NSNull()
                    }
                }
                cost += row.reduce(0) { $0 + (($1 as? String)?.utf8.count ?? 16) }
                rows.append(row)
                status = sqlite3_step(statement)
            }
            guard truncated || status == SQLITE_DONE else { throw InspectError.failed }
            return ["path": path, "columns": columns, "rows": rows, "truncated": truncated]
        }
    }
}

extension RuntimeKit {
    /// Call where the app receives a notification payload. The newest 50 are kept for `inspect push`.
    public nonisolated func recordPush(_ userInfo: [AnyHashable: Any]) {
        AppInspector.recordPush(userInfo)
    }
}
#endif
