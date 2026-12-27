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
                card.bounds.size = CGSize(width: card === sheet ? 176 : 72, height: 40)
                card.isOpaque = false
                card.layer.cornerRadius = 12
                addSubview(card)
            }
        }

        required init?(coder: NSCoder) { nil }

        override func layoutSubviews() {
            super.layoutSubviews()
            let y = bounds.midY - 80
            sheet.center = CGPoint(x: bounds.midX, y: y)
            first.center = CGPoint(x: bounds.midX - 48, y: y)
            second.center = CGPoint(x: bounds.midX + 48, y: y)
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
            backgroundColor = UIColor(red: 242/255, green: 246/255, blue: 252/255, alpha: 1)
            for card in scene.hasPrefix("pair") ? [first, second] : [sheet] {
                card.backgroundColor = card === second
                    ? UIColor(red: 13/255, green: 148/255, blue: 136/255, alpha: 1)
                    : UIColor(red: 37/255, green: 99/255, blue: 235/255, alpha: 1)
                let dot = CALayer()
                dot.bounds.size = CGSize(width: 12, height: 12)
                dot.position = CGPoint(x: card.bounds.midX, y: card.bounds.midY)
                dot.backgroundColor = UIColor.white.cgColor
                dot.cornerRadius = 6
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
                move(second, at: start, quadratic: scene == "pair-drift")
            } else {
                move(sheet, at: start, reverse: scene == "sheet-wrong-way")
            }
            CATransaction.commit()
            CATransaction.flush()
        }

        private func move(_ card: UIView, at start: CFTimeInterval, reverse: Bool = false, quadratic: Bool = false) {
            let animation = CAKeyframeAnimation(keyPath: "transform.translation.y")
            animation.beginTime = card.layer.convertTime(start, from: nil)
            animation.fillMode = .backwards
            animation.duration = 0.8
            animation.values = reverse ? [0, -20, 160] : [0, 160]
            animation.keyTimes = reverse ? [0, 0.2, 1] : [0, 1]
            let linear = CAMediaTimingFunction(name: .linear)
            // With x(t) = t and y(t) = t² the moving pair has a peak separation of 40 pt.
            let square = CAMediaTimingFunction(controlPoints: 1.0 / 3, 0, 2.0 / 3, 1.0 / 3)
            animation.timingFunctions = reverse ? [linear, linear] : [quadratic ? square : linear]
            card.layer.transform = CATransform3DMakeTranslation(0, 160, 0)
            card.layer.add(animation, forKey: "motion")
        }
    }
}
#endif
