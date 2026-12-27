import Foundation

/// Rolling JSONL files. Not thread-safe: the owner serialises access.
/// Each line goes straight to the kernel with `write`, so it survives a process crash.
final class LogStore {
    let directory: URL
    private let launchId: String
    private let fileLimit: Int
    private let totalLimit: Int
    private var handle: FileHandle?
    private var size = 0
    private var index = 0

    init(directory: URL, launchId: String,
         fileLimit: Int = DiagLimits.fileBytes, totalLimit: Int = DiagLimits.totalLogBytes) {
        self.directory = directory
        self.launchId = launchId
        self.fileLimit = fileLimit
        self.totalLimit = totalLimit
    }

    func append(_ line: Data) {
        var data = line
        data.append(0x0A)
        guard data.count <= fileLimit else { return }
        if handle == nil || size + data.count > fileLimit { rotate() }
        guard let handle else { return }
        do {
            try handle.write(contentsOf: data)
            size += data.count
        } catch {
            // Disk full or file removed: retry with a new file next time.
            self.handle = nil
        }
    }

    private func rotate() {
        try? handle?.close()
        handle = nil
        size = 0
        // Leave room for the new file to grow to its limit.
        prune(reserving: fileLimit)
        index += 1
        let url = directory.appendingPathComponent(String(format: "%@-%04d.jsonl", launchId, index))
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        guard FileManager.default.createFile(atPath: url.path, contents: nil) else { return }
        handle = try? FileHandle(forWritingTo: url)
    }

    func prune(reserving: Int = 0, now: Date = Date()) {
        var files = DiagFiles.list(directory, suffix: ".jsonl")
        files.removeAll { file in
            guard now.timeIntervalSince(file.modified) > DiagLimits.maxAge else { return false }
            try? FileManager.default.removeItem(at: file.url)
            return true
        }
        var total = files.reduce(0) { $0 + $1.size }
        for file in files where total + reserving > totalLimit {
            try? FileManager.default.removeItem(at: file.url)
            total -= file.size
        }
    }

    /// The last `count` valid lines of one launch, oldest first.
    static func tail(directory: URL, launchId: String, count: Int = DiagLimits.reportLogLines) -> [[String: Any]] {
        var result: [[String: Any]] = []
        let files = DiagFiles.list(directory, suffix: ".jsonl")
            .filter { $0.url.lastPathComponent.hasPrefix(launchId + "-") }
            .sorted { $0.url.lastPathComponent > $1.url.lastPathComponent }
        for file in files {
            guard file.size <= DiagLimits.fileBytes, let data = try? Data(contentsOf: file.url) else { continue }
            for raw in data.split(separator: 0x0A).reversed() {
                // A line cut off by the crash is skipped.
                guard let object = try? JSONSerialization.jsonObject(with: Data(raw)) as? [String: Any]
                else { continue }
                result.append(object)
                if result.count == count { return result.reversed() }
            }
        }
        return result.reversed()
    }
}

enum DiagFiles {
    struct Entry {
        let url: URL
        let size: Int
        let modified: Date
    }

    /// Oldest first.
    static func list(_ directory: URL, suffix: String) -> [Entry] {
        let keys: Set<URLResourceKey> = [.fileSizeKey, .contentModificationDateKey]
        let urls = (try? FileManager.default.contentsOfDirectory(
            at: directory, includingPropertiesForKeys: Array(keys))) ?? []
        return urls.filter { $0.lastPathComponent.hasSuffix(suffix) }
            .map { url in
                let values = try? url.resourceValues(forKeys: keys)
                return Entry(url: url, size: values?.fileSize ?? 0,
                             modified: values?.contentModificationDate ?? .distantPast)
            }
            .sorted { ($0.modified, $0.url.lastPathComponent) < ($1.modified, $1.url.lastPathComponent) }
    }
}
