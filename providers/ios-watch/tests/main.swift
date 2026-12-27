import Foundation
import CoreGraphics

typealias Row = [String: Any]
let key = String(repeating: "a", count: 32)
let start: Row = ["recordingId": key, "durationMs": 1200, "targets": ["badge"]]
func parse(_ data: Data?) -> Row {
    guard let data, let row = try? JSONSerialization.jsonObject(with: data) as? Row else {
        preconditionFailure("Missing or malformed sample")
    }
    return row
}

let region = [0.25, 0.0, 0.5, 1.0]
let request = WatchRequest(op: "start", params: start.merging(["region": region]) { _, b in b })!
precondition(request.region.values == region)
precondition(WatchRequest(op: "start", params: start)?.region.values == [0, 0, 1, 1])
precondition(WatchRequest(op: "stop", params: ["recordingId": key, "region": region]) == nil)
for invalid: Any in [[0, 1], [0, 0, 0, 1], [-1, 0, 1, 1], [0.5, 0, 1, 1], [0, 0, 1, true] as [Any],
                     [Double.nan, 0, 1, 1], NSNull()] {
    var params = start
    params["region"] = invalid
    precondition(WatchRequest(op: "start", params: params) == nil)
}

let area = request.region.rect(in: CGRect(x: 10, y: 20, width: 200, height: 80))
precondition(area == CGRect(x: 60, y: 20, width: 100, height: 80))
let left = CGRect(x: 40, y: 20, width: 20, height: 50)
let clipped = WatchClip(area: area, bounds: left, masksToBounds: true)
let open = WatchClip(area: area, bounds: left, masksToBounds: false)
precondition(!clipped.visible && clipped.children.isEmpty)
precondition(!open.visible && open.children == area)
let parent = WatchClip(area: area, bounds: left.offsetBy(dx: 5, dy: 0), masksToBounds: true)
precondition(parent.visible && parent.children.width == 5)
precondition(!WatchClip(area: parent.children, bounds: left.offsetBy(dx: 25, dy: 0), masksToBounds: false).visible)

func encoder(bytes: Int = LayerRecordingEncoder.maxBytes, samples: Int = 2000) -> LayerRecordingEncoder {
    LayerRecordingEncoder(recordingId: key, screen: (200, 80), scale: 2, durationMs: 1200,
                          targets: request.targets, region: request.region, byteLimit: bytes, sampleLimit: samples)
}
let stream = encoder()
let header = parse(stream.header)
precondition(header["version"] as? Int == 2 && header["region"] as? [Double] == region)
let root = LayerSample(id: 1, className: "Window", context: true)
var badge = LayerSample(id: 2, parent: 1, className: "Badge", target: 0, presentation: LayerValues())
let text = LayerSample(id: 3, parent: 2, className: "Label")
for i in 0...60 {
    var nodes = [root, badge, text]
    if i == 2 { badge.presentation?.position[0] = 12; nodes[1] = badge }
    if i == 29 { nodes = [root] }
    if i >= 30 { nodes = [root, LayerSample(id: 4, parent: 1, className: "Returned")] }
    let row = parse(stream.encode(LayerFrame(t: Double(i * 16), late: i == 1 ? 2 : 0, nodes: nodes)))
    precondition(row["i"] as? Int == i && row["t"] as? Int == i * 16 && row["hold"] == nil)
    let adds = (row["add"] as? [Row])?.compactMap { $0["n"] as? Int }
    if [0, 29, 59].contains(i) {
        precondition(row["full"] as? Bool == true && adds == nodes.map(\.id) && row["set"] == nil)
    } else {
        precondition(row["full"] == nil && (i == 30 ? adds == [4] : adds == nil))
    }
    precondition(i == 29 ? row["remove"] as? [Int] == [2] : row["remove"] == nil)
    precondition(i == 2 ? (row["set"] as? [Row])?.first?["q"] != nil : row["set"] == nil)
    if i == 1 { precondition(row["late"] as? Int == 2) }
}
let end = parse(stream.footer(reason: "duration"))
precondition(end["samples"] as? Int == 61 && end["changedFrames"] as? Int == 4)

let empty = encoder()
precondition((parse(empty.encode(LayerFrame(t: 0, nodes: [])))["add"] as? [Row])?.isEmpty == true)
precondition(empty.changedFrames == 0)
let capped = encoder(bytes: 1200)
precondition(capped.encode(LayerFrame(t: 0, nodes: [root])) == nil && capped.isFull && capped.samples == 0)

func checkWriter() throws {
    let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try Data().write(to: file, options: .withoutOverwriting)
    defer { try? FileManager.default.removeItem(at: file) }
    let writer = try WatchWriter(encoder: encoder(), file: FileHandle(forWritingTo: file))
    precondition(writer.append(LayerFrame(t: 0, nodes: [root])))
    precondition(writer.append(LayerFrame(t: 16, nodes: [], truncated: true)))
    writer.finish("stopped")
    let lines = try Data(contentsOf: file).split(separator: 10).map { parse(Data($0)) }
    precondition(lines.count == 3 && lines[2]["reason"] as? String == "limit")
    precondition(lines[2]["samples"] as? Int == 1 && writer.isFinished)
}
try checkWriter()

// Suspend the writer to model a stalled disk deterministically. Sampling,
// querying counters and automatic termination cannot wait for this queue.
func checkBackpressure(layers: Int, capacity: Int) throws {
    let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try Data().write(to: file, options: .withoutOverwriting)
    defer { try? FileManager.default.removeItem(at: file) }
    let queue = DispatchQueue(label: "test.stalled-disk")
    let writer = try WatchWriter(encoder: encoder(), file: FileHandle(forWritingTo: file), queue: queue)
    let nodes = (1...layers).map { LayerSample(id: $0, className: "Row") }
    queue.suspend()
    for i in 0..<capacity {
        precondition(writer.append(LayerFrame(t: Double(i * 8), nodes: nodes)))
    }
    precondition(!writer.append(LayerFrame(t: 1000, nodes: nodes)))
    precondition(writer.counts().samples == 0)
    writer.finishLater("limit")
    precondition(!writer.append(LayerFrame(t: 1010, nodes: [])))
    queue.resume()
    writer.finish("stopped")
    let lines = try Data(contentsOf: file).split(separator: 10)
    precondition(lines.count == capacity + 2 && writer.counts().samples == capacity)
    precondition(parse(Data(lines.last!))["reason"] as? String == "limit")
}
try checkBackpressure(layers: 1, capacity: 120)
try checkBackpressure(layers: 1500, capacity: 8)
print("iOS watch v2 encoding, region and limits passed")
