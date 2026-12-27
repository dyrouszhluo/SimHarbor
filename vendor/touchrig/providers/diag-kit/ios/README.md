# DiagKit（iOS / macOS）

在 App 内记录日志、用户行为事件和故障，写到本地文件，由 TouchRig 在 Mac 上收集。**不联网**，Release 包可用。数据格式见 [`docs/diag-contract.md`](../../../docs/diag-contract.md)。

要求 iOS 16+（macOS 13+ 用于在主机上跑测试）。

## 接入

在 Xcode 中 *Add Package Dependencies → Add Local…* 选择本目录，或在 `Package.swift` 中：

```swift
.package(path: "path/to/providers/diag-kit/ios")
// target 依赖
.product(name: "DiagKit", package: "ios")
```

尽早启动（`App.init` 或 `application(_:didFinishLaunchingWithOptions:)` 开头）：

```swift
import DiagKit

do {
    let result = try DiagKit.start()
    // result.crashCapture: .enabled / .disabled / .failed(原因)
} catch {
    // 目录不可写；或用不同配置重复调用了 start
}
```

## API

| 调用 | 说明 |
| --- | --- |
| `DiagKit.start(DiagConfiguration)` | 幂等；相同配置再次调用返回 `alreadyStarted`，不同配置抛 `configurationConflict` |
| `DiagKit.log(.info, "sync", "upload finished", fields: ["count": 3], traceId: nil)` | 诊断日志，级别 `debug/info/warning/error` |
| `DiagKit.event("tap_buy", fields: ["sku": "a1"])` | 用户行为事件 |
| `DiagKit.record(error: error)` | 非致命错误，生成 `kind: error` 报告 |
| `DiagKit.flush()` | 阻塞到已记录的内容写完 |

`DiagConfiguration(captureCrashes:osLogSubsystem:directory:)`：`osLogSubsystem` 非空时，把脱敏后的消息同时发给 `os.Logger`（`privacy: .public`，category 为 module）；`directory` 仅供测试，主机只读默认目录。

字段值支持字符串、整数、布尔。`start` 之前的调用被忽略。

`debug` 级别异步写入；其余级别（含事件）等写盘完成才返回，紧接着崩溃也不丢。高频日志请用 `debug`。

## 故障记录

- 致命崩溃由 [KSCrash](https://github.com/kstenerud/KSCrash) 2.6.1 捕获（Mach 异常、信号、C++ 异常、NSException；Swift 的 `fatalError`/强制解包属于 Mach 异常）。报告在**下次启动**时转成契约 JSON，写成功后才删除 KSCrash 的原始记录；读不了的原始记录直接丢弃，同一条最多尝试 3 次。
- 帧只有镜像 UUID 和偏移，App 内帧的 `symbol` 为 `null`，需在主机用 dSYM 符号化。请保留每个发布版本的 dSYM。
- **挂着 LLDB（从 Xcode 运行）时崩溃会被调试器拦截，拿不到报告。** 验证时请停掉调试器，从桌面图标启动，触发崩溃后再启动一次。

## 与其他崩溃 SDK 共存

同一进程里两个崩溃处理器会互相干扰。已经接了 Crashlytics、Sentry、Bugly 等的 App 请用：

```swift
try DiagKit.start(DiagConfiguration(captureCrashes: false))
```

此时只记录日志、事件和 `record(error:)`，不安装任何崩溃处理器。如果本工程其他依赖也用了 KSCrash（例如某些版本的 Sentry 内嵌了它），同样应关闭。

## 隐私

- 数据只在 App 容器内的 `Library/Application Support/TouchRigDiag/`，不备份到 iCloud，SDK 没有任何网络代码。
- 写入前脱敏：键名含 `password/token/secret/cookie/authorization/email/phone` 的字段值，以及文本中的邮箱、`Bearer …`、JWT、URL 查询串。
- 脱敏是按模式匹配的，**不能识别所有敏感数据**（手机号、姓名、写在正文里的密码等）。不要把它们写进日志。
- KSCrash 的原始报告（在 `kscrash/` 子目录，转换后即删）包含未脱敏的异常原因。
- 附带 `PrivacyInfo.xcprivacy`（文件时间戳，C617.1）。如果你把数据传出设备，需要自行更新隐私声明。

## 上限

| 项 | 值 |
| --- | --- |
| 单个日志文件 / 日志合计 / 保留 | 256 KiB / 2 MiB / 7 天 |
| 报告数 / 单份大小 | 20 / 512 KiB（超大时裁掉较早的日志） |
| 报告内帧数 / 日志行数 | 64 / 200 |
| 字段数 / 消息长度 / 字段值长度 | 16（按键名排序取前 16） / 1024 / 256（UTF-16 单元） |
| 每次启动的错误报告 | 10 份；同类型同调用位置只报一次 |
| 待写队列 | 5000 条，超出后丢弃非 error 日志 |
| 待转换的原始崩溃 | 5 份 |

## 已知限制

- 不记录卡顿/看门狗终止（`anr`）和系统 OOM 杀进程。
- 目录在首次解锁前不可访问时（预热启动等），写入会失败。
- App Extension 与主 App 容器不同，需各自启动，主机默认只看主 App。

## 测试

```sh
swift test   # 含在 macOS 上用子进程真实崩溃、再次启动转换的用例
```

## 第三方许可

本库依赖 KSCrash，发布 App 时请附带其许可声明：

```
MIT License

Copyright (c) 2012 Karl Stenerud

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
