import SwiftUI

@main
struct __APP__App: App {
    #if DEBUG && targetEnvironment(simulator)
    private let runtime = RuntimeKit()

    init() {
        runtime.observeRoute(identifiers: ["home"]) { "home" }
        runtime.captureNetwork()
        do { try runtime.startIfEnabled() } catch { print("Runtime unavailable") }
    }
    #endif

    var body: some Scene {
        WindowGroup {
            Text("__APP__")
                .accessibilityIdentifier("app.placeholder")
        }
    }
}
