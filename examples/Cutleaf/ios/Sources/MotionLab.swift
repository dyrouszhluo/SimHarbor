#if DEBUG && targetEnvironment(simulator)
import SwiftUI
import UIKit

/// The overlay stays attached so Watch can also start before the stage is prepared.
@MainActor
struct MotionLab: UIViewRepresentable {
    private let stage = Stage(frame: .zero)

    func makeUIView(context: Context) -> UIView { stage }
    func updateUIView(_ view: UIView, context: Context) {}

    struct Overlay: ViewModifier {
        let lab: MotionLab?
        @State private var presented = false

        func body(content: Content) -> some View {
            content.overlay {
                if let lab {
                    lab.ignoresSafeArea().allowsHitTesting(false).accessibilityHidden(true)
                        .onReceive(lab.stage.$prepared) { presented = $0 != nil }
                }
            }
            .statusBarHidden(presented)
            .persistentSystemOverlays(presented ? .hidden : .automatic)
        }
    }

    func register(in runtime: RuntimeKit) {
        runtime.registerAction("resetMotion") { [weak stage] _ in stage?.reset() }
        runtime.registerAction("markMotionEnd") { [weak stage] _ in
            guard let stage, stage.prepared != nil else { throw LabError.notReady }
            stage.markEnd()
        }
        runtime.registerAction("animateLayerPair") { [weak stage, weak runtime] _ in
            guard let stage, let clock = runtime?.watchClock else { throw LabError.notReady }
            try stage.animatePair(clock: clock)
        }
        let scenes: Set<String> = [
            "sheet", "sheet-wrong-way", "pair", "pair-drift", "system-scroll", "fitted-scroll", "linear-scroll",
            "paired-scroll"
        ]
        runtime.registerAction("prepareMotion", arguments: ["scene": scenes]) { [weak stage] args in
            guard let stage, let scene = args["scene"], stage.window != nil else { throw LabError.notReady }
            stage.prepare(scene)
        }
        runtime.registerAction("animate", arguments: ["scene": scenes]) { [weak stage] args in
            guard let stage, let scene = args["scene"], stage.window != nil else { throw LabError.notReady }
            try stage.animate(scene)
        }
    }

    func reset() { stage.reset() }

    private enum LabError: Error { case notReady }

    /// Only a numeric, uniformly sampled function is accepted. The playback app
    /// never reads the reference recording or evaluates generated source code.
    private struct Playback: Decodable {
        let format: String
        let durationMs: Double
        let progress: [Double]

        static func read() throws -> Playback {
            let url = URL.documentsDirectory.appendingPathComponent("SimHarborMotion.json")
            let info = try url.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey, .isSymbolicLinkKey])
            guard info.isRegularFile == true, info.isSymbolicLink != true,
                  let size = info.fileSize, (1...16384).contains(size) else { throw LabError.notReady }
            let curve = try JSONDecoder().decode(Playback.self, from: Data(contentsOf: url))
            guard curve.format == "simharbor-playback/v1", (50...5000).contains(curve.durationMs),
                  (2...601).contains(curve.progress.count), curve.progress.first == 0, curve.progress.last == 1,
                  curve.progress.allSatisfy({ (-1...2).contains($0) }) else { throw LabError.notReady }
            return curve
        }
    }

    private final class Stage: UIView {
        private let scroll = UIScrollView()
        private let sheet = UIView()
        private let replica = UIView()
        private let first = UIView()
        private let second = UIView()
        private let endMark = UIView()
        @Published private(set) var prepared: String?
        private var played = false
        private var driver: CADisplayLink?
        private var preparedAt: CFTimeInterval = 0
        private var replayY: CGFloat = 0
        private var layerProbe: MotionLayerProbe?
        private var armed: CFTimeInterval?
        private var started: CFTimeInterval?
        private var curve: Playback?

        override init(frame: CGRect) {
            super.init(frame: frame)
            isUserInteractionEnabled = false
            accessibilityElementsHidden = true
            accessibilityElements = []
            isOpaque = false
            scroll.showsVerticalScrollIndicator = false
            scroll.showsHorizontalScrollIndicator = false
            scroll.contentInsetAdjustmentBehavior = .never
            scroll.isHidden = true
            addSubview(scroll)
            for (card, name) in [(sheet, "lab-sheet"), (first, "lab-pair-a"), (second, "lab-pair-b"),
                                 (replica, "lab-replay")] {
                card.accessibilityIdentifier = name
                card.isAccessibilityElement = false
                card.accessibilityElementsHidden = true
                card.bounds.size = CGSize(width: card === sheet || card === replica ? MotionSpec.cardWidth : MotionSpec.pairWidth, height: MotionSpec.height)
                card.isHidden = true
                card.isOpaque = false
                card.layer.cornerRadius = MotionSpec.radius
                addSubview(card)
            }
        }

        required init?(coder: NSCoder) { nil }

        override func layoutSubviews() {
            super.layoutSubviews()
            let scrolling = prepared?.hasSuffix("-scroll") == true
            let y = bounds.midY - (scrolling ? 80 : MotionSpec.travel / 2)
            let half = (MotionSpec.pairWidth + MotionSpec.pairGap) / 2
            if scroll.frame != bounds { scroll.frame = bounds }
            let content = CGSize(width: bounds.width, height: bounds.height + 160)
            if scroll.contentSize != content { scroll.contentSize = content }
            let scale = window?.windowScene?.screen.scale ?? 1
            let left = (bounds.width / 4 * scale).rounded() / scale
            sheet.center = CGPoint(x: prepared == "paired-scroll" ? left : bounds.midX,
                                   y: scrolling ? y + 160 : y)
            replica.center = CGPoint(x: left + bounds.width / 2, y: y + 160 + replayY)
            first.center = CGPoint(x: bounds.midX - half, y: y)
            second.center = CGPoint(x: bounds.midX + half, y: y)
        }

        func reset() {
            stopDriver()
            replayY = 0
            endMark.removeFromSuperview()
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            backgroundColor = .clear
            scroll.setContentOffset(.zero, animated: false)
            scroll.isHidden = true
            if sheet.superview !== self { addSubview(sheet) }
            for card in [sheet, first, second, replica] {
                card.isHidden = true
                card.layer.removeAnimation(forKey: "motion")
                card.layer.transform = CATransform3DIdentity
                card.layer.sublayers?.forEach { $0.removeFromSuperlayer() }
                card.backgroundColor = .clear
            }
            prepared = nil
            played = false
            setNeedsLayout()
            CATransaction.commit()
        }

        func markEnd() {
            // Simulator video omits unchanged frames. In the optional screen
            // pass, produce one additional real refresh well after the motion,
            // outside the center crop, without touching the measured card.
            endMark.backgroundColor = UIColor(red: 13/255, green: 148/255, blue: 136/255, alpha: 1)
            endMark.frame = CGRect(x: bounds.maxX - 28, y: 72, width: 8, height: 8)
            endMark.layer.cornerRadius = 4
            addSubview(endMark)
        }

        func prepare(_ scene: String) {
            reset()
            prepared = scene
            if scene == "system-scroll" || scene == "paired-scroll" {
                scroll.isHidden = false
                scroll.addSubview(sheet)
            }
            let marker = scene.hasSuffix("-scroll")
            sheet.bounds.size = marker ? CGSize(width: 176, height: 40) : CGSize(width: MotionSpec.cardWidth, height: MotionSpec.height)
            if marker { replica.bounds.size = sheet.bounds.size }
            setNeedsLayout()
            layoutIfNeeded()
            backgroundColor = marker ? UIColor(red: 242/255, green: 246/255, blue: 252/255, alpha: 1) : MotionSpec.background
            let cards = scene == "paired-scroll" ? [sheet, replica] : scene.hasPrefix("pair") ? [first, second] : [sheet]
            for card in cards {
                card.isHidden = false
                // The screen tracker uses a fixed calibration marker, independent of the design spec.
                card.layer.cornerRadius = marker ? 12 : MotionSpec.radius
                card.backgroundColor = marker ? UIColor(red: 37/255, green: 99/255, blue: 235/255, alpha: 1)
                    : (card === second ? MotionSpec.secondary : MotionSpec.primary)
                let dotSize: CGFloat = marker ? 12 : MotionSpec.dot
                let dot = CALayer()
                dot.bounds.size = CGSize(width: dotSize, height: dotSize)
                dot.position = CGPoint(x: card.bounds.midX, y: card.bounds.midY)
                dot.backgroundColor = UIColor.white.cgColor
                dot.cornerRadius = dotSize / 2
                card.layer.addSublayer(dot)
            }
            // Start the link during the stationary pre-roll. A cold link can
            // deliver its first callback in a different refresh phase.
            if scene == "paired-scroll" {
                preparedAt = CACurrentMediaTime()
                startDriver()
            }
            CATransaction.flush()
        }

        func animatePair(clock: (id: String, origin: CFTimeInterval)) throws {
            guard prepared == "paired-scroll", window != nil else { throw LabError.notReady }
            try animate("paired-scroll")
            layerProbe = MotionLayerProbe(clock: clock)
        }

        func animate(_ scene: String) throws {
            guard !played else { throw LabError.notReady }
            if prepared != scene { prepare(scene) }
            let playback = scene == "fitted-scroll" || scene == "paired-scroll" ? try Playback.read() : nil
            if scene == "paired-scroll" && bounds.width < 352 { throw LabError.notReady }
            played = true
            if scene == "system-scroll" {
                // The reference has no supplied duration, timing function or keyframes.
                scroll.setContentOffset(CGPoint(x: 0, y: 160), animated: true)
                return
            }
            if scene.hasSuffix("-scroll") {
                // Start on an actual display phase. A wall-clock start can fall
                // between refreshes and shift a short replay by nearly a frame.
                // The control uses the same duration and travel as the learned
                // motion. Without a table it still works as a standalone preset.
                curve = playback ?? Playback(format: "simharbor-playback/v1",
                                             durationMs: (try? Playback.read().durationMs) ?? 300, progress: [0, 1])
                startDriver()
                return
            }
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            // Commit both cards before their shared first display tick. Backwards
            // fill keeps the presentation at the start while the model is already final.
            let start = CACurrentMediaTime() + 0.06
            if scene.hasPrefix("pair") {
                move(first, at: start)
                move(second, at: start, quadratic: scene == "pair-drift" ? MotionSpec.pairLagEasingQuadratic : MotionSpec.easingQuadratic)
            } else {
                move(sheet, at: start, reverse: scene == "sheet-wrong-way")
            }
            CATransaction.commit()
            CATransaction.flush()
        }

        private func startDriver() {
            guard driver == nil else { return }
            let link = CADisplayLink(target: self, selector: #selector(step(_:)))
            driver = link
            link.add(to: .main, forMode: .common)
        }

        private func stopDriver() {
            driver?.invalidate()
            driver = nil
            armed = nil
            started = nil
            curve = nil
            layerProbe = nil
        }

        @objc private func step(_ link: CADisplayLink) {
            guard window != nil else { return stopDriver() }
            guard let curve else {
                // A cancelled test may never issue animate after prepare.
                if CACurrentMediaTime() - preparedAt > 15 { stopDriver() }
                return
            }
            // Share only the start signal. The replica never consults scroll
            // position. Both cards will be measured in the same video frame.
            let paired = prepared == "paired-scroll"
            if paired && started == nil {
                if armed == nil {
                    // Use a separate main-loop turn so drawing a diagnostic
                    // frame is outside the shared start signal. If the next
                    // boundary is imminent, leave both controls at rest.
                    let now = CACurrentMediaTime()
                    let period = link.targetTimestamp - link.timestamp
                    let deadline = link.targetTimestamp - now >= period / 2
                        ? link.targetTimestamp : link.targetTimestamp + period
                    armed = deadline
                    DispatchQueue.main.asyncAfter(deadline: .now() + max(0, deadline - now)) { [weak self] in
                        guard let self, self.armed == deadline, self.prepared == "paired-scroll" else { return }
                        self.scroll.setContentOffset(CGPoint(x: 0, y: 160), animated: true)
                        // On this simulator UIKit establishes the first
                        // stationary pose on the next refresh. The immutable
                        // curve starts there, even if a later frame is late.
                        self.started = deadline + period
                    }
                }
                return
            }
            let start = started ?? link.targetTimestamp
            started = start
            // Capture from the actual first presentation of the stationary
            // pose. A raster pass during arming can delay UIKit's first tick.
            // The independent Watch recording checks both endpoints and every
            // motion tick. A missed start cannot be treated as a match.
            if link.timestamp >= start - (link.targetTimestamp - link.timestamp) / 2 {
                layerProbe?.capture(self, at: link.timestamp)
            }
            let t = max(0, min(1, (link.targetTimestamp - start) * 1000 / curve.durationMs))
            let x = t * Double(curve.progress.count - 1)
            let i = min(Int(x), curve.progress.count - 2)
            let value = curve.progress[i] + (x - Double(i)) * (curve.progress[i + 1] - curve.progress[i])
            let scale = window?.windowScene?.screen.scale ?? 1
            let y = (CGFloat(-160 * value) * scale).rounded() / scale
            UIView.performWithoutAnimation {
                if paired {
                    replayY = y
                    replica.center.y = bounds.midY + 80 + replayY
                } else {
                    sheet.transform = CGAffineTransform(translationX: 0, y: y)
                }
            }
            if t >= 1, layerProbe?.finish() ?? true { stopDriver() }
        }

        private func move(_ card: UIView, at start: CFTimeInterval, reverse: Bool = false, quadratic: Bool = MotionSpec.easingQuadratic) {
            let animation = CAKeyframeAnimation(keyPath: "transform.translation.y")
            animation.beginTime = card.layer.convertTime(start, from: nil)
            animation.fillMode = .backwards
            animation.duration = Double(MotionSpec.durationMs) / 1000
            animation.values = reverse ? [0, MotionSpec.reverseY, MotionSpec.travel] : [0, MotionSpec.travel]
            animation.keyTimes = reverse ? [0, NSNumber(value: MotionSpec.reverseAt), 1] : [0, 1]
            let linear = CAMediaTimingFunction(name: .linear)
            // With x(t) = t and y(t) = t² the moving pair has a peak separation of 40 pt.
            let square = CAMediaTimingFunction(controlPoints: 1.0 / 3, 0, 2.0 / 3, 1.0 / 3)
            animation.timingFunctions = reverse ? [linear, linear] : [quadratic ? square : linear]
            card.layer.transform = CATransform3DMakeTranslation(0, MotionSpec.travel, 0)
            card.layer.add(animation, forKey: "motion")
        }
    }
}
#endif
