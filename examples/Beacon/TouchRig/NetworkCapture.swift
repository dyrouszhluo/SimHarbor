#if DEBUG
import Foundation
import os

struct CapturedRequest: Sendable {
    let seq: Int
    let method: String
    let url: String
    let startedMs: Int
    let started = DispatchTime.now().uptimeNanoseconds
    var status: Int?
    var durationMs: Int?
    var requestBytes: Int?
    var responseBytes = 0
    var mime: String?
    var error: String?
    var state = "running"
    var requestHeaders: [String: String] = [:]
    var responseHeaders: [String: String] = [:]
    var requestBody: Data?
    var requestCut = false
    var responseBody: Data?
    var responseCut = false

    var held: Int { (requestBody?.count ?? 0) + (responseBody?.count ?? 0) }
}

/// A bounded ring of captured requests, safe from any thread.
final class NetworkLog: Sendable {
    static let shared = NetworkLog()
    static let maxRows = 200
    static let maxBody = 65_536
    static let maxBodies = 4 << 20

    private struct State: Sendable {
        var rows: [CapturedRequest] = []
        var sequence = 0
        var dropped = 0
        var bodies = 0
        var enabled = false
    }

    private let state = OSAllocatedUnfairLock(initialState: State())

    func enable() { state.withLock { $0.enabled = true } }

    func begin(_ request: URLRequest) -> Int {
        let method = String((request.httpMethod ?? "GET").prefix(16))
        let url = String(Redaction.url(request.url?.absoluteString ?? "").prefix(2048))
        let headers = Self.headers(request.allHTTPHeaderFields ?? [:])
        let at = AppInspector.sinceStart()
        return state.withLock {
            $0.sequence += 1
            var row = CapturedRequest(seq: $0.sequence, method: method, url: url, startedMs: at)
            row.requestHeaders = headers
            $0.rows.append(row)
            if $0.rows.count > Self.maxRows {
                $0.bodies -= $0.rows.removeFirst().held
                $0.dropped += 1
            }
            return $0.sequence
        }
    }

    private func update(_ seq: Int, _ change: @Sendable (inout CapturedRequest) -> Void) {
        state.withLock {
            guard let index = $0.rows.firstIndex(where: { $0.seq == seq }) else { return }
            let before = $0.rows[index].held
            change(&$0.rows[index])
            $0.bodies += $0.rows[index].held - before
            var oldest = 0
            while $0.bodies > Self.maxBodies, oldest < $0.rows.count {
                $0.bodies -= $0.rows[oldest].held
                $0.rows[oldest].requestBody = nil
                $0.rows[oldest].responseBody = nil
                oldest += 1
            }
        }
    }

    func requestBody(_ seq: Int, _ body: Data, total: Int) {
        let kept = Data(body.prefix(Self.maxBody))
        update(seq) {
            $0.requestBytes = total
            $0.requestBody = total > 0 ? kept : nil
            $0.requestCut = total > kept.count
        }
    }

    func response(_ seq: Int, _ response: URLResponse) {
        let http = response as? HTTPURLResponse
        var fields: [String: String] = [:]
        for (name, value) in http?.allHeaderFields ?? [:] { fields[String(describing: name)] = String(describing: value) }
        let headers = Self.headers(fields)
        let status = http?.statusCode
        let mime = response.mimeType.map { String($0.prefix(128)) }
        update(seq) {
            $0.status = status
            $0.mime = mime
            $0.responseHeaders = headers
        }
    }

    func received(_ seq: Int, _ data: Data) {
        update(seq) {
            // A body dropped for space stays dropped.
            let room = $0.responseBytes == ($0.responseBody?.count ?? 0) ? Self.maxBody - $0.responseBytes : 0
            $0.responseBytes += data.count
            if room > 0 { $0.responseBody = ($0.responseBody ?? Data()) + data.prefix(room) }
            if data.count > room { $0.responseCut = true }
        }
    }

    func finish(_ seq: Int, state: String, error: Error? = nil) {
        let text = error.map { error -> String in
            let error = error as NSError
            return String("\(error.domain) \(error.code): \(error.localizedDescription)".prefix(200))
        }
        update(seq) {
            guard $0.state == "running" else { return }
            // Following a redirect stops the first load; that is not a cancellation.
            $0.state = state == "cancelled" && (300..<400).contains($0.status ?? 0) ? "finished" : state
            $0.error = text
            $0.durationMs = Int((DispatchTime.now().uptimeNanoseconds - $0.started) / 1_000_000)
        }
    }

    private static func headers(_ fields: [String: String]) -> [String: String] {
        var result: [String: String] = [:]
        for (name, value) in fields.sorted(by: { $0.key < $1.key }).prefix(100) {
            let safe = Redaction.sensitive(name) ? Redaction.mark
                : ["location", "content-location", "referer"].contains(name.lowercased()) ? Redaction.url(value) : value
            result[String(name.prefix(128))] = String(safe.prefix(2048))
        }
        return result
    }

    private static func row(_ item: CapturedRequest) -> [String: Any] {
        ["seq": item.seq, "method": item.method, "url": item.url, "status": item.status as Any? ?? NSNull(),
         "startedMs": item.startedMs, "durationMs": item.durationMs as Any? ?? NSNull(),
         "requestBytes": item.requestBytes as Any? ?? NSNull(), "responseBytes": item.responseBytes,
         "mime": item.mime as Any? ?? NSNull(), "error": item.error as Any? ?? NSNull(), "state": item.state]
    }

    func list(after: Int, limit: Int) -> [String: Any] {
        let (rows, dropped, enabled) = state.withLock { ($0.rows.filter { $0.seq > after }, $0.dropped, $0.enabled) }
        let page = rows.prefix(limit)
        var result: [String: Any] = [
            "enabled": enabled, "requests": page.map(Self.row), "dropped": dropped,
            "nextAfter": page.last?.seq ?? after
        ]
        if rows.count > limit { result["truncated"] = true }
        return result
    }

    func detail(_ seq: Int) throws -> [String: Any] {
        guard let item = state.withLock({ $0.rows.first { $0.seq == seq } }) else { throw InspectError.notFound }
        var result = Self.row(item)
        result["requestHeaders"] = item.requestHeaders
        result["responseHeaders"] = item.responseHeaders
        result["requestBody"] = Self.body(item.requestBody, item.requestHeaders, cut: item.requestCut)
        result["responseBody"] = Self.body(item.responseBody, item.responseHeaders, cut: item.responseCut)
        return result
    }

    private static func body(_ data: Data?, _ headers: [String: String], cut: Bool) -> Any {
        guard let data else { return NSNull() }
        let type = headers.first { $0.key.lowercased() == "content-type" }?.value ?? ""
        var safe = Redaction.json(data)
        if type.lowercased().contains("x-www-form-urlencoded") {
            safe = Data(Redaction.form(String(decoding: safe, as: UTF8.self)).utf8)
        } else if type.lowercased().contains("multipart/") {
            safe = multipart(safe, type)
        }
        let kept = Data(safe.prefix(maxBody))
        let truncated = cut || kept.count < safe.count
        let (encoding, content, _) = AppInspector.encode(kept, more: truncated)
        return ["encoding": encoding, "content": content, "truncated": truncated]
    }

    /// Replaces the content of parts whose field name is sensitive.
    private static func multipart(_ data: Data, _ type: String) -> Data {
        let hidden = Data(Redaction.mark.utf8)
        guard let range = type.range(of: "boundary=", options: .caseInsensitive) else { return hidden }
        let boundary = type[range.upperBound...].prefix { $0 != ";" }
            .trimmingCharacters(in: CharacterSet(charactersIn: "\" "))
        // Latin-1 maps every byte to one character and back.
        guard !boundary.isEmpty, let text = String(data: data, encoding: .isoLatin1) else { return hidden }
        let parts = text.components(separatedBy: "--" + boundary).map { part -> String in
            guard let split = part.range(of: "\r\n\r\n") else { return part }
            let head = part[..<split.lowerBound]
            guard let name = head.range(of: #"name="?[^";\r\n]*"#, options: .regularExpression),
                  Redaction.sensitive(String(head[name].dropFirst(5))) else { return part }
            return head + "\r\n\r\n" + Redaction.mark + "\r\n"
        }
        return parts.joined(separator: "--" + boundary).data(using: .isoLatin1) ?? hidden
    }
}

private let capturedKey = "dev.apploop.captured"

/// Records HTTP traffic and forwards it through a separate plain session.
class NetworkCapture: URLProtocol {
    private var relay: CaptureRelay?

    class var forwarding: URLSession { defaultForwarding }
    private static let defaultForwarding = session(.default)
    fileprivate static let ephemeralForwarding = session(.ephemeral)

    private static let derived = OSAllocatedUnfairLock(initialState: ())
    private static let derivedKey = NSSelectorFromString("apploopForwardingSession")

    /// Not public API: the only way to reach the session that owns the task being loaded.
    fileprivate static func owner(of task: URLSessionTask?) -> URLSession? {
        guard let task, task.responds(to: NSSelectorFromString("session")) else { return nil }
        return task.value(forKey: "session") as? URLSession
    }

    /// Forward with the app session's own cookies, cache, proxy and timeouts, so capturing does not change behaviour.
    private static func forwarding(for task: URLSessionTask?) -> URLSession? {
        guard let owning = owner(of: task) else { return nil }
        let key = unsafeBitCast(derivedKey, to: UnsafeRawPointer.self)
        return derived.withLockUnchecked { _ in
            if let known = objc_getAssociatedObject(owning, key) as? URLSession { return known }
            let created = session(owning.configuration)
            objc_setAssociatedObject(owning, key, created, .OBJC_ASSOCIATION_RETAIN)
            return created
        }
    }

    private static func session(_ configuration: URLSessionConfiguration) -> URLSession {
        configuration.protocolClasses = configuration.protocolClasses?.filter { !($0 is NetworkCapture.Type) }
        return URLSession(configuration: configuration)
    }

    private static let installed: Void = {
        // Create the forwarding sessions before the configuration getters are changed.
        _ = defaultForwarding
        _ = ephemeralForwarding
        hook("defaultSessionConfiguration", adding: NetworkCapture.self)
        hook("ephemeralSessionConfiguration", adding: EphemeralNetworkCapture.self)
        URLProtocol.registerClass(NetworkCapture.self)
        NetworkLog.shared.enable()
    }()

    static func install() { _ = installed }

    private static func hook(_ name: String, adding capture: NetworkCapture.Type) {
        let selector = NSSelectorFromString(name)
        guard let method = class_getClassMethod(URLSessionConfiguration.self, selector) else { return }
        typealias Getter = @convention(c) (AnyObject, Selector) -> URLSessionConfiguration
        let original = unsafeBitCast(method_getImplementation(method), to: Getter.self)
        let replacement: @convention(block) (AnyObject) -> URLSessionConfiguration = { receiver in
            let configuration = original(receiver, NSSelectorFromString(name))
            configuration.protocolClasses = [capture] + (configuration.protocolClasses ?? [])
            return configuration
        }
        method_setImplementation(method, imp_implementationWithBlock(replacement))
    }

    override class func canInit(with request: URLRequest) -> Bool {
        guard let scheme = request.url?.scheme?.lowercased(), scheme == "http" || scheme == "https",
              URLProtocol.property(forKey: capturedKey, in: request) == nil,
              request.value(forHTTPHeaderField: "Upgrade") == nil else { return false }
        return true
    }

    override class func canInit(with task: URLSessionTask) -> Bool {
        // Upload and stream bodies are not visible to a protocol; leave those tasks alone.
        guard !(task is URLSessionUploadTask), !(task is URLSessionWebSocketTask), !(task is URLSessionStreamTask),
              let request = task.currentRequest else { return false }
        return canInit(with: request)
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let relay = CaptureRelay(owner: self, seq: NetworkLog.shared.begin(request))
        self.relay = relay
        relay.start(request, through: NetworkCapture.forwarding(for: task) ?? type(of: self).forwarding)
    }

    override func stopLoading() {
        relay?.stop()
        relay = nil
    }
}

final class EphemeralNetworkCapture: NetworkCapture {
    override class var forwarding: URLSession { ephemeralForwarding }
}

/// One forwarded load. `owner`, `task` and `spooled` are only touched on the URL loading thread that called
/// `startLoading`; delegate and body-reading queues hop there through `onLoadingThread`.
private final class CaptureRelay: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private let runLoop: CFRunLoop = CFRunLoopGetCurrent()
    private let mode: String = RunLoop.current.currentMode?.rawValue ?? RunLoop.Mode.default.rawValue
    private let cancelled = OSAllocatedUnfairLock(initialState: false)
    private let seq: Int
    private let original: URLSessionTask?
    private var owner: URLProtocol?
    private var task: URLSessionTask?
    private var spooled: URL?

    init(owner: URLProtocol, seq: Int) {
        original = owner.task
        self.owner = owner
        self.seq = seq
    }

    private func onLoadingThread(_ work: @escaping @Sendable () -> Void) {
        CFRunLoopPerformBlock(runLoop, [mode, RunLoop.Mode.default.rawValue] as CFArray, work)
        CFRunLoopWakeUp(runLoop)
    }

    private func onClient(_ work: @escaping @Sendable (URLProtocol, URLProtocolClient) -> Void) {
        onLoadingThread { [self] in
            guard let owner, let client = owner.client else { return }
            work(owner, client)
        }
    }

    func start(_ request: URLRequest, through session: URLSession) {
        let marked = (request as NSURLRequest).mutableCopy() as! NSMutableURLRequest
        URLProtocol.setProperty(true, forKey: capturedKey, in: marked)
        var forwarded = marked as URLRequest
        if let body = request.httpBody {
            NetworkLog.shared.requestBody(seq, body, total: body.count)
        } else if let stream = request.httpBodyStream {
            forwarded.httpBodyStream = nil
            let pending = forwarded
            nonisolated(unsafe) let body = stream  // Handed to one reader and not touched again.
            DispatchQueue.global(qos: .userInitiated).async { [self] in read(body, then: pending, through: session) }
            return
        } else {
            NetworkLog.shared.requestBody(seq, Data(), total: 0)
        }
        resume(session.dataTask(with: forwarded))
    }

    /// Small bodies stay in memory; larger ones are spooled so an upload cannot exhaust the app.
    private func read(_ stream: InputStream, then request: URLRequest, through session: URLSession) {
        var head = Data()
        var data = Data()
        var total = 0
        var spool: (URL, FileHandle)?
        var buffer = [UInt8](repeating: 0, count: 65_536)
        var failure: Error?
        stream.open()
        defer { stream.close() }
        while !cancelled.withLock({ $0 }) {
            let count = stream.read(&buffer, maxLength: buffer.count)
            if count == 0 { break }
            if count < 0 { failure = stream.streamError ?? URLError(.requestBodyStreamExhausted); break }
            total += count
            let chunk = Data(buffer[0..<count])
            if head.count < NetworkLog.maxBody { head += chunk.prefix(NetworkLog.maxBody - head.count) }
            do {
                if let spool {
                    try spool.1.write(contentsOf: chunk)
                    continue
                }
                data += chunk
                if data.count > 4 << 20 {
                    let url = FileManager.default.temporaryDirectory
                        .appendingPathComponent("apploop-body-\(UUID().uuidString)")
                    try Data().write(to: url)
                    let handle = try FileHandle(forWritingTo: url)
                    spool = (url, handle)
                    try handle.write(contentsOf: data)
                    data = Data()
                }
            } catch {
                failure = error
                break
            }
        }
        try? spool?.1.close()
        NetworkLog.shared.requestBody(seq, head, total: total)
        let file = spool?.0
        let body = data
        let error = failure
        onLoadingThread { [self] in
            spooled = file
            guard let owner else { return removeSpool() }
            if let error {
                NetworkLog.shared.finish(seq, state: "failed", error: error)
                owner.client?.urlProtocol(owner, didFailWithError: error)
            } else if let file {
                resume(session.uploadTask(with: request, fromFile: file))
            } else {
                var request = request
                request.httpBody = body
                resume(session.dataTask(with: request))
            }
        }
    }

    private func removeSpool() {
        if let spooled { try? FileManager.default.removeItem(at: spooled) }
        spooled = nil
    }

    private func resume(_ task: URLSessionTask) {
        task.delegate = self
        self.task = task
        task.resume()
    }

    func stop() {
        cancelled.withLock { $0 = true }
        NetworkLog.shared.finish(seq, state: "cancelled")
        owner = nil
        task?.cancel()
        task = nil
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping @Sendable (URLSession.ResponseDisposition) -> Void) {
        NetworkLog.shared.response(seq, response)
        onClient { owner, client in client.urlProtocol(owner, didReceive: response, cacheStoragePolicy: .notAllowed) }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        NetworkLog.shared.received(seq, data)
        onClient { owner, client in client.urlProtocol(owner, didLoad: data) }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        NetworkLog.shared.finish(seq, state: error == nil ? "finished" : "failed", error: error)
        onLoadingThread { [self] in removeSpool() }
        onClient { owner, client in
            if let error {
                client.urlProtocol(owner, didFailWithError: error)
            } else {
                client.urlProtocolDidFinishLoading(owner)
            }
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        let next = (request as NSURLRequest).mutableCopy() as! NSMutableURLRequest
        URLProtocol.removeProperty(forKey: capturedKey, in: next)
        let redirected = next as URLRequest
        NetworkLog.shared.response(seq, response)
        // The client decides whether to follow. If it does, it stops this load; if not, the 3xx completes it.
        onClient { owner, client in client.urlProtocol(owner, wasRedirectedTo: redirected, redirectResponse: response) }
        completionHandler(nil)
    }

    /// A protocol cannot hand a challenge back through its client with URLSession, so ask the app's own
    /// delegate the way the original session would have. Without one, the system default applies.
    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping @Sendable (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        guard let original else { return completionHandler(.performDefaultHandling, nil) }
        let owning = NetworkCapture.owner(of: original)
        let own = original.delegate
        let shared = owning?.delegate
        let connectionWide = [
            NSURLAuthenticationMethodServerTrust, NSURLAuthenticationMethodClientCertificate,
            NSURLAuthenticationMethodNTLM, NSURLAuthenticationMethodNegotiate
        ].contains(challenge.protectionSpace.authenticationMethod)
        let forSession = #selector(URLSessionDelegate.urlSession(_:didReceive:completionHandler:))
        let forTask = #selector(URLSessionTaskDelegate.urlSession(_:task:didReceive:completionHandler:))
        let queue = owning?.delegateQueue ?? .main
        if let owning, connectionWide, let shared, shared.responds(to: forSession) {
            queue.addOperation { shared.urlSession?(owning, didReceive: challenge, completionHandler: completionHandler) }
        } else if let owning, let target = [own, shared as? URLSessionTaskDelegate].compactMap({ $0 })
                    .first(where: { $0.responds(to: forTask) }) {
            queue.addOperation {
                target.urlSession?(owning, task: original, didReceive: challenge, completionHandler: completionHandler)
            }
        } else {
            completionHandler(.performDefaultHandling, nil)
        }
    }
}

extension RuntimeKit {
    /// Record HTTP(S) traffic for `inspect network`. Call before `startIfEnabled()` and before creating sessions.
    public func captureNetwork() {
        guard ProcessInfo.processInfo.environment["APPLOOP_RUNTIME"] == "1" else { return }
        NetworkCapture.install()
    }
}
#endif
