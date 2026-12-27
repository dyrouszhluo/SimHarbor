import Foundation

/// Local-only logs, events and crash reports. Nothing is sent over the network.
/// Calls made before `start` are ignored.
public enum DiagKit {
    private static let lock = NSLock()
    private static var state: (engine: DiagEngine, configuration: DiagConfiguration, result: DiagStartResult)?

    private static var engine: DiagEngine? {
        lock.lock()
        defer { lock.unlock() }
        return state?.engine
    }

    /// Call as early as possible. Calling again with the same configuration does nothing.
    @discardableResult
    public static func start(_ configuration: DiagConfiguration = DiagConfiguration()) throws -> DiagStartResult {
        lock.lock()
        defer { lock.unlock() }
        if let state {
            guard state.configuration == configuration else { throw DiagError.configurationConflict }
            return DiagStartResult(launchId: state.result.launchId, alreadyStarted: true,
                                   crashCapture: state.result.crashCapture)
        }
        let root: URL
        if let directory = configuration.directory {
            root = directory
        } else {
            guard let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            else { throw DiagError.storageUnavailable("Application Support not found") }
            root = support.appendingPathComponent("TouchRigDiag", isDirectory: true)
        }
        let engine = try DiagEngine(root: root, osLogSubsystem: configuration.osLogSubsystem)
        let launchId = engine.launchId

        var capture = DiagCrashCapture.disabled
        if configuration.captureCrashes {
            do {
                try CrashCapture.install(root: root, launchId: launchId)
                capture = .enabled
                // Before pruning, so the crashed launch's logs are still there.
                engine.async { CrashCapture.convertPending(root: root, currentLaunchId: launchId) }
            } catch {
                capture = .failed(error.localizedDescription)
            }
        }
        engine.prune()
        let result = DiagStartResult(launchId: launchId, alreadyStarted: false, crashCapture: capture)
        state = (engine, configuration, result)
        return result
    }

    public static func log(_ level: DiagLevel, _ module: String, _ message: String,
                           fields: [String: DiagValue] = [:], traceId: String? = nil) {
        engine?.write(kind: "log", level: level, module: module, message: message, fields: fields, traceId: traceId)
    }

    /// A user-behaviour event.
    public static func event(_ name: String, fields: [String: DiagValue] = [:]) {
        engine?.write(kind: "event", level: .info, module: "event", message: name, fields: fields, traceId: nil)
    }

    /// A non-fatal error: writes an `error` report with the caller's stack.
    public static func record(error: Error) {
        guard let engine else { return }
        let addresses = Array(Thread.callStackReturnAddresses.dropFirst())
        let bridged = error as NSError
        engine.record(type: String(reflecting: Swift.type(of: error)),
                      reason: "\(bridged.domain) \(bridged.code): \(bridged.localizedDescription)",
                      addresses: addresses, isMain: Thread.isMainThread)
    }

    /// Blocks until everything logged so far is written.
    public static func flush() {
        engine?.flush()
    }
}
