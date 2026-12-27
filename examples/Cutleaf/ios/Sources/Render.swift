import AVFoundation
import CoreImage
import CoreTransferable
import UniformTypeIdentifiers
import UIKit

struct MovieFile: Transferable {
    let url: URL

    static let staging = FileManager.default.temporaryDirectory
        .appendingPathComponent("CutleafImports", isDirectory: true)

    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .movie) { received in
            let manager = FileManager.default
            try manager.createDirectory(at: staging, withIntermediateDirectories: true)
            let copy = staging.appendingPathComponent(UUID().uuidString)
                .appendingPathExtension(received.file.pathExtension)
            do {
                try manager.copyItem(at: received.file, to: copy)
                try Task.checkCancellation()
                return MovieFile(url: copy)
            } catch {
                try? manager.removeItem(at: copy)
                throw error
            }
        }
    }
}

enum MediaError: LocalizedError {
    case noVideo, render, save, photoCreation, interrupted
    var errorDescription: String? {
        switch self {
        case .noVideo: "Choose a playable video with at least half a second of footage."
        case .render: "The video couldn’t be rendered. Check your storage and try again."
        case .photoCreation: "Photos couldn’t add this video. Use Share to save the exported file."
        case .interrupted: "Export stopped in the background. Keep Cutleaf open while you try again."
        case .save: "Allow Cutleaf to add videos in Settings, or use Share to save the file."
        }
    }
}

func mediaTime(_ seconds: Double) -> CMTime {
    CMTime(seconds: seconds, preferredTimescale: 60000)
}

struct Footage {
    let asset: AVURLAsset
    let video: AVAssetTrack
    let audio: AVAssetTrack?
    let videoRange: CMTimeRange
    let audioRange: CMTimeRange?
    let transform: CGAffineTransform
    let size: CGSize

    static func open(_ url: URL, validate: Bool) async throws -> Footage {
        let asset = AVURLAsset(url: url, options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
        let (playable, protected) = try await asset.load(.isPlayable, .hasProtectedContent)
        guard playable, !protected else { throw MediaError.noVideo }
        guard let video = try await asset.loadTracks(withMediaType: .video).first else { throw MediaError.noVideo }
        let audio = try await asset.loadTracks(withMediaType: .audio).first
        let (range, size, transform) = try await video.load(.timeRange, .naturalSize, .preferredTransform)
        guard range.duration.seconds.isFinite, range.duration.seconds >= 0.5,
              size.width > 0, size.height > 0 else { throw MediaError.noVideo }
        if validate {
            let probe = AVAssetImageGenerator(asset: asset)
            probe.maximumSize = CGSize(width: 180, height: 180)
            _ = try await probe.image(at: range.start + mediaTime(range.duration.seconds / 2))
        }
        let oriented = CGRect(origin: .zero, size: size).applying(transform).standardized.size
        return Footage(asset: asset, video: video, audio: audio, videoRange: range,
                       audioRange: try await audio?.load(.timeRange), transform: transform, size: oriented)
    }

    func thumbnails(count: Int = 28) async -> [UIImage] {
        let generator = AVAssetImageGenerator(asset: asset)
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: 240, height: 240)
        let times = (0..<count).map { videoRange.start + mediaTime(videoRange.duration.seconds * Double($0) / Double(count)) }
        var frames = [UIImage?](repeating: nil, count: count)
        for await result in generator.images(for: times) {
            if Task.isCancelled { generator.cancelAllCGImageGeneration(); return [] }
            if case let .success(requested, image, _) = result, let index = times.firstIndex(of: requested) {
                frames[index] = UIImage(cgImage: image)
            }
        }
        return frames.compactMap { $0 }
    }
}

enum Aspect: String, CaseIterable {
    case original = "Original", landscape = "16:9", square = "1:1", portrait = "9:16", classic = "4:3", feed = "4:5"

    var identifier: String {
        switch self {
        case .original: "original"
        case .landscape: "landscape"
        case .square: "square"
        case .portrait: "portrait"
        case .feed: "feed"
        case .classic: "classic"
        }
    }

    func output(for size: CGSize) -> CGSize {
        let sourceRatio = size.width / size.height
        let ratio: CGFloat
        switch self {
        case .original: ratio = sourceRatio
        case .landscape: ratio = 16 / 9
        case .square: ratio = 1
        case .portrait: ratio = 9 / 16
        case .feed: ratio = 4 / 5
        case .classic: ratio = 4 / 3
        }
        let height = min(size.height, size.width / ratio)
        // Use a standard portrait canvas for HD crops, keeping smaller clips at native scale.
        if self == .portrait, height >= 720, height < 1280 {
            return CGSize(width: 720, height: 1280)
        }
        let scale = min(1, 1920 / (height * max(1, ratio)))
        func even(_ value: CGFloat) -> CGFloat { max(2, (value * scale / 2).rounded() * 2) }
        return CGSize(width: even(height * ratio), height: even(height))
    }
}

enum Look: String, CaseIterable {
    case natural = "Original", mono = "Mono", vivid = "Vivid", amber = "Amber", fade = "Fade"
}

struct Grade: Equatable {
    var look = Look.natural
    var brightness = 0
    var contrast = 0
    var saturation = 0

    // Apply the matrix to linear RGB and convert back to sRGB at the output boundary.
    static let colorSpace = CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB()
    static let context = CIContext(options: [
        .workingColorSpace: CGColorSpace(name: CGColorSpace.linearSRGB) ?? colorSpace,
        .outputColorSpace: colorSpace,
        .cacheIntermediates: false
    ])

    func apply(_ image: CIImage) -> CIImage {
        if self == Grade() { return image }
        let intensity: CGFloat
        let strength: CGFloat
        switch look {
        case .natural: (intensity, strength) = (1, 1)
        case .mono: (intensity, strength) = (0, 1.22)
        case .vivid: (intensity, strength) = (1.55, 1.1)
        case .amber: (intensity, strength) = (0.55, 1)
        case .fade: (intensity, strength) = (0.7, 0.78)
        }
        let s = intensity * (1 + CGFloat(saturation) / 100)
        let c = strength * (1 + CGFloat(contrast) / 125)
        let tint: CGFloat = look == .amber ? 0.3 : 0
        let bias = CGFloat(brightness) / 250 + 0.22 * (1 - c)
        func row(_ gain: CGFloat, _ index: Int) -> CIVector {
            let weights: [CGFloat] = [0.2126, 0.7152, 0.0722]
            func coefficient(_ column: Int) -> CGFloat {
                gain * c * (weights[column] * (1 - s) + (index == column ? s : 0))
            }
            return CIVector(x: coefficient(0), y: coefficient(1), z: coefficient(2), w: 0)
        }
        return image.applyingFilter("CIColorMatrix", parameters: [
            "inputRVector": row(1 + tint, 0), "inputGVector": row(1, 1), "inputBVector": row(1 - tint, 2),
            "inputBiasVector": CIVector(x: bias, y: bias, z: bias, w: 0)
        ])
    }
}

struct Clip: Equatable {
    var start: Double
    var end: Double
    var length: Double { end - start }
}

struct Project: Equatable {
    var clips: [Clip]
    var duration: Double { clips.reduce(0) { $0 + $1.length } / speed }
    var speed = 1.0
    var aspect = Aspect.original
    var grade = Grade()
    var muted = false

    func offset(_ index: Int) -> Double {
        clips.prefix(index).reduce(0) { $0 + $1.length } / speed
    }

    func index(at time: Double) -> Int {
        var next = 0.0
        for (index, clip) in clips.enumerated() {
            next += clip.length / speed
            if time < next { return index }
        }
        return clips.count - 1
    }
}

private final class FrameRecipe: NSObject, AVVideoCompositionInstructionProtocol {
    let timeRange: CMTimeRange
    let enablePostProcessing = false
    let containsTweening = false
    let passthroughTrackID = kCMPersistentTrackID_Invalid
    let track: CMPersistentTrackID
    var requiredSourceTrackIDs: [NSValue]? { [NSNumber(value: track)] }
    let transform: CGAffineTransform
    let grade: Grade

    init(duration: CMTime, track: CMPersistentTrackID, transform: CGAffineTransform, grade: Grade) {
        self.timeRange = CMTimeRange(start: .zero, duration: duration)
        self.track = track
        self.transform = transform
        self.grade = grade
    }
}

private final class FrameRenderer: NSObject, AVVideoCompositing {
    var sourcePixelBufferAttributes: [String: any Sendable]? {
        [kCVPixelBufferPixelFormatTypeKey as String: [kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                                                     kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,
                                                     kCVPixelFormatType_32BGRA]]
    }
    var requiredPixelBufferAttributesForRenderContext: [String: any Sendable] {
        [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
    }
    func renderContextChanged(_ newRenderContext: AVVideoCompositionRenderContext) {}

    func startRequest(_ request: AVAsynchronousVideoCompositionRequest) {
        autoreleasepool {
            guard let recipe = request.videoCompositionInstruction as? FrameRecipe,
                  let input = request.sourceFrame(byTrackID: recipe.track),
                  let output = request.renderContext.newPixelBuffer() else {
                request.finish(with: MediaError.render)
                return
            }
            // Track transforms use top-left coordinates. Core Image starts at bottom left.
            let flip = CGAffineTransform(scaleX: 1, y: -1)
            let image = CIImage(cvPixelBuffer: input)
                .transformed(by: flip.concatenating(recipe.transform).concatenating(flip))
            let size = request.renderContext.size
            let scale = max(size.width / image.extent.width, size.height / image.extent.height)
            let centered = image.transformed(by: CGAffineTransform(
                a: scale, b: 0, c: 0, d: scale,
                tx: size.width / 2 - image.extent.midX * scale,
                ty: size.height / 2 - image.extent.midY * scale
            ))
            let bounds = CGRect(origin: .zero, size: size)
            Grade.context.render(recipe.grade.apply(centered.cropped(to: bounds)), to: output,
                                 bounds: bounds, colorSpace: Grade.colorSpace)
            request.finish(withComposedVideoFrame: output)
        }
    }
}

struct Render {
    let asset: AVMutableComposition
    let effects: AVMutableVideoComposition
    private let unscaledAudio: (asset: AVMutableComposition, speed: Double)?

    init(_ project: Project, source: Footage, exporting: Bool = false) throws {
        let composition = AVMutableComposition()
        guard let video = composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid)
        else { throw MediaError.render }
        // Preserve the same clip boundaries for preview and export. Only the export
        // needs an unscaled audio edit to avoid a gap in the system time stretcher.
        let sound = exporting && project.speed != 1 ? AVMutableComposition() : composition
        let audio = project.muted || source.audio == nil ? nil :
            sound.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)
        var cursor = CMTime.zero
        for clip in project.clips {
            let start = source.videoRange.start + mediaTime(clip.start)
            let end = min(source.videoRange.end, source.videoRange.start + mediaTime(clip.end))
            let range = CMTimeRange(start: start, end: end)
            try video.insertTimeRange(range, of: source.video, at: cursor)
            if let audio, let track = source.audio, let sound = source.audioRange {
                let intersection = sound.intersection(range)
                if intersection.duration > .zero {
                    try audio.insertTimeRange(intersection, of: track, at: cursor + (intersection.start - start))
                }
            }
            cursor = cursor + range.duration
        }
        let duration = mediaTime(project.duration)
        if project.speed != 1 {
            composition.scaleTimeRange(CMTimeRange(start: .zero, duration: cursor), toDuration: duration)
        }
        let effects = AVMutableVideoComposition()
        effects.customVideoCompositorClass = FrameRenderer.self
        effects.renderSize = project.aspect.output(for: source.size)
        effects.frameDuration = CMTime(value: 1, timescale: 30)
        effects.instructions = [FrameRecipe(duration: composition.duration, track: video.trackID,
                                            transform: source.transform, grade: project.grade)]
        self.asset = composition
        self.effects = effects
        self.unscaledAudio = sound !== composition && audio?.segments.isEmpty == false ? (sound, project.speed) : nil
    }

    @MainActor
    func playerItem() -> AVPlayerItem {
        let item = AVPlayerItem(asset: asset)
        item.videoComposition = effects
        // Match Android and HarmonyOS. Rate and pitch change together.
        item.audioTimePitchAlgorithm = .varispeed
        return item
    }

    private func writeAudio(_ source: AVComposition, speed: Double, to url: URL) throws {
        // Feed the same samples to the file at a new rate. The final AAC encode
        // resamples them once, changing pitch and duration together.
        guard let input = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 48000, channels: 2, interleaved: true),
              let output = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: input.sampleRate * speed,
                                         channels: 2, interleaved: true) else { throw MediaError.render }
        let reader = try AVAssetReader(asset: source)
        let audio = AVAssetReaderAudioMixOutput(audioTracks: source.tracks(withMediaType: .audio),
                                               audioSettings: input.settings)
        guard reader.canAdd(audio) else { throw MediaError.render }
        reader.add(audio)
        guard reader.startReading() else { throw reader.error ?? MediaError.render }
        defer { reader.cancelReading() }
        let file = try AVAudioFile(forWriting: url, settings: output.settings, commonFormat: .pcmFormatInt16,
                                   interleaved: true)
        while let sample = audio.copyNextSampleBuffer() {
            try Task.checkCancellation()
            let count = CMSampleBufferGetNumSamples(sample)
            guard let block = AVAudioPCMBuffer(pcmFormat: output, frameCapacity: AVAudioFrameCount(count))
            else { throw MediaError.render }
            block.frameLength = block.frameCapacity
            guard CMSampleBufferCopyPCMDataIntoAudioBufferList(sample, at: 0, frameCount: Int32(count),
                                                              into: block.mutableAudioBufferList) == noErr
            else { throw MediaError.render }
            try file.write(from: block)
        }
        guard reader.status == .completed else { throw reader.error ?? MediaError.render }
    }

    func exporter(to url: URL, audioFile: URL) async throws -> AVAssetExportSession {
        if let unscaledAudio {
            try writeAudio(unscaledAudio.asset, speed: unscaledAudio.speed, to: audioFile)
            try Task.checkCancellation()
            let sound = AVURLAsset(url: audioFile)
            guard let track = try await sound.loadTracks(withMediaType: .audio).first,
                  let target = asset.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid)
            else { throw MediaError.render }
            let range = try await track.load(.timeRange)
            let duration = min(range.duration, asset.duration)
            try target.insertTimeRange(CMTimeRange(start: range.start, duration: duration), of: track, at: .zero)
        }
        guard let session = AVAssetExportSession(asset: asset, presetName: AVAssetExportPresetHighestQuality),
              session.supportedFileTypes.contains(.mp4) else { throw MediaError.render }
        session.outputURL = url
        session.outputFileType = .mp4
        session.videoComposition = effects
        session.audioTimePitchAlgorithm = .varispeed
        session.shouldOptimizeForNetworkUse = true
        session.timeRange = CMTimeRange(start: .zero, duration: asset.duration)
        return session
    }
}
