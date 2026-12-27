# 动画观测（animation watch）

有些问题只出现在过程里：弹窗本该下滑，却先向上弹了一下；两个应该同步的视图只在中间几帧错开。开头和结尾的截图看不出来。动画观测在录制期间逐帧记录选定的图层子树，之后按节点、时间查询，把过程变成可以比较的数字。

3.5.0 之后新增。仅 iOS 模拟器的 Debug 应用。CLI 是 `session watch`，MCP 是 `apploop_session_watch`（`ios` 和 `all` 分组）。

要自动判定通过与否，用[动画检查](motion-checks.md)。

## 记录什么

Core Animation 里每个图层有两份值：

| 名称 | 来源 | 含义 |
| --- | --- | --- |
| 目标值（model） | `CALayer` 本身 | 代码设定的值，动画要到达的状态 |
| 当前值（presentation） | `layer.presentation()` | 这一帧动画走到了哪里 |

应用在主线程的 `CADisplayLink` 回调里遍历子树，只复制数值；量化、比较和写文件在后台串行队列完成。录制结束后，宿主把文件移到会话目录并校验，之后的查询都在 Mac 上算。

```mermaid
flowchart LR
    A[watch start] --> B[触发动画]
    B --> C[watch stop]
    C --> D[report 看观察项]
    D --> E[frames / tree / compare 追查]
```

## 给应用接入

RuntimeKit 现在是五个 Swift 文件：`RuntimeKit.swift`、`RuntimeBridge.swift`、`AnimationWatch.swift`、`AppInspector.swift`、`NetworkCapture.swift`。

| 现状 | 做法 |
| --- | --- |
| 手动加过文件 | 把五个文件一起更新到当前版本，新增的加入 App target。只换其中几个会编译失败 |
| 用 `integrate apply` 接入过 | `integrate status` 取摘要，`integrate remove` 后重新 `plan`、`apply`。改过的套件文件会保留，先看 `kept` |
| 还没接入 | 按[接入说明](integrate.md)或 [RuntimeKit](../providers/runtime-kit/README.md) |

注册代码无需改动。应用仍按原方式启动 RuntimeKit，会话由 `session start` 建立连接。旧版 SDK 收到录制请求时返回 `SDK_OUTDATED`。

## 一次完整操作

以内置 Input Lab 为例。它注册了动作 `animate`，参数 `scene` 有四个值。

| `scene` | 画面上发生什么 | 节点标识 |
| --- | --- | --- |
| `sheet` | 面板下滑到位 | `lab-sheet` |
| `sheet-wrong-way` | 故意的缺陷：面板先上移再下滑 | `lab-sheet` |
| `pair` | 两个视图用同一曲线移动 | `lab-pair-a`、`lab-pair-b` |
| `pair-drift` | 故意的缺陷：两者曲线不同 | `lab-pair-a`、`lab-pair-b` |

```sh
bin/apploop --json session start --demo
# 记下 session.id 为 SID，轮询到 running
bin/apploop --json session status "$SID"

bin/apploop --json session watch "$SID" start --target lab-sheet
bin/apploop --json session runtime "$SID" perform --params '{"name":"animate","args":{"scene":"sheet-wrong-way"}}'
bin/apploop --json session watch "$SID" stop
```

自己的应用可以用 `session tap` 或手动操作触发。先 `start` 再触发，才能录到起点。录制到时长上限（默认也是最长 15 秒）会自行结束，动画要在这之前触发。画面静止不写文件，留长一些没有代价。之后任何读取操作会把文件取回。

`start` 输出：

```text
{"recordingId": "8d9e4affe134a78baeac21f64270f227", "state": "recording", "samples": 1, "changedFrames": 1}
```

### 弹窗是不是先往上跳

```sh
bin/apploop --json session watch "$SID" report
bin/apploop --json session watch "$SID" frames --node lab-sheet --limit 60
bin/apploop --json session watch "$SID" tree --at-ms 1300
```

先看 `observations`。这个场景要找的是 `channel` 为 `y` 的 `wrongWay`：净位移向下，第一段却向上。屏幕坐标 y 向下为正，所以 `firstDelta` 为负表示上移。再用 `frames` 看每个采样里目标值和当前值的变化，用 `tree` 看那一刻整棵子树的位置。

`report` 输出（iPhone 模拟器实录，只摘关键字段）：

```text
samples: 257  changedFrames: 41  late.count: 0
cost: {"maxSampleMs": 2.674, "meanSampleMs": 0.433}
observations:
  {"type": "wrongWay", "channel": "y", "fromMs": 1270.9, "atMs": 1354.25, "firstDelta": -18.24, "netDelta": 265.75, "node": "#3"}
nodes[lab-sheet].segments.y:
  {"fromMs": 1270.9, "toMs": 1354.25, "from": 174.25, "to": 156.01, "delta": -18.24}
  {"fromMs": 1370.92, "toMs": 1870.91, "from": 156.01, "to": 440.0, "delta": 283.99}
```

`frames` 输出（整理成表）：

```text
i     tMs       目标值 y   当前值 y
76    1270.9    156.0      174.25
77    1287.57   156.0      168.71
78    1304.24   156.0      163.94
79    1320.91   156.0      160.02
80    1337.57   156.0      157.24
81    1354.25   156.0      156.01
82    1370.92   440.0      156.0
83    1387.57   440.0      170.41
84    1404.25   440.0      185.62
85    1420.9    440.0      200.33
86    1437.57   440.0      214.74
87    1454.24   440.0      228.77
…
```

### 两个视图是否一直对齐

```sh
bin/apploop --json session watch "$SID" start --target lab-pair-a --target lab-pair-b
bin/apploop --json session runtime "$SID" perform --params '{"name":"animate","args":{"scene":"pair-drift"}}'
bin/apploop --json session watch "$SID" stop
bin/apploop --json session watch "$SID" compare --node lab-pair-a --node lab-pair-b
```

| 字段 | 读法 |
| --- | --- |
| `aligned` | 每个比较过的采样是否都在容差内 |
| `firstDivergenceMs` | 第一次超出容差的时间 |
| `channels.<项>.maxDelta` | 各项的最大差值及时间 |
| `constantOffset.aligned` | 两者有固定间距时，间距是否保持不变 |
| `worst`、`missing` | 差得最多的几帧；只有一方存在的时段 |

`--tolerance`（0–100，默认 0.5）作用于位置和尺寸（pt）。透明度容差固定 0.02，旋转取容差和 1° 的较小值。

`compare` 输出（摘录）：

```text
aligned: false  firstDivergenceMs: 1648.86  samplesCompared: 32
channels.y: {"maxDelta": 77.37, "atMs": 1948.85}
worst[0].delta: {"x": 0.0, "y": 77.37, "w": 0.0, "h": 0.0, "opacity": 0.0, "rotation": 0.0}
```

比较两次录制时加 `--other-recording-id`，第二个节点在那份录制里查找，两边按各自开始运动的时刻对齐，必要时在相邻采样间插值。适合核对“改之前和改之后是否一致”。

## 查询参数

| 操作 | 参数 | 返回 |
| --- | --- | --- |
| `start` | `--target` 最多 8 个（可省略），`--duration-ms` 100–15000，默认 15000 | `recordingId`、状态 |
| `stop` | `--recording-id` 可选 | 取回文件并附报告 |
| `status` | `--recording-id` 可选 | 录制状态 |
| `list` | 无 | 本会话保存的录制 |
| `report` | `--recording-id` 可选 | 节点摘要、分段运动、观察项、丢帧和开销 |
| `frames` | `--node` 必填，`--after`、`--limit` 1–240 | 逐采样的目标值和当前值 |
| `tree` | `--at-ms` 必填 | 该时刻的子树 |
| `compare` | 两个 `--node`，可选 `--other-recording-id`、`--tolerance` | 差异汇总 |

省略 `--recording-id` 时取最新一份。`list`、`report`、`frames`、`tree`、`compare` 在会话结束后仍可用。

| 错误码 | 处理 |
| --- | --- |
| `SDK_OUTDATED` | 更新应用里的 RuntimeKit 并重新构建 |
| `SDK_UNAVAILABLE` | 应用没有连上推送通道，检查是否启动了 RuntimeKit |
| `SDK_NO_RECEIPT` | `start` 没有回执，应用可能已在录制，按提示的 `recordingId` 查 `status` |
| `WATCH_ACTIVE` | 先 `stop` 正在进行的录制 |
| `WATCH_QUERY_INVALID` | 节点选择器无匹配或有多个，按列出的候选改用 `#编号`；结果过大时调小 `--limit` |

- **目标怎么匹配**：先按 `accessibilityIdentifier`，再按类名（`Module.Type` 或 `Type`），取窗口先序中的第一个。开始时不存在的目标在每一帧继续查找，录制中途创建的弹窗也能录到。不写 `--target` 会记录全部 App 窗口。
- **节点怎么指定**：`#12` 是节点编号，也可用目标串、标识或类名。匹配到多个时报错并列出候选，改用编号。同一视图离开窗口再回来会得到新编号。
- **几何量**：查询结果里的 `x`、`y` 是屏幕上外接矩形的中心，`w`、`h` 是外接矩形尺寸，`opacity` 已乘上祖先的值，`rotation` 单位是度。
- **节点上的 `inherited`**：自身数值没变，运动来自祖先。

## 存储格式

应用写入 `Documents/AppLoopWatch/<recordingId>.jsonl`，宿主移到 `<会话目录>/watch/`（文件 0600，目录 0700），每个会话最多保留 20 份，超出删最旧的。会话结束后仍可查询。

| 行 | 内容 |
| --- | --- |
| `header` | 版本、录制 ID、屏幕尺寸与缩放、时长、目标 |
| `frame` | 采样序号 `i`、毫秒时间 `t`，以及 `add`、`remove`、`set` |
| `end` | 结束原因、采样数、有变化的帧数、主线程遍历耗时 |

**只存图层自身的值。** 文件里是相对父图层的 position、bounds、anchorPoint、transform、sublayerTransform、透明度、隐藏、圆角。父视图移动时只有父节点产生一条变化，几百个子节点不用重复写；屏幕坐标由宿主在查询时逐层相乘得到。

**只存差异。** 新节点写一次完整值（默认值省略），之后只写变了的字段。当前值只写和目标值不同的部分。数值先量化（长度 0.01，变换 0.00001）再比较，浮点抖动不会变成变化。完全没变化的采样不写行，下一行用 `hold` 记下静止持续到什么时候，查询不会跨静止段插值。`late` 表示错过了几个显示周期。

上限：8 MiB、1500 个节点、100 层、2000 个采样。到上限即结束（`reason: "limit"`），单帧超过节点或层数时标 `truncated`。应用退到后台记为 `background`。没有 `end` 行的文件按 `interrupted` 处理，已写入的部分仍可读。

## 观察项怎么读

`report` 的观察项只根据当前值的曲线计算。

| 类型 | 含义 | 触发门槛 |
| --- | --- | --- |
| `wrongWay` | 净变化朝一个方向，第一段却朝反方向 | 位置尺寸 0.5 pt，透明度 0.02，旋转 0.5° |
| `overshoot` | 越过最终位置后又回来，`amount` 是越过量 | 同上 |
| `returned` | 离开后回到起点，净变化几乎为零 | 同上 |
| `jump` | 单个采样里 `x` 或 `y` 突然大幅移动，明显大于相邻步长 | 大于 8 pt |
| `unsettled` | 最后一个采样时当前值仍与目标值不同 | 同第一行 |

这些是事实，不是结论。弹簧动画本来就会 `overshoot`，预备动作会产生 `wrongWay`，呼吸效果会 `returned`，录制时长不够会 `unsettled`。要判断是不是缺陷，需对照设计预期。没有观察项也不证明动画正确：幅度低于门槛、节点未被列出或目标没录到，都不会出现。先看 `targets[].found`、`coverage`、`late` 和 `truncated`。

## 限制

- 只支持 iOS 模拟器的 Debug 应用，不支持 Android 和 iOS 真机。
- `presentation()` 是对屏幕内容的近似，不是渲染服务的真实画面。需要看像素时另取画面预览。
- 录制中途才创建的视图，第一个采样还没有当前值，动画最前面约一帧量不到。上例设计上移 24 pt，录到约 18 pt。需要精确幅度时让视图先出现再触发动画。
- 不改变图层几何和透明度的效果看不到：Metal、视频、着色器、原地重绘的内容，以及颜色等未记录的属性。
- SwiftUI 只能看到它实际创建的平台图层，一个 SwiftUI 视图未必对应一个节点。
- 键盘窗口不录。可编辑和安全输入控件只记自身，不展开内部。不记录任何文字。
- 录制本身占用主线程时间，节点越多越明显。`report.cost` 给出 `maxSampleMs` 和 `meanSampleMs`。用 `--target` 缩小范围；分析卡顿时要扣除这部分影响。
- 同时只能有一份录制（`WATCH_ACTIVE`）。没有前台窗口或无法建文件时返回 `WATCH_UNAVAILABLE`。
