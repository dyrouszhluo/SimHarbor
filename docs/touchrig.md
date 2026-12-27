# 在同一对移动设备上用 TouchRig、Docker 和 Agent

屏幕上的“已导出”只说明界面变了。实际验收还要知道剪辑项目有没有变、文件是否刚刚生成、下载下来的内容是不是这一版。SimHarbor 把这些检查分开做，再用同一份运行记录关联它们。用 Cutleaf 操作一次即可看到整个过程。

[Animation Watch 指南](animation-watch.md)介绍 iOS、Android、HarmonyOS 的网页录制、同步回放和一致性对比。

## 启动实验室

需要 Mac、Python 3.9+、Xcode 和 iOS 17+ 模拟器运行时。双端模式还需要 [Android 工具链](android.md) 和 Kotlin 2.0.21 构建依赖。验收需要 FFmpeg 和 ffprobe。首次使用项目专属 Linux 虚拟机需要联网，已有工具和缓存会复用。

```sh
./harbor doctor
./harbor android doctor
./scripts/setup-media
./scripts/lab up
./scripts/lab open
```

如只装了 Xcode，跳过 Android 检查并使用 `./scripts/lab up --ios-only`。支持 `--profile bazel`、`--port 7418` 和 `--wait 0`。在仓库根目录执行，默认数据目录为 `~/.simharbor-touchrig`，可用 `SIMHARBOR_HOME` 指定专用目录。不要与另一个正在编辑应用的沙盒共用数据目录。`up` 重复执行会检查并复用配置一致的会话。`status` 的 `ready` 表示网关及其授权探测成功，业务状态还要读 SDK。

网页的 **Side by side** 展示两台真正在运行的模拟设备。切到 **iOS → Inspect → TouchRig** 可以选择平台和操作，双栏里的 Android 侧也有 TouchRig 入口。用 **Acceptance** 跑固定场景，结果页可以播放、检查和复制两份成片。

```sh
./scripts/lab status
./scripts/lab call describe
./scripts/lab call touchrig.inspect '{"kind":"process","samples":2}'
./scripts/lab call touchrig.stream '{"operation":"snapshot"}'
./scripts/lab call android.touchrig.stream.snapshot
./scripts/lab call android.touchrig.inspect '{"kind":"screen","views":true}'
./scripts/lab verify --inspect --transfer
```

`verify` 会重置示例时间线并重新导出，先保存要保留的作品。它执行界面动作和断言，验证媒体内容，匹配两端 SDK 的片段数、滤镜和时长，再下载完整视频并与验收摘要比对。`--inspect` 另外验证每端的六类状态查询。能读取网络和通知状态，不代表已开启网络采集或收到过推送。`--transfer` 仅限双端，会将成片各导入对侧媒体库并验证重复请求回执。导出完成晚于等待上限仍记失败，之后出现的同名文件不会替前一次检查补分。`verify` 不运行原生测试，按需使用 `workspace run --test` 或 `scripts/cutleaf --check`。

```sh
./scripts/lab stop
SIMHARBOR_HOME="$HOME/.simharbor-touchrig" ./scripts/isolated stop
```

第一行关闭配对网关和示例设备，保留示例应用数据。只想关闭服务可加 `--keep-devices`。第二行用于默认数据目录下的专用 Linux 虚拟机，确定没有其他运行中的任务再停。若自定义数据目录，请沿用它。前台运行方式为 `./scripts/isolated cutleaf --touchrig`。已有本地 Docker 引擎可用 `./scripts/cutleaf --docker --touchrig`。这两条前台命令沿用普通 `harbor` 的默认目录 `~/.simharbor`，除非显式指定 `SIMHARBOR_HOME`。

## 让编码 Agent 连接

- `./scripts/lab connect` 输出本次启动的 MCP 配置。拷贝 `mcpServers` 项给支持 stdio 的客户端。配置引用权限为 0600 的本地文件，不含令牌本身。服务重开后重新生成配置。选择当前实例的另一种方法是把 `./scripts/lab mcp` 作为 stdio 入口。
- 已经有前台网页和私有链接时，可从私有环境变量 `SIMHARBOR_URL` 或 `./harbor client-mcp --url-file PRIVATE_FILE` 接入。文本文件只放一行完整链接，权限限制为当前用户。不要把链接贴进聊天、工单或代码。
- 直接接 Mac 的现有沙盒时，用 `./harbor connect BOX --android`。Android 使用另一份专用目录时改用 `--android-home PATH`。`--device-only` 不允许配对或访问 TouchRig 调试数据。单独使用只读 Android MCP 可运行 `./harbor android mcp --read-only`。
- 要让 Agent **修改源码**，先给独立副本[分配任务](agent.md)，然后使用 `./harbor connect BOX --edit`，或用[独立工作区 MCP](workspaces.md)只授权指定文件。实验室默认授权控制设备和执行固定构建流程，不会自动开放源码编辑。

可直接交给 Agent 的任务示例：

> 先调用 harbor_discover，只使用当前会话声明的操作。读取两端 TouchRig 快照，记录 processInstance 和 seq。确认编辑器已打开、只有一个片段后，在 Android 上按一次 tool_split。写操作带唯一 requestId。等待 storage.clips 变为 2，核对同一进程、matched、freshness 和 gap，再查时间线。遇到设备忙、断点中断或回执未知，先观察，避免重复点击。最后汇报触发动作、观测到的变化及未验证的部分。

下面是同一过程的 Python 版本。例子要求 Android 位于原始 8 秒片段的编辑界面，先关闭预览并还原示例，或使用新建的实验室。

```python
from uuid import uuid4
from simharbor.client import Client

client = Client()  # 从 SIMHARBOR_URL 读取当前私有链接
state = client.call("android.touchrig.stream.snapshot")
assert state["connected"] and state["freshness"] == "fresh" and not state["gap"]
assert state["snapshot"]["storage"]["clips"] == 1
receipt = client.call("android.tap", {"target": "tool_split"}, uuid4().hex)
event = client.call(
    "android.touchrig.stream.wait",
    {
        "after": state["seq"],
        "processInstance": state["processInstance"],
        "where": {"storage.clips": 2},
        "timeoutMs": 5000,
    },
)
assert event["matched"] and not event["gap"] and event["freshness"] == "fresh"
assert event["processInstance"] == state["processInstance"]
print(receipt["requestId"], event["matchSeq"])
```

## 哪些能力复用当前会话

| 需求 | 操作 | 使用条件 |
| --- | --- | --- |
| 读取两端进程、屏幕、存储、数据库、网络、通知 | `touchrig.inspect`、`android.touchrig.inspect`，参数 `kind` 为 `process / screen / storage / database / network / push` | 开启 Debug RuntimeKit，使用测试数据。通知服务超时时可能只返回部分字段 |
| 实时状态、增量和条件等待 | `touchrig.stream`，`android.touchrig.stream.*` | 使用前一次 `processInstance` 和 `seq`。断线、换进程或历史缺口时重新读快照 |
| 解释一次手势或 SDK 动作 | `touchrig.timeline`、`android.touchrig.timeline.*` | 结合动作 ID、时间线和对应状态，区分 SDK 明确报告的因果关系和基于时序的推断 |
| Android 动画采样和判定 | `android.touchrig.watch.*`、`android.touchrig.motion` | 需要接入 Debug 观察器。先停止录制并导出，再删除 AVD |
| iOS 动画采样和判定 | `touchrig.watch`、`touchrig.motion` | 采集后可关机再查。`failed` 和 `inconclusive` 都不能算通过 |
| 业务动作和网络模拟 | `runtime.inspect / perform / mock / reset`，`android.touchrig.runtime.*` | 只允许应用注册的动作、字段及端点。`reset` 的业务含义由应用定义 |
| 调试、日志和证据 | `debug`、`app.logs`、`android.logs`、`android.touchrig.diagnostics` | LLDB 只转发结构化操作。任意表达式和 Android JDI 留在宿主本地 |
| 模拟通知和蓝牙 | `app.push`、`gatt` | 见 [iOS 通知](ios-notifications.md)及 [GATT](protocol.md)。模拟器夹具不验证真实 APNs 服务端 |
| 配对设备和图片 | `harbor_observe`、`harbor_android_screen`、Python `frame() / android_frame()`、Node `frame() / androidFrame()` | 需要实际绑定的设备 |

客户端先查询 `describe`，传 `{"schemas":true}` 获得当前参数。MCP 可先用 `harbor_discover`，再用 `harbor_call`。Android 检查可直接调用 `harbor_android_inspect_app`。iOS 支持直接入口 `harbor_inspect_app`、`harbor_stream`、`harbor_timeline`、`harbor_watch`、`harbor_motion_check`。v1 写入只在最外层使用一个 `requestId`。回执和绑定关系一并检查。设备重建、输入不同或换操作都不能直接复用旧回执。[Android 授权、有效期和手动重连](android-touchrig.md)有独立说明。

以下本机 CLI 用法假设已有名为 `demo` 的 Beacon 沙盒。看录制结果再选择节点编号，不能把上一次的 `#36` 当成固定业务 ID。

```sh
./harbor inspect-app demo process --samples 2
./harbor stream demo snapshot
./harbor watch demo start
./harbor call demo ui.tap '{"target":"place.save"}'
./harbor watch demo stop
./harbor timeline demo list
./harbor watch demo report --recording-id RECORDING_ID
./harbor motion-check demo --recording-id RECORDING_ID \
  --checks '[{"id":"frames","type":"smooth","node":"#36","maxMissed":0}]'
```

## 接入现有工程

仅需要安装、UI 自动化、截图和底层调试时无需改动应用。要让 Agent 直接读到业务状态，先看接入计划。下面用指定工程目录，含多平台或多目标时加 `--platform`、`--target` 或 `--module`。

```sh
app=/absolute/path/to/my-project
./harbor touchrig --json --project "$app" integrate plan --kit runtime
./harbor touchrig --json --project "$app" integrate apply --kit runtime --digest PLAN_DIGEST
./harbor touchrig --json --project "$app" integrate status
./harbor up inbox --project "$app/MyApp.xcodeproj" --scheme MyApp --touchrig runtime --mode copy --run
./harbor inspect-app inbox process
./harbor stream inbox snapshot
```

`plan` 只读。检查文件差异及手工步骤，再将 `planDigest` 传给 `apply`，后者会修改所选工程。撤回时用 `integrate status` 的摘要执行 `./harbor touchrig --json --project "$app" integrate remove --digest PLAN_DIGEST`。原始备份在 `.touchrig` 中，不要提交该目录。使用 `--mode copy` 后，原项目和副本的后续变化互不传播。请参照 [Beacon](../examples/Beacon/Sources/HarborStore.swift) 或 [Cutleaf Android](../examples/Cutleaf/android/app/src/touchrig/) 主动注册有限业务字段。刚安装通用桥时，业务状态可以为空。

## 按版本保留验收结果

`./scripts/lab up` 适合直接调试仓库中的 Cutleaf。需要在 Agent 改下一版时保留上一次的截图、成片和应用字段，可以使用 [`lab up --workspace`](workspaces.md#在同一版剪辑应用上做双端验收)。命令行验收时，工作区会记录本轮运行的输入版本。执行 `lab stop` 后仍可离线复核结果。

## 完整原生工具集

`./harbor touchrig` 直接调用仓库内的原生入口，保留 TouchRig 自己的参数、JSON 和 MCP 协议。它使用 `$SIMHARBOR_HOME/touchrig` 下的独立数据，不需要全局安装 `apploop`。

```sh
./harbor touchrig --version
./harbor touchrig --json describe
./harbor touchrig --project "$app" mcp serve --profile ios
./harbor touchrig journey list
```

内置版本的 `describe` 列出 94 个工具，包含设备池、旅程、评审、故障诊断、真机和工程集成。原生包还保留 Studio。具体可用性取决于平台、工具链和授权。TouchRig 自己的 `session start` 会建立独立会话。复用 SimHarbor 现有设备时用上面的受限操作。原生工具可以在当前用户权限下操作本机，只授权给可信操作者。网关不允许任意调用这批原生命令。

## 维护内置版本

[版本清单](../vendor/TOUCHRIG.json)记录了选取的目录、提交和内容摘要，许可见 [THIRD_PARTY](../THIRD_PARTY.md)。执行 `./scripts/check-touchrig` 可离线校验 576 个上游文件。在拥有相同提交的开发机上，`./scripts/check-touchrig --source /path/to/TouchRig` 还会逐项比对 Git 索引中的文件对象和执行权限。更新时从已审查的本地提交执行 `git archive COMMIT -- PATHS`，将清单所列路径解到新的暂存目录，审核差异和许可后替换快照。更新 `commit` 与脚本 `digest()` 计算的 `snapshot`，随后重新运行校验、原生冒烟和 [Docker 验收](measurements/touchrig-docker.json)。
