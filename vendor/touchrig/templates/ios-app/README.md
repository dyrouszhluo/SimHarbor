# __NAME__

SwiftUI 起步工程，最低 iOS 17。用 Xcode 打开 `__NAME__.xcodeproj`。

命令行构建：

```sh
xcodebuild -project __NAME__.xcodeproj -scheme __NAME__ -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
```

TouchRig 检查场景在 `.apploop/smoke/launch.json`：`apploop --project . scenario run launch`。
