import Foundation

typealias Object = [String: Any]

func parse(_ data: Data?) -> Object {
    guard let data, data.last == 10, !data.dropLast().contains(10),
          let object = (try? JSONSerialization.jsonObject(with: data)) as? Object else {
        preconditionFailure("Expected one JSON line")
    }
    return object
}
func list(_ value: Any?) -> [Object] { value as? [Object] ?? [] }
func numbers(_ value: Any?) -> [Double] { value as? [Double] ?? [] }

func encoder(bytes: Int = LayerRecordingEncoder.maxBytes, samples: Int = 2000) -> LayerRecordingEncoder {
    LayerRecordingEncoder(recordingId: String(repeating: "a", count: 32), screen: (390, 844), scale: 3,
                          durationMs: 3000, targets: ["popup \"x\""], byteLimit: bytes, sampleLimit: samples)
}
func node(_ id: Int, _ parent: Int?, y: Double = 10, q: Double? = nil) -> LayerSample {
    var model = LayerValues()
    model.position = [5, y]
    model.bounds = [0, 0, 100, 50]
    var presentation = model
    if let q { presentation.position = [5, q] }
    return LayerSample(id: id, parent: parent, className: "Lab.Box", model: model, presentation: presentation)
}

let header = parse(encoder().header)
precondition(header["type"] as? String == "header" && header["version"] as? Int == 1 && header["unit"] as? String == "pt")
precondition(numbers(header["screen"]) == [390, 844] && header["scale"] as? Int == 3)
precondition(header["durationMs"] as? Int == 3000 && header["targets"] as? [String] == ["popup \"x\""])

// First sample: context root, target with a null presentation, child with defaults omitted.
let recording = encoder()
var root = node(1, nil)
root.context = true
var popup = node(2, 1)
popup.identifier = "popup"
popup.target = 0
popup.presentation = nil
let child = node(3, 2, q: 4.5)
let first = parse(recording.encode(LayerFrame(t: 0, nodes: [root, popup, child], walkMs: 1)))
let added = list(first["add"])
precondition(first["i"] as? Int == 0 && first["t"] as? Double == 0 && first["hold"] == nil && first["late"] == nil)
precondition(first["remove"] == nil && first["set"] == nil && first["truncated"] == nil && added.count == 3)
precondition(added[0]["ctx"] as? Bool == true && added[0]["p"] is NSNull)
precondition((added[0]["q"] as? Object)?.isEmpty == true && added[0]["a"] == nil)
precondition(Set((added[0]["m"] as? Object ?? [:]).keys) == ["pos", "bounds"])
precondition(added[1]["id"] as? String == "popup" && added[1]["target"] as? Int == 0 && added[1]["q"] is NSNull)
precondition(added[1]["ctx"] == nil && added[2]["p"] as? Int == 2 && added[2]["c"] as? String == "Lab.Box")
precondition(numbers((added[2]["q"] as? Object)?["pos"]) == [5, 4.5])

// Quiet samples and sub-quantum noise write nothing; the next line reports how long values held.
func noisy(_ sample: LayerSample) -> LayerSample {
    var result = sample
    result.model.position[1] += 0.001
    result.model.transform[0] += 0.000001
    result.model.opacity -= 0.0001
    result.model.z = -0.0
    result.model.radius = .nan
    return result
}
precondition(recording.encode(LayerFrame(t: 16.667, nodes: [root, popup, child])) == nil)
precondition(recording.encode(LayerFrame(t: 33.333, nodes: [noisy(root), popup, child])) == nil)

// Only changed fields; null -> value carries every presentation field.
var moved = popup
moved.model.position = [5, 30]
moved.presentation = moved.model
let second = parse(recording.encode(LayerFrame(t: 50, nodes: [root, moved, child], walkMs: 3)))
precondition(second["i"] as? Int == 3 && second["hold"] as? Double == 33.33 && second["add"] == nil)
let change = list(second["set"])
precondition(change.count == 1 && change[0]["n"] as? Int == 2 && change[0]["a"] == nil)
precondition(Set((change[0]["m"] as? Object ?? [:]).keys) == ["pos"])
precondition((change[0]["q"] as? Object)?.count == 10)

// Model and presentation are diffed independently; value -> null is explicit.
var flight = moved
flight.presentation?.opacity = 0.5
var gone = child
gone.presentation = nil
let third = parse(recording.encode(LayerFrame(t: 66, nodes: [root, flight, gone])))
precondition(third["hold"] == nil)
let parts = list(third["set"])
precondition(parts[0]["m"] == nil && Set((parts[0]["q"] as? Object ?? [:]).keys) == ["opacity"])
precondition(parts[1]["q"] is NSNull && parts[1]["m"] == nil)

// Animations are replaced as a whole list.
var animated = flight
animated.animations = [LayerAnimation(key: "position", type: "CABasicAnimation", keyPath: "position",
                                      duration: 0.5, delay: 0)]
let started = list(parse(recording.encode(LayerFrame(t: 83, nodes: [root, animated, gone])))["set"])
precondition(started.count == 1 && Set(started[0].keys) == ["n", "a"] && list(started[0]["a"]).count == 1)
precondition(list(started[0]["a"])[0]["duration"] as? Double == 0.5)
precondition(recording.encode(LayerFrame(t: 90, nodes: [root, animated, gone])) == nil)
let ended = list(parse(recording.encode(LayerFrame(t: 100, nodes: [root, flight, gone])))["set"])
precondition(list(ended[0]["a"]).isEmpty && ended[0]["a"] != nil)

// A late sample writes a line even without changes.
let late = parse(recording.encode(LayerFrame(t: 150, late: 2, nodes: [root, flight, gone])))
precondition(late["late"] as? Int == 2 && late["set"] == nil && late["add"] == nil)

// Removing a subtree lists only its root; additions keep parents first.
let removed = parse(recording.encode(LayerFrame(t: 166, nodes: [root, node(4, 1), node(5, 4)], truncated: true)))
precondition(removed["remove"] as? [Int] == [2] && removed["truncated"] as? Bool == true)
precondition(list(removed["add"]).map { $0["n"] as? Int } == [4, 5])

let footer = parse(recording.footer(reason: "stopped"))
precondition(footer["type"] as? String == "end" && footer["reason"] as? String == "stopped")
precondition(footer["samples"] as? Int == 10 && footer["changedFrames"] as? Int == 7)
precondition(footer["t"] as? Double == 166 && footer["maxSampleMs"] as? Double == 3)
precondition(footer["meanSampleMs"] as? Double == 0.4)

// Text and numbers stay within what the host accepts.
var odd = node(1, nil, y: 1e300)
odd.identifier = "a\nb\u{2028}\u{7f}\"\\"
odd.model.radius = .infinity
let safe = list(parse(encoder().encode(LayerFrame(t: 0, nodes: [odd])))["add"])[0]
precondition(safe["id"] as? String == "a b  \"\\")
precondition(numbers((safe["m"] as? Object)?["pos"]) == [5, 1e12])

// Limits: nodes, samples and bytes.
let wide = encoder()
let many = parse(wide.encode(LayerFrame(t: 0, nodes: (1...1600).map { node($0, nil) })))
precondition(list(many["add"]).count == 1500 && many["truncated"] as? Bool == true)
let short = encoder(samples: 2)
precondition(short.encode(LayerFrame(t: 0, nodes: [node(1, nil)])) != nil && !short.isFull)
precondition(short.encode(LayerFrame(t: 16, nodes: [node(1, nil)])) == nil && short.isFull)
precondition(short.encode(LayerFrame(t: 32, nodes: [])) == nil && short.samples == 2)
let small = encoder(bytes: 2048)
var written = small.header.count
var step = 0
while !small.isFull {
    written += small.encode(LayerFrame(t: Double(step), nodes: [node(1, nil, y: Double(step))]))?.count ?? 0
    step += 1
    precondition(step < 100)
}
precondition(written + small.footer(reason: "limit").count <= 2048 && small.samples == step - 1)

// The writer appends in order, closes once and keeps the first reason.
let url = URL(fileURLWithPath: CommandLine.arguments[1]).appendingPathComponent("watch.jsonl")
try Data().write(to: url)
let writer = try WatchWriter(encoder: encoder(samples: 3), file: FileHandle(forWritingTo: url))
for index in 0..<5 {
    precondition(writer.append(LayerFrame(t: Double(index), nodes: [node(1, nil, y: Double(index))])))
}
writer.finish("stopped")
precondition(writer.isFinished && writer.counts() == (3, 3))
let lines = try String(contentsOf: url, encoding: .utf8).split(separator: "\n").map { parse(Data("\($0)\n".utf8)) }
precondition(lines.map { $0["type"] as? String } == ["header", "frame", "frame", "frame", "end"])
precondition(lines.last?["reason"] as? String == "limit")
print("Animation watch encoder tests passed")
