# DiagKit 验证工程

两个最小 App，用来在模拟器上确认故障证据能走到 `project state` 的 `open` 和 `fault show`。
`ios/`：按钮 `log`、`crash`、`nonfatal`；`android/`：另有 `anr`。命令在仓库根目录用 bash 执行。

## iOS

```bash
P=integration/diag-kit/ios
al() { bin/apploop --project $P --json "$@"; }
al session start --path DiagLab.xcodeproj --scheme DiagLab --preview --ttl 600   # 记下 session id
al session status <id>            # 等到 running
al session tap <id> log
al session tap <id> nonfatal
al session tap <id> crash
al session status <id>            # 等到 error（APP_CRASHED）
al project state                  # open 中应有 crash（Crash.swift:4）和 error
al fault show --fault-id <faultId>
al session stop <id>
```

改动 `App/Crash.swift` 的行号，先 `al fault resolve --fault-id <faultId> --note …`，再崩一次：同一条应重新打开。

`session tap` 目前看不到 SwiftUI 按钮，所以实验按钮用 UIKit 实现。

### 重启转换（KSCrash）

会话的一次性模拟器不会再次启动 App，因此这条路径单独用 `simctl` 验证：

```bash
xcodebuild -project $P/DiagLab.xcodeproj -scheme DiagLab -configuration Release -sdk iphonesimulator \
  -destination 'generic/platform=iOS Simulator' -derivedDataPath /tmp/diaglab CODE_SIGNING_ALLOWED=NO build
U=$(xcrun simctl create diaglab com.apple.CoreSimulator.SimDeviceType.iPhone-18-Pro)
xcrun simctl bootstatus $U -b
xcrun simctl install $U /tmp/diaglab/Build/Products/Release-iphonesimulator/DiagLab.app
SIMCTL_CHILD_DIAGLAB_CRASH=1 xcrun simctl launch $U dev.touchrig.diaglab; sleep 8   # 启动 1 秒后崩溃
xcrun simctl launch $U dev.touchrig.diaglab; sleep 6                                # 生成 reports/*.json
python3 -c 'import sys; from pathlib import Path; from apploop import diag
home = Path("/tmp/diaglab/state").resolve(); home.mkdir(mode=0o700, exist_ok=True)
print(diag.harvest_ios(home, Path(sys.argv[1]).resolve(), "dev.touchrig.diaglab", dsyms=[sys.argv[2]]))
print(diag.open_faults(home))' \
  "$(xcrun simctl get_app_container $U dev.touchrig.diaglab data)" \
  /tmp/diaglab/Build/Products/Release-iphonesimulator/DiagLab.app.dSYM
xcrun simctl shutdown $U; xcrun simctl delete $U
```

## Android

需要 JDK 17、Android SDK、PATH 上的 Gradle 8.11.1；AVD 不在默认位置时设 `ANDROID_AVD_HOME`。

```bash
P=integration/diag-kit/android
al() { bin/apploop --project $P --json "$@"; }
al android build
al android emulator-start --avd AppLoop_API_35          # 记下 serial、leaseId
T="--serial <serial> --lease-id <leaseId>"
al android install $T --apk app/build/outputs/apk/debug/app-debug.apk
al android start $T --component dev.touchrig.diaglab/.MainActivity
al android tap $T --resource-id dev.touchrig.diaglab:id/log      # 再依次点 nonfatal、crash
al android start $T --component dev.touchrig.diaglab/.MainActivity
al fault collect --platform android $T --package dev.touchrig.diaglab
al project state
al android emulator-stop --lease-id <leaseId>
```

ANR：点 `anr` 后再发一次输入（`adb shell input keyevent KEYCODE_DPAD_DOWN`），等系统弹窗并点 “Close app”，
重新启动 App 后收集。系统只记录导致进程退出的 ANR。

Release（`cd $P && gradle :app:assembleRelease`，实验工程用调试密钥签名）能写出报告，但非 debuggable 包
无法用 `run-as` 收集。帧为混淆名，用 `retrace app/build/outputs/mapping/release/mapping.txt` 还原。
