#if DEBUG
import Foundation
#if canImport(UIKit)
import UIKit
#endif

/// Validated params of a "watch" frame.
struct WatchRequest {
    enum Operation: String { case start, stop, status }

    let operation: Operation
    let recordingId: String
    var targets: [String] = []
    var durationMs = 0

    init?(op: Any?, params: Any?) {
        guard let op = op as? String, let operation = Operation(rawValue: op),
              let params = params as? [String: Any],
              let recordingId = RuntimeWire.lowerHex(params["recordingId"], length: 32) else { return nil }
        self.operation = operation
        self.recordingId = recordingId
        guard operation == .start else {
            if params.count != 1 { return nil }
            return
        }
        guard Set(params.keys) == ["recordingId", "targets", "durationMs"],
              let targets = params["targets"] as? [String], targets.count <= 8,
              targets.allSatisfy({ target in
                  (1...256).contains(target.unicodeScalars.count)
                      && !target.unicodeScalars.contains(where: LayerRecordingEncoder.breaksText)
              }),
              let number = params["durationMs"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
              let durationMs = params["durationMs"] as? Int, (100...15_000).contains(durationMs) else { return nil }
        self.targets = targets
        self.durationMs = durationMs
    }
}

struct LayerValues: Sendable {
    static let identity: [Double] = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

    var position = [0.0, 0]
    var z = 0.0
    var bounds = [0.0, 0, 0, 0]
    var anchor = [0.5, 0.5]
    var anchorZ = 0.0
    var transform = LayerValues.identity
    var sublayerTransform = LayerValues.identity
    var opacity = 1.0
    var hidden = false
    var radius = 0.0
}

struct LayerAnimation: Sendable {
    var key: String
    var type: String
    var keyPath: String
    var duration: Double
    var delay: Double
}

struct LayerSample: Sendable {
    var id: Int
    var parent: Int?
    var className: String
    var identifier: String?
    var target: Int?
    var context = false
    var model = LayerValues()
    var presentation: LayerValues?
    var animations: [LayerAnimation] = []
}

struct LayerFrame: Sendable {
    /// Milliseconds since the first sample.
    var t: Double
    var late = 0
    /// Preorder: parents come before children.
    var nodes: [LayerSample]
    var truncated = false
    var walkMs = 0.0
}

/// Quantizes and diffs samples into the recording's JSONL lines. Not thread safe.
final class LayerRecordingEncoder {
    static let maxBytes = 8 * 1024 * 1024
    static let maxNodes = 1500
    static let maxSamples = 2000
    static let maxAnimations = 16
    private static let footerReserve = 1024

    private struct Field {
        let name: String
        let scale: Double
        let scalar: Bool
        let omissible: Bool
    }

    private static let fields = [
        Field(name: "pos", scale: 100, scalar: false, omissible: false),
        Field(name: "z", scale: 100, scalar: true, omissible: true),
        Field(name: "bounds", scale: 100, scalar: false, omissible: false),
        Field(name: "anchor", scale: 10_000, scalar: false, omissible: true),
        Field(name: "anchorZ", scale: 100, scalar: true, omissible: true),
        Field(name: "transform", scale: 100_000, scalar: false, omissible: true),
        Field(name: "sub", scale: 100_000, scalar: false, omissible: true),
        Field(name: "opacity", scale: 1000, scalar: true, omissible: true),
        Field(name: "hidden", scale: 1, scalar: true, omissible: true),
        Field(name: "radius", scale: 100, scalar: true, omissible: true),
    ]
    private static let defaults = quantize(LayerValues())

    private struct State {
        let parent: Int?
        let model: [[Int64]]
        let presentation: [[Int64]]?
        let animations: String
    }

    let header: Data
    private let byteLimit: Int
    private let sampleLimit: Int
    private var previous: [Int: State] = [:]
    private var bytes: Int
    private var skipped: Double?
    private var lastTime = 0.0
    private var maxWalk = 0.0
    private var totalWalk = 0.0
    private(set) var samples = 0
    private(set) var changedFrames = 0
    private(set) var isFull = false

    init(recordingId: String, screen: (width: Double, height: Double), scale: Double, durationMs: Int,
         targets: [String], byteLimit: Int = maxBytes, sampleLimit: Int = maxSamples) {
        self.byteLimit = byteLimit
        self.sampleLimit = sampleLimit
        let size = [screen.width, screen.height].map { Self.number($0, 100) }.joined(separator: ",")
        let names = targets.map(Self.quote).joined(separator: ",")
        header = Data(("{\"type\":\"header\",\"version\":1,\"recordingId\":\(Self.quote(recordingId)),\"unit\":\"pt\","
            + "\"screen\":[\(size)],\"scale\":\(Self.number(scale, 100)),\"durationMs\":\(durationMs),"
            + "\"targets\":[\(names)]}\n").utf8)
        bytes = header.count
    }

    /// The line to append, or nil when the sample changed nothing or no longer fits.
    func encode(_ frame: LayerFrame) -> Data? {
        guard !isFull else { return nil }
        var next: [Int: State] = [:]
        var added: [String] = []
        var changed: [String] = []
        for node in frame.nodes.prefix(Self.maxNodes) {
            let state = State(parent: node.parent, model: Self.quantize(node.model),
                              presentation: node.presentation.map(Self.quantize),
                              animations: Self.list(node.animations))
            next[node.id] = state
            if let old = previous[node.id] {
                if let line = Self.change(node.id, from: old, to: state) { changed.append(line) }
            } else {
                added.append(Self.add(node, state))
            }
        }
        let removed = previous.filter { id, state in
            next[id] == nil && state.parent.map { previous[$0] == nil || next[$0] != nil } != false
        }.keys.sorted()

        guard samples == 0 || !added.isEmpty || !changed.isEmpty || !removed.isEmpty || frame.late > 0 else {
            account(frame)
            skipped = frame.t
            previous = next
            return nil
        }
        var line = "{\"type\":\"frame\",\"i\":\(samples),\"t\":\(Self.number(frame.t, 100))"
        if let skipped { line += ",\"hold\":\(Self.number(skipped, 100))" }
        if frame.late > 0 { line += ",\"late\":\(frame.late)" }
        if !added.isEmpty { line += ",\"add\":[\(added.joined(separator: ","))]" }
        if !removed.isEmpty { line += ",\"remove\":[\(removed.map(String.init).joined(separator: ","))]" }
        if !changed.isEmpty { line += ",\"set\":[\(changed.joined(separator: ","))]" }
        if frame.truncated || frame.nodes.count > Self.maxNodes { line += ",\"truncated\":true" }
        line += "}\n"
        let data = Data(line.utf8)
        guard bytes + data.count <= byteLimit - Self.footerReserve else {
            isFull = true
            return nil
        }
        account(frame)
        bytes += data.count
        skipped = nil
        previous = next
        changedFrames += 1
        return data
    }

    func footer(reason: String) -> Data {
        previous = [:]
        let mean = samples > 0 ? totalWalk / Double(samples) : 0
        return Data(("{\"type\":\"end\",\"reason\":\(Self.quote(reason)),\"samples\":\(samples),"
            + "\"t\":\(Self.number(lastTime, 100)),\"changedFrames\":\(changedFrames),"
            + "\"maxSampleMs\":\(Self.number(maxWalk, 1000)),\"meanSampleMs\":\(Self.number(mean, 1000))}\n").utf8)
    }

    private func account(_ frame: LayerFrame) {
        samples += 1
        lastTime = frame.t
        maxWalk = max(maxWalk, frame.walkMs)
        totalWalk += frame.walkMs
        if samples >= sampleLimit { isFull = true }
    }

    private static func add(_ node: LayerSample, _ state: State) -> String {
        var line = "{\"n\":\(node.id),\"p\":\(node.parent.map(String.init) ?? "null")"
        line += ",\"c\":\(quote(clip(node.className, 200)))"
        if let identifier = node.identifier, !identifier.isEmpty { line += ",\"id\":\(quote(clip(identifier, 240)))" }
        if let target = node.target { line += ",\"target\":\(target)" }
        if node.context { line += ",\"ctx\":true" }
        line += ",\"m\":" + values(state.model) { !fields[$0].omissible || state.model[$0] != defaults[$0] }
        line += ",\"q\":" + (state.presentation.map { q in values(q) { q[$0] != state.model[$0] } } ?? "null")
        if state.animations != "[]" { line += ",\"a\":\(state.animations)" }
        return line + "}"
    }

    private static func change(_ id: Int, from old: State, to new: State) -> String? {
        var parts: [String] = []
        if old.model != new.model {
            parts.append("\"m\":" + values(new.model) { old.model[$0] != new.model[$0] })
        }
        if let q = new.presentation {
            if old.presentation != q {
                let last = old.presentation
                parts.append("\"q\":" + values(q) { last == nil || last?[$0] != q[$0] })
            }
        } else if old.presentation != nil {
            parts.append("\"q\":null")
        }
        if old.animations != new.animations { parts.append("\"a\":\(new.animations)") }
        return parts.isEmpty ? nil : "{\"n\":\(id),\(parts.joined(separator: ","))}"
    }

    private static func quantize(_ v: LayerValues) -> [[Int64]] {
        let raw = [v.position, [v.z], v.bounds, v.anchor, [v.anchorZ], v.transform, v.sublayerTransform,
                   [v.opacity], [v.hidden ? 1 : 0], [v.radius]]
        return zip(raw, fields).map { values, field in values.map { units($0, field.scale) } }
    }

    private static func values(_ quantized: [[Int64]], include: (Int) -> Bool) -> String {
        let parts = fields.indices.filter(include).map { index -> String in
            let field = fields[index]
            let numbers = quantized[index].map { format($0, field.scale) }
            let value: String
            if field.name == "hidden" {
                value = quantized[index] == [0] ? "false" : "true"
            } else {
                value = field.scalar ? numbers[0] : "[\(numbers.joined(separator: ","))]"
            }
            return "\"\(field.name)\":\(value)"
        }
        return "{\(parts.joined(separator: ","))}"
    }

    private static func list(_ animations: [LayerAnimation]) -> String {
        let items = animations.prefix(maxAnimations).map {
            "{\"key\":\(quote(clip($0.key, 120))),\"type\":\(quote(clip($0.type, 120))),"
                + "\"keyPath\":\(quote(clip($0.keyPath, 120))),\"duration\":\(number($0.duration, 1000)),"
                + "\"delay\":\(number($0.delay, 1000))}"
        }
        return "[\(items.joined(separator: ","))]"
    }

    /// Non-finite values become 0 and integers drop negative zero. The host rejects magnitudes over 1e12.
    private static func units(_ value: Double, _ scale: Double) -> Int64 {
        value.isFinite ? Int64((min(max(value, -1e12), 1e12) * scale).rounded()) : 0
    }

    private static func format(_ units: Int64, _ scale: Double) -> String {
        let value = Double(units) / scale
        return value == value.rounded() ? String(Int64(value)) : String(value)
    }

    private static func number(_ value: Double, _ scale: Double) -> String {
        format(units(value, scale), scale)
    }

    /// At most `limit` code points. The host rejects a recording with control or separator characters.
    private static func clip(_ value: String, _ limit: Int) -> String {
        var result = String.UnicodeScalarView()
        for scalar in value.unicodeScalars.prefix(limit) {
            result.append(breaksText(scalar) ? " " : scalar)
        }
        return String(result)
    }

    static func breaksText(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.properties.generalCategory {
        case .control, .lineSeparator, .paragraphSeparator: return true
        default: return false
        }
    }

    private static func quote(_ value: String) -> String {
        var result = "\""
        for scalar in value.unicodeScalars {
            if scalar == "\"" || scalar == "\\" {
                result += "\\"
                result.unicodeScalars.append(scalar)
            } else {
                result.unicodeScalars.append(scalar)
            }
        }
        return result + "\""
    }
}

/// Encodes and appends on a private queue so the main thread only copies values.
final class WatchWriter: @unchecked Sendable {
    static let maxBacklog = 120
    private let queue = DispatchQueue(label: "dev.apploop.animation-watch", qos: .userInitiated)
    private let lock = NSLock()
    private var pending = 0
    private var finished = false
    // Owned by the queue.
    private let encoder: LayerRecordingEncoder
    private let file: FileHandle

    init(encoder: LayerRecordingEncoder, file: FileHandle) throws {
        self.encoder = encoder
        self.file = file
        try file.write(contentsOf: encoder.header)
    }

    var isFinished: Bool { lock.withLock { finished } }

    /// False when the encoder has fallen too far behind.
    func append(_ frame: LayerFrame) -> Bool {
        let accepted = lock.withLock {
            guard pending < Self.maxBacklog else { return false }
            pending += 1
            return true
        }
        guard accepted else { return false }
        queue.async { [self] in
            lock.withLock { pending -= 1 }
            guard !isFinished else { return }
            var failed = false
            if let line = encoder.encode(frame) {
                do { try file.write(contentsOf: line) } catch { failed = true }
            }
            if failed || encoder.isFull { close("limit") }
        }
        return true
    }

    /// Returns after everything queued and the footer are written. Only the first reason counts.
    func finish(_ reason: String) {
        queue.sync { close(reason) }
    }

    func counts() -> (samples: Int, changedFrames: Int) {
        queue.sync { (encoder.samples, encoder.changedFrames) }
    }

    private func close(_ reason: String) {
        guard !isFinished else { return }
        try? file.write(contentsOf: encoder.footer(reason: reason))
        try? file.close()
        lock.withLock { finished = true }
    }
}

#if canImport(UIKit)
/// CADisplayLink retains its target, so it gets this instead of the recorder.
@MainActor
private final class WatchLinkProxy: NSObject {
    weak var recorder: AnimationWatchRecorder?

    @objc func tick(_ link: CADisplayLink) {
        if let recorder { recorder.tick(link) } else { link.invalidate() }
    }
}

/// Walks the selected layers once per display frame and copies plain values.
@MainActor
final class AnimationWatchRecorder: NSObject {
    private final class Entry {
        let id: Int
        let parent: Int?
        let target: Int?
        let context: Bool
        var seen = 0
        var delays: [String: (begin: Double, delay: Double)] = [:]

        init(id: Int, parent: Int?, target: Int?, context: Bool) {
            self.id = id
            self.parent = parent
            self.target = target
            self.context = context
        }
    }

    private final class Match {
        weak var view: UIView?
    }

    let recordingId: String
    private let targets: [String]
    private let durationMs: Int
    private let writer: WatchWriter
    private let matches: [Match]
    private let entries = NSMapTable<CALayer, Entry>(
        keyOptions: [.weakMemory, .objectPointerPersonality], valueOptions: .strongMemory)
    private var classNames: [ObjectIdentifier: String] = [:]
    private var link: CADisplayLink?
    private var lastTick: (timestamp: CFTimeInterval, interval: CFTimeInterval)?
    private var start: CFTimeInterval = 0
    private var nextID = 0
    private var sample = 0

    // State of the walk in progress.
    private var nodes: [LayerSample] = []
    private var roots: [ObjectIdentifier: Int] = [:]
    private var ancestors: Set<ObjectIdentifier> = []
    private var truncated = false
    private var now: CFTimeInterval = 0

    /// Nil without a foreground window or when the file cannot be created.
    init?(request: WatchRequest) {
        guard let screen = RuntimeViewTree.appWindows().first?.screen else { return nil }
        let directory = URL.documentsDirectory.appendingPathComponent("AppLoopWatch", isDirectory: true)
        let url = directory.appendingPathComponent(request.recordingId + ".jsonl")
        let encoder = LayerRecordingEncoder(
            recordingId: request.recordingId, screen: (screen.bounds.width, screen.bounds.height),
            scale: screen.scale, durationMs: request.durationMs, targets: request.targets)
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try Data().write(to: url, options: .withoutOverwriting)
            writer = try WatchWriter(encoder: encoder, file: FileHandle(forWritingTo: url))
        } catch {
            return nil
        }
        recordingId = request.recordingId
        targets = request.targets
        durationMs = request.durationMs
        matches = request.targets.map { _ in Match() }
        super.init()
    }

    func begin() {
        start = CACurrentMediaTime()
        // Taken now so the state before the agent's next action is in the file.
        capture(late: 0)
        guard !writer.isFinished else { return }
        let proxy = WatchLinkProxy()
        proxy.recorder = self
        let link = CADisplayLink(target: proxy, selector: #selector(WatchLinkProxy.tick(_:)))
        link.add(to: .main, forMode: .common)
        self.link = link
        NotificationCenter.default.addObserver(
            self, selector: #selector(enteredBackground), name: UIApplication.didEnterBackgroundNotification, object: nil)
        // Ends the recording even if the display link stops firing.
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(durationMs + 500)) { [weak self] in
            self?.finish("duration")
        }
    }

    func summary() -> [String: Any] {
        let finished = writer.isFinished
        let counts = writer.counts()
        return ["recordingId": recordingId, "state": finished ? "finished" : "recording",
                "samples": counts.samples, "changedFrames": counts.changedFrames]
    }

    var isRecording: Bool { !writer.isFinished }

    func finish(_ reason: String) {
        link?.invalidate()
        link = nil
        NotificationCenter.default.removeObserver(self)
        writer.finish(reason)
    }

    @objc private func enteredBackground() {
        finish("background")
    }

    func tick(_ link: CADisplayLink) {
        guard !writer.isFinished else { return finish("limit") }
        var late = 0
        if let lastTick, lastTick.interval > 0 {
            late = max(0, Int(((link.timestamp - lastTick.timestamp) / lastTick.interval).rounded()) - 1)
        }
        lastTick = (link.timestamp, link.targetTimestamp - link.timestamp)
        capture(late: late)
    }

    private func capture(late: Int) {
        now = CACurrentMediaTime()
        let t = (now - start) * 1000
        guard t < Double(durationMs) else { return finish("duration") }
        walk()
        let walkMs = (CACurrentMediaTime() - now) * 1000
        let frame = LayerFrame(t: t, late: late, nodes: nodes, truncated: truncated, walkMs: walkMs)
        nodes = []
        if !writer.append(frame) { finish("limit") }
    }

    private func walk() {
        sample += 1
        truncated = false
        nodes.reserveCapacity(64)
        let windows = RuntimeViewTree.appWindows()
        resolve(in: windows)
        roots = [:]
        ancestors = []
        for (index, match) in matches.enumerated() {
            guard let layer = match.view?.layer else { continue }
            let key = ObjectIdentifier(layer)
            if roots[key] == nil { roots[key] = index }
            var above = layer.superlayer
            while let parent = above {
                ancestors.insert(ObjectIdentifier(parent))
                above = parent.superlayer
            }
        }
        for window in windows { visit(window.layer, parent: nil, depth: 0, inside: targets.isEmpty) }
    }

    private func visit(_ layer: CALayer, parent: Int?, depth: Int, inside: Bool) {
        let key = ObjectIdentifier(layer)
        let target = roots[key]
        let recorded = inside || target != nil
        guard recorded || ancestors.contains(key) else { return }
        guard depth < RuntimeViewTree.maxDepth, nodes.count < LayerRecordingEncoder.maxNodes else {
            truncated = true
            return
        }
        let view = layer.delegate as? UIView
        let entry = entry(for: layer, parent: parent, target: target, context: !recorded)
        nodes.append(LayerSample(
            id: entry.id, parent: parent, className: className(type(of: view ?? layer as AnyObject)),
            identifier: view?.accessibilityIdentifier, target: target, context: !recorded,
            model: Self.values(layer), presentation: layer.presentation().map(Self.values),
            animations: animations(layer, entry)))
        if let view, RuntimeViewTree.isSensitive(view) { return }
        for child in layer.sublayers ?? [] { visit(child, parent: entry.id, depth: depth + 1, inside: recorded) }
    }

    /// A layer that moved, changed role or was absent from the previous walk gets a new id.
    private func entry(for layer: CALayer, parent: Int?, target: Int?, context: Bool) -> Entry {
        if let entry = entries.object(forKey: layer), entry.seen == sample - 1,
           entry.parent == parent, entry.target == target, entry.context == context {
            entry.seen = sample
            return entry
        }
        nextID += 1
        let entry = Entry(id: nextID, parent: parent, target: target, context: context)
        entry.seen = sample
        entries.setObject(entry, forKey: layer)
        return entry
    }

    private func resolve(in windows: [UIWindow]) {
        for match in matches {
            if let view = match.view, !windows.contains(where: { $0 === view.window }) { match.view = nil }
        }
        let missing = matches.indices.filter { matches[$0].view == nil }
        guard !missing.isEmpty else { return }
        var identified: [Int: UIView] = [:]
        var typed: [Int: UIView] = [:]
        func search(_ view: UIView, depth: Int) {
            guard depth <= RuntimeViewTree.maxDepth else { return }
            let name = className(type(of: view))
            let short = name.prefix { $0 != "<" }.split(separator: ".").last.map(String.init)
            for index in missing {
                if identified[index] == nil, view.accessibilityIdentifier == targets[index] { identified[index] = view }
                if typed[index] == nil, name == targets[index] || short == targets[index] { typed[index] = view }
            }
            if RuntimeViewTree.isSensitive(view) { return }
            for child in view.subviews { search(child, depth: depth + 1) }
        }
        for window in windows { search(window, depth: 0) }
        for index in missing { matches[index].view = identified[index] ?? typed[index] }
    }

    private func className(_ type: AnyObject.Type) -> String {
        let key = ObjectIdentifier(type)
        if let name = classNames[key] { return name }
        let name = RuntimeViewTree.className(type)
        classNames[key] = name
        return name
    }

    private func animations(_ layer: CALayer, _ entry: Entry) -> [LayerAnimation] {
        guard let keys = layer.animationKeys(), !keys.isEmpty else { return [] }
        return keys.prefix(LayerRecordingEncoder.maxAnimations).compactMap { key in
            guard let animation = layer.animation(forKey: key) else { return nil }
            // beginTime is absolute; fix the delay when the animation is first seen so it does not count down.
            if entry.delays[key]?.begin != animation.beginTime {
                let delay = animation.beginTime > 0
                    ? max(0, animation.beginTime - layer.convertTime(now, from: nil)) : 0
                entry.delays[key] = (animation.beginTime, delay)
            }
            return LayerAnimation(
                key: key, type: String(describing: type(of: animation)),
                keyPath: (animation as? CAPropertyAnimation)?.keyPath ?? "",
                duration: animation.duration, delay: entry.delays[key]?.delay ?? 0)
        }
    }

    private static func values(_ layer: CALayer) -> LayerValues {
        let bounds = layer.bounds
        return LayerValues(
            position: [layer.position.x, layer.position.y], z: layer.zPosition,
            bounds: [bounds.origin.x, bounds.origin.y, bounds.size.width, bounds.size.height],
            anchor: [layer.anchorPoint.x, layer.anchorPoint.y], anchorZ: layer.anchorPointZ,
            transform: matrix(layer.transform), sublayerTransform: matrix(layer.sublayerTransform),
            opacity: Double(layer.opacity), hidden: layer.isHidden, radius: layer.cornerRadius)
    }

    private static func matrix(_ t: CATransform3D) -> [Double] {
        if CATransform3DIsIdentity(t) { return LayerValues.identity }
        return [t.m11, t.m12, t.m13, t.m14, t.m21, t.m22, t.m23, t.m24,
                t.m31, t.m32, t.m33, t.m34, t.m41, t.m42, t.m43, t.m44].map { Double($0) }
    }
}
#endif
#endif
