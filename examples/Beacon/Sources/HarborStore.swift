import Foundation
import SwiftUI
import os

@MainActor
final class HarborStore: ObservableObject {
    @Published var route = "coast" {
        didSet {
            #if DEBUG && targetEnvironment(simulator)
            if route != oldValue { runtime.publish() }
            #endif
        }
    }
    @Published var saved = UserDefaults.standard.bool(forKey: "saved")
    @Published var forecast = "clear"
    @Published var alias: String?
    @Published var note = ""
    private let log = Logger(subsystem: "dev.simharbor.Beacon", category: "travel")
    #if DEBUG && targetEnvironment(simulator)
    let runtime = RuntimeKit()
    #endif

    init() {
        #if DEBUG && targetEnvironment(simulator)
        runtime.observeRoute(identifiers: ["coast", "journal"]) { [weak self] in self?.route }
        runtime.observeLogin(aliases: ["guest", "guide"]) { [weak self] in
            let alias = self?.alias
            return (alias == nil ? .signedOut : .signedIn, alias)
        }
        runtime.observeStorage("saved", as: .boolean) { .boolean(UserDefaults.standard.bool(forKey: "saved")) }
        runtime.observeStorage("forecast", as: .symbol(["clear", "error", "timeout"])) { [weak self] in
            self.map { .symbol($0.forecast) }
        }
        runtime.registerLog("place.saved", fields: ["saved": .boolean])
        runtime.registerEndpoint("forecast", successBody: Data("clear".utf8))
        runtime.registerAction("refresh") { [weak self] _ in self?.refresh() }
        runtime.registerAction("login", arguments: ["alias": ["guest", "guide"]]) { [weak self] args in
            self?.alias = args["alias"]
        }
        runtime.registerAction("open", arguments: ["page": ["coast", "journal"]]) { [weak self] args in
            if let page = args["page"] { self?.route = page }
        }
        runtime.registerReset { [weak self] in
            self?.alias = nil
            self?.route = "coast"
            self?.forecast = "clear"
            self?.note = ""
            self?.setSaved(false)
        }
        runtime.captureNetwork()
        do { try runtime.startIfEnabled() } catch { log.error("Could not start the test bridge") }
        AppLoopGATT.start()
        #endif
        log.notice("Beacon ready")
    }

    func setSaved(_ value: Bool) {
        saved = value
        UserDefaults.standard.set(value, forKey: "saved")
        #if DEBUG && targetEnvironment(simulator)
        runtime.log("place.saved", fields: ["saved": .boolean(value)])
        #endif
        log.notice("Bookmark changed to \(value, privacy: .public)")
    }

    func refresh() {
        #if DEBUG && targetEnvironment(simulator)
        switch runtime.response(for: "forecast") {
        case .response(let status, _): forecast = status == 200 ? "clear" : "error"
        case .timeout: forecast = "timeout"
        case .denied: forecast = "clear" // Use the offline fixture outside mock scenarios.
        }
        runtime.publish()
        #else
        forecast = "clear"
        #endif
        log.notice("Forecast refreshed")
    }
}
