// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "DiagKit",
    platforms: [.iOS(.v16), .macOS(.v13)],
    products: [.library(name: "DiagKit", targets: ["DiagKit"])],
    dependencies: [.package(url: "https://github.com/kstenerud/KSCrash", exact: "2.6.1")],
    targets: [
        .target(
            name: "DiagKit",
            dependencies: [.product(name: "Recording", package: "KSCrash")],
            resources: [.copy("PrivacyInfo.xcprivacy")]
        ),
        // Test-only: a process that really crashes, for the relaunch test.
        .executableTarget(name: "DiagKitCrashHelper", dependencies: ["DiagKit"]),
        .testTarget(
            name: "DiagKitTests",
            dependencies: ["DiagKit", "DiagKitCrashHelper"],
            resources: [.copy("Fixtures")]
        ),
    ]
)
