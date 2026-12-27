# SimHarbor v1 · 工程、操作和调试

协议标识为 `simharbor/v1`。本项目提供的是可复用的开放协议草案，尚未成为行业标准。命令 `./harbor schema` 给出完整目录，`./harbor describe NAME --schemas` 返回该实例此刻实际有权使用的子集、不可用原因及动态注册的业务动作。

| 文件 | 使用方式 |
| --- | --- |
| [project.v1.schema.json](../contracts/project.v1.schema.json) | 检查工程声明的基本格式 |
| [task.v1.schema.json](../contracts/task.v1.schema.json) | 检查任务、允许的输入文件和场景步骤 |
| [call.v1.schema.json](../contracts/call.v1.schema.json) | 检查传输请求的操作名和参数 |
| [operations.v1.json](../contracts/operations.v1.json) | 读取权限、实现来源、参数说明和是否有写入效果 |
| [paired-android.v1.json](../contracts/paired-android.v1.json) | 查询宿主选择配对时可用的 Android 与 TouchRig 操作上限 |

使用 JSON Schema Draft 2020-12。运行时还会验证文件归属、选择器互斥、场景最后一步必须是断言、暂停点引用和其他跨字段约束。[生成器](../simharbor/specs.py)与执行端共享操作目录。运行 `./scripts/contracts --check` 可以检查文件是否过期。

## 工程声明

把 `simharbor.json` 放在工程根目录。完整示例可见 [Beacon](../examples/Beacon/simharbor.json)。以下配置假定相应工程与 Bazel workspace 都存在，不使用的 profile 可以删除。

```json
{
  "version": 1,
  "bundleId": "dev.example.Inbox",
  "default": "xcode",
  "exclude": ["PrivateFixtures/", "*.local.json"],
  "profiles": {
    "xcode": {
      "kind": "xcode",
      "path": "Inbox.xcworkspace",
      "scheme": "Inbox",
      "configuration": "Debug"
    },
    "bazel": {
      "kind": "bazel",
      "target": "//ios:Inbox",
      "tests": ["//ios:InboxTests"]
    }
  }
}
```

- **Xcode** 支持工程或 workspace。使用共享 scheme，确保目标可构建到选中的模拟器。如果应用有多个目标，用 `bundleId` 指定其中一个。`test` 要有可执行测试的 scheme，完成后尝试恢复之前的应用。XCTest 必须提供可解析的 `xcresulttool get test-results summary`，至少一项通过且零失败。摘要缺失会报告 `TEST_RESULTS_UNAVAILABLE`，无法确认的结果不会标为通过。
- **Bazel** 用 `--profile bazel` 选择工程配置。显式 `--bazel //ios:Inbox` 可绕过清单快速指定一个 target。默认 Debug，Apple Silicon 使用 `sim_arm64`。期望目标生成唯一的模拟器应用包。构建时请求 `--apple_generate_dsym` 与 `--output_groups=+dsyms`，通过 [rules_apple 的输出组](https://github.com/bazelbuild/rules_apple/blob/main/doc/common_info.md)收集符号。存在 `MODULE.bazel` 时先构建一次，确保 lockfile 就绪再冻结验收任务。
- **预编译** 应用通过 `--app` 或 `install NAME FILE` 导入。支持 `.app`、仅含一个顶层应用的 `.zip` 或 `.ipa`。必须是 Simulator 产物，真机 IPA 不可直接运行，压缩包中的链接会被拒绝。
- **来源** 显式传入 `.xcodeproj`、`.xcworkspace` 或 `--bazel` 会直接生成配置。要使用清单中的插件与过滤规则，传入包含清单的目录。`flags` 为宿主认可的额外参数数组，不能由远端工具动态传入。工程依赖、外部路径、构建脚本和 flags 都需要事先审核。

| 模式 | 构建读取的位置 | 典型用途 |
| --- | --- | --- |
| `mirror` | 每次构建前通过 rsync 同步，忽略部分本地状态和敏感文件 | 人在原工程改代码，Agent 验证最新结果 |
| `copy` | 首次复制后独立保存，后续构建不再覆盖 | 编程、分支尝试、批量验收 |
| `live` | 直接使用原工程，过滤规则不应用于该目录 | 需要原目录布局的可信本地工程 |

## 生命周期

```bash
./harbor devices
./harbor up desk --project examples/Beacon --mode copy --run
./harbor --pretty describe desk
./harbor path desk
./harbor build desk
./harbor call desk app.install
./harbor launch desk --arg=-ExampleFlag --arg YES --env MODE=fixture
./harbor logs desk --lines 40 --seconds 90
./harbor media desk docs/images/iphone.png docs/images/bookmark.mp4
./harbor call desk app.status '{"waitMs":3000}'
./harbor stop desk
./harbor fork desk trial --boot
./harbor launch trial
```

`up` 默认创建并启动设备，`--run` 还会构建、安装和启动应用。传 `--reuse` 时仅复用同名同配置设备。`fork` 从关机设备复制工作区与当前数据，不继承任务授权。`reset` 擦除本实例的设备数据并重启，之后用 `run` 或 `app.install` 重新安装。`rm` 会删除实例文件与证据，独立副本需显式添加 `--discard`。不要对正在提交修改的实例做重置或删除。

## 常用操作

以下命令使用 `./harbor demo` 创建的 Beacon。`call` 最后一个参数也可以用 `@文件路径` 或 `-` 从标准输入读取。写入操作可指定 `--request-id`。

```bash
./harbor tree demo --compact --filter place
./harbor call demo ui.settle '{"stableMs":300}'
./harbor call demo ui.scrollTo '{"target":"place.save","direction":"up","maxSwipes":3}'
./harbor tap demo place.save
./harbor call demo ui.wait '{"target":"place.save","label":"Saved to journal"}'
./harbor call demo device.appearance '{"style":"dark"}'
./harbor call demo device.location '{"latitude":37.996,"longitude":-123.019}'
./harbor call demo device.location '{}'
./harbor call demo device.privacy '{"action":"grant","service":"photos-add"}'
./harbor call demo app.status
./harbor launch demo
./harbor call demo device.statusBar '{"mode":"preview"}'
./harbor screenshot demo
./harbor call demo device.statusBar '{"mode":"clear"}'
./harbor call demo app.url '{"url":"beacon://journal"}'
./harbor call demo ui.type '{"target":"journal.note","text":"Morning fog"}'
```

示例点按前先确认收藏状态，必要时先执行 `./harbor call demo runtime.reset`。控件优先选择稳定的 accessibility ID。`ui.wait` 支持 ID 和 label 同时匹配，`ui.tap`、`ui.press`、`ui.type`、`ui.check` 和 `ui.scrollTo` 只能选一个选择器。`ui.point` 和 `ui.drag` 使用相对于目标 App 的 0 到 1 坐标。`ui.settle` 比较多次可访问性快照，不能替代业务断言。`ui.rotate` 请求旋转，应用支持的方向决定最终显示。`app.push` 使用带 aps 字段的模拟通知，取决于应用本身的通知处理。

更改模拟器权限可能让 iOS 终止应用，应用中的未保存内容也会丢失。最好在 `app.install` 后、`app.launch` 前设置权限。`device.privacy` 成功时返回 `ok` 和观察到的 `appState`。若有 `nextOperation`，按提示用 `app.launch` 重新启动，或先用 `app.status` 检查退出原因。观察失败会保留已完成的授权回执，返回 `unknown` 和 `observationError`。不要因为观察失败重发授权操作。场景中的这一步也保存观察结果，宿主不会自动重启应用。上方示例显式冷启动了一次。

遇到系统选择器或确认弹窗时，先等预期控件完整出现。若控件已出现但还在移动，可用 `ui.settle` 和 `ui.check` 确认位置、可交互性，再点按并断言结果。新照片入库是异步的，控件树短暂稳定不能证明新文件已出现。[回读相册的例子](../examples/Cutleaf/tools/roundtrip-ios)会同时核实原视频和新增视频。

`media NAME FILE…` 从 Mac 导入测试图片、视频或 vCard 到当前设备，仅限本机终端使用。它不能模拟真实摄像头。`app.status` 在进程退出时会尝试匹配本机崩溃报告。`waitMs` 等待系统写入报告，最多 20 秒。报告缺失时返回 `APP_EXITED`，有证据才返回 `APP_CRASHED`。匹配符号后可读取出错文件与行号。网页在 Logs → Process 下展示这些信息。

`record NAME SECONDS` 可录制 1 至 60 秒。要边操作边录制，可依次调用 `video.start`、其他设备操作、`video.stop`。后者要求传入本次返回的 `recordingId`。自动结束上限 120 秒。通过 `video.status` 读取状态。录制完成后，结果包含本机路径和下载 URL 路径。

## 接入 TouchRig

`describe` 的 `capabilities` 是本次会话的实际授权。配对会话的 `platforms` 列出 iOS 和 Android。使用 `touchrig.inspect` 与 `android.touchrig.inspect` 读取同一种状态。例如传 `{"kind":"process","samples":2}`。`runtime.inspect` 和 `android.touchrig.runtime.inspect` 返回应用注册的业务状态与动作，和进程检查分开。完整调用顺序见[双端指南](touchrig.md)。

配对请求只接受最外层的 `requestId`。回执随宿主绑定保存。流式条件等待应携带最近一次快照的 `processInstance` 和 `seq`，后者作为 `after` 传入。遇到新进程或 `gap` 时重新取快照。连接实验室的 `./scripts/lab mcp` 与对应的 `client-mcp --url-file FILE` 使用同一套可用操作。独立的[工作区 MCP](workspaces.md)只读写显式授权的持久状态。

普通应用可直接通过独立的 [XCTest 执行通道](../simharbor/Bridge/Bridge.swift)操作。[XCUIAutomation](https://developer.apple.com/documentation/XCUIAutomation) 读取控件和注入手势，业务状态由应用选择性公开。

1. 已有项目先用 [TouchRig 集成计划](touchrig.md#接入现有工程)。手工集成时将 [RuntimeKit、RuntimeBridge、AppInspector、NetworkCapture、AnimationWatch](../examples/Beacon/TouchRig/) 的 Swift 源码和许可一起放入工程，按需加入虚拟 GATT。建议只在 Debug 模拟器目标编译。只做黑盒测试时不需要这些文件。
2. 在长期持有的业务对象中注册有限字段、参数枚举、端点和重置动作，启动桥接。参见 [HarborStore.swift](../examples/Beacon/Sources/HarborStore.swift) 与[计数器](../templates/Counter/App.swift)。生产构建不可包含测试入口。
3. 在清单顶层添加 `"touchrig": ["runtime", "gatt"]`。也可以在 `up` 时用 `--touchrig runtime --touchrig gatt`。只声明实际启用的通道。宿主会给启动进程提供对应开关。
4. 用 `describe` 检查 `plugins.runtime.actions`、`arguments`、`storage`、`endpoints` 和 `plugins.gatt.characteristics`。动作或参数没注册时先检查应用及当前构建版本。

```bash
./harbor call demo runtime.reset
./harbor call demo runtime.perform '{"name":"login","args":{"alias":"guest"}}'
./harbor call demo runtime.mock '{"endpoint":"forecast","outcome":"http-500"}'
./harbor call demo runtime.perform '{"name":"refresh"}'
./harbor call demo runtime.wait '{"where":{"storage.forecast":"error","network.forecast.hits":1}}'
./harbor call demo runtime.inspect
./harbor call demo runtime.reset
```

![网络端点返回 500 后的界面与运行状态](images/mock.png)

只有通过 RuntimeKit 查询的端点才会受 mock 影响。`gatt` 是应用内虚拟外设，支持 `2A37` 与 `FFF1`，不是物理蓝牙。以下命令可验证一次订阅与通知。

```bash
./harbor call demo gatt '{"action":"reset"}'
./harbor call demo gatt '{"action":"advertise"}'
./harbor call demo gatt '{"action":"scan"}'
./harbor call demo gatt '{"action":"connect"}'
./harbor call demo gatt '{"action":"subscribe","params":{"characteristic":"2A37"}}'
./harbor call demo gatt '{"action":"notify","params":{"characteristic":"2A37","value":86}}'
./harbor call demo gatt '{"action":"reset"}'
```

## LLDB 调试

### 结构化调试会话

```bash
./harbor call demo runtime.reset
./harbor debug demo attach '{"breakpoints":[{"path":"Sources/HarborStore.swift","line":51}]}'
./harbor tap demo place.save
./harbor --pretty debug demo status
```

点击可能立即收到 `DEBUGGER_STOPPED`，表示动作触发了断点。先检查当前状态。命令行可以将首次暂停标识保存在本地变量中。

```bash
STOP="$(./harbor debug demo status | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["stopId"])')"
./harbor debug demo threads "{\"stopId\":\"$STOP\"}"
./harbor debug demo stack "{\"stopId\":\"$STOP\",\"levels\":6}"
./harbor inspect demo --stop-id "$STOP" --command 'frame info'
./harbor debug demo continue "{\"stopId\":\"$STOP\"}"
./harbor debug demo detach
```

| 操作 | 参数与约束 |
| --- | --- |
| `attach` | 附加当前应用。可选 `breakpoints` 和 `stopOnEntry`，默认继续执行 |
| `launch` | 重启已安装的目标并等待调试器附加。默认在入口停止。可在启动前传断点，设置 `stopOnEntry=false` 后运行至断点 |
| `breakpoints` | 空参数查询，传完整 `breakpoints` 数组替换。包含 file/line 的项目使用 `{"path":"Sources/App.swift","line":24}`，符号使用 `{"symbol":"main"}`。空数组清除 |
| `status`、`pause`、`detach` | 查看、暂停、脱离。结束后再重启应用或执行验收 |
| `threads`、`stack` | 传当前 `stopId`。栈支持 threadId、startFrame、levels |
| `scopes` | 传 `stopId` 和 `frames[].id` 作为 frameId |
| `variables` | 传 `stopId` 和上一步返回的 variablesReference。输出限量且对敏感值脱敏 |
| `continue`、`next`、`stepIn`、`stepOut` | 传当前 stopId 和可选 threadId。动作后重新读取 status，不能复用旧 stopId、frameId 或 variablesReference |

![LLDB 在保存操作断点读到 Bool 局部变量及调用栈](images/debug.png)

`harbor inspect` 只在 Mac 终端可用。`--command` 支持 `frame variable`、`register read`、`disassemble --frame` 等限制命令，`--expr` 允许受信任开发者求值。原始输出可能含敏感信息，表达式可能有副作用。普通 MCP、HTTP、JSONL 均没有表达式执行入口。

### 独立的原生终端

```bash
./harbor lldb demo -- --batch -o 'bt all'
./harbor lldb demo
```

可以用 `./harbor launch demo --wait-for-debugger` 先挂起启动，再执行 `./harbor lldb demo`。向 `--` 后传入 Xcode LLDB 支持的参数。指定额外符号使用 `./harbor lldb demo --dsym /path/to/App.app.dSYM -- --batch -o 'image list'`。原生会话独占本沙盒的操作锁。其他 Agent 需要继续操作时先 detach 并退出。自动符号发现检查应用包旁的 `.app.dSYM` 或 Bazel 声明的 dSYM 候选，按主程序镜像 UUID 与架构校验后归档。构建回执中 `symbolStatus` 的 `matched` 表示找到匹配文件，`unavailable` 表示未发现候选，`unmatched` 表示无法确认任何候选匹配。Bazel 产生的相对源码路径会映射到当前工作区，结构化会话会在附加前加载匹配符号。其他路径重写、缺失 Swift 模块、优化级别及工具链仍会影响源码行和变量。参考 [LLDB DAP](https://lldb.llvm.org/use/lldbdap.html)。

## HTTP、Python 与 TypeScript

`./harbor serve demo --port 0` 会使用随机可用端口。Docker 方式需显式固定端口。浏览器 URL 的 `#` 后为 Bearer token，浏览器在加载后从地址栏移除，保存在该会话的 sessionStorage。

```python
from getpass import getpass
from uuid import uuid4
from simharbor.client import Client

client = Client(getpass("Private SimHarbor URL: "))
info = client.call("describe")
print(info["scopes"], sorted(info["capabilities"]))
print(client.call("ui.tree", {"compact": True, "limit": 20}))
print(client.call("screenshot", request_id=uuid4().hex))
```

需要保存长录像时使用 Python 的流式入口。下面的 `recording` 是 `video.stop` 或 `record` 的返回值。

```python
with open("review.mp4", "xb") as output:
    written = client.evidence(recording["url"], stream=output)
```

Node.js 18+ 和 TypeScript 可直接导入仓库内的 [Node 客户端](../clients/node/index.mjs)。它从相同的环境变量读入私有链接，自动生成请求 ID，支持显式传入稳定的 ID。以下示例假定已连接一个完成验收的实例。在仓库根目录用 ES 模块运行。

```js
import { HarborClient } from './clients/node/index.mjs'

const client = new HarborClient()
const info = await client.call('describe')
const context = await client.call('agent.context')
const proof = context.history?.at(-1)?.proofs[0]
if (proof) {
  const screenshot = await client.evidence(proof.image)
  console.log(info.platform, context.phase, screenshot.byteLength)
}
```

[操作类型](../clients/node/operations.d.mts)从同一目录生成。类型约束覆盖操作名和基础参数，实时权限、业务字段和跨字段条件仍由宿主检查。大型 MP4 建议用流式 HTTP 客户端下载，Node 示例的 `evidence` 会将全部内容读入内存。

直接使用 HTTP 时，连接 `http://127.0.0.1:PORT`，给私有路由发送 `Authorization: Bearer TOKEN`。`POST /v1/call` 要求 `Content-Type: application/json`，请求体最多 1 MiB。

```json
{"op":"ui.tap","args":{"target":"place.save"},"requestId":"repair-42-step-3"}
```

| 方法与路由 | 返回 |
| --- | --- |
| `POST /v1/call` | 成功为 `{"ok":true,"data":{}}`，失败为 `{"ok":false,"error":{"code":"…","message":"…"}}` |
| `GET /v1/frame.jpg` | 实时画面 |
| `GET /v1/capture/<id>.png` | 已保存截图 |
| `GET /v1/video/<recordingId>.mp4` | 已完成的录像，按块从 Mac 传送 |
| `GET /v1/proof/<sequence>/<round>-<scenario>` | 当前任务某次验收某一轮的图片，需 task 权限 |
| `GET /v1/review/<id>` | 当前实例的冻结标注图片，需 task 权限 |

CLI 可从 `SIMHARBOR_URL` 读取完整私有链接，或将无 fragment 的 URL 与 `SIMHARBOR_TOKEN` 分开设置，使用 `./harbor client describe` 调用同一网关。HTTP 传输成功不代表验收通过，须再检查 `data.phase`。`./harbor connect` 直接输出 MCP 客户端配置，`serve` 输出私有 URL，`mcp` 专用标准输出，`lldb` 使用原生终端。其他常用 CLI 操作输出 JSON。

## 大文件、操作后观察和本地交付

`agent.read` 的 `start` 从 1 开始，`column` 从 0 开始，按 Unicode 字符计算。每次最多 1500 行、48000 字符。`agent.diff` 每页最多 32000 字符。两者都可直接把响应的 `next` 用作下一次的 `args`。`next` 为空时已读完。版本改变会返回 `STALE_SOURCE`，必须从头重读。`agent.patch` 的前后片段各限 48000 字符。只有文件本身为空且版本匹配时才能用空的 `before` 初始化内容。

以下示例在 iOS 上只点一次分割，同时读取总时长文本和 TouchRig 已公开的片段数量。

```json
{"op":"ui.tap","args":{"target":"tool.split","observe":{"targets":["time.duration"],"fields":["storage.parts"]}},"requestId":"split-01"}
```

`ui.tap`、`ui.point`、`ui.drag` 可传 `observe`。`observation` 是手势交付后的一次快照，异步行为仍需 `ui.wait` 或 `runtime.wait`。如果响应为 `delivered: true` 且有 `observationError`，先查询状态，不能再点一次。Android 的交互使用独立工具集。

`deliver`、`pull`、`check-video` 和 `codex` 是本机 CLI 命令。配对网页通过 `/local/features` 发现主机明确开放的扩展，使用 `/local/action` 调用预先绑定的动作。`/local/ios.mp4` 和 `/local/android.mp4` 只允许读取固定文件名。返回的强 ETag 为快照 SHA-256，检查轨道时重新核对。这些网页扩展独立于通用 v1 操作。[实验室的 Docker 中继](../simharbor/console_relay.py)支持已绑定的双端操作、验收、截图和分块传片。可选的模型 CLI 入口只在本机原生控制台启用。

## 失败语义与回执

- 退出码 `0` 表示调用成功，`1` 表示断言、编译、测试或验收未通过，`2` 表示输入或配置无效，`3` 表示资源、能力或状态不允许，`4` 表示执行中断或结果不确定。人工中断终端通常为 `130`。HTTP 按错误类别返回 4xx 或 502。认证失败为 401 或 403。
- 写操作在独立实例的 SQLite 中先记意图，再记结果。相同请求 ID 和相同输入可重读原回执，`replayed=true` 表示没有再次执行。不同输入占用同一 ID 会返回 `REQUEST_CONFLICT`。读请求不保存这样的回执。`events --after N --limit M` 返回带游标的紧凑事件列表。
- `written=none` 表示未写，`partial` 表示操作只完成一部分，`unknown` 表示可能已送达。任何不确定状态都应先观察，禁止换请求 ID 盲重放。断网、杀进程和并发访问时，不能保证跨系统的严格一次性执行。
