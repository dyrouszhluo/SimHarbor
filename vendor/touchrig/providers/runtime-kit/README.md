# RuntimeKit

RuntimeKit 为 iOS Simulator 的 Debug App 提供应用主动注册的日志、登录态、路由、存储观察和测试网络。Input Lab 注册了完整示例。SDK 使用 Foundation、CryptoKit 和 Network，目标可设置为 iOS 16 或更高版本。

## 接入 Debug App

1. 把 `RuntimeKit.swift`、`RuntimeBridge.swift`、`AnimationWatch.swift`、`AppInspector.swift` 和 `NetworkCapture.swift` 加入 App target。为 Debug 配置设定 Swift Active Compilation Conditions `DEBUG`。接入代码也应放在 `#if DEBUG` 中。
2. 在主线程创建并保留一个 `RuntimeKit` 实例。先注册需要观察的字段和允许执行的测试动作，再调用 `try runtime.startIfEnabled()`。启动 App 时传入 `APPLOOP_RUNTIME=1` 以启用 RuntimeKit。通过 `simctl launch` 传环境变量时加上 `SIMCTL_CHILD_` 前缀。
3. 让被测业务通过显式注入的测试传输调用 `response(for:)`。对于超时和拒绝，按应用的错误分支处理。测试传输没有联网能力，接入层遇到拒绝时也应结束该请求。
4. 应用更新已注册的登录态、路由或存储后，可调用 `runtime.publish()` 主动推送完整快照。已注册的日志、测试网络计数和成功的测试操作会自动推送。结束调试时调用 `runtime.stop()` 停止传输。

### 独立观察点

下面的每个注册点可单独使用。示例变量由应用自己的测试业务逻辑维护。

```swift
runtime.registerLog("profile.loaded", fields: [
    "attempt": .integer,
    "source": .symbol(["fixture"]),
    "token": .redacted
])
runtime.log("profile.loaded", fields: ["attempt": .integer(1), "source": .symbol("fixture")])
```

```swift
runtime.observeLogin(aliases: ["demo-a", "demo-b"]) { (loginStatus, fixtureAlias) }
runtime.observeRoute(identifiers: ["home", "details"]) { currentRoute }
```

```swift
runtime.observeStorage("compactMode", as: .boolean) {
    .boolean(UserDefaults.standard.bool(forKey: "compactMode"))
}
```

```swift
runtime.registerEndpoint("profile", successBody: Data(#"{"name":"Demo"}"#.utf8))
runtime.registerAction("login", arguments: ["alias": ["demo-a", "demo-b"]]) { arguments in
    try fixtureSession.signIn(alias: arguments["alias"]!)
}
runtime.registerReset { fixtureSession.reset() }
```

日志仅接收已注册的事件和字段。已注册字段类型错误、符号不在允许列表中或字段规则为 `.redacted` 时，输出占位符 `[REDACTED]`。未通过类型或符号检查的存储值直接省略。注册者应使用固定测试代号、合成账号和安全计数，避免从账号、URL、日志文本或认证资料生成字段名及允许列表。登录状态可以更新为已过期并保留合成账号代号。未知代号和路由在快照中显示为 `null`。

测试动作的参数必须精确匹配已注册的参数名和固定值集合。抛出的错误映射为固定的 `ACTION_FAILED`，应用错误描述留在应用内。注册动作应保持同步且快速。网络超时在调用时立即返回确定性的超时结果。所有注册、观察、日志和调用都在主线程执行。

## 应用内检查（inspect）

App 集成后，Mac 端用 `session inspect <SID> <KIND>` 读取进程、页面、存储、数据库、网络和推送状态。只走回环推送连接，仅限 iOS Simulator 的 Debug 构建；读取不改动应用状态，主线程卡住时除 `screen` 外仍可读取，`push` 中暂时取不到的项为 `null`。

两个可选 API：

```swift
runtime.captureNetwork()          // 在 startIfEnabled() 和创建 URLSession 之前调用；未设置 APPLOOP_RUNTIME=1 时不做任何事
runtime.recordPush(userInfo)      // 在收到通知内容处调用，保留最近 50 条，供 inspect push 查看
```

| KIND | 内容 |
| --- | --- |
| `process` | 启动时长、内存占用、CPU 与最忙的 10 个线程、温度状态、低电量模式 |
| `screen` | 顶层控制器、控制器树（≤200）、第一响应者、深浅色、字号、方向、屏幕尺寸；`views` 附带视图树 |
| `storage` | 应用域 UserDefaults（≤500）、Documents/Library/tmp 文件（≤1000）、URLCache 与 Cookie 数量；可读单个键或按偏移读单个文件 |
| `database` | SQLite 文件（≤50）、表结构与行数（≤200）、单条只读 SQL（≤200 行，1 秒超时） |
| `network` | 最近 200 个请求；请求体和响应体各最多 64 KiB、合计 4 MiB，超出时先丢最早的 |
| `push` | 通知授权、远程注册状态、已送达和待发送通知、`recordPush` 记录 |

脱敏在应用内完成。名称（忽略大小写、`-`、`_`）含 `password`、`passwd`、`secret`、`token`、`authorization`、`cookie`、`credential`、`apikey`、`privatekey`、`sessionkey`，或含单词 `otp` 时，值替换为 `[REDACTED]`。适用于 UserDefaults、URL 参数、请求头、JSON 和表单内容、推送内容和 SQL 结果列。数据库文件、日志伴生文件、Cookie 文件和敏感命名的文件不返回原始内容。钥匙串从不读取。脱敏只看名称：放在普通名称下的密钥、纯文本或 URL 路径里的密钥、键值表中的值不会被识别。

限制：

- SQL 中读取敏感列得到 `NULL`（直接按列名选出时显示 `[REDACTED]`），因此别名、表达式和 `WHERE` 条件都拿不到原值。
- 超过单行上限（400000 字节）时列表或内容会截短并带 `truncated`。
- 网络记录覆盖 `URLSession.shared` 以及之后用 `.default`、`.ephemeral` 配置创建的会话。上传任务（含 `upload(for:from:)`）、WebSocket、后台会话和 `WKWebView` 不记录。
- 被记录的请求由 SDK 转发，转发会话复制原会话的配置，因此 Cookie、缓存、代理和超时保持不变。
- 认证质询（含证书校验）直接交给应用的会话或任务代理处理；取得原会话及其代理用到了非公开的 `session` 属性（仅 Debug）。没有代理时按系统默认处理。

## 动画观测

`AnimationWatch.swift` 处理回环推送连接上的录制请求：在 `CADisplayLink` 回调里读取选定图层子树的目标值和当前值，由后台队列把差异写入 `Documents/AppLoopWatch/`。它只在 `DEBUG` 下编译，无需额外注册；收到请求前不录制，录制不记录任何文字。文件桥接不支持录制。用法见[动画观测](../../docs/animation-watch.md)。

## Input Lab

开启 RuntimeKit 的 Input Lab 在应用标题下显示登录态、路由和最近一次资料读取的结果。Runtime 菜单也可手动触发登录、过期、路由和资料读取。使用一个运行中的 AppLoop 会话的 ID 从仓库根目录调用：

```sh
bin/apploop session runtime "$SESSION_ID" inspect --json
bin/apploop session runtime "$SESSION_ID" perform --params '{"name":"login","args":{"alias":"demo-a"}}' --json
bin/apploop session runtime "$SESSION_ID" mock --params '{"endpoint":"profile","outcome":"success"}' --json
bin/apploop session runtime "$SESSION_ID" perform --params '{"name":"fetch-profile"}' --json
```

把 Mock 结果改为 `http-500` 或 `timeout` 后重复资料读取，可以观察错误处理、日志以及 Mock 命中数。用 `clear` 清除 Mock 后读取会记录 `mock-miss`。`seed-inspect` 写入供 `inspect` 读取的合成数据（含 `lab.sqlite`），`send-request`（`target` 为 `refused` 或 `example`）发起一个可在 `inspect network` 中看到的请求，`enable-push` 申请无需弹窗的临时通知权限。执行 `expire` 后登录态会变为 `expired`，路由回到 `home`，资料读取动作返回 `ACTION_FAILED`。其余注册动作包括 `logout`、`switch-account`（接受 `alias`）和 `route`（接受 `home`、`profile` 或 `settings`）。

## 回环推送

已注册动作可将日志、网络和存储证据关联到会话时间线，使用方式见 [RuntimeKit 动作追踪](../../docs/runtime-traces.md)。

宿主可为启动的模拟器进程设置 `APPLOOP_STREAM_PORT`（十进制端口）和 `APPLOOP_STREAM_KEY`（本次会话独立的 64 位小写十六进制密钥）。启用推送时，SDK 从后台队列主动连接 `127.0.0.1`，完成双向 HMAC-SHA256 验证后推送状态，并通过同一连接接收测试操作。环境变量格式不合法时，启动会返回固定错误。密钥留在进程环境和内存中。

在同一应用中接入[相机和麦克风](../ios-camera/README.md)时，媒体中继独立使用 `APPLOOP_MEDIA_PORT` 和 `APPLOOP_MEDIA_TOKEN`。保留 `APPLOOP_STREAM_PORT` 与 `APPLOOP_STREAM_KEY` 给 RuntimeKit。只需要文件桥接时，同时省略这两个 RuntimeKit 参数。

每次连接或重连都会采集当前完整快照。在线时，每次 `publish()` 都会采集一份独立快照。待发送状态最多保留 16 份，溢出时丢弃最早的待发送状态，序号缺口可供宿主检测。连接断开时的最新状态会在重连后重新采集。基于后台定时器的心跳约每秒发送一次，主线程完成心跳探测后计数才会前进。

宿主每次只能提交一个操作。请求上限为 16 KiB，帧上限为 256 KiB。连接重试采用最长两秒的退避。已经接收过的变更请求 ID 在同一个 SDK 实例的生命周期内只能执行一次。变更 ID 集合达到 65,536 条时，SDK 拒绝新的变更请求。

## 文件桥接协议

启用 RuntimeKit 且两个推送环境变量均未配置时，使用文件桥接。

目录为 App 沙盒的 `Documents/AppLoopRuntime`。宿主在新进程启动前清理上次会话的桥接文件，启动后等待原子写入的 `ready.json`（`{"version":1}`）。

宿主串行操作，每次原子替换 `request.json` 并等待同一 ID 的 `response.json`。请求限制为 16 KiB。ID 是 32 位小写十六进制，应为每次新操作生成唯一值。进程内已处理 ID 会被忽略，响应写入失败会重试写入。重新启动时已存在的最后一个回执也会阻止相同 ID 再次执行。缺少有效 ID 或无法解码的请求不会产生回执。

| `action` | `params` |
| --- | --- |
| `inspect` | `{}` |
| `perform` | `{"name":"login","args":{"alias":"demo-a"}}`。无参数动作可省略 `args` |
| `mock` | `{"endpoint":"profile","outcome":"success"}`。支持 `success`、`http-500`、`timeout`、`clear` |
| `reset` | `{}`。执行应用的重置动作并清空 Mock、计数和日志 |

成功回执含 `id`、`ok: true` 和 `snapshot`。快照字段为：

- `login`（`status` 和 `alias`）、`route`、`storage`（注册的安全标量）。
- `network`（注册的端点及其 `outcome`、`hits`、`misses`）。未配置的端点每次请求都会产生未命中，未知端点直接拒绝。配置变更保留累计计数。
- `logs`（最近 100 条记录，含 `sequence`、`level`、`event` 和 `fields`）及 `actions`（注册的动作名）。
- `actionSpecs`（动作名到参数名、再到排序后的允许值数组；无参数动作为 `{}`）。供 Studio 生成表单。旧版 SDK 没有此字段。宿主发现某动作含不安全的名称或取值时，整个省略该动作的说明。

失败回执含 `id`、`ok: false` 和 `error`（固定 `code`、`message`）。错误代码包括 `INVALID_REQUEST`、`UNKNOWN_ACTION`、`UNKNOWN_ENDPOINT`、`INVALID_ARGUMENTS` 和 `ACTION_FAILED`。

## 验证

在装有 Xcode 和 Python 3 的 Mac 执行 `providers/runtime-kit/test.sh`。测试覆盖各项检查与脱敏、路径越界、SQL 写入拒绝、对本地回环服务器的网络记录、注册操作、文件回执重试、双向验证、独立推送、主线程暂停时的心跳、重连、重复请求和停止传输。脚本也验证未启用 `DEBUG` 时 SDK 无法引用。测试使用临时目录、回环连接和合成数据。

`examples/input-lab/build.sh /absolute/path/InputLab.app` 编译 Debug 示例。设置 `CONFIGURATION=Release` 会编译省略 RuntimeKit 的示例。
