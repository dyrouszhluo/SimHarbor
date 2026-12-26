// The loopback Channel is from TouchRig 3.3.4 (MIT). See THIRD_PARTY.md.
import Darwin
import Foundation
import XCTest

private enum ChannelError: Error {
    case invalidConfiguration
    case socketFailure
    case oversizedMessage
}

private struct Channel {
    let socket: Int32

    init(port: UInt16) throws {
        socket = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        guard socket >= 0 else { throw ChannelError.socketFailure }

        var suppressSignal: Int32 = 1
        setsockopt(socket, SOL_SOCKET, SO_NOSIGPIPE, &suppressSignal,
                   socklen_t(MemoryLayout.size(ofValue: suppressSignal)))
        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = port.bigEndian
        address.sin_addr = in_addr(s_addr: INADDR_LOOPBACK.bigEndian)
        let result = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(socket, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard result == 0 else {
            Darwin.close(socket)
            throw ChannelError.socketFailure
        }
    }

    func send(_ data: Data) throws {
        var line = data
        line.append(0x0A)
        try line.withUnsafeBytes { bytes in
            guard let base = bytes.baseAddress else { throw ChannelError.socketFailure }
            var offset = 0
            while offset < bytes.count {
                let written = Darwin.write(socket, base.advanced(by: offset), bytes.count - offset)
                guard written > 0 else { throw ChannelError.socketFailure }
                offset += written
            }
        }
    }

    func read() throws -> Data? {
        var line = Data()
        while line.count < 16384 {
            var byte: UInt8 = 0
            let count = Darwin.read(socket, &byte, 1)
            if count == 0 { return nil }
            guard count > 0 else { throw ChannelError.socketFailure }
            if byte == 0x0A { return line }
            line.append(byte)
        }
        throw ChannelError.oversizedMessage
    }
}


private struct Command: Decodable {
    let action: String
    let decision: String?
    let title: String?
    let appName: String?
    let target: String?
    let label: String?
    let text: String?
    let direction: String?
    let x: Double?
    let y: Double?
    let endX: Double?
    let endY: Double?
}

private typealias Record = [String: Any]

private func rect(_ frame: CGRect) -> [Double] {
    [frame.minX, frame.minY, frame.width, frame.height].map { $0.isFinite ? Double($0) : 0 }
}

private func role(_ kind: XCUIElement.ElementType) -> String {
    switch kind {
    case .application: return "Application"
    case .window: return "Window"
    case .button: return "Button"
    case .staticText: return "Text"
    case .image: return "Image"
    case .textField: return "TextField"
    case .secureTextField: return "SecureTextField"
    case .textView: return "TextView"
    case .searchField: return "SearchField"
    case .table: return "Table"
    case .cell: return "Cell"
    case .collectionView: return "Collection"
    case .scrollView: return "ScrollView"
    case .tabBar: return "TabBar"
    case .navigationBar: return "NavigationBar"
    case .switch: return "Switch"
    case .slider: return "Slider"
    case .link: return "Link"
    case .keyboard: return "Keyboard"
    case .key: return "Key"
    case .alert: return "Alert"
    case .sheet: return "Sheet"
    case .webView: return "WebView"
    default: return "Other"
    }
}

final class HarborUITests: XCTestCase {
    private var issue = false
    override func record(_ value: XCTIssue) {
        issue = true
        super.record(value)
    }

    @MainActor
    func testBridge() throws {
        let env = ProcessInfo.processInfo.environment
        guard let token = env["HARBOR_TOKEN"], let bundle = env["HARBOR_BUNDLE"],
              let raw = env["HARBOR_PORT"], let port = UInt16(raw) else { throw ChannelError.invalidConfiguration }
        let app = XCUIApplication(bundleIdentifier: bundle)
        let channel = try Channel(port: port)
        defer { Darwin.close(channel.socket) }
        try channel.send(Data(token.utf8))
        continueAfterFailure = true
        while let line = try channel.read() {
            let request = try JSONDecoder().decode(Command.self, from: line)
            if request.action == "close" { return }
            issue = false
            let result: Record
            do { result = try perform(request, app) }
            catch { result = failure("UI_UNAVAILABLE") }
            let response = issue ? failure("UI_ACTION_UNCONFIRMED") : result
            try channel.send(JSONSerialization.data(withJSONObject: response))
        }
    }

    private func failure(_ code: String) -> Record { ["ok": false, "code": code] }

    @MainActor
    private func tree(_ app: XCUIApplication) throws -> Record {
        let root = try app.snapshot()
        let screen = root.frame
        var nodes: [Record] = []
        var truncated = false
        func visit(_ node: XCUIElementSnapshot, parent: Int, depth: Int) {
            guard depth < 50, nodes.count < 500 else { truncated = true; return }
            let frame = node.frame
            let kind = node.elementType
            let id = String(node.identifier.prefix(160))
            let label = String(node.label.prefix(200))
            let type = role(kind)
            var next = parent
            if !frame.isEmpty, screen.intersects(frame), (!id.isEmpty || !label.isEmpty || type != "Other") {
                next = nodes.count
                var item: Record = ["id": id, "label": label, "role": type, "frame": rect(frame),
                                    "enabled": node.isEnabled, "parent": parent]
                if kind != .secureTextField, let value = node.value as? String, !value.isEmpty {
                    item["value"] = String(value.prefix(200))
                }
                nodes.append(item)
            }
            if kind == .secureTextField { return }
            for child in node.children { visit(child, parent: next, depth: depth + 1) }
        }
        visit(root, parent: -1, depth: 0)
        return ["ok": true, "screen": rect(screen), "nodes": nodes, "truncated": truncated]
    }

    @MainActor
    private func notification(_ q: Command) -> Record {
        guard let name = q.appName, !name.isEmpty else { return failure("INVALID_ARGUMENT") }
        let system = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let query: XCUIElementQuery
        if q.action == "notificationPermission" {
            // Scope this to the installed app's notification alert. Never click a
            // generic Allow button or rely on button order in another language.
            guard let decision = q.decision, ["allow", "deny"].contains(decision) else {
                return failure("INVALID_ARGUMENT")
            }
            let titles = ["“\(name)” Would Like to Send You Notifications",
                          "“\(name)”想给你发送通知", "「\(name)」想要傳送通知給你"]
            let labels = decision == "allow" ? ["Allow", "允许", "允許"] : ["Don’t Allow", "Don't Allow", "不允许", "不允許"]
            let alert = system.alerts.matching(NSPredicate(format: "label IN %@", titles))
            query = alert.buttons.matching(NSPredicate(format: "label IN %@", labels))
        } else {
            guard let title = q.title else { return failure("INVALID_ARGUMENT") }
            let banner = NSPredicate(format: "identifier == %@ AND label BEGINSWITH[c] %@",
                                     "NotificationShortLookView", name + ", ")
            let headline = NSPredicate(format: "identifier == %@ AND label == %@", "NotificationTitle", title)
            query = system.descendants(matching: .any).matching(banner).containing(headline)
        }
        guard query.firstMatch.waitForExistence(timeout: 4) else { return failure("NOTIFICATION_NOT_FOUND") }
        guard query.count == 1 else { return failure("AMBIGUOUS_ELEMENT") }
        let match = query.element
        guard match.isEnabled && match.isHittable else { return failure("ELEMENT_NOT_HITTABLE") }
        match.tap()
        return ["ok": true]
    }

    @MainActor
    private func perform(_ q: Command, _ app: XCUIApplication) throws -> Record {
        let ok: Record = ["ok": true]
        if q.action == "activate" { app.activate(); return ok }
        if q.action == "home" { XCUIDevice.shared.press(.home); return ok }
        if q.action == "openNotification" { return notification(q) }
        guard app.state == .runningForeground else { return failure("APP_NOT_FOREGROUND") }
        if q.action == "notificationPermission" { return notification(q) }
        if q.action == "tree" { return try tree(app) }
        if q.action == "rotate" {
            switch q.direction {
            case "portrait": XCUIDevice.shared.orientation = .portrait
            case "landscapeLeft": XCUIDevice.shared.orientation = .landscapeLeft
            case "landscapeRight": XCUIDevice.shared.orientation = .landscapeRight
            default: return failure("INVALID_ARGUMENT")
            }
            return ok
        }
        if q.action == "point" || q.action == "drag" {
            guard let x = q.x, let y = q.y else { return failure("INVALID_ARGUMENT") }
            let start = app.coordinate(withNormalizedOffset: CGVector(dx: x, dy: y))
            if q.action == "drag", let u = q.endX, let v = q.endY {
                start.press(forDuration: 0.08, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: u, dy: v)))
            } else { start.tap() }
            return ok
        }
        if q.action == "swipe" {
            switch q.direction {
            case "up": app.swipeUp()
            case "down": app.swipeDown()
            case "left": app.swipeLeft()
            case "right": app.swipeRight()
            default: return failure("INVALID_ARGUMENT")
            }
            return ok
        }
        let predicate: NSPredicate
        if let id = q.target {
            predicate = NSPredicate(format: "identifier == %@", id)
        } else if let label = q.label {
            predicate = NSPredicate(format: "label == %@", label)
        } else { return failure("SELECTOR_REQUIRED") }
        let elements = app.descendants(matching: .any).matching(predicate).allElementsBoundByAccessibilityElement
        guard !elements.isEmpty else { return failure("ELEMENT_NOT_FOUND") }
        guard elements.count == 1 else { return failure("AMBIGUOUS_ELEMENT") }
        let element = elements[0]
        guard element.isEnabled && element.isHittable else { return failure("ELEMENT_NOT_HITTABLE") }
        switch q.action {
        case "tap": element.tap()
        case "press": element.press(forDuration: 0.8)
        case "type":
            guard let text = q.text, [.textField, .searchField, .textView].contains(element.elementType)
            else { return failure("TEXT_FIELD_REQUIRED") }
            element.tap()
            if issue { return failure("FOCUS_FAILED") }
            element.typeText(text)
        case "check": break
        default: return failure("INVALID_ARGUMENT")
        }
        return ok
    }
}
