// Capture only the single, visible window of the disposable HarmonyOS emulator.
// Built on demand on macOS 14+. No desktop or audio capture, no permission prompt.
import AppKit
import AVFoundation
import ScreenCaptureKit

private enum CaptureError: String, Error {
    case access, locked, display, window, ambiguous, size, viewport, output, dropped, stopped
}

@available(macOS 14.0, *)
private func configuration(_ width: Int, _ height: Int) -> SCStreamConfiguration {
    let config = SCStreamConfiguration()
    config.width = width
    config.height = height
    config.capturesAudio = false
    config.showsCursor = false
    config.ignoreShadowsSingleWindow = true
    config.minimumFrameInterval = CMTime(value: 1, timescale: 120)
    config.queueDepth = 5
    config.pixelFormat = kCVPixelFormatType_32BGRA
    return config
}

// Locate the Motion Lab background, independently of the moving card. Reject
// occluded or unknown skins instead of treating emulator controls as app pixels.
private func viewport(_ image: CGImage, aspect: Double) throws -> CGRect {
    let w = image.width, h = image.height
    guard w > 200, h > 300, w <= 4096, h <= 6144 else { throw CaptureError.size }
    var pixels = [UInt8](repeating: 0, count: w * h * 4)
    try pixels.withUnsafeMutableBytes { buf in
        guard let ctx = CGContext(data: buf.baseAddress, width: w, height: h, bitsPerComponent: 8,
                                 bytesPerRow: w * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                 bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
            throw CaptureError.size
        }
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    }
    var cols = [Int](repeating: 0, count: w), rows = [Int](repeating: 0, count: h)
    for y in 0..<h {
        for x in 0..<w {
            let i = 4 * (y * w + x)
            if abs(Int(pixels[i]) - 242) <= 5 && abs(Int(pixels[i+1]) - 246) <= 5 &&
                abs(Int(pixels[i+2]) - 252) <= 5 {
                cols[x] += 1
                rows[y] += 1
            }
        }
    }
    guard let left = cols.firstIndex(where: { $0 > h / 2 }),
          let right = cols.lastIndex(where: { $0 > h / 2 }),
          let top = rows.firstIndex(where: { $0 > w / 3 }),
          let bottom = rows.lastIndex(where: { $0 > w / 3 }) else { throw CaptureError.viewport }
    let width = (right - left + 1) / 2 * 2, height = (bottom - top + 1) / 2 * 2
    guard width >= 200, height >= 400, abs(Double(width) / Double(height) - aspect) <= 0.012 else {
        throw CaptureError.viewport
    }
    return CGRect(x: left, y: top, width: width, height: height)
}

@available(macOS 14.0, *)
private final class Recorder: NSObject, SCStreamOutput, SCStreamDelegate {
    let queue = DispatchQueue(label: "simharbor.window")
    let writer: AVAssetWriter
    let input: AVAssetWriterInput
    var first: CMTime?
    var last: CMTime?
    var frames = 0
    var failure: CaptureError?

    init(_ url: URL, _ config: SCStreamConfiguration) throws {
        writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: config.width, AVVideoHeightKey: config.height,
            AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: 5_000_000, AVVideoAllowFrameReorderingKey: false]
        ])
        input.expectsMediaDataInRealTime = true
        input.mediaTimeScale = 60000
        guard writer.canAdd(input) else { throw CaptureError.output }
        writer.add(input)
        guard writer.startWriting() else { throw CaptureError.output }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        queue.async { self.failure = .stopped }
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, failure == nil, sample.isValid,
              let info = (CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]])?.first,
              let status = info[.status] as? Int, status == SCFrameStatus.complete.rawValue,
              sample.imageBuffer != nil else { return }
        let t = sample.presentationTimeStamp
        guard t.isNumeric, last == nil || t > last! else { failure = .dropped; return }
        if first == nil {
            first = t
            writer.startSession(atSourceTime: t)
        }
        guard input.isReadyForMoreMediaData, input.append(sample) else { failure = .dropped; return }
        last = t
        if frames == 0 { FileHandle.standardOutput.write(Data("READY\n".utf8)) }
        frames += 1
    }

    func finish() async throws {
        try queue.sync {
            if let failure { throw failure }
            guard frames > 1, let first, let last else { throw CaptureError.stopped }
            // SCStream sends no new image for an unchanged surface. End the
            // final sample at capture stop, without generating duplicate frames.
            let now = CMClockGetTime(CMClockGetHostTimeClock())
            guard now > last, (now - first).seconds < 25 else { throw CaptureError.stopped }
            writer.endSession(atSourceTime: now)
            input.markAsFinished()
        }
        await writer.finishWriting()
        guard writer.status == .completed else { throw CaptureError.output }
        print("SAVED",frames)
    }
}

@main
struct WindowCapture {
    @MainActor static func main() async {
        guard #available(macOS 14.0, *) else { exit(2) }
        do {
            NSApplication.shared.setActivationPolicy(.prohibited)
            try await record(CommandLine.arguments)
        } catch {
            // Emit only a category and a numeric reason. Framework messages
            // can contain local paths or window metadata.
            let code = (error as? CaptureError)?.rawValue ?? "\(stage)_\((error as NSError).code)"
            FileHandle.standardOutput.write(Data("UNAVAILABLE \(code)\n".utf8))
            exit(1)
        }
    }

    @MainActor private static var stage = "access"

    @available(macOS 14.0, *)
    @MainActor static func record(_ args: [String]) async throws {
        guard args.count == 6, let pid = Int32(args[1]), pid > 1, let w = Int(args[3]), let h = Int(args[4]),
              w > 0, h > 0, URL(fileURLWithPath: args[2]).lastPathComponent == "Emulator",
              NSRunningApplication(processIdentifier: pid)?.executableURL?.resolvingSymlinksInPath().path ==
                URL(fileURLWithPath: args[2]).resolvingSymlinksInPath().path,
              CGPreflightScreenCaptureAccess() else { throw CaptureError.access }
        stage = "content"
        if (CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"] as? Bool == true {
            throw CaptureError.locked
        }
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        if content.displays.allSatisfy({ CGDisplayIsAsleep($0.displayID) != 0 }) {
            throw CaptureError.display
        }
        let windows = content.windows.filter {
            $0.owningApplication?.processID == pid && $0.windowLayer == 0 && $0.isOnScreen && $0.frame.width >= 150
        }
        guard let window = windows.first else { throw CaptureError.window }
        guard windows.count == 1 else { throw CaptureError.ambiguous }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let scale = CGFloat(filter.pointPixelScale)
        let width = Int(window.frame.width * scale), height = Int(window.frame.height * scale)
        guard width <= 4096 && height <= 6144 else { throw CaptureError.size }
        stage = "snapshot"
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter,
                                                               configuration: configuration(width, height))
        let box = try viewport(image, aspect: Double(w) / Double(h))
        let config = configuration(Int(box.width), Int(box.height))
        config.sourceRect = box.applying(CGAffineTransform(scaleX: 1 / scale, y: 1 / scale))
        stage = "writer"
        let recorder = try Recorder(URL(fileURLWithPath: args[5]), config)
        stage = "stream"
        let stream = SCStream(filter: filter, configuration: config, delegate: recorder)
        try stream.addStreamOutput(recorder, type: .screen, sampleHandlerQueue: recorder.queue)
        DispatchQueue.global().asyncAfter(deadline: .now() + 26) { exit(3) }
        try await stream.startCapture()
        _ = await Task.detached { readLine() }.value
        stage = "stop"
        try await stream.stopCapture()
        try await recorder.finish()
    }
}
