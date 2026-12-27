#if DEBUG
import Foundation
#if canImport(UIKit)
import UIKit
#endif

public enum RuntimeValue {
    case boolean(Bool)
    case integer(Int)
    case symbol(String)
}

public enum RuntimeField {
    case boolean
    case integer
    case symbol(Set<String>)
    case redacted

    fileprivate func project(_ value: RuntimeValue) -> Any? {
        switch (self, value) {
        case (.boolean, .boolean(let value)): return value
        case (.integer, .integer(let value)): return value
        case (.symbol(let allowed), .symbol(let value)) where allowed.contains(value): return value
        default: return nil
        }
    }
}

public enum RuntimeLoginStatus: String {
    case signedOut = "signed-out"
    case signedIn = "signed-in"
    case expired
    case unknown
}

public enum RuntimeLogLevel: String {
    case info, warning, error
}

public enum RuntimeNetworkResult {
    case response(status: Int, body: Data)
    case timeout
    case denied
}

public enum RuntimeNetworkCompletion {
    case httpStatus(Int)
    case transportFailure
    case cancelled

    fileprivate var statusClass: String {
        if case .httpStatus(let status) = self, (100...599).contains(status) {
            return "\(status / 100)xx"
        }
        return "none"
    }

    fileprivate var isCancelled: Bool {
        if case .cancelled = self { return true }
        return false
    }
}

public enum RuntimeStorageObservation {
    case saveSucceeded
    case saveFailed
    case readback(matched: Bool)
}

/// App code registers safe observations and test actions, then starts the bridge on the main thread.
@MainActor
public final class RuntimeKit {
    public struct TraceContext: Sendable {
        fileprivate let owner: UUID
        fileprivate let id: String
    }

    @MainActor
    public final class NetworkObservation {
        fileprivate let owner: UUID
        fileprivate let endpoint: String
        fileprivate let trace: TraceContext?
        fileprivate let start = DispatchTime.now().uptimeNanoseconds
        fileprivate var finished = false

        fileprivate init(owner: UUID, endpoint: String, trace: TraceContext?) {
            self.owner = owner
            self.endpoint = endpoint
            self.trace = trace
        }
    }

    private enum Outcome: String {
        case success, http500 = "http-500", timeout
    }

    private struct Endpoint {
        let success: Data
        let failure: Data
        var outcome: Outcome?
        var hits = 0
        var misses = 0
    }

    private struct Action {
        let arguments: [String: Set<String>]
        let perform: ([String: String]) throws -> Void
    }

    private var login: (() -> (RuntimeLoginStatus, String?))?
    private var route: (() -> String?)?
    private var storage: [String: () -> Any?] = [:]
    private var logSchemas: [String: [String: RuntimeField]] = [:]
    private var logs: [[String: Any]] = []
    private var sequence = 0
    private var endpoints: [String: Endpoint] = [:]
    private var actions: [String: Action] = [:]
    private var reset: (() -> Void)?
    private var bridge: RuntimeBridge?
    private var stream: RuntimeStream?
    private var started = false
    private lazy var processInstance = RuntimeWire.randomID()
    private var streamSequence: UInt64 = 0
    private var mainTick: UInt64 = 0
    private var mutationIDs = Set<String>()
    private let traceOwner = UUID()
    private var activeTraceID: String?
    #if canImport(UIKit)
    private var watch: AnimationWatchRecorder?
    // Internal to the instrumented app. Sidecar probes use the same display
    // time base without exposing the system uptime on the control channel.
    var watchClock: (id: String, origin: CFTimeInterval)? {
        guard let watch, watch.isRecording else { return nil }
        return watch.clock
    }
    private var pastWatches: [String: [String: Any]] = [:]
    #endif

    public init() {}

    public func observeLogin(aliases: Set<String>, read: @escaping () -> (RuntimeLoginStatus, String?)) {
        checkRegistration(aliases)
        login = {
            let (status, alias) = read()
            guard status == .signedIn || status == .expired, let alias, aliases.contains(alias) else {
                return (status, nil)
            }
            return (status, alias)
        }
    }

    public func observeRoute(identifiers: Set<String>, read: @escaping () -> String?) {
        checkRegistration(identifiers)
        route = { read().flatMap { identifiers.contains($0) ? $0 : nil } }
    }

    public func observeStorage(_ key: String, as field: RuntimeField, read: @escaping () -> RuntimeValue?) {
        checkRegistration([key])
        checkSymbols(in: field)
        storage[key] = { read().flatMap { field.project($0) } }
    }

    public func registerLog(_ event: String, fields: [String: RuntimeField] = [:]) {
        checkRegistration([event] + Array(fields.keys))
        fields.values.forEach(checkSymbols(in:))
        logSchemas[event] = fields
    }

    public func log(_ event: String, level: RuntimeLogLevel = .info, fields: [String: RuntimeValue] = [:]) {
        guard let schema = logSchemas[event] else { return }
        var projected: [String: Any] = [:]
        for (name, rule) in schema {
            if let value = fields[name] {
                projected[name] = rule.project(value) ?? "[REDACTED]"
            }
        }
        appendLog(event, level: level, fields: projected)
    }

    /// Capture an action's trace before scheduling work. This context belongs to this kit.
    public func captureTrace() -> TraceContext? {
        activeTraceID.map { TraceContext(owner: traceOwner, id: $0) }
    }

    /// Apply a captured trace for the synchronous body of a callback on the main actor.
    public func withTrace<T>(_ trace: TraceContext?, perform: () throws -> T) rethrows -> T {
        try withTraceID(trace.flatMap { $0.owner == traceOwner ? $0.id : nil }, perform: perform)
    }

    /// Begin observing a registered endpoint. Call before starting app-owned work.
    public func beginNetwork(_ endpoint: String) -> NetworkObservation? {
        guard endpoints[endpoint] != nil else { return nil }
        let observation = NetworkObservation(owner: traceOwner, endpoint: endpoint, trace: captureTrace())
        appendLog("network.request.started", level: .info, fields: ["endpoint": endpoint])
        return observation
    }

    /// Finish an observation once, including after an asynchronous request returns to the main actor.
    public func finishNetwork(
        _ observation: NetworkObservation?, completion: RuntimeNetworkCompletion, retries: Int = 0, mockMatched: Bool
    ) {
        guard let observation, observation.owner == traceOwner, !observation.finished else { return }
        observation.finished = true
        let elapsed = (DispatchTime.now().uptimeNanoseconds - observation.start) / 1_000_000
        withTrace(observation.trace) {
            appendLog("network.request.completed", level: .info, fields: [
                "endpoint": observation.endpoint, "statusClass": completion.statusClass,
                "latencyMs": Int(min(elapsed, 3_600_000)), "retries": min(max(retries, 0), 100),
                "cancelled": completion.isCancelled, "mockMatched": mockMatched
            ])
        }
    }

    /// Report an app-confirmed write outcome or a comparison after reading registered storage.
    public func recordStorage(_ key: String, _ observation: RuntimeStorageObservation) {
        guard storage[key] != nil else { return }
        switch observation {
        case .saveSucceeded:
            appendLog("storage.save.succeeded", level: .info, fields: ["storageKey": key])
        case .saveFailed:
            appendLog("storage.save.failed", level: .warning, fields: ["storageKey": key])
        case .readback(let matched):
            appendLog("storage.readback", level: .info, fields: ["storageKey": key, "matched": matched])
        }
    }

    private func appendLog(_ event: String, level: RuntimeLogLevel, fields: [String: Any]) {
        sequence += 1
        var row: [String: Any] = ["sequence": sequence, "level": level.rawValue, "event": event, "fields": fields]
        if let activeTraceID { row["traceId"] = activeTraceID }
        logs.append(row)
        if logs.count > 100 { logs.removeFirst() }
        publish()
    }

    private func withTraceID<T>(_ id: String?, perform: () throws -> T) rethrows -> T {
        let previous = activeTraceID
        activeTraceID = id
        defer { activeTraceID = previous }
        return try perform()
    }

    public func registerEndpoint(_ name: String, successBody: Data, failureBody: Data = Data()) {
        checkRegistration([name])
        endpoints[name] = Endpoint(success: successBody, failure: failureBody)
    }

    /// Requests go through this test transport. Denied requests never contact a backend.
    public func response(for endpoint: String) -> RuntimeNetworkResult {
        guard var registered = endpoints[endpoint] else { return .denied }
        defer {
            endpoints[endpoint] = registered
            publish()
        }
        guard let outcome = registered.outcome else {
            registered.misses += 1
            return .denied
        }
        registered.hits += 1
        switch outcome {
        case .success: return .response(status: 200, body: registered.success)
        case .http500: return .response(status: 500, body: registered.failure)
        case .timeout: return .timeout
        }
    }

    public func registerAction(
        _ name: String, arguments: [String: Set<String>] = [:], perform: @escaping ([String: String]) throws -> Void
    ) {
        checkRegistration([name] + Array(arguments.keys))
        arguments.values.forEach { checkRegistration($0) }
        actions[name] = Action(arguments: arguments, perform: perform)
    }

    public func registerReset(_ perform: @escaping () -> Void) {
        checkRegistration([])
        reset = perform
    }

    /// Keep this instance alive for the app's lifetime after starting it.
    @discardableResult
    public func startIfEnabled() throws -> Bool {
        let env = ProcessInfo.processInfo.environment
        guard env["APPLOOP_RUNTIME"] == "1" else { return false }
        if bridge != nil || stream != nil { return true }
        if let configuration = try RuntimeStream.Configuration(
            port: env["APPLOOP_STREAM_PORT"], key: env["APPLOOP_STREAM_KEY"]
        ) {
            guard let appID = Bundle.main.bundleIdentifier else {
                throw RuntimeStream.ConfigurationError.invalid
            }
            startStream(configuration, appID: appID)
        } else {
            let directory = URL.documentsDirectory.appendingPathComponent("AppLoopRuntime", isDirectory: true)
            let bridge = try RuntimeBridge(directory: directory, runtime: self)
            self.bridge = bridge
            started = true
            bridge.start()
        }
        return true
    }

    /// Send a full state after changing observed app state on the main actor.
    /// Logs, test network counters and successful runtime mutations publish automatically.
    public func publish() {
        publish(snapshot: nil)
    }

    /// Stop the active debug transport and cancel pending connection attempts.
    public func stop() {
        #if canImport(UIKit)
        watch?.finish("stopped")
        #endif
        bridge?.stop()
        bridge = nil
        stream?.stop()
        stream = nil
    }

    func startStream(_ configuration: RuntimeStream.Configuration, appID: String) {
        precondition(bridge == nil && stream == nil)
        let stream = RuntimeStream(configuration: configuration, appID: appID,
                                   processInstance: processInstance, tick: mainTick, runtime: self)
        self.stream = stream
        started = true
        stream.start()
    }

    private func publish(snapshot: [String: Any]?) {
        guard let stream, let generation = stream.publishingGeneration() else { return }
        if let frame = stateFrame(snapshot: snapshot) {
            stream.publish(frame, generation: generation)
        }
    }

    func stateFrame(snapshot: [String: Any]? = nil) -> Data? {
        streamSequence += 1
        return RuntimeWire.frame(["type": "state", "seq": streamSequence, "snapshot": snapshot ?? self.snapshot()])
    }

    func ping() -> UInt64 {
        mainTick += 1
        return mainTick
    }

    func handleAuthenticatedStreamRequest(_ bytes: Data) -> Data? {
        guard let object = RuntimeWire.object(bytes), let id = RuntimeWire.lowerHex(object["id"], length: 32) else {
            return nil
        }
        if Set(object.keys) == ["type", "id"], object["type"] as? String == "viewTree" {
            // An on-demand debug read. It neither publishes state nor counts as a mutation.
            guard let views = viewTree() else { return RuntimeWire.errorReply(id, code: "ACTION_FAILED") }
            return RuntimeWire.frame(["type": "views", "id": id, "views": views], limit: RuntimeWire.viewLimit)
                ?? RuntimeWire.errorReply(id, code: "ACTION_FAILED")
        }
        if Set(object.keys) == ["type", "id", "op", "params"], object["type"] as? String == "watch" {
            // Debug recording. It neither publishes state nor counts as a mutation.
            guard let request = WatchRequest(op: object["op"], params: object["params"]) else {
                return RuntimeWire.errorReply(id, code: "INVALID_ARGUMENTS")
            }
            return watchReply(id, request)
        }
        let result: [String: Any]
        if Set(object.keys) == ["type", "id", "action", "params"], object["type"] as? String == "request",
           let action = object["action"] as? String, let params = object["params"] as? [String: Any] {
            if ["perform", "mock", "reset"].contains(action) {
                if mutationIDs.contains(id) {
                    return RuntimeWire.errorReply(id, code: "DUPLICATE_REQUEST")
                }
                // Keep every mutation ID for the SDK lifetime, even across socket reconnects.
                guard mutationIDs.count < 65_536 else {
                    return RuntimeWire.errorReply(id, code: "MUTATION_LIMIT")
                }
                mutationIDs.insert(id)
            }
            result = handle(action: action, params: params, actionTraceID: id)
        } else {
            return RuntimeWire.errorReply(id, code: "INVALID_REQUEST")
        }
        var reply: [String: Any] = ["type": "reply", "id": id, "ok": result["ok"] as? Bool == true]
        if let snapshot = result["snapshot"] {
            reply["snapshot"] = snapshot
        } else {
            reply["error"] = ["code": (result["error"] as? [String: String])?["code"] ?? "ACTION_FAILED"]
        }
        return RuntimeWire.frame(reply) ?? RuntimeWire.errorReply(id, code: "SNAPSHOT_TOO_LARGE")
    }

    private func watchReply(_ id: String, _ request: WatchRequest) -> Data? {
        #if canImport(UIKit)
        let summary: [String: Any]
        switch request.operation {
        case .start:
            guard watch?.isRecording != true else { return RuntimeWire.errorReply(id, code: "WATCH_ACTIVE") }
            guard let recorder = AnimationWatchRecorder(request: request) else {
                return RuntimeWire.errorReply(id, code: "WATCH_UNAVAILABLE")
            }
            if let watch {
                watch.finish("stopped")
                pastWatches[watch.recordingId] = watch.summary()
            }
            watch = recorder
            recorder.begin()
            summary = recorder.summary()
        case .stop, .status:
            if let watch, watch.recordingId == request.recordingId {
                if request.operation == .stop { watch.finish("stopped") }
                summary = watch.summary()
            } else if let past = pastWatches[request.recordingId] {
                summary = past
            } else {
                return RuntimeWire.errorReply(id, code: "WATCH_NOT_FOUND")
            }
        }
        return RuntimeWire.frame(["type": "watch", "id": id, "result": summary])
        #else
        return RuntimeWire.errorReply(id, code: "WATCH_UNAVAILABLE")
        #endif
    }

    private func viewTree() -> [String: Any]? {
        #if canImport(UIKit)
        return RuntimeViewTree.captureApp()
        #else
        return nil
        #endif
    }

    fileprivate struct Failure: Error {
        let code: String
        let message: String
        static let invalidArguments = Failure(code: "INVALID_ARGUMENTS", message: "Arguments do not match the registered operation.")
    }

    func handle(action: String, params: [String: Any]) -> [String: Any] {
        handle(action: action, params: params, actionTraceID: nil)
    }

    private func handle(action: String, params: [String: Any], actionTraceID: String?) -> [String: Any] {
        do {
            switch action {
            case "inspect":
                guard params.isEmpty else { throw Failure.invalidArguments }
            case "perform":
                try perform(params, traceID: actionTraceID)
            case "mock":
                try configureMock(params)
            case "reset":
                guard params.isEmpty else { throw Failure.invalidArguments }
                withTraceID(actionTraceID) { reset?() }
                for key in Array(endpoints.keys) {
                    endpoints[key]?.outcome = nil
                    endpoints[key]?.hits = 0
                    endpoints[key]?.misses = 0
                }
                // Stream readers deduplicate log sequences for the lifetime of this process.
                logs.removeAll()
            default:
                throw Failure(code: "UNKNOWN_ACTION", message: "The runtime operation is not registered.")
            }
            let state = snapshot()
            if action != "inspect" { publish(snapshot: state) }
            return ["ok": true, "snapshot": state]
        } catch let failure as Failure {
            return ["ok": false, "error": ["code": failure.code, "message": failure.message]]
        } catch {
            return ["ok": false, "error": ["code": "ACTION_FAILED", "message": "The app could not complete the test action."]]
        }
    }

    private func perform(_ params: [String: Any], traceID: String?) throws {
        guard Set(params.keys).isSubset(of: ["name", "args"]), let name = params["name"] as? String else {
            throw Failure.invalidArguments
        }
        guard let action = actions[name] else {
            throw Failure(code: "UNKNOWN_ACTION", message: "The test action is not registered.")
        }
        let arguments: [String: String]
        if let raw = params["args"] {
            guard let decoded = raw as? [String: String] else { throw Failure.invalidArguments }
            arguments = decoded
        } else {
            arguments = [:]
        }
        guard Set(arguments.keys) == Set(action.arguments.keys),
              arguments.allSatisfy({ action.arguments[$0.key]?.contains($0.value) == true }) else {
            throw Failure.invalidArguments
        }
        try withTraceID(traceID) { try action.perform(arguments) }
    }

    private func configureMock(_ params: [String: Any]) throws {
        guard Set(params.keys) == ["endpoint", "outcome"], let name = params["endpoint"] as? String,
              let requested = params["outcome"] as? String else { throw Failure.invalidArguments }
        guard endpoints[name] != nil else {
            throw Failure(code: "UNKNOWN_ENDPOINT", message: "The endpoint is not registered.")
        }
        let outcome = Outcome(rawValue: requested)
        guard outcome != nil || requested == "clear" else { throw Failure.invalidArguments }
        endpoints[name]?.outcome = outcome
    }

    private func snapshot() -> [String: Any] {
        let (status, alias) = login?() ?? (.unknown, nil)
        return [
            "login": ["status": status.rawValue, "alias": alias as Any? ?? NSNull()],
            "route": route?() as Any? ?? NSNull(),
            "storage": storage.compactMapValues { $0() },
            "network": endpoints.mapValues {
                ["outcome": $0.outcome?.rawValue as Any? ?? NSNull(), "hits": $0.hits, "misses": $0.misses]
            },
            "logs": logs,
            "actions": actions.keys.sorted(),
            "actionSpecs": actions.mapValues { $0.arguments.mapValues { $0.sorted() } }
        ]
    }

    private func checkRegistration(_ names: some Sequence<String>) {
        precondition(!started, "Register before starting RuntimeKit.")
        precondition(names.allSatisfy { name in
            !name.isEmpty && name.utf8.count <= 64 && name.utf8.allSatisfy {
                (48...57).contains($0) || (65...90).contains($0) || (97...122).contains($0) || [45, 46, 95].contains($0)
            }
        }, "Register fixed identifiers of at most 64 ASCII letters, digits, dots, underscores or hyphens.")
    }

    private func checkSymbols(in field: RuntimeField) {
        if case .symbol(let values) = field { checkRegistration(values) }
    }
}

/// One view as the collector sees it. Bounds are unclipped [left, top, right, bottom] screen points.
struct RuntimeViewSource {
    var className: String
    var bounds: [Double]
    var details: [String: Any] = [:]
    var hidden = false
    var clips = false
    /// Editable or secure: report class and bounds only and never look inside.
    var sensitive = false
    var children: @MainActor () -> [RuntimeViewSource] = { [] }
}

/// Bounded preorder description of the screen. Over any limit it stops and reports `truncated`.
@MainActor
struct RuntimeViewTree {
    static let maxNodes = 1500
    static let maxDepth = 100
    static let maxCost = 480_000
    static let maxText = 120
    private let width: Double
    private let height: Double
    private let deadline: DispatchTime
    private var nodes: [[String: Any]] = []
    private var cost = 0
    private var truncated = false
    private var full = false

    static func collect(
        _ roots: [RuntimeViewSource], width: Double, height: Double, budget: DispatchTimeInterval = .milliseconds(500)
    ) -> [String: Any]? {
        var tree = RuntimeViewTree(width: width, height: height, deadline: .now() + budget)
        for root in roots { tree.visit(root, parent: nil, depth: 0) }
        guard !tree.nodes.isEmpty else { return nil }
        return ["unit": "pt", "width": width, "height": height, "truncated": tree.truncated, "nodes": tree.nodes]
    }

    private mutating func visit(_ view: RuntimeViewSource, parent: Int?, depth: Int) {
        guard !full, !view.hidden else { return }
        if depth > Self.maxDepth {
            truncated = true
            return
        }
        if nodes.count >= Self.maxNodes || DispatchTime.now() >= deadline {
            truncated = true
            full = true
            return
        }
        var index = parent
        var level = depth
        let box = view.bounds.count == 4 && view.bounds.allSatisfy(\.isFinite) ? view.bounds : [0, 0, 0, 0]
        let clipped = [max(box[0], 0), max(box[1], 0), min(box[2], width), min(box[3], height)]
            .map { ($0 * 100).rounded() / 100 }
        if clipped[0] < clipped[2] && clipped[1] < clipped[3] {
            var node: [String: Any] = view.sensitive ? [:] : view.details.mapValues(Self.clean)
            node["class"] = Self.text(view.className, limit: 200)
            node["bounds"] = clipped
            node["index"] = nodes.count
            node["parent"] = parent as Any? ?? NSNull()
            cost += 120 + node.values.reduce(0) { $0 + Self.weight($1) }
            if cost > Self.maxCost {
                truncated = true
                full = true
                return
            }
            index = nodes.count
            level = depth + 1
            nodes.append(node)
        } else if view.clips {
            return
        }
        guard !view.sensitive else { return }
        for child in view.children() { visit(child, parent: index, depth: level) }
    }

    private static func clean(_ value: Any) -> Any {
        if let string = value as? String { return text(string, limit: maxText * 2) }
        return value
    }

    /// At most `limit` code points with control characters replaced.
    static func text(_ value: String, limit: Int) -> String {
        var result = String.UnicodeScalarView()
        for scalar in value.unicodeScalars.prefix(limit) {
            result.append(scalar.properties.generalCategory == .control ? " " : scalar)
        }
        return String(result)
    }

    /// Upper bound of the ASCII-escaped JSON size the host measures.
    private static func weight(_ value: Any) -> Int {
        if let string = value as? String {
            return string.utf16.reduce(16) { $0 + ($1 >= 32 && $1 < 127 && $1 != 34 && $1 != 92 ? 1 : 6) }
        }
        if let object = value as? [String: Any] { return object.values.reduce(0) { $0 + 16 + weight($1) } }
        if let list = value as? [Any] { return list.reduce(0) { $0 + weight($1) } }
        return 16
    }
}

#if canImport(UIKit)
extension RuntimeViewTree {
    /// The app's own foreground windows, using public UIKit only.
    static func captureApp() -> [String: Any]? {
        let windows = appWindows()
        guard let screen = windows.first?.screen else { return nil }
        return collect(windows.map { source($0, in: $0) },
                       width: screen.bounds.width, height: screen.bounds.height)
    }

    /// Foreground windows in drawing order, without the keyboard's.
    static func appWindows() -> [UIWindow] {
        UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .filter { $0.activationState == .foregroundActive || $0.activationState == .foregroundInactive }
            .flatMap(\.windows)
            .filter { window in
                let name = String(describing: type(of: window))
                return !window.isHidden && !name.contains("Keyboard") && !name.contains("TextEffects")
            }
            .sorted { $0.windowLevel < $1.windowLevel }
    }

    /// Editable or secure views are never looked into.
    static func isSensitive(_ view: UIView) -> Bool {
        let secure = (view as? UITextInputTraits)?.isSecureTextEntry ?? false
        return view is UITextField || view is UITextView || view is UIKeyInput || secure
    }

    private static func source(_ view: UIView, in window: UIWindow) -> RuntimeViewSource {
        let frame = window.convert(view.convert(view.bounds, to: window), to: window.screen.coordinateSpace)
        let sensitive = isSensitive(view)
        var result = RuntimeViewSource(
            className: className(type(of: view)),
            bounds: [frame.minX, frame.minY, frame.maxX, frame.maxY],
            hidden: view.isHidden || view.alpha < 0.01,
            clips: view.clipsToBounds,
            sensitive: sensitive
        )
        if !sensitive && !result.hidden { result.details = details(view) }
        result.children = { view.subviews.map { source($0, in: window) } }
        return result
    }

    private static func details(_ view: UIView) -> [String: Any] {
        var result: [String: Any] = [:]
        if let identifier = view.accessibilityIdentifier, !identifier.isEmpty {
            result["identifier"] = text(identifier, limit: 240)
        }
        let label = (view as? UILabel)?.text ?? (view as? UIButton)?.currentTitle
            ?? (view.isAccessibilityElement ? view.accessibilityLabel : nil)
        if let label, !label.isEmpty { result["label"] = text(label, limit: maxText) }
        var responder: UIResponder? = view
        while let current = responder {
            if let controller = current as? UIViewController {
                result["owner"] = text(className(type(of: controller)), limit: 200)
                break
            }
            responder = current.next
        }
        if view.alpha < 1 { result["alpha"] = Double(view.alpha) }
        if view.layer.cornerRadius > 0 { result["cornerRadius"] = Double(view.layer.cornerRadius) }
        if let color = hex(view.backgroundColor, view) { result["backgroundColor"] = color }
        let style: (UIColor?, UIFont?)
        if let label = view as? UILabel {
            style = (label.textColor, label.font)
        } else if let button = view as? UIButton, button.currentTitle != nil {
            style = (button.titleLabel?.textColor, button.titleLabel?.font)
        } else {
            style = (nil, nil)
        }
        if let color = hex(style.0, view) { result["textColor"] = color }
        if let font = style.1 {
            result["font"] = ["name": text(font.fontName, limit: maxText), "size": Double(font.pointSize)]
        }
        return result
    }

    /// Module-qualified, without the compiler's markers for private and imported types.
    static func className(_ type: AnyClass) -> String {
        String(reflecting: type)
            .replacingOccurrences(of: #"\(unknown context at \$[0-9a-fA-F]+\)\."#, with: "", options: .regularExpression)
            .replacingOccurrences(of: "__C.", with: "")
    }

    private static func hex(_ color: UIColor?, _ view: UIView) -> String? {
        var red: CGFloat = 0, green: CGFloat = 0, blue: CGFloat = 0, alpha: CGFloat = 0
        guard let color, color.resolvedColor(with: view.traitCollection)
            .getRed(&red, green: &green, blue: &blue, alpha: &alpha) else { return nil }
        let bytes = [red, green, blue, alpha].map { UInt8((min(max($0, 0), 1) * 255).rounded()) }
        return "#" + RuntimeWire.hex(bytes).uppercased()
    }
}
#endif
#endif
