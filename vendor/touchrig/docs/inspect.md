# 读取运行时状态（inspect）

`session inspect`（iOS）和 `android inspect`（Android）让 Agent 直接读取正在运行的 App：内存和 CPU、页面、存储、数据库、网络、推送。App 内由 RuntimeKit 采集和脱敏，Mac 端校验后返回 JSON。读取不改变应用状态。

支持 iOS 模拟器和 Android 的 Debug 应用，App 需要[集成 RuntimeKit](integrate.md)。Chrome 和鸿蒙尚未实现。

## 用法

下面以 iOS 为例，Android 的写法和差异见 [Android](#android)。

```sh
bin/apploop --json session inspect "$SID" process --samples 5 --interval-ms 500
bin/apploop --json session inspect "$SID" screen --views
bin/apploop --json session inspect "$SID" storage --path Documents/settings.json
bin/apploop --json session inspect "$SID" database --path Documents/app.sqlite --sql "SELECT id, title FROM notes LIMIT 20"
bin/apploop --json session inspect "$SID" network
bin/apploop --json session inspect "$SID" push
```

MCP 工具是 `apploop_session_inspect`，参数同名（驼峰写法）。

| 类别 | 不带参数时返回 | 进一步读取 |
| --- | --- | --- |
| `process` | 内存占用与峰值、CPU、最忙的 10 个线程、发热状态 | `--samples`（1–20）、`--interval-ms` 连续采样，附首末值和最大最小值 |
| `screen` | 当前控制器、控制器树、第一响应者、深浅色、字号、方向 | `--views` 附带整棵视图树 |
| `storage` | UserDefaults 的键、沙盒文件列表、URL 缓存大小、Cookie 数量 | `--key` 读一个键；`--path` 读一个文件，用 `--offset`、`--limit` 分段 |
| `database` | 沙盒里的 SQLite 文件 | `--path` 看表结构和行数；加 `--sql` 执行一条只读查询 |
| `network` | 最近的请求：地址、状态码、耗时、大小、错误 | `--seq` 看一个请求的头和正文；`--after` 接着上次往后读 |
| `push` | 通知权限、已送达、待发送、App 收到的推送 | 用 `session push` 发送 |

App 主线程卡住时，除 `screen` 返回 `SDK_STALE` 外，其他类别仍可读取，可配合 [LLDB](debugger.md) 查卡在哪里。

结果被截短时带 `truncated: true`。取不到的值是 `null`。

## 发送测试推送

```sh
bin/apploop --json session push "$SID" --payload '{"aps":{"alert":{"title":"标题","body":"正文"}},"order":7}'
```

推送直接送进模拟器，不经过 APNS 服务器，内容不超过 4096 字节。

| 返回 | 含义 |
| --- | --- |
| `sent: true` | 模拟器已接收，不代表已展示或被 App 处理。用 `inspect push` 核对 |
| `PUSH_NOT_AUTHORIZED` | App 还没有通知权限，先让它申请 |
| `PUSH_UNCONFIRMED` | 没有及时确认，推送可能稍后到达。先用 `inspect push` 核对，不要直接重发 |

新启动的模拟器里，通知服务可能很久才应答，机器繁忙时实测超过一分钟。这期间 `inspect push` 约 3 秒后返回，系统提供的各项为 `null`，表示未知，不是没有权限；`received` 照常可读。稍后重试即可。

App 在收到推送的回调里调用 `recordPush(userInfo)`，内容才会出现在 `received` 中。

## 真实输出（iOS）

以下来自 iPhone 模拟器上的 Input Lab，只摘关键字段。

```text
$ inspect process
memory: {"footprintBytes": 20695392, "peakFootprintBytes": 20711776, "residentBytes": 231194624}
cpu: {"percent": 1.7, "threadCount": 19, "threads": [{"name": "main", "percent": 1.2}, …]}

$ inspect storage --path Documents/lab.json
content: {"name":"Demo","token":"[REDACTED]"}

$ inspect database --path Documents/lab.sqlite --sql "select * from notes order by 1"
columns: ["id", "title"]   rows: [[1, "First"], [2, "Second"], [3, "Third"]]

$ inspect network
#1 GET http://127.0.0.1:9/lab?token=[REDACTED]  failed  10 ms  NSURLErrorDomain -1004: Could not connect to the server.
#2 GET https://example.com/                     200     915 ms  text/html  577 B
```

## Android

先连接 App 的状态流，再读取。类别用 `--kind` 指定，其余选项与上文相同。

```sh
TARGET=(--serial "$SERIAL" --lease-id "$LEASE")
bin/apploop --json android start "${TARGET[@]}" --component com.example.app/.MainActivity --stream
bin/apploop --json android inspect "${TARGET[@]}" --package com.example.app --kind process
bin/apploop --json android inspect "${TARGET[@]}" --package com.example.app --kind database --path databases/app.db --sql "SELECT id, title FROM notes LIMIT 20"
```

读取已有设备或模拟器时，用 `--allow-device` 代替 `--lease-id`。MCP 工具是 `apploop_android_inspect`。没有连接时返回 `ANDROID_STREAM_UNAVAILABLE`，读取不会自动建立连接。

| 类别 | 与 iOS 的差别 |
| --- | --- |
| `process` | `footprintBytes` 是 PSS，另有 `javaHeapBytes` 和 `nativeHeapBytes`；没有内存峰值 |
| `screen` | `controllers` 是 Activity 和 Fragment，尺寸单位是像素 |
| `storage` | 键写成 `<SharedPreferences 文件名>/<键>`；路径相对应用数据目录，如 `files/a.json`；返回 `cacheBytes`，没有 Cookie 数量 |
| `database` | 敏感列用临时视图遮住，查询带敏感列的表时不能选 `rowid`；不能写 `main.` 前缀 |
| `network` | 需要 App 添加 OkHttp 拦截器，见下文 |
| `push` | 读通知权限和已显示的通知；`registered`、`pending` 始终为 `null`；不支持发送测试推送 |

**网络**：Android 没有统一的拦截入口。在 Debug 源码集加一个扩展函数，在 Release 源码集返回原对象，然后在创建 `OkHttpClient` 时调用：

```kotlin
// src/debug
fun OkHttpClient.Builder.capture() = addInterceptor(dev.apploop.runtime.android.NetworkCapture.okHttpInterceptor())
// src/release
fun OkHttpClient.Builder.capture() = this
```

支持 OkHttp 3.12 及以上。`enabled: false` 表示 App 还没有添加拦截器。`HttpURLConnection`、WebView 和 WebSocket 不采集；其他网络库可以调用 `NetworkLog.begin(...)` 自行上报。

**推送**：收到推送时在 Debug 源码集调用 `AndroidRuntimeBridge.recordPush(...)`，内容才会出现在 `received` 中。

以下来自 Android 模拟器上的 Android Lab，只摘关键字段：

```text
$ --kind process
memory: {"footprintBytes": 38615040, "residentBytes": 160292864, "javaHeapBytes": 5495056, "nativeHeapBytes": 17483648}

$ --kind database --path databases/lab.db --sql "select * from accounts"
columns: ["id", "name", "authToken"]   rows: [[1, "Demo", "[REDACTED]"]]

$ --kind network
#1 GET http://127.0.0.1:9/lab?token=[REDACTED]  failed  20 ms    ConnectException: Failed to connect to /127.0.0.1:9
#2 GET https://example.com/                     200     1210 ms  text/html  577 B
```

## 网络采集（iOS）

`integrate` 生成的启动代码会自动开启。手动接入时，在 `startIfEnabled()` 和创建 `URLSession` 之前调用 `captureNetwork()`。

- 覆盖 `URLSession.shared` 和之后用 `.default`、`.ephemeral` 创建的会话，沿用原会话的 Cookie、缓存、代理和超时。
- 不覆盖上传任务、WebSocket、后台会话、`WKWebView` 和不走 `URLSession` 的网络库。列表里没有某个请求，不能证明它没有发出。
- 请求由 SDK 转发。怀疑它影响了 App 行为时，去掉 `captureNetwork()` 再对比一次。

## 安全

- 名称里含 `password`、`token`、`secret`、`cookie`、`authorization` 等字样的字段，在离开 App 前替换为 `[REDACTED]`。脱敏只看名称，放在普通字段或纯文本里的敏感内容不会被识别，请使用测试账号。
- 数据库以只读方式打开，只接受一条查询语句，最多运行 1 秒。写入、附加数据库和修改设置都会被拒绝。
- 只能读取应用自己的数据目录，不能通过 `..` 或符号链接越界。Keychain 和 Android Keystore 从不读取。

常见错误：`INSPECT_UNAVAILABLE` 表示 App 里的 RuntimeKit 太旧，需要更新并重新构建；`INSPECT_TOO_LARGE` 表示要缩小读取范围。完整字段和限制见 [iOS](../providers/runtime-kit/README.md#应用内检查inspect) 和 [Android](../providers/android-runtime/README.md#inspection) 的 RuntimeKit 说明。
