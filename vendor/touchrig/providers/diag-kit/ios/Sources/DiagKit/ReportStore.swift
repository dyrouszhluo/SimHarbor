import Foundation

struct ReportStore {
    let directory: URL

    /// Writes atomically (temporary file, then rename). Trims the oldest log lines to fit the size limit.
    @discardableResult
    func write(_ report: [String: Any]) throws -> URL {
        guard let id = report["id"] as? String, diagIsID(id) else { throw CocoaError(.fileWriteInvalidFileName) }
        var report = report
        var data = try Self.encode(report)
        while data.count > DiagLimits.reportBytes {
            guard let logs = report["logs"] as? [Any], !logs.isEmpty else { throw CocoaError(.fileWriteOutOfSpace) }
            report["logs"] = Array(logs.suffix(logs.count / 2))
            data = try Self.encode(report)
        }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent(id + ".json")
        try data.write(to: url, options: .atomic)
        prune(keeping: url)
        return url
    }

    private static func encode(_ report: [String: Any]) throws -> Data {
        guard JSONSerialization.isValidJSONObject(report) else { throw CocoaError(.coderInvalidValue) }
        return try JSONSerialization.data(withJSONObject: report, options: [.sortedKeys, .withoutEscapingSlashes])
    }

    func prune(keeping: URL? = nil, now: Date = Date()) {
        var files = DiagFiles.list(directory, suffix: ".json")
        files.removeAll { file in
            guard now.timeIntervalSince(file.modified) > DiagLimits.maxAge else { return false }
            try? FileManager.default.removeItem(at: file.url)
            return true
        }
        var excess = files.count - DiagLimits.reportCount
        for file in files where excess > 0 && file.url.lastPathComponent != keeping?.lastPathComponent {
            try? FileManager.default.removeItem(at: file.url)
            excess -= 1
        }
    }
}
