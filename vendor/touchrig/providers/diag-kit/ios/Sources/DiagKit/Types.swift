import Foundation

public enum DiagLevel: String, Sendable {
    case debug, info, warning, error
}

/// A field value: string, integer or boolean.
public enum DiagValue: Sendable, Equatable {
    case string(String)
    case int(Int)
    case bool(Bool)
}

extension DiagValue: ExpressibleByStringLiteral, ExpressibleByStringInterpolation,
    ExpressibleByIntegerLiteral, ExpressibleByBooleanLiteral {
    public init(stringLiteral value: String) { self = .string(value) }
    public init(integerLiteral value: Int) { self = .int(value) }
    public init(booleanLiteral value: Bool) { self = .bool(value) }
}

public struct DiagConfiguration: Sendable, Equatable {
    /// Set to false when the app already ships another crash SDK: logs, events and non-fatal errors only.
    public var captureCrashes: Bool
    /// When set, every line (already redacted) is also sent to `os.Logger` with this subsystem.
    public var osLogSubsystem: String?
    /// Root directory. Defaults to `Application Support/TouchRigDiag`, which is where the host looks.
    public var directory: URL?

    public init(captureCrashes: Bool = true, osLogSubsystem: String? = nil, directory: URL? = nil) {
        self.captureCrashes = captureCrashes
        self.osLogSubsystem = osLogSubsystem
        self.directory = directory
    }
}

public enum DiagCrashCapture: Sendable, Equatable {
    case enabled
    case disabled
    /// Logging works, but fatal crashes are not recorded.
    case failed(String)
}

public struct DiagStartResult: Sendable, Equatable {
    public let launchId: String
    public let alreadyStarted: Bool
    public let crashCapture: DiagCrashCapture
}

public enum DiagError: Error, Equatable {
    /// The diagnostics directory cannot be created or written.
    case storageUnavailable(String)
    /// `start` was already called with a different configuration; the first one stays active.
    case configurationConflict
}

enum DiagLimits {
    static let fileBytes = 256 * 1024
    static let totalLogBytes = 2 * 1024 * 1024
    static let maxAge: TimeInterval = 7 * 24 * 3600
    static let reportCount = 20
    static let reportBytes = 512 * 1024
    static let frames = 64
    static let reportLogLines = 200
    static let fields = 16
    static let message = 1024
    static let fieldValue = 256
    static let fieldKey = 64
    static let name = 128
}

func diagNewID() -> String {
    UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
}

func diagIsID(_ value: String) -> Bool {
    value.utf8.count == 32 && value.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
}

func diagNow() -> Int { Int(Date().timeIntervalSince1970 * 1000) }
