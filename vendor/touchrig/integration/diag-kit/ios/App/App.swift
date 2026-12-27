import DiagKit
import SwiftUI

// The buttons are UIKit on purpose: `session tap` sees UIKit views, not SwiftUI's accessibility elements.
@main
struct DiagLabApp: App {
    init() {
        do { try DiagKit.start() } catch { print("DiagKit: \(error)") }
        DiagKit.log(.info, "lab", "launched")
        // For relaunch checks without UI automation: SIMCTL_CHILD_DIAGLAB_CRASH=1 xcrun simctl launch …
        if ProcessInfo.processInfo.environment["DIAGLAB_CRASH"] != nil {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
                DiagKit.log(.info, "lab", "crash button")
                crashNow(Int("x"))
            }
        }
    }

    var body: some Scene {
        WindowGroup { Lab() }
    }
}

struct Lab: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> LabController { LabController() }
    func updateUIViewController(_ controller: LabController, context: Context) {}
}

final class LabController: UIViewController {
    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        let stack = UIStackView(arrangedSubviews: [
            button("log", "Log") {
                DiagKit.log(.info, "lab", "log button", fields: ["token": "abc", "n": 1])
                DiagKit.event("tap_log")
            },
            button("crash", "Crash") {
                DiagKit.log(.info, "lab", "crash button")
                crashNow(Int("x"))
            },
            button("nonfatal", "Non-fatal") { DiagKit.record(error: LabError.expected) },
        ])
        stack.axis = .vertical
        stack.spacing = 32
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: view.centerYAnchor),
        ])
    }

    private func button(_ id: String, _ title: String, _ action: @escaping () -> Void) -> UIButton {
        let button = UIButton(type: .system, primaryAction: UIAction(title: title) { _ in action() })
        button.accessibilityIdentifier = id
        return button
    }
}

enum LabError: Error { case expected }
