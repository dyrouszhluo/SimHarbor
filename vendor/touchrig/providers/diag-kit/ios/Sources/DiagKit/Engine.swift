import Foundation
import os

/// One launch's worth of diagnostics. All file access happens on `queue`.
final class DiagEngine: @unchecked Sendable {
    static let maxPending = 5000
    static let maxErrorReports = 10

    let launchId: String
    let root: URL
    private let queue = DispatchQueue(label: "touchrig.diagkit", qos: .utility)
    private let lock = NSLock()
    private var seq = 0
    private var pending = 0
    private var errorKeys = Set<String>()
    private let logs: LogStore
    private let reports: ReportStore
    private let subsystem: String?

    init(root: URL, launchId: String = diagNewID(), osLogSubsystem: String? = nil) throws {
        self.root = root
        self.launchId = launchId
        self.subsystem = osLogSubsystem
        var directory = root
        do {
            for name in ["logs", "reports"] {
                try FileManager.default.createDirectory(
                    at: root.appendingPathComponent(name), withIntermediateDirectories: true)
            }
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try? directory.setResourceValues(values)
        } catch {
            throw DiagError.storageUnavailable(error.localizedDescription)
        }
        logs = LogStore(directory: root.appendingPathComponent("logs"), launchId: launchId)
        reports = ReportStore(directory: root.appendingPathComponent("reports"))
    }

    func async(_ work: @escaping @Sendable () -> Void) { queue.async(execute: work) }

    func prune() {
        queue.async {
            self.logs.prune()
            self.reports.prune()
        }
    }

    func flush() { queue.sync {} }

    func write(kind: String, level: DiagLevel, module: String, message: String,
               fields: [String: DiagValue], traceId: String?) {
        let ts = diagNow()
        // Everything above debug is on disk before the caller continues: the line logged just
        // before a crash is the one that explains it.
        let urgent = level != .debug
        lock.lock()
        if pending >= Self.maxPending && !urgent {
            lock.unlock()
            return
        }
        pending += 1
        seq += 1
        let number = seq
        queue.async {
            self.append(seq: number, ts: ts, kind: kind, level: level, module: module,
                        message: message, fields: fields, traceId: traceId)
            self.lock.lock()
            self.pending -= 1
            self.lock.unlock()
        }
        lock.unlock()
        if urgent { queue.sync {} }
    }

    private func append(seq: Int, ts: Int, kind: String, level: DiagLevel, module: String,
                        message: String, fields: [String: DiagValue], traceId: String?) {
        let module = Redaction.text(module, limit: DiagLimits.name)
        let message = Redaction.text(message)
        let line: [String: Any] = [
            "v": 1, "seq": seq, "ts": ts, "launchId": launchId, "kind": kind, "level": level.rawValue,
            "module": module, "message": message, "fields": Redaction.fields(fields),
            "traceId": ReportConverter.orNull(traceId.map { Redaction.text($0, limit: DiagLimits.name) }),
        ]
        if let data = try? JSONSerialization.data(withJSONObject: line, options: [.sortedKeys, .withoutEscapingSlashes]) {
            logs.append(data)
        }
        if let subsystem {
            let type: OSLogType = level == .error ? .error : level == .debug ? .debug : level == .info ? .info : .default
            Logger(subsystem: subsystem, category: module).log(level: type, "\(message, privacy: .public)")
        }
    }

    /// Writes a `kind: error` report. The same error from the same place is reported once per launch.
    func record(type: String, reason: String, addresses: [NSNumber], isMain: Bool) {
        let capturedAt = diagNow()
        let key = "\(type)|\(addresses.prefix(3).map(\.stringValue).joined(separator: ","))"
        write(kind: "log", level: .error, module: "error", message: "\(type): \(reason)", fields: [:], traceId: nil)
        lock.lock()
        let accept = errorKeys.count < Self.maxErrorReports && errorKeys.insert(key).inserted
        lock.unlock()
        guard accept else { return }
        queue.async {
            var system = utsname()
            uname(&system)
            let machine: String = ProcessInfo.processInfo.environment["SIMULATOR_MODEL_IDENTIFIER"]
                ?? withUnsafeBytes(of: &system.machine) { String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self) }
            let os = ProcessInfo.processInfo.operatingSystemVersion
            let info = Bundle.main.infoDictionary
            let report = ReportConverter.report(
                id: diagNewID(), kind: "error", capturedAt: capturedAt, launchId: self.launchId,
                app: ReportConverter.app(id: Bundle.main.bundleIdentifier,
                                         version: info?["CFBundleShortVersionString"] as? String,
                                         build: info?["CFBundleVersion"] as? String),
                os: "\(os.majorVersion).\(os.minorVersion)" + (os.patchVersion > 0 ? ".\(os.patchVersion)" : ""),
                deviceModel: machine, exceptionType: type, signal: nil, reason: reason,
                thread: isMain ? "main" : "background",
                frames: RuntimeFrames.frames(addresses),
                logs: LogStore.tail(directory: self.logs.directory, launchId: self.launchId))
            _ = try? self.reports.write(report)
        }
    }
}
