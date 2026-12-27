import SwiftUI
import WebKit

@main
struct __APP__App: App {
    var body: some Scene {
        WindowGroup {
            OfflinePage()
                .background(Color(red: 247 / 255, green: 247 / 255, blue: 242 / 255).ignoresSafeArea())
                .preferredColorScheme(.light)
        }
    }
}

struct OfflinePage: UIViewRepresentable {
    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate {
        let entry: URL
        #if DEBUG && targetEnvironment(simulator)
        private let runtime = RuntimeKit()
        private var changes: NSKeyValueObservation?
        #endif

        init(entry: URL) {
            self.entry = entry
            super.init()
        }

        func observe(_ view: WKWebView) {
            #if DEBUG && targetEnvironment(simulator)
            // Restrict the testing bridge to numeric facts from the visible page.
            var values: [String: Int] = [:]
            changes = view.observe(\.title, options: [.new, .initial]) { [weak runtime] web, _ in
                defer { MainActor.assumeIsolated { runtime?.publish() } }
                let fields = (web.title ?? "").split(separator: "|")
                guard fields.count == 3, fields[0] == "Ledger",
                      let cents = Int(fields[1]), let count = Int(fields[2]) else {
                    values = [:]
                    return
                }
                values = ["cents": cents, "entries": count]
            }
            for key in ["cents", "entries"] {
                runtime.observeStorage(key, as: .integer) { values[key].map { .integer($0) } }
            }
            runtime.captureNetwork()
            do { try runtime.startIfEnabled() } catch { print(error.localizedDescription) }
            #endif
        }

        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            let local = action.request.url?.standardizedFileURL == entry.standardizedFileURL
            decisionHandler(local && action.targetFrame?.isMainFrame == true ? .allow : .cancel)
        }
    }

    func makeCoordinator() -> Coordinator {
        guard let page = Bundle.main.url(forResource: "index", withExtension: "html") else {
            preconditionFailure("Missing the shared page. Run harbor trio sync and rebuild.")
        }
        return Coordinator(entry: page)
    }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.scrollView.contentInsetAdjustmentBehavior = .never
        view.scrollView.bounces = false
        view.isOpaque = false
        view.accessibilityIdentifier = "trio.web"
        view.navigationDelegate = context.coordinator
        context.coordinator.observe(view)
        let entry = context.coordinator.entry
        view.loadFileURL(entry, allowingReadAccessTo: entry)
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {}
}
