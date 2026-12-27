import Foundation
import SQLite3

// The driver points CFFIXED_USER_HOME at a temporary directory; never touch a real home.
let env = ProcessInfo.processInfo.environment
let home = NSHomeDirectory()
precondition(home == env["CFFIXED_USER_HOME"]!, "home was not redirected")
let port = env["LAB_PORT"]!
let base = "http://127.0.0.1:\(port)"
let manager = FileManager.default
for name in ["Documents", "Library", "tmp", "tmp/many"] {
    try manager.createDirectory(atPath: "\(home)/\(name)", withIntermediateDirectories: true)
}
func put(_ path: String, _ data: Data) throws { try data.write(to: URL(fileURLWithPath: "\(home)/\(path)")) }

let defaults = UserDefaults.standard
defaults.set("Demo", forKey: "name")
defaults.set("synthetic-1", forKey: "authToken")
defaults.set(["password": "synthetic-2", "ok": 1, "otpCode": "3", "hotpath": "kept"], forKey: "nested")
defaults.set(Data(#"{"access_token":"synthetic-4","n":1}"#.utf8), forKey: "blob")

try put("Documents/lab.json", Data(#"{"a":{"api-key":"synthetic-5","list":[{"Secret":{"x":"synthetic-6"}}]},"b":2}"#.utf8))
try put("Documents/secrets.txt", Data("synthetic-7".utf8))
try put("Documents/wide.txt", Data(String(repeating: "é", count: 100).utf8))
try put("Documents/control.bin", Data(repeating: 1, count: 70_000))
try put("Library/state.plist", PropertyListSerialization.data(
    fromPropertyList: ["sessionKey": "synthetic-8", "n": 3], format: .binary, options: 0))
try manager.createSymbolicLink(atPath: "\(home)/Documents/escape", withDestinationPath: "/etc/hosts")
try manager.createSymbolicLink(atPath: "\(home)/Documents/outside", withDestinationPath: "/etc")
for index in 0..<1100 { try put("tmp/many/\(index)-" + String(repeating: "x", count: 200), Data()) }

var db: OpaquePointer?
precondition(sqlite3_open("\(home)/Documents/lab.sqlite", &db) == SQLITE_OK)
precondition(sqlite3_exec(db, """
    CREATE TABLE notes(id INTEGER PRIMARY KEY, title TEXT, token TEXT, data BLOB);
    INSERT INTO notes VALUES (1, 'one', 'synthetic-9', x'0102'), (2, '{"password":"synthetic-10"}', NULL, NULL),
        (3, 'three', 'synthetic-9', NULL);
    CREATE TABLE wide(v TEXT);
    WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 300)
        INSERT INTO wide SELECT printf('%.4000c', 'w') FROM n;
    """, nil, nil, nil) == SQLITE_OK)
sqlite3_close(db)

func check(_ value: Bool, _ note: String = "", line: UInt = #line) { precondition(value, note, line: line) }

// Ring and body limits on a private log.
let ring = NetworkLog()
for index in 1...205 {
    let seq = ring.begin(URLRequest(url: URL(string: "\(base)/\(index)")!))
    ring.requestBody(seq, Data(repeating: 97, count: 70_000), total: 70_000)
}
let page = ring.list(after: 0, limit: 100)
precondition(page["dropped"] as! Int == 5 && page["truncated"] as! Bool && page["nextAfter"] as! Int == 105)
check(try ring.detail(6)["requestBody"] is NSNull, "oldest bodies go first")
let newest = try ring.detail(205)["requestBody"] as! [String: Any]
precondition((newest["content"] as! String).utf8.count == 65_536 && newest["truncated"] as! Bool)

precondition(["pass_word", "X-Api-Key", "Set-Cookie", "OTP", "userOTP", "otp_code"].allSatisfy(Redaction.sensitive))
precondition(!["hotpath", "laptop", "name"].contains(where: Redaction.sensitive))
precondition(Redaction.url("https://u:p@h.test/a?token=abc&q=1#access_token=z")
    == "https://h.test/a?token=[REDACTED]&q=1#access_token=[REDACTED]")
precondition(String(decoding: Redaction.json(Data(#"{"token":"abc\"d","x":1,"cookie":{"a":[1,"#.utf8)), as: UTF8.self)
    == #"{"token":"[REDACTED]","x":1,"cookie":"[REDACTED]""#)

let runtime = RuntimeKit()
runtime.recordPush(["aps": ["alert": "hi"], "session_token": "synthetic-11"])
let push = AppInspector.receivedPushes()[0]["userInfo"] as! [String: Any]
precondition(push["session_token"] as! String == "[REDACTED]" && push["aps"] != nil)
runtime.captureNetwork()

final class Delegate: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping @Sendable (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        if challenge.previousFailureCount > 0 { return completionHandler(.cancelAuthenticationChallenge, nil) }
        completionHandler(.useCredential, URLCredential(user: "lab", password: "lab", persistence: .none))
    }
}

func get(_ path: String, _ session: URLSession = .shared, delegate: Delegate? = nil) async throws -> (Int, Data) {
    let (data, response) = try await session.data(from: URL(string: base + path)!, delegate: delegate)
    return ((response as! HTTPURLResponse).statusCode, data)
}

func post(_ body: Data, _ type: String, stream: Bool = false, upload: Bool = false) async throws -> Int {
    var request = URLRequest(url: URL(string: base + "/echo")!)
    request.httpMethod = "POST"
    request.setValue(type, forHTTPHeaderField: "Content-Type")
    request.setValue("synthetic-12", forHTTPHeaderField: "Authorization")
    let session = URLSession(configuration: .ephemeral)
    let data: Data
    if upload {
        data = try await session.upload(for: request, from: body).0
    } else {
        if stream { request.httpBodyStream = InputStream(data: body) } else { request.httpBody = body }
        data = try await session.data(for: request).0
    }
    return (try JSONSerialization.jsonObject(with: data) as! [String: Any])["length"] as! Int
}

precondition(URLSessionConfiguration.default.protocolClasses!.first == NetworkCapture.self)
let extra = URLSessionConfiguration.ephemeral
extra.httpAdditionalHeaders = ["X-Lab": "kept"]
check(try await get("/header", URLSession(configuration: extra)).1 == Data("kept".utf8), "session headers survive")
// Each app session keeps its own cookie store: capturing must not share or lose cookies.
let own = URLSession(configuration: .ephemeral), other = URLSession(configuration: .ephemeral)
_ = try await get("/set-cookie", own)
check(try await get("/cookie", own).1 == Data("lab=1".utf8), "a session keeps its cookies")
check(try await get("/cookie", other).1 == Data("none".utf8), "cookies do not leak between sessions")
let hasty = URLSessionConfiguration.ephemeral
hasty.timeoutIntervalForRequest = 0.5
do {
    _ = try await get("/slow", URLSession(configuration: hasty))
    preconditionFailure("expected a timeout")
} catch let error as URLError {
    precondition(error.code == .timedOut)
}
let parts = "--b\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nsynthetic-17\r\n--b--\r\n"
check(try await post(Data(parts.utf8), "multipart/form-data; boundary=b") == parts.utf8.count)
let first = try await get("/lab?token=abc&q=1")
precondition(first.0 == 200 && first.1.count > 0)
let json = Data(#"{"user":"a","password":"synthetic-13"}"#.utf8)
let form = Data("user=a&token=synthetic-14".utf8)
check(try await post(json, "application/json") == json.count)
check(try await post(form, "application/x-www-form-urlencoded") == form.count)
check(try await post(Data(repeating: 98, count: 6 << 20), "text/plain", stream: true) == 6 << 20)
check(try await post(json, "application/json", upload: true) == json.count, "uploads keep their body")
let followed = try await get("/redirect", URLSession(configuration: .default))
precondition(followed.0 == 200)
let declined = try await get("/redirect", delegate: Delegate())
precondition(declined.0 == 302, "a declined redirect returns the 3xx")
check(try await get("/auth", URLSession(configuration: .default), delegate: Delegate()).0 == 200)
check(try await get("/auth", URLSession(configuration: .ephemeral)).0 == 401)
check(try await get("/big").1.count == 300_000)
do {
    _ = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:9/refused")!)
    preconditionFailure("expected a refused connection")
} catch let error as URLError {
    precondition(error.code == .cannotConnectToHost)
}
let slow = Task { try await get("/slow") }
try await Task.sleep(for: .milliseconds(300))
slow.cancel()
do {
    _ = try await slow.value
    preconditionFailure("expected cancellation")
} catch {
    precondition((error as? URLError)?.code == .cancelled)
}

runtime.registerAction("stall") { _ in Thread.sleep(forTimeInterval: 6) }
runtime.registerAction("cleanup") { _ in
    UserDefaults.standard.removePersistentDomain(forName: Bundle.main.bundleIdentifier!)
}
check(try runtime.startIfEnabled())
try await Task.sleep(for: .seconds(60))
