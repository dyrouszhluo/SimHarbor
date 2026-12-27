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
        let scenes: Set<String> = ["sheet", "sheet-wrong-way", "pair", "pair-drift"]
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

    private final class Stage: UIView {
        private let sheet = UIView()
        private let first = UIView()
        private let second = UIView()
        @Published private(set) var prepared: String?
        private var played = false

        override init(frame: CGRect) {
            super.init(frame: frame)
            isUserInteractionEnabled = false
            accessibilityElementsHidden = true
            accessibilityElements = []
            isOpaque = false
            for (card, name) in [(sheet, "lab-sheet"), (first, "lab-pair-a"), (second, "lab-pair-b")] {
                card.accessibilityIdentifier = name
                card.isAccessibilityElement = false
                card.accessibilityElementsHidden = true
                card.bounds.size = CGSize(width: card === sheet ? MotionSpec.cardWidth : MotionSpec.pairWidth, height: MotionSpec.height)
                card.isOpaque = false
                card.layer.cornerRadius = MotionSpec.radius
                addSubview(card)
            }
        }

        required init?(coder: NSCoder) { nil }

        override func layoutSubviews() {
            super.layoutSubviews()
            let y = bounds.midY - MotionSpec.travel / 2
            let half = (MotionSpec.pairWidth + MotionSpec.pairGap) / 2
            sheet.center = CGPoint(x: bounds.midX, y: y)
            first.center = CGPoint(x: bounds.midX - half, y: y)
            second.center = CGPoint(x: bounds.midX + half, y: y)
        }

        func reset() {
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            backgroundColor = .clear
            for card in [sheet, first, second] {
                card.layer.removeAnimation(forKey: "motion")
                card.layer.transform = CATransform3DIdentity
                card.layer.sublayers?.forEach { $0.removeFromSuperlayer() }
                card.backgroundColor = .clear
            }
            prepared = nil
            played = false
            CATransaction.commit()
        }

        func prepare(_ scene: String) {
            reset()
            prepared = scene
            backgroundColor = MotionSpec.background
            for card in scene.hasPrefix("pair") ? [first, second] : [sheet] {
                card.backgroundColor = card === second
                    ? MotionSpec.secondary
                    : MotionSpec.primary
                let dot = CALayer()
                dot.bounds.size = CGSize(width: MotionSpec.dot, height: MotionSpec.dot)
                dot.position = CGPoint(x: card.bounds.midX, y: card.bounds.midY)
                dot.backgroundColor = UIColor.white.cgColor
                dot.cornerRadius = MotionSpec.dot / 2
                card.layer.addSublayer(dot)
            }
            CATransaction.flush()
        }

        func animate(_ scene: String) throws {
            guard !played else { throw LabError.notReady }
            if prepared != scene { prepare(scene) }
            played = true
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
