import Foundation
import KSCrashRecording

/// Fatal crash capture on top of KSCrash. Nothing is ever sent: the store is only read locally.
enum CrashCapture {
    private static let maxAttempts = 3

    static func install(root: URL, launchId: String) throws {
        let configuration = KSCrashConfiguration()
        configuration.installPath = root.appendingPathComponent("kscrash").path
        configuration.monitors = [.machException, .signal, .cppException, .nsException]
        configuration.userInfoJSON = ["launchId": launchId]
        configuration.reportStoreConfiguration.maxReportCount = 5
        try KSCrash.shared.install(with: configuration)
    }

    /// Converts reports left by earlier launches; each is deleted only once its JSON is on disk.
    static func convertPending(root: URL, currentLaunchId: String) {
        guard let store = KSCrash.shared.reportStore else { return }
        let reports = ReportStore(directory: root.appendingPathComponent("reports"))
        let logs = root.appendingPathComponent("logs")
        for number in store.reportIDs {
            let id = number.int64Value
            // Guards against a report that takes the process down while being read.
            let marker = root.appendingPathComponent("kscrash/attempt-\(id)")
            let attempts = (try? String(contentsOf: marker, encoding: .utf8)).flatMap { Int($0) } ?? 0
            if attempts >= maxAttempts {
                store.deleteReport(with: id)
                try? FileManager.default.removeItem(at: marker)
                continue
            }
            try? String(attempts + 1).write(to: marker, atomically: true, encoding: .utf8)
            defer { try? FileManager.default.removeItem(at: marker) }

            if let raw = store.report(for: id)?.value,
               (raw["user"] as? [String: Any])?["launchId"] as? String != currentLaunchId,
               let report = ReportConverter.convert(raw, logs: { LogStore.tail(directory: logs, launchId: $0) }) {
                // A write failure (e.g. disk full) keeps the raw report for the next launch.
                do { try reports.write(report) } catch { continue }
            }
            // Converted, or unreadable and never going to be.
            store.deleteReport(with: id)
        }
    }
}
