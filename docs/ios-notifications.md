# iOS 通知与本地设备调试

`./harbor push` 把测试数据通过标准输入交给本机的 `xcrun simctl push`，目标为沙盒绑定的模拟器及其已安装应用。无需连接 Apple 推送服务、调用提供商 API 或配置推送密钥。这里能验证 UI、应用回调和业务路由，无法验证真实设备令牌、证书、APNs 网络投递、推送优先级、后台调度或 VoIP。请使用虚构内容。终端历史、截图、应用日志和测试产物可能保留通知正文。

## 用 Relay 跑通一次

需要完整的 Xcode、iOS 17+ 模拟器运行时和 rsync。在仓库根目录执行以下命令。

```sh
./scripts/smoke-notifications
```

脚本在新的临时数据根创建 [Relay](../examples/Relay/App.swift) 工程和专用模拟器，可用 `--device`、`--runtime` 选择本机已有的型号和运行时。Relay 使用 UserNotifications 和原生 XCTest，不启用 TouchRig。首次启动时通知服务可能晚于主屏幕就绪。若 XCTest 确认尚未按下授权按钮，脚本最多再等约 180 秒。脚本不会自动重发推送。

1. 点击 Enable notifications，处理系统授权弹窗，检查权限为 On、行李转盘尚未分配。
2. 前台注入 [arrival.apns](../examples/Relay/arrival.apns)。先检查 `willPresent` 已更新收到的标题、打开状态仍为空。再点击系统横幅，验证 `didReceive` 开启相应航班并显示 Carousel B7。
3. 回到主屏幕发送另一个标题和转盘号。点击第二条横幅，检查应用显示新的标题与 Carousel C2，排除读取上一次结果的情况。

退出时脚本删除自己创建的模拟器，保留输出中 `folder` 指向的工程、`report.json` 和四张截图。报告中的 `passed`、`removed` 应均为 true。失败时检查 `error` 和可能存在的 `failed.png`。若进程被强制结束或报告包含 `cleanupError`，先确认输出目录属于本次执行，再在该数据根检查并回收。

```sh
SIMHARBOR_HOME="$folder/home" ./harbor status relay
SIMHARBOR_HOME="$folder/home" ./harbor rm relay
```

## 在自己的开发循环里复用

已有开发实例可以直接将下文的 `relay` 换为实例名，载荷里的目标和断言改为自己的应用。若需要保留 Relay 做手工调试，以下命令会创建一个独立的工程和模拟器。

```sh
work="$(mktemp -d)"
export SIMHARBOR_HOME="$work/home"
./scripts/smoke-notifications --create "$work/Relay"
./harbor up relay --project "$work/Relay" --run
./harbor tap relay alerts.enable
./harbor call relay ui.notificationPermission '{"decision":"allow"}'
./harbor call relay ui.wait '{"target":"alerts.status","label":"On","timeoutMs":30000}'
```

在自己的应用中先通过系统 API 请求通知权限。只有弹窗实际出现时才调用 `ui.notificationPermission`。可选 `allow` 或 `deny`。它按当前应用的显示名称、通知授权标题和按钮标签匹配部分中英文系统文案。其他语言、已授权、已拒绝或系统版本不同都可能没有匹配项。此时检查截图和应用设置。当前 `simctl privacy` 没有 notifications 授权项，不要用麦克风或照片权限代替。

### 网页操作

运行 `./harbor serve relay --device-only`，在本机打开私有控制台链接，不要共享此链接。窄屏先切到 **Project**。选择 **Simulator → Push notification**。可在应用已弹出授权请求时点击 Allow 或 Deny。加载本地 .apns / JSON 文件或编辑 JSON，核对应用 ID 和字节数。浏览器仅提交 JSON 内容。**Send locally** 只发一次推送。**Send & open** 需要运行中的前台应用和显式的 `aps.alert.title`，会先准备 XCTest，再发送并点击同名系统横幅。若提示横幅操作失败，请先检查屏幕和回调，避免重复投递。

### 命令行

下列方式任选一种。文件、内联和标准输入都使用原始 APNs 对象。CLI 会拒绝重复 JSON 键、非法数值以及错误的常见 aps 字段类型。

```sh
./harbor push relay --file examples/Relay/arrival.apns --request-id flight-204
./harbor push relay --alert 'Tap to view your flight' --title 'Arrival'
./harbor push relay --json '{"aps":{"alert":{"title":"Gate change","body":"See the board"}},"flight":"RL204","carousel":"D4"}'
printf '%s' '{"aps":{"badge":0}}' | ./harbor push relay --file -
```

- 文件和内联原文最多 64 KiB。去除可选的 Xcode 元数据 `Simulator Target Bundle` 后，紧凑 JSON 最多 4096 个 UTF-8 字节。目标字段若存在，必须与已安装应用完全一致。自定义字段保留给应用。
- 需要非空 `aps` 对象。`alert` 可为字符串或字典。带 `content-available` 的静默载荷可以测试输入，不能假设一定唤醒应用或存在可点击的横幅。详见 [Apple 载荷字段](https://developer.apple.com/documentation/usernotifications/generating-a-remote-notification)。
- `accepted:true` 只代表 simctl 接受命令。同一实例复用相同请求键和相同参数会得到 `replayed:true`，不会再次注入。若要验证新事件，请用新的请求键和可区分的内容。超时、`written:"unknown"` 或已有部分步骤执行时先查状态与事件。
- `PUSH_TOO_LARGE` 可查看实际字节数。`BUNDLE_MISMATCH` 时检查目标。`PUSH_REJECTED` 时核对安装、运行时和载荷。`NOTIFICATION_NOT_FOUND` 可能意味着通知尚未出现、横幅已消失或标题不符。仅在 `written:"none"` 且能确认目标仍可见时重试单个点击动作。

### 自动断言

HTTP、MCP、TypeScript 和 `./harbor call` 的设备接口只接受 `app.push` 的 `{"payload": ...}` 参数，不接受主机路径。已授权的 Relay 可运行下面的前台验证。每次冷启动应用以清空示例的内存状态，保留系统授权。示例使用独特的新标题和转盘，减少误匹配。

```sh
./harbor call relay flow - <<'JSON'
{
  "steps": [
    {"op":"app.launch"},
    {"op":"ui.wait","args":{"target":"alerts.status","label":"On","timeoutMs":30000}},
    {"op":"ui.wait","args":{"target":"alerts.opened","label":"No alert opened"}},
    {"op":"app.push","args":{"payload":{
      "Simulator Target Bundle":"dev.simharbor.Relay",
      "aps":{"alert":{"title":"RL204 transfer","body":"Tap for baggage claim"}},
      "flight":"RL204","carousel":"D4"
    }}},
    {"op":"ui.wait","args":{"target":"alerts.received","label":"RL204 transfer"}},
    {"op":"ui.openNotification","args":{"title":"RL204 transfer"}},
    {"op":"ui.wait","args":{"target":"alerts.opened","label":"RL204 transfer"}},
    {"op":"ui.wait","args":{"target":"bag.destination","label":"Carousel D4"}}
  ]
}
JSON
```

`ui.openNotification` 要求受管应用进程仍存活，限定 SpringBoard 中带有该应用显示名和精确标题的通知横幅。不会搜索历史通知或盲点坐标。系统 UI 标识可能随版本、语言改变，显示名也可能重名。请在专用模拟器上测试并使用唯一标题。自有应用在前台需要实现 [通知展示与点击回调](https://developer.apple.com/documentation/usernotifications/handling-notifications-and-notification-related-actions)，再用可访问性标识或已显式注册的 `runtime.wait` 业务字段作最终断言。仅发送和点击都不能通过冻结验收。

## 其他设备操作

[Limrun 的 iOS 设备文档](https://docs.limrun.com/ios/run-simulator) 中的 Post notifications 指 Darwin 系统通知。它不创建 APNs 横幅。SimHarbor 的本机 `notify` 命令只接受应用内名字后缀。例如在 Relay Debug 模拟器进程存活时，`refresh` 对应 `dev.simharbor.Relay.refresh`。

```sh
./harbor notify relay set refresh 17
./harbor notify relay get refresh
./harbor notify relay post refresh
./harbor tree relay --filter signals.count
```

`set` 只设置无符号 64 位状态，`post` 单独发出事件。状态依赖运行中的注册者。Relay 在 Debug 模拟器上监听 refresh，第一次发出后会显示信号计数 1。最后一个监听者退出后状态可能消失。写入后读值不符会返回 `NOTIFY_UNCONFIRMED`。没有通用的系统通知名或宿主命令入口。

```sh
./harbor call relay app.terminate
./harbor defaults relay write previewEnabled true
./harbor defaults relay read previewEnabled
./harbor defaults relay delete previewEnabled
./harbor launch relay --env DEMO_MODE=1
./harbor call relay app.metrics '{"samples":5,"intervalMs":250}'
```

- `notify`、`defaults`、`clipboard` 限本地 CLI，拒绝冻结任务、已附加调试器和未启动的模拟器。`defaults` 只处理当前应用域的单个键。写入 JSON 字符串、32 位整数或布尔值，读取结果为 defaults 的文本。修改前停止应用，之后重新启动。不能读写全局域。
- 关闭模拟器剪贴板自动同步后，可用 `./harbor clipboard relay --text 'Sample text'` 写入 1–4096 字符的虚构内容。该命令只对当前模拟器使用 pbcopy，不读取剪贴板，没有主机同步选项。
- `app.metrics` 在采样前后核对应用二进制、PID 和启动身份。每组 1–20 个样本，间隔 100–500 ms。每组调用会持有实例锁。需要持续观察时分组调用，留出操作窗口。macOS ps 的 CPU 百分比经过平滑且可以大于 100。常驻集以字节计。指标不能直接诊断卡顿、丢帧或主线程阻塞。
- `device.textSize` 接受 `{"size":"accessibility-large"}` 等 Dynamic Type 分级，`device.increaseContrast` 接受 `{"enabled":true}`。两项设置都读取结果确认。网页入口为 Text & contrast。
- `device.biometric` 接受单一 `action`。先用 `enroll`，在匹配机型的系统扫描提示出现后选 `faceMatch`、`faceNoMatch`、`touchMatch` 或 `touchNoMatch`。结束用 `unenroll`。仅发送预定义模拟器事件。登记状态可读回，扫描结果仍需验证应用 UI。网页入口为 Biometrics。
- 相关对照见 [Limrun 的 UI 自动化文档](https://docs.limrun.com/ios/automate-apps) 和 [Apple 通知授权说明](https://developer.apple.com/documentation/usernotifications/asking-permission-to-use-notifications)。本地接口没有提供云端租用、任意设备进程执行、麦克风音频注入、摄像头视频注入或应用卡顿事件流。麦克风权限仅控制访问，不产生音频。

完成后可用 `./harbor rm relay` 删除上面手动创建的实例。生成的 Swift 工程仍在 `$work/Relay`。
