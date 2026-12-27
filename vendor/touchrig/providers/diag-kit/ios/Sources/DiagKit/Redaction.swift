import Foundation

enum Redaction {
    static let placeholder = "[REDACTED]"
    private static let sensitiveKeys = ["password", "token", "secret", "cookie", "authorization", "email", "phone"]

    private static func regex(_ pattern: String) -> NSRegularExpression {
        // Patterns are constants covered by tests.
        try! NSRegularExpression(pattern: pattern, options: [.caseInsensitive])
    }

    private static let rules: [(NSRegularExpression, String)] = [
        (regex(#"\bbearer\s+[A-Za-z0-9._~+/=\-]+"#), "Bearer \(placeholder)"),
        (regex(#"\beyJ[A-Za-z0-9_\-]*\.[A-Za-z0-9_\-]*\.[A-Za-z0-9_\-]*"#), placeholder),
        (regex(#"\b([a-z][a-z0-9+.\-]{0,31}://[^\s?#"'<>]*)\?[^\s#"'<>]*"#), "$1?\(placeholder)"),
        // Relative URLs such as /path?key=value
        (regex(#"(/[^\s?#"'<>]*)\?[^\s#"'<>=&]+=[^\s#"'<>]*"#), "$1?\(placeholder)"),
        (regex(#"[\p{L}0-9._%+\-]{1,64}(@|%40)[\p{L}0-9.\-]{1,253}\.\p{L}{2,24}"#), placeholder),
    ]

    static func isSensitive(key: String) -> Bool {
        let key = key.lowercased()
        return sensitiveKeys.contains { key.contains($0) }
    }

    /// Redacts, then truncates to `limit` UTF-16 units.
    static func text(_ input: String, limit: Int = DiagLimits.message) -> String {
        // Bound the regex work for huge inputs.
        var value = truncate(input, 16 * 1024)
        for (rule, template) in rules {
            value = rule.stringByReplacingMatches(
                in: value, range: NSRange(value.startIndex..., in: value), withTemplate: template)
        }
        return truncate(value, limit)
    }

    static func truncate(_ value: String, _ limit: Int) -> String {
        guard value.utf16.count > limit else { return value }
        var result = String.UnicodeScalarView()
        var used = 0
        for scalar in value.unicodeScalars {
            used += scalar.utf16.count
            if used > limit { break }
            result.append(scalar)
        }
        return String(result)
    }

    static func fields(_ input: [String: DiagValue]) -> [String: Any] {
        var result: [String: Any] = [:]
        for key in input.keys.sorted() {
            if result.count == DiagLimits.fields { break }
            let name = truncate(key, DiagLimits.fieldKey)
            if isSensitive(key: key) {
                result[name] = placeholder
                continue
            }
            switch input[key]! {
            case .string(let s): result[name] = text(s, limit: DiagLimits.fieldValue)
            case .int(let i): result[name] = i
            case .bool(let b): result[name] = b
            }
        }
        return result
    }
}
