// Test-only executable: `DiagKitCrashHelper <directory> <abort|exception|trap|recover>`.
import DiagKit
import Foundation

let arguments = CommandLine.arguments
guard arguments.count == 3 else { exit(2) }
let result = try DiagKit.start(DiagConfiguration(directory: URL(fileURLWithPath: arguments[1])))
guard result.crashCapture == .enabled else { exit(3) }
print(result.launchId)
fflush(stdout)

DiagKit.log(.info, "helper", "before crash", fields: ["password": "hunter2", "n": 1])
DiagKit.event("tapped")
DiagKit.log(.error, "helper", "about to crash for a@b.example.com")

@inline(never) func innerTrap() { fatalError("swift trap") }
@inline(never) func outerTrap() {
    innerTrap()
    print("unreachable")
}

switch arguments[2] {
case "abort": abort()
case "exception":
    NSException(name: .invalidArgumentException, reason: "bad value for a@b.example.com").raise()
case "trap": outerTrap()
default: DiagKit.flush()
}
