import SwiftUI

@MainActor
final class Counter: ObservableObject {
    @Published private(set) var value = UserDefaults.standard.integer(forKey: "count")

    #if DEBUG && targetEnvironment(simulator)
    let runtime = RuntimeKit()
    #endif

    init() {
        #if DEBUG && targetEnvironment(simulator)
        runtime.observeRoute(identifiers: ["home"]) { "home" }
        runtime.observeStorage("count", as: .integer) { [weak self] in self.map { .integer($0.value) } }
        runtime.registerAction("increment") { [weak self] _ in self?.increment() }
        runtime.registerReset { [weak self] in self?.set(0) }
        runtime.captureNetwork()
        do { try runtime.startIfEnabled() } catch { print("Runtime unavailable") }
        #endif
    }

    func increment() { set(value + 1) }

    func set(_ number: Int) {
        value = number
        UserDefaults.standard.set(value, forKey: "count")
        #if DEBUG && targetEnvironment(simulator)
        runtime.publish()
        #endif
    }
}

@main
struct CounterDemo: App {
    @StateObject private var counter = Counter()

    var body: some Scene {
        WindowGroup {
            VStack(spacing: 20) {
                HStack {
                    Image(systemName: "square.stack.3d.up.fill").foregroundStyle(.indigo)
                    Text("__APP__").font(.title2.bold())
                    Spacer()
                    Button("Reset") { counter.set(0) }
                        .accessibilityIdentifier("count.reset")
                }
                Spacer()
                Text("COUNT").font(.caption.bold()).tracking(3).foregroundStyle(.secondary)
                Text(String(counter.value))
                    .font(.system(size: 112, weight: .medium, design: .rounded))
                    .monospacedDigit().minimumScaleFactor(0.35).lineLimit(1)
                    .accessibilityIdentifier("count.value")
                Spacer()
                Button(action: counter.increment) {
                    Label("Add one", systemImage: "plus").font(.headline)
                        .frame(maxWidth: .infinity).padding(.vertical, 10)
                }
                .buttonStyle(.borderedProminent).accessibilityIdentifier("count.add")
            }
            .frame(maxWidth: 500).padding(28).tint(.indigo)
        }
    }
}
