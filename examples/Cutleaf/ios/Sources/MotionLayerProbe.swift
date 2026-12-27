#if DEBUG && targetEnvironment(simulator)
import UIKit

/// Optional, offscreen evidence for the two-card lab only. The whole overlay
/// is rendered once per tick, preserving any difference between its halves.
/// This cannot observe the system compositor or the final display.
@MainActor
final class MotionLayerProbe {
    private let id: String
    private let origin: CFTimeInterval
    private var samples = [(CGImage, Double)]()
    private var tail = 0
    private var incomplete = false
    private var pool = [CGContext]()

    private static func canvas() -> CGContext? {
        guard let rgb = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        return CGContext(data: nil, width: 1206, height: 1206, bitsPerComponent: 8,
                         bytesPerRow: 1206 * 4, space: rgb, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue
                            | CGBitmapInfo.byteOrder32Little.rawValue)
    }

    init(clock: (id: String, origin: CFTimeInterval)) {
        id = clock.id
        origin = clock.origin
        // Prepare just the first few native-order buffers during arming.
        // Each is consumed once. No earlier image stands in for a new tick.
        for _ in 0..<5 {
            if let canvas = Self.canvas() {
                canvas.fill(CGRect(x: 0, y: 0, width: 1206, height: 1206))
                pool.append(canvas)
            }
        }
    }

    func capture(_ stage: UIView, at time: CFTimeInterval) {
        guard !incomplete else { return }
        guard samples.count < 28, let tree = stage.layer.presentation(),
              let display = stage.window?.windowScene?.screen, display.scale == 3,
              stage.bounds == CGRect(x: 0, y: 0, width: 402, height: 874),
              let canvas = pool.popLast() ?? Self.canvas()
        else {
            incomplete = true
            return
        }
        canvas.translateBy(x: 0, y: 1206)
        canvas.scaleBy(x: display.scale, y: -display.scale)
        canvas.translateBy(x: 0, y: -236)
        tree.render(in: canvas)
        guard let image = canvas.makeImage() else {
            incomplete = true
            return
        }
        samples.append((image, (time - origin) * 1000))
    }

    /// Include two ticks after setting the final pose. Encode only after
    /// the movement, away from the main thread. No absolute times leave iOS.
    func finish() -> Bool {
        tail += 1
        guard tail == 3 else { return false }
        let frames = samples, key = id, truncated = incomplete
        samples.removeAll()
        DispatchQueue.global(qos: .userInitiated).async {
            var images = [[String: Any]]()
            for (image, _) in frames {
                guard let png = UIImage(cgImage: image).pngData() else { return }
                images.append(["count": 1, "png": png.base64EncodedString()])
            }
            let record: [String: Any] = [
                "format": "simharbor-ios-layers/v1", "recordingId": key, "incomplete": truncated,
                "timesMs": frames.map { ($0.1 * 100).rounded() / 100 },
                "region": [0, 708, 1206, 1206], "images": images
            ]
            let url = URL.documentsDirectory.appendingPathComponent("lab-\(key).json")
            try? JSONSerialization.data(withJSONObject: record).write(to: url, options: .atomic)
        }
        return true
    }
}
#endif
