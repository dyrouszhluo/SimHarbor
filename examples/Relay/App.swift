import SwiftUI
import UserNotifications

/// No registration for remote notifications. Simulator injects the fixture locally.
final class Alerts: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate, ObservableObject {
    @Published var permission = "Checking"
    @Published var received: String?
    @Published var opened: String?
    @Published var carousel: String?
    @Published var refreshes = 0

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        #if DEBUG && targetEnvironment(simulator)
        // Keep a live app observer. Darwin state ceases to exist with its last listener.
        CFNotificationCenterAddObserver(CFNotificationCenterGetDarwinNotifyCenter(),
            Unmanaged.passUnretained(self).toOpaque(), { _, observer, _, _, _ in
                guard let observer else { return }
                let alerts = Unmanaged<Alerts>.fromOpaque(observer).takeUnretainedValue()
                DispatchQueue.main.async { alerts.refreshes += 1 }
            }, "dev.simharbor.Relay.refresh" as CFString, nil, .deliverImmediately)
        #endif
        return true
    }

    deinit {
        CFNotificationCenterRemoveEveryObserver(CFNotificationCenterGetDarwinNotifyCenter(),
            Unmanaged.passUnretained(self).toOpaque())
    }

    @MainActor
    func refresh() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        switch settings.authorizationStatus {
        case .notDetermined: permission = "Off"
        case .authorized: permission = settings.alertSetting == .enabled ? "On" : "Alerts disabled"
        default: permission = "Check Settings"
        }
    }

    @MainActor
    func request() async {
        do {
            let granted = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .badge])
            permission = granted ? "On" : "Check Settings"
            await refresh()
        } catch {
            permission = "Request failed"
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        let content = notification.request.content
        DispatchQueue.main.async {
            self.received = content.title
            self.opened = nil
            self.carousel = nil
        }
        done([.banner, .list])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier else { done(); return }
        let content = response.notification.request.content
        DispatchQueue.main.async {
            self.opened = content.title
            self.carousel = nil
            if content.userInfo["flight"] as? String == "RL204",
               let belt = content.userInfo["carousel"] as? String,
               belt.range(of: #"^[A-Z][0-9]{1,2}$"#, options: .regularExpression) != nil {
                self.carousel = belt
            }
            done()
        }
    }
}

@main
struct RelayApp: App {
    @UIApplicationDelegateAdaptor(Alerts.self) private var alerts
    var body: some Scene { WindowGroup { Arrivals(alerts: alerts) } }
}

struct Arrivals: View {
    @ObservedObject var alerts: Alerts
    @Environment(\.scenePhase) private var phase
    private let navy = Color(red: 0.03, green: 0.13, blue: 0.20)
    private let mint = Color(red: 0.58, green: 0.94, blue: 0.83)

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                Label("Relay", systemImage: "paperplane.fill")
                    .font(.title.bold()).foregroundStyle(mint)
                VStack(alignment: .leading, spacing: 18) {
                    Text("RL204    /    ARRIVALS").font(.caption.monospaced().bold())
                    HStack {
                        Text("SFO").fixedSize()
                        Rectangle().frame(height: 1)
                        Image(systemName: "airplane").font(.title2)
                        Rectangle().frame(height: 1)
                        Text("SEA").fixedSize()
                    }.font(.title.bold()).dynamicTypeSize(...DynamicTypeSize.xxLarge)
                    Divider()
                    Label("Baggage claim", systemImage: "suitcase.rolling.fill").font(.headline)
                    if let belt = alerts.carousel {
                        Text("Carousel " + belt).font(.largeTitle.bold()).accessibilityIdentifier("bag.destination")
                    } else {
                        Text(alerts.opened == nil ? "Waiting for an assignment" : "No update for this flight")
                            .accessibilityIdentifier("bag.pending")
                    }
                }
                .padding(24).foregroundStyle(navy).background(mint, in: RoundedRectangle(cornerRadius: 22))
                VStack(alignment: .leading, spacing: 14) {
                    HStack {
                        Label("Flight alerts", systemImage: "bell.badge")
                        Spacer()
                        Text(alerts.permission).foregroundStyle(mint).accessibilityIdentifier("alerts.status")
                    }.font(.headline)
                    if alerts.permission == "Off" || alerts.permission == "Checking" {
                        Button("Enable notifications") { Task { await alerts.request() } }
                            .buttonStyle(.borderedProminent).tint(mint).foregroundStyle(navy)
                            .accessibilityIdentifier("alerts.enable")
                    } else if alerts.permission == "On" {
                        Text("Tap the notification banner to see your carousel.").foregroundStyle(.secondary)
                    }
                    Divider()
                    Text("RECEIVED").font(.caption.monospaced()).foregroundStyle(mint)
                    Text(alerts.received ?? "Waiting for an alert").accessibilityIdentifier("alerts.received")
                    Text("OPENED").font(.caption.monospaced()).foregroundStyle(mint)
                    Text(alerts.opened ?? "No alert opened").accessibilityIdentifier("alerts.opened")
                    if alerts.refreshes > 0 {
                        Text("Refresh signals: \(alerts.refreshes)").accessibilityIdentifier("signals.count")
                    }
                }
                .padding(.horizontal, 6)
            }
            .frame(maxWidth: 540).padding(24)
        }
        .frame(maxWidth: .infinity).background(navy.ignoresSafeArea()).preferredColorScheme(.dark)
        .task { await alerts.refresh() }
        .onChange(of: phase) { _, next in
            if next == .active { Task { await alerts.refresh() } }
        }
    }
}
