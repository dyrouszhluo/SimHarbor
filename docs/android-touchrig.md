# 用 TouchRig 查看 Android 应用状态

`./harbor android touchrig` 使用当前 `SIMHARBOR_HOME` 里的私有 AVD、adb 服务和已绑定的应用。每个 Android 实例单独授权。已有 Android 工程、APK 和 MCP 会话默认不启用 SDK。命令行初始化、构建与设备要求见 [Android 沙盒](android.md)。

[Animation Watch](animation-watch.md) 可以逐帧查看 View 和已登记的 Canvas 区域。Cutleaf 已接入时间线、播放头和四个测试场景。

## 运行 Cutleaf 示例

以下命令会新建一台一次性设备。需要 JDK 17、SDK 35、Gradle 8.11.1，以及含 Kotlin Android 2.0.21 的依赖缓存或可访问的 Maven 仓库。已有离线快照但缺少 Kotlin 依赖时，按 [Android 构建说明](android.md) 重新准备快照，构建时带上 `--touchrig`。

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
./harbor android up -p examples/Cutleaf/android --package dev.simharbor.cutleaf --touchrig --run
./harbor android touchrig stream.snapshot
./harbor android touchrig runtime.inspect
./harbor android touchrig inspect '{"kind":"process","samples":2}'
./harbor android touchrig inspect '{"kind":"screen","views":true}'
./harbor android touchrig runtime.perform '{"name":"mute","args":{"value":"on"}}'
./harbor android touchrig runtime.mock '{"endpoint":"preset","outcome":"success"}'
./harbor android touchrig runtime.perform '{"name":"applyPreset"}'
./harbor android touchrig timeline.list '{"limit":20}'
```

在已有设备上运行 `./harbor android touchrig enable` 会保存授权、重建并安装 Debug 应用，然后冷启动。APK 模式下仅重新安装已绑定的 APK。请先保存未完成的编辑。只有集成了 SDK 的可调试 APK 才能完成握手。即使握手失败也可能已启动应用，检查错误中的 `launched` 字段与 `android status`。

Cutleaf 返回编辑页、导出页或结果页的 `route` 和四个编辑字段。以下状态均来自当前 Activity 中的实际剪辑工程。

| 字段 | 含义 |
| --- | --- |
| `storage.clips` | 时间线片段数，新工程为 1 |
| `storage.muted` | 静音开关，使用 `mute` 动作并传入 `value` 为 `on` 或 `off` |
| `storage.filter` | 当前滤镜，使用 `filter` 动作并传入 `name`，可用值见 `actionSpecs` |
| `storage.durationMs` | 考虑播放速度后的总时长，单位为毫秒 |

`applyPreset` 调用仅供调试的 `preset` 模拟端点。设成 `success` 后应用 Mono 滤镜。`timeout`、`http-500` 或 `clear` 保持原滤镜。检查 `network.preset.hits`、`misses` 和 `logs` 可区分匹配、未命中和响应结果。不联系外部服务。Cutleaf 的 `runtime.reset` 仅清除模拟配置、计数和日志，保留剪辑。其他应用的重置范围由各自的 Debug 注册代码决定。

## 观察操作与排查故障

- `inspect` 读取当前进程的资源、界面、存储、数据库、网络和通知。用 `kind` 选择 `process`、`screen`、`storage`、`database`、`network` 或 `push`。屏幕尺寸为像素，偏好项的键为 `prefs/key`。路径相对应用数据目录，只允许读取，SQLite 查询由 SDK 限制。需要网络内容时，使用 OkHttp 的调试客户端可安装 `NetworkCapture.okHttpInterceptor()`。离线 Cutleaf 没有 OkHttp 依赖，`enabled: false` 表示未采集。请只接入测试数据。
- `stream.status` 只读取连接状态。每个连接的服务期限为 20 分钟，检查 `expiresAt`。到期后使用 `stream.connect` 重新连接已启动的 SDK。`stream.disconnect` 关闭本次连接并移除自己的反向映射。正常 `android launch` 或 `android run` 会为新进程重新握手。
- `stream.snapshot` 是最近一次发布。检查 `connected` 和 `freshness`，保存 `seq` 和 `processInstance`。需要应用主线程即时确认时调用 `runtime.inspect`。短时间内多次变化可能形成多条记录。
- `stream.changes` 返回增量，使用 `nextCursor` 作为下一次的 `after`，每页最多 20 条。`stream.wait` 查询游标之后的一次新发布，支持一个字段的严格等值比较，等待上限为 5000 毫秒。先保存游标，再触发操作，最后用保存的游标查询。仅当 `matched` 为真且 `gap` 为假时，才能确认观察到匹配的变化。重新启动、SDK 重连或缓存淘汰可能导致缺口，此时重新读取快照。
- `timeline.list` 和 `timeline.incident` 的 `after` 是时间线游标，与 SDK 序号相互独立。`timeline.explain` 接受动作回执中的 `actionId`。事件里的 `explicit` 代表动作标识匹配，`inferred` 仅代表时间相近。界面点按记录资源 ID 或归一化坐标，不记录控件文案和输入内容。时间线保留于设备私有目录，断开后仍可查询。
- `diagnostics.checkpoint` 创建一个限时检查点。复现后把 `checkpointId` 传给 `diagnostics`，查看绑定应用的 Java 崩溃、原生崩溃和 ANR 证据。不传检查点则查询最近两分钟。留意 `missing`、`buffers` 和 `truncated`，日志缺失时无法排除崩溃。
- 对 `runtime.perform`、`runtime.mock`、`runtime.reset`，调用方可提供 32 位小写十六进制 `requestId`。同一设备上的同一请求 ID 和参数会复用持久回执，参数冲突会被拒绝。回执丢失时保留未确认标记。看到 `written: "unknown"` 时应先检查状态，避免以新 ID 重发。

例如，先保存新工程的快照，再点按分割并查询。

```sh
./harbor android launch
cursor="$(./harbor android touchrig stream.snapshot | python3 -c '
import json,sys
s=json.load(sys.stdin)["data"]
print(json.dumps({"after":s["seq"],"processInstance":s["processInstance"],"where":{"storage.clips":2}}))')"
./harbor android tap --id tool_split
./harbor android touchrig stream.wait "$cursor"
```

## 本机授权与清理

`./harbor android mcp` 在启动时读取本机授权。先调用 `android_discover` 查看可用工具，如 `android_touchrig_stream_snapshot`。只读模式 `--read-only` 隐藏且拒绝 SDK 写操作，包括连接、断开和创建检查点。配对控制台使用 `android.touchrig.` 前缀，例如 `android.touchrig.stream.snapshot`，还需宿主授予对应的访问权限。更改绑定后重新连接控制台或 MCP。

`./harbor android touchrig disable` 将断开并停止已运行的绑定应用，撤销后续授权。之后用 `./harbor android run` 可重新构建不含 SDK 的普通 Cutleaf。完成后执行 `./harbor android down` 会删除这台设备、SDK 时间线及回执。自动化回归可执行 `./scripts/smoke-android-touchrig`，脚本始终使用新实例并保留私有检查报告。

## 接入其他应用

1. 在可信工程的 Debug 源集引入 [Android RuntimeKit](../vendor/touchrig/providers/android-runtime/README.md) 的 core 和 android 模块，并在 Debug 清单声明 `android.permission.INTERNET`。示例的 [Gradle 配置](../examples/Cutleaf/android/app/build.gradle) 只在 `-Psimharbor.touchrig=true` 时编译调试源。授权后的 SimHarbor Gradle 构建会传入此属性。可直接构建示例 `gradle -p examples/Cutleaf/android -Psimharbor.touchrig=true :app:assembleDebug`。
2. 参考 [CutleafDebug.kt](../examples/Cutleaf/android/app/src/touchrig/kotlin/dev/simharbor/cutleaf/CutleafDebug.kt)，在主线程用固定符号注册允许的观察字段、动作及参数选项。不要注册账号信息、路径、令牌和自由文本。对非 SDK 触发的变化调用 `publish()` 或发布已注册的日志。
3. 使用 `AndroidRuntimeBridge.startIfOptedIn`。它检查 debuggable 标记和启动参数 `apploopRuntime=true`。Activity 销毁时关闭桥接。仅在配置变化时保留连接配置。单独构建 Release，确保最终 APK 无 SDK 类和调试专用权限。
4. 宿主会核对已登记的模拟器、私有 adb 和包进程 PID，通过 `run-as` 将一次性配置写到应用私有目录。SDK 经对应的 adb 反向映射连接回环地址，双方验证 HMAC 后才交换数据。任何远程输入都不能指定设备、端口、凭证、宿主文件路径或 adb 命令。断线时不会退回文件通道重发写操作。
