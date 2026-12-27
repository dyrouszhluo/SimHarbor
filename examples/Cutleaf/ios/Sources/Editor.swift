import AVFoundation
import PhotosUI
import SwiftUI

enum Tool: String, CaseIterable {
    case trim = "Trim", split = "Split", crop = "Crop", filter = "Filter", adjust = "Adjust", speed = "Speed"
    var symbol: String {
        switch self {
        case .trim: "timeline.selection"
        case .split: "scissors"
        case .crop: "crop"
        case .filter: "camera.filters"
        case .adjust: "slider.horizontal.3"
        case .speed: "speedometer"
        }
    }
}

enum Parameter: String, CaseIterable {
    case brightness = "Brightness", contrast = "Contrast", saturation = "Saturation"
    var key: WritableKeyPath<Grade, Int> {
        switch self {
        case .brightness: \.brightness
        case .contrast: \.contrast
        case .saturation: \.saturation
        }
    }
}

func timecode(_ seconds: Double) -> String {
    let ticks = Int((seconds * 100).rounded())
    return String(format: "%02d:%02d.%02d", ticks / 6000, ticks / 100 % 60, ticks % 100)
}

struct Snapshot {
    var project: Project
    var selected = 0
    var playhead: Double
}

@MainActor
final class Editor: ObservableObject {
    static let minimum = 0.25
    let player = AVPlayer()
    @Published private(set) var state = Snapshot(project: Project(clips: [Clip(start: 0, end: 8)]), playhead: 4)
    @Published private(set) var source: Footage?
    @Published private(set) var frames = [UIImage]()
    @Published private(set) var playing = false
    @Published private(set) var loading = true
    @Published var tool = Tool.trim
    @Published var parameter = Parameter.brightness
    @Published var errorMessage: String?
    @Published var showExport = false
    @Published var exportProgress = 0.0
    @Published var exported: URL?
    @Published var saved = false
    @Published var saving = false
    private var exports = 0
    private var observer: Any?
    private var statusObserver: NSKeyValueObservation?
    private var thumbnailing: Task<Void, Never>?
    private var endObserver: NSObjectProtocol?
    private var failureObserver: NSObjectProtocol?
    private var history = [Snapshot]()
    private var future = [Snapshot]()
    private var preparing: Task<Void, Never>?
    private var rendering: Task<Void, Never>?
    private var session: AVAssetExportSession?
    private var background: UIBackgroundTaskIdentifier = .invalid
    private var original: Footage?
    private var sampleFrames = [UIImage]()
    private var importedURL: URL?

    var project: Project { state.project }
    var selected: Int { state.selected }
    var head: Double { state.playhead }
    var clip: Clip { project.clips[selected] }
    var canUndo: Bool { !history.isEmpty }
    var canRedo: Bool { !future.isEmpty }
    var size: CGSize { project.aspect.output(for: source?.size ?? CGSize(width: 1280, height: 720)) }

    #if DEBUG && targetEnvironment(simulator)
    private let runtime = RuntimeKit()
    let motionLab = ProcessInfo.processInfo.environment["APPLOOP_RUNTIME"] == "1" ? MotionLab() : nil
    #endif

    init() {
        try? FileManager.default.removeItem(at: MovieFile.staging)
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback)
        observer = player.addPeriodicTimeObserver(forInterval: CMTime(value: 1, timescale: 30), queue: .main) { [weak self] time in
            MainActor.assumeIsolated {
                guard let self, self.playing, time.seconds.isFinite else { return }
                self.state.playhead = min(time.seconds, self.project.duration)
                self.state.selected = self.project.index(at: self.head)
                if self.head >= self.project.duration - 0.001 { self.pause() }
            }
        }
        endObserver = NotificationCenter.default.addObserver(forName: AVPlayerItem.didPlayToEndTimeNotification, object: nil, queue: .main) { [weak self] notification in
            let item = notification.object as? AVPlayerItem
            MainActor.assumeIsolated {
                guard let self, item === self.player.currentItem else { return }
                self.pause()
                self.state.playhead = self.project.duration
            }
        }
        failureObserver = NotificationCenter.default.addObserver(forName: AVPlayerItem.failedToPlayToEndTimeNotification, object: nil, queue: .main) { [weak self] notification in
            let item = notification.object as? AVPlayerItem
            MainActor.assumeIsolated {
                guard let self, item === self.player.currentItem else { return }
                self.pause()
                self.errorMessage = item?.error?.localizedDescription ?? MediaError.render.localizedDescription
            }
        }
        #if DEBUG && targetEnvironment(simulator)
        runtime.observeRoute(identifiers: ["editor", "export"]) { [weak self] in self?.showExport == true ? "export" : "editor" }
        let fields: [String: (Editor) -> Int] = [
            "parts": { $0.project.clips.count },
            "durationMs": { Int(($0.project.duration * 1000).rounded()) },
            "speedPercent": { Int(($0.project.speed * 100).rounded()) },
            "square": { $0.project.aspect == .square ? 1 : 0 },
            "cropRatioMilli": { editor in
                let size = editor.size
                return Int((1000 * size.width / size.height).rounded())
            },
            "mono": { $0.project.grade.look == .mono ? 1 : 0 },
            "brightness": { $0.project.grade.brightness },
            "contrast": { $0.project.grade.contrast },
            "saturation": { $0.project.grade.saturation },
            "exports": { $0.exports }
        ]
        for (key, read) in fields {
            runtime.observeStorage(key, as: .integer) { [weak self] in self.map { .integer(read($0)) } }
        }
        runtime.observeStorage("filter", as: .symbol(Set(Look.allCases.map(\.rawValue)))) { [weak self] in
            self.map { .symbol($0.project.grade.look.rawValue) }
        }
        motionLab?.register(in: runtime)
        runtime.registerReset { [weak self] in
            self?.motionLab?.reset()
            self?.reset()
        }
        runtime.captureNetwork()
        do { try runtime.startIfEnabled() } catch { print(error.localizedDescription) }
        #endif
        reset()
    }

    deinit {
        if let observer { player.removeTimeObserver(observer) }
        if let endObserver { NotificationCenter.default.removeObserver(endObserver) }
        if let failureObserver { NotificationCenter.default.removeObserver(failureObserver) }
    }

    private func publish() {
        #if DEBUG && targetEnvironment(simulator)
        runtime.publish()
        #endif
    }

    func reset() {
        pause()
        cancelImport()
        cancelExport()
        exports = 0
        errorMessage = nil
        if let original {
            install(original, imported: false)
        } else {
            guard let url = Bundle.main.url(forResource: "Coast", withExtension: "mp4") else {
                errorMessage = MediaError.noVideo.localizedDescription
                loading = false
                return
            }
            prepare { url }
        }
    }

    func importMovie(_ item: PhotosPickerItem) {
        prepare(imported: true) {
            guard let file = try await item.loadTransferable(type: MovieFile.self) else { throw MediaError.noVideo }
            return file.url
        }
    }

    func cancelImport() {
        preparing?.cancel()
        preparing = nil
        loading = false
    }

    private func prepare(imported: Bool = false, url: @escaping () async throws -> URL) {
        pause()
        loading = true
        preparing?.cancel()
        preparing = Task {
            var staged: URL?
            defer {
                if let staged, staged != importedURL { try? FileManager.default.removeItem(at: staged) }
            }
            do {
                let file = try await url()
                if imported { staged = file }
                try Task.checkCancellation()
                let source = try await Footage.open(file, validate: imported)
                try Task.checkCancellation()
                if !imported { original = source }
                install(source, imported: imported)
            } catch {
                guard !Task.isCancelled else { return }
                loading = false
                errorMessage = error.localizedDescription
            }
        }
    }

    private func install(_ footage: Footage, imported: Bool) {
        let length = footage.videoRange.duration.seconds
        let initial = Snapshot(project: Project(clips: [Clip(start: 0, end: length)]), playhead: length / 2)
        loading = false
        guard restore(initial, footage: footage) else { return }
        thumbnailing?.cancel()
        if let importedURL { try? FileManager.default.removeItem(at: importedURL) }
        importedURL = imported ? footage.asset.url : nil
        tool = .trim
        parameter = .brightness
        history.removeAll()
        future.removeAll()
        frames = imported ? [] : sampleFrames
        if frames.isEmpty {
            thumbnailing = Task {
                let images = await footage.thumbnails()
                guard !Task.isCancelled else { return }
                frames = images
                if !imported { sampleFrames = images }
            }
        }
    }

    @discardableResult
    private func restore(_ next: Snapshot, footage: Footage? = nil) -> Bool {
        guard let active = footage ?? source else { return false }
        do {
            let item = try Render(next.project, source: active).playerItem()
            pause()
            source = active
            state = next
            statusObserver = item.observe(\.status, options: [.initial, .new]) { [weak self] item, _ in
                Task { @MainActor [weak self] in
                    guard let self, item === self.player.currentItem, item.status == .failed else { return }
                    self.pause()
                    self.errorMessage = item.error?.localizedDescription ?? MediaError.render.localizedDescription
                }
            }
            player.replaceCurrentItem(with: item)
            position()
            publish()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func change(_ edit: (inout Project) -> Void) {
        var next = state
        edit(&next.project)
        next.playhead = head * project.speed / next.project.speed
        commit(next)
    }

    private func commit(_ proposed: Snapshot) {
        guard proposed.project != project else { return }
        var next = proposed
        next.playhead = min(max(0, next.playhead), next.project.duration)
        let previous = state
        if restore(next) {
            history.append(previous)
            if history.count > 100 { history.removeFirst() }
            future.removeAll()
        }
    }

    func undo() {
        let previous = state
        if let next = history.last, restore(next) { future.append(previous); history.removeLast() }
    }

    func redo() {
        let previous = state
        if let next = future.last, restore(next) { history.append(previous); future.removeLast() }
    }

    func pause() {
        player.pause()
        playing = false
    }

    func toggle() {
        if playing { pause(); return }
        if head >= project.duration - 0.03 { seek(0) }
        playing = true
        player.play()
    }

    func seek(_ seconds: Double) {
        pause()
        state.playhead = min(max(0, seconds), project.duration)
        state.selected = project.index(at: head)
        position()
    }

    private func position() {
        let target = min(head, project.duration - 1 / 30)
        player.seek(to: mediaTime(target), toleranceBefore: .zero, toleranceAfter: .zero)
    }

    func select(_ index: Int) {
        guard project.clips.indices.contains(index) else { return }
        seek(project.offset(index) + project.clips[index].length / project.speed / 2)
    }

    var canSplit: Bool {
        let part = (head - project.offset(selected)) * project.speed
        return min(part, clip.length - part) >= Self.minimum
    }

    func split(at time: Double) {
        let index = project.index(at: time)
        let current = project.clips[index]
        let cut = current.start + (time - project.offset(index)) * project.speed
        guard min(cut - current.start, current.end - cut) >= Self.minimum else { return }
        var next = state
        next.project.clips[index].end = cut
        next.project.clips.insert(Clip(start: cut, end: current.end), at: index + 1)
        next.selected = index + 1
        next.playhead = time
        commit(next)
    }

    func removeClip() {
        guard project.clips.count > 1 else { return }
        var next = state
        next.project.clips.remove(at: selected)
        next.selected = min(selected, next.project.clips.count - 1)
        next.playhead = next.project.offset(next.selected) + next.project.clips[next.selected].length / project.speed / 2
        commit(next)
    }

    func limit(leading: Bool, delta: Double) -> Double {
        if leading {
            let lower = selected == 0 ? 0 : project.clips[selected - 1].end
            return min(clip.end - Self.minimum, max(lower, clip.start + delta)) - clip.start
        }
        let upper = selected + 1 < project.clips.count ? project.clips[selected + 1].start : source?.videoRange.duration.seconds ?? clip.end
        return max(clip.start + Self.minimum, min(upper, clip.end + delta)) - clip.end
    }

    func trim(leading: Bool, by delta: Double) {
        let amount = limit(leading: leading, delta: delta)
        guard abs(amount) > 0.0001 else { return }
        var next = state
        if leading { next.project.clips[selected].start += amount }
        else { next.project.clips[selected].end += amount }
        let start = next.project.offset(selected)
        let end = start + next.project.clips[selected].length / project.speed
        // Keep the current source frame when it survives the trim.
        let position = head - (leading ? amount / project.speed : 0)
        next.playhead = min(max(start, position), max(start, end - 0.001 / project.speed))
        commit(next)
    }

    func export() {
        guard let source, rendering == nil, !showExport, !loading, !saving else { return }
        pause()
        let output = URL.documentsDirectory.appendingPathComponent("Cutleaf.mp4")
        let temporary = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".mp4")
        let audioFile = temporary.deletingPathExtension().appendingPathExtension("caf")
        do {
            let render = try Render(project, source: source, exporting: true)
            exportProgress = 0
            exported = nil
            saved = false
            showExport = true
            publish()
            rendering = Task { [self] in
                defer {
                    try? FileManager.default.removeItem(at: audioFile)
                    try? FileManager.default.removeItem(at: temporary)
                }
                guard !Task.isCancelled else { return }
                background = UIApplication.shared.beginBackgroundTask(withName: "Cutleaf export") { [weak self] in
                    guard let self, self.rendering != nil else { return }
                    self.cancelExport()
                    self.errorMessage = MediaError.interrupted.localizedDescription
                }
                do {
                    let job = try await render.exporter(to: temporary, audioFile: audioFile)
                    try Task.checkCancellation()
                    session = job
                    let monitor = Task {
                        while !Task.isCancelled && session === job {
                            exportProgress = Double(job.progress)
                            try? await Task.sleep(for: .milliseconds(100))
                        }
                    }
                    await job.export()
                    monitor.cancel()
                    guard !Task.isCancelled, session === job else { return }
                    endBackgroundTask()
                    guard job.status == .completed else { throw job.error ?? MediaError.render }
                    let manager = FileManager.default
                    if manager.fileExists(atPath: output.path) {
                        _ = try manager.replaceItemAt(output, withItemAt: temporary)
                    } else {
                        try manager.moveItem(at: temporary, to: output)
                    }
                    exported = output
                    exports += 1
                    publish()
                } catch {
                    guard !Task.isCancelled else { return }
                    cancelExport()
                    errorMessage = error.localizedDescription
                }
                session = nil
                rendering = nil
            }
        } catch { errorMessage = error.localizedDescription }
    }

    private func endBackgroundTask() {
        guard background != .invalid else { return }
        UIApplication.shared.endBackgroundTask(background)
        background = .invalid
    }

    func cancelExport() {
        rendering?.cancel()
        rendering = nil
        endBackgroundTask()
        session?.cancelExport()
        session = nil
        showExport = false
        exported = nil
        publish()
    }

    func save() {
        guard let exported, !saving, !saved else { return }
        saving = true
        Task {
            defer { saving = false }
            do {
                let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
                guard status == .authorized || status == .limited else { throw MediaError.save }
                try await Task.detached(priority: .userInitiated) {
                    var created = false
                    try PHPhotoLibrary.shared().performChangesAndWait {
                        created = PHAssetChangeRequest.creationRequestForAssetFromVideo(atFileURL: exported) != nil
                    }
                    guard created else { throw MediaError.photoCreation }
                }.value
                saved = true
                errorMessage = nil
            } catch { errorMessage = error.localizedDescription }
        }
    }
}
