# <img src="simharbor/web/mark.svg" width="34" alt=""> SimHarbor

**Mobile Agent Sandbox Harness · 面向 iOS、Android 和 HarmonyOS 的本地开发沙盒**

从空白工程开始，或把已有项目交给不同的编码 Agent 并行修改。SimHarbor 保存每个版本，按文件分配权限，再把审核过的同一版源码交给三个 Worker 编译、启动、调试和验收。设备回收后，仍能打开离线报告，查看截图、断点与测试结果。

**只需一台开发机。** Docker 负责工作区、队列和检查。受信任的 Mac 使用各端 SDK 驱动临时模拟器。无需云服务器、模型密钥、Codex GUI 或另一个 TouchRig 仓库。Linux 可单独运行协调服务和检查任务。iOS 和 Android 另有可交互的双端网页控制台和 [TouchRig](docs/touchrig.md) 集成。

[English](README.en.md) · [快速上手](#快速上手) · [Agent 工作流](docs/agent.md) · [LLDB 与协议](docs/protocol.md) · [Limrun 能力对照](docs/limrun.md) · [架构](docs/architecture.md) · [实测](docs/validation.md) · [安全边界](SECURITY.md)

![Cutleaf 在三台临时设备上完成相同剪辑，时间线均为 3.75 秒](docs/images/native-editors.png)

## 独立运行

克隆本仓库，或将[可搬走的源码包](docs/standalone.md#生成可搬走的源码包)解压到新目录。源码包由 `./scripts/package-sandbox --out /tmp/SimHarbor.tar.gz` 从已提交的版本生成。

准备 Python 3.9+，在仓库根目录执行。Linux 使用本机 Docker，Mac 默认创建独立的 Lima 虚拟机。Mac 已有 Docker 时可先设置 `export SIMHARBOR_CLOUD_ENGINE=docker`。首次启动需要联网准备镜像。

```sh
./scripts/sandbox doctor
./scripts/sandbox up --workers 3
./scripts/sandbox smoke
```

这三步验证两个客户端改代码、排队检查、合并和处理冲突。`--workers` 控制容器内的检查并发数。运行真实应用还需[准备相应的 SDK 和模拟器](docs/standalone.md)。**只执行可信项目**，原生构建脚本拥有 Mac 上当前账号的权限。

换版本时可以保留已安装的工具。安装前设置 `export SIMHARBOR_MOBILE_TOOLS="$HOME/.simharbor-cloud/toolchains"`，以后在任意一份源码里设置同一个值。见[复用移动工具链](docs/standalone.md#跨版本复用移动工具链)。

**从零开发一个应用。** 下例生成 PocketStart，把一份本地页面装入三个原生工程。每端都要启动、进入调试器、恢复执行、点击 Start 并等到 Ready。最后打开 `$demo/review/index.html`。

```sh
demo="$(mktemp -d)"
./scripts/sandbox new "$demo/PocketStart" --name PocketStart
./scripts/sandbox check -p "$demo/PocketStart" --files > "$demo/plan.json"
digest="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["digest"])' < "$demo/plan.json")"
./scripts/sandbox run -p "$demo/PocketStart" --expect "$digest" --out "$demo/review" \
  --allow-harmony-window --allow-unsigned-emulator
```

编辑 `shared/index.html` 后执行 `./scripts/sandbox sync -p "$demo/PocketStart"`，再检查、核对清单并用新目录运行。`--expect` 在上传前核对文件、执行权限和任务。设备下线后用 `./scripts/sandbox collect --batch-id <批次号> --out <新目录>` 取回报告。[从项目到验收的完整示例](docs/sandbox-project.md)

**接入已有应用。** 把 `-p` 指向工程目录，按需提供一至三份 `--spec`，写明包名、模块、调试选项和应看到的界面。只有 Android 项目也能单独跑。见[已有工程配置与失败恢复](docs/standalone.md#接入已有项目)。

**验收原生视频剪辑。** 准备 FFmpeg 和 ffprobe 后，运行下例。它在三个原生编辑器的分割函数里停一次，再剪辑、导出和重新解码 MP4。上例和下例的两个鸿蒙选项分别允许显示模拟器窗口和在本次临时模拟器上安装未签名 Debug HAP。请根据本机环境决定是否启用。

```sh
./scripts/sandbox cutleaf --out ./cutleaf-review --allow-harmony-window --allow-unsigned-emulator &&
  ./scripts/sandbox status --recent 3
```

打开 `cutleaf-review/index.html` 同步看成片、切换音轨或逐帧查看。每次运行请选择新目录。即使三端都导出成功，比较超出容差时 `cutleaf` 也会返回非零退出码。用完后单独运行 `./scripts/sandbox down`，保留工作区数据卷和引擎。[三端实测与差异](docs/mobile-workers.md) · [独立安装和停机](docs/standalone.md) · [多 Agent 分支协作](docs/cloud.md)

当 Mac 已经在运行其他模拟器时，可以给 `run` 或 `cutleaf` 加上 `--device-limit 2`。内存紧张时改用 `--device-limit 1`。三个 Worker 仍可并行准备源码和构建，设备按空位启动。`status --recent 1` 会区分等候设备名额、等候冷启动和实际运行。

## 让自绘控件跟上系统动画

没有模拟器可以先运行 `./scripts/system-motion ios --example --out /tmp/scroll-sample`，打开 `/tmp/scroll-sample/index.html`。加 `--paired` 会用 FFmpeg 重新解码仓库里的同屏录像。把 `ios` 换成 `android` 或 `harmony` 就能复验另两端的实测样本。

让系统原生滚动 160 个逻辑单位，观察每次刷新的实际位置，再用一张数字表驱动独立的卡片。下面的例子在新 iOS 模拟器上复测系统本身，对比匀速反例，再测三次回放。无需 Docker 或模型服务。改用 `android` 或 `harmony` 可分别测量另外两端。

```sh
./scripts/system-motion ios --out /tmp/scroll-review
```

打开 `/tmp/scroll-review/index.html` 查看哪一帧偏差最大。**要查晚启动一帧的情况，加 `--paired`**。同一屏幕左边跑系统控件，右边跑拟合的函数，用 FFmpeg 逐帧测两张卡的中心位置差。加 `--max-paired-px 1`，任一帧超过 1 个录像像素就会判失败。`--screens` 另录两段完整的无声屏幕，适合分别慢放。

已有自己的应用时，用 [Animation Watch](docs/animation-watch.md) 针对目标节点采集。只有 Python 也能用仓库里的实测轨迹[离线拟合和复验](docs/system-motion.md)，得到 Swift、Kotlin 和 TypeScript 函数。结果只对所测系统、动作、距离和属性有效。

## 选一条最短路径

| 我想做什么 | 从哪里开始 |
| --- | --- |
| 多个 Agent 一起开发同一个 App，各自改代码、跑检查、再合并 | `./scripts/cloud up --workers 2` 启动本地 Docker 协调服务。按[并行开发示例](docs/cloud.md)分配分支和 MCP 权限，最后对合并版本做原生验收 |
| 跑通剪辑 App、调试和双端验收 | 准备 Xcode、[Android 工具链](docs/android.md)和 FFmpeg 后执行 `./scripts/lab up`、`./scripts/lab open`。[本地 Docker 指南](docs/touchrig.md) |
| 把自己的编码 Agent 接到这对设备 | `./scripts/lab connect` 生成 MCP 配置。也可直接用 `./scripts/lab call describe` 查看当下可用的操作。无需打开 Codex GUI |
| 关着模拟器读代码、改文件、查看昨日证据 | `./harbor workspace init studio -p examples/Cutleaf`。再按版本[分支、按需运行和保存修复](docs/workspaces.md) |
| 给两端固定同一版代码，验收时继续修改下一版 | [把工作区接入实验室](docs/workspaces.md#在同一版剪辑应用上做双端验收)。关机后仍可取回两份成片、截图和应用状态 |
| 从零写应用，或给已有应用增加 Debug 观测 | 从[工程模板](#从零创建应用或接入现有工程)开始，已有项目先用 [TouchRig 集成预览](docs/touchrig.md#接入现有工程)检查差异 |
| 一份页面交给 iOS、Android、HarmonyOS | 见[三端工程的独立流程](docs/harmony.md)。双端实验室覆盖 iOS 与 Android |
| 对比 iOS、Android、HarmonyOS 的动画 | 用 [Animation Watch](docs/animation-watch.md) 录制同一动画，并排回放实录与曲线，按阈值标出超标帧，导出带截图和曲线的[离线报告](docs/examples/animation-watch-report.html) |

### 多个 Agent 并行开发

在这台 Mac 上用 Docker 模拟远程存储和任务队列。一个 Agent 改 iOS，一个改 Android，另一个补测试。它们从同一个版本出发，可以在设备关机时独立读写。服务按文件摘要去重，用版本号防止覆盖，Worker 领取任务后只下载指定版本。合并前能预览冲突，还能要求指定任务通过。

```sh
./scripts/cloud up --workers 2
./scripts/smoke-cloud --profile ~/.simharbor-cloud/owner.json
./scripts/cloud push studio -p examples/Cutleaf
./scripts/cloud status studio
```

冒烟测试用两个受限客户端修改同一个 Swift 文件，验证并发提交、独立检查、合并和冲突拒绝。`push` 的 `studio` 是新工作区名，第二次更新要带上 `--base`。参见[接入自己的 Agent、原生工具链和三分支实测](docs/cloud.md)。`./scripts/cloud down` 关闭这些容器，保留工作区卷和运行记录。

在[Cutleaf 实测](docs/validation.md#多个-agent-协作开发-cutleaf)中，三个 Agent 分别修改 iOS、Android 和测试。合并后，两端都能把 8 秒素材切到 0.75× 和 1.25×，界面时长分别为 10.67 和 6.40 秒。想把开发进度带到另一台机器，可用 [`cloud backup` 和 `cloud restore`](docs/cloud.md#7-换一套-docker-部署后继续开发)迁移源码、任务历史和工件，再给协作者签发新凭据。

### 本机 Docker 实验室

```sh
./scripts/lab up
./scripts/lab status
./scripts/lab open
./scripts/lab connect
./scripts/lab verify --inspect
./scripts/lab stop
```

`up` 首次会准备专用 Linux 虚拟机、构建镜像和示例应用。第二次执行会复用当前会话。只有 iOS 时用 `./scripts/lab up --ios-only`。默认使用独立的 `~/.simharbor-touchrig`，也可提前设置 `SIMHARBOR_HOME`。验收会重置示例时间线和导出，`verify --transfer` 还会在两端导入成片。网关和可选的 Linux 计算使用 Docker，原生工具链及模拟设备留在 Mac。详见[启动、接入、回收与实测](docs/touchrig.md)。

两端各有六类 TouchRig 状态检查。`verify --inspect` 将界面断言、成片检查、实时状态和下载校验放进同一份结果。查看[实测结果与边界](docs/validation.md)或[脱敏 JSON](docs/measurements/touchrig-docker.json)。

想让另一个 Agent 在验收时继续改代码，可以[固定工作区版本](docs/workspaces.md#在同一版剪辑应用上做双端验收)。关掉设备后用 `./scripts/lab workspace runs edits` 查运行 ID，执行 `./scripts/lab workspace review edits RUN_ID --out ./review`，打开 `review/index.html` 离线同步播放两端成片。

![Docker 网关里的双端 Cutleaf 导出验收](docs/images/touchrig-docker.png)

## 在双端控制台手动剪辑

[Cutleaf](examples/Cutleaf/README.md) 使用 SwiftUI、AVFoundation 和 AndroidX Media3。内置 8 秒原创短片，可以直接分割、修剪、裁画幅、调色、变速和导出。宿主能把导出的视频与原片逐帧抽样比对。[观看 46 秒双端录屏](docs/images/cutleaf.mp4) · [查看实测和改进记录](docs/cutleaf.md) · [查看验收界面](docs/images/cutleaf-acceptance.png)

```sh
./harbor doctor
./harbor android doctor
./scripts/setup-media
./scripts/cutleaf
```

需要完整 Xcode、iOS 模拟器和 [Android 工具链](docs/android.md#准备工具)。终端打印私有链接，在浏览器打开即可。只装了 Xcode 时用 `./scripts/cutleaf --ios-only`。在 Apple Silicon 上，`setup-media` 优先用已有 FFmpeg 和 ffprobe，缺少时用 npm 安装至项目内。只做编辑和回放可以略过。

- 在页面点 **Acceptance** 运行双端场景并检查新导出的 MP4。`./scripts/cutleaf --check` 还会运行 XCTest 和 Android 单元测试，输出 JSON。复跑会重置示例时间线并替换示例导出，请先保存需要的作品。
- `./scripts/cutleaf --cross-check` 在一对新设备上执行完整验收，验证追加、取消、两端复剪和相册回读，然后回收本轮设备。返回 JSON 中的 `preview` 指向[离线对照页](examples/Cutleaf/README.md#一条命令验收双向复剪)，可以同步拖动两端的真实成片。加 `--profile bazel` 可复用本工作区的 Bazel 磁盘缓存。
- 打开 **View export**，选择 **Copy to Android** 或 **Copy to iOS**，确认复制到目标模拟器媒体库，再在目标应用里选片。当前剪辑保持原样。两端都有用对方导出文件做二次剪辑的回归脚本。[双向传片和再剪辑](examples/Cutleaf/README.md#把成片送到另一端)
- 加 `--codex-cli` 可在页面用 **Astra CLI** 预览并确认一条构建、运行或测试指令。默认关闭，不需要 Codex 桌面端或 SDK。编译由 Xcode、Bazel 或 Gradle 完成。
- 用 `Ctrl+C` 关闭网页服务。`./scripts/cutleaf --stop` 关闭示例设备并保留数据，使用与启动时相同的 `--profile` 和 `--ios-only` 设置。

## 快速上手

以下是只需要 iOS 工具链的 Beacon 入门练习。[查看单机控制台](docs/images/console.png)

在已完成首次启动配置的 Xcode 中安装 iOS 模拟器运行时。需要 Python 3.9+、`rsync` 和 Git。示例工程使用 Xcode 16+ 工程格式、iOS 17+ 和 SwiftUI，已在 Apple Silicon 的 Xcode 27.3 与 iOS 27.3 验证。旧版本兼容性见[验证记录](docs/validation.md)。

在本仓库根目录执行以下命令。

```bash
./harbor --pretty doctor
./harbor demo
./harbor serve demo
```

打开终端输出的私有 URL。可以点按或拖动中间的模拟器，使用右侧 **Inspect** 查看控件 ID，在 **Runtime** 中设置网络失败，在 **Debug** 中用 **Break on Save to journal** 添加断点，再按 **Attach debugger** 并点击收藏。左侧 **Run tests** 运行项目自带的 XCTest。

- 首次创建、启动模拟器和准备 XCTest 通道可能需要几分钟。以后 `./harbor demo` 复用同名设备。
- 链接含本地访问令牌，请保密。按 `Ctrl+C` 关闭网页服务。`./harbor stop demo` 关机并保留数据。`./harbor rm demo` 删除示例设备及其本地产物。
- [查看断点现场](docs/images/debug.png) · [查看真实录屏](docs/images/bookmark.mp4) · [查看手机布局](docs/images/mobile.png)

## 让 Agent 修一个真实可复现的缺陷

```bash
./harbor exercise repair
./harbor context repair
./harbor connect repair --edit
```

`exercise` 在独立副本里植入收藏状态无法跨启动保存的缺陷，用 iOS 模拟器验证第 6 步失败。`connect` 打印可复制到支持 stdio 的 MCP 客户端的 `mcpServers` 配置。配置绑定当前任务和沙盒。换任务后重新生成。

给 Agent 一段简短指令即可开始。

> 先用 harbor_discover 和 harbor_context 读取实际能力及验收条件。复现保存失败，用最小补丁修复持久化问题。不要改验收步骤。只有 harbor_verify 的 phase 为 verified 才能报告通过，并给出两轮证据。

没有配置 Agent 也可以用内置的确定性驱动走完整个流程。下面的命令接着使用上面刚创建、尚未修复的 `repair`。

```bash
./harbor loop repair --example
./harbor --pretty score repair --cohorts
./harbor export repair -o repair.patch
./harbor serve repair --edit
```

打开 **Agent** 页可查看首次失败、修改内容、重试次数和两轮截图。示例补丁针对被注入缺陷的副本。仓库里的 Beacon 源码已经包含正确实现。导出后可用 `./harbor rm repair --discard` 清理副本。

![任务记录与验收证据](docs/images/agent.png)

## 从零创建应用或接入现有工程

```bash
./harbor new ./Tally
./harbor up tally --project ./Tally --mode copy --run
./harbor task tally ./Tally/Tasks/feature.json
./harbor connect tally --edit
```

新工程包含 Xcode、Bazel、SwiftUI、XCTest、TouchRig 和两份验收任务。`feature.json` 要求增加一个独立的减一按钮并保证下界为零。可以用已接入的 Agent 开发，也可运行[示例 Python 客户端](examples/add_feature.py)。[完整命令](docs/agent.md#开发一个新功能)包含验收和补丁检查。

已有工程可以显式选择构建入口，以下各行是独立示例。

```bash
./harbor up inbox --project /path/to/Inbox.xcworkspace --scheme Inbox --mode copy --run
./harbor up buildbox --project /path/to/workspace --bazel //ios:App --mode copy --run
./harbor up preview --app /path/to/Simulator.app --run
```

默认 `mirror` 在每次构建前把原工程同步到沙盒。`copy` 只复制一次，适用于 Agent 可写任务。显式的 `live` 在原工程内构建。接入已有应用无需改源码即可使用 XCTest 交互、日志、截图和调试。声明 [TouchRig Debug 桥](docs/protocol.md#接入-touchrig)后才有业务状态与虚拟外设。

## 接口一览

| 工作 | 命令或入口 |
| --- | --- |
| 发现设备和动作 | `./harbor devices`、`./harbor describe demo --schemas`、`./harbor schema` |
| 构建与运行 | `./harbor build demo`、`./harbor run demo`、`./harbor test demo` |
| 观察与交互 | `./harbor tree demo --compact`、`./harbor tap demo place.save`、`./harbor screenshot demo` |
| 运行诊断 | `./harbor call demo app.status`、`./harbor logs demo`、`./harbor record demo 5`、`./harbor media demo /path/to/test.png` |
| 原生调试 | `./harbor lldb demo -- --batch -o 'bt all'` 或 `./harbor debug demo attach` |
| 接入模型 | `./harbor connect demo --device-only`、[MCP](simharbor/mcp.py)、[Python](simharbor/client.py)、[Node / TS](clients/node/index.mjs)、[JSONL](simharbor/driver.py)、[本地模型示例](examples/ollama_driver.py) |
| 从评审进入任务 | 在网页标注屏幕，运行 `./harbor task BOX spec.json --review ID` |
| 验证与交付 | `./harbor check-video`、`./harbor pull`、`./harbor deliver`、[三端示例](examples/Cutleaf/README.md) |
| 运行对照 | `./scripts/compare-agents`、`./scripts/compare-cache`、`./harbor score` |

## Bazel 与多设备

```bash
./scripts/setup-bazelisk
./harbor demo fast --profile bazel
./harbor --pretty run fast
./scripts/compare-cache
```

脚本把校验过的 Bazelisk 放入仓库内忽略跟踪的 `.tools/bin`。同一个数据根下的实例共享 Bazel 磁盘缓存，每个实例独立 output base。构建时同时生成 dSYM，按可执行文件的 UUID 和架构匹配符号。一次同源、独立输出目录的[本机测量](docs/validation.md)从 41.6 秒变为 6.4 秒，命中 186 个磁盘缓存条目。实际收益取决于工程、工具链和机器负载。

```bash
./harbor matrix examples/tasks/recovery.json --project examples/Beacon \
  --device 'iPhone 16' --device 'iPad Pro 11-inch (M5)' --jobs 1
```

先用 `./harbor devices` 查看本机支持的机型。矩阵从一次源码快照分配临时设备、保存报告，再删除实例。默认串行，最多 4 个并发作业。单台 Mac 初次启动模拟器时开销很大，建议先用一个作业验证。

也可以为每个失败的副本启动一个独立的 JSONL 编程驱动，比较最终代码、断言和补丁。见[多设备编码实验](docs/agent.md#多设备编码实验)。

## Docker 和隔离

已有本地 Docker 引擎可用 `./harbor serve demo --docker`。没有引擎时，可以在 Mac 上创建项目专用的 Lima/VZ Linux 虚拟机。

```bash
./scripts/isolated serve demo
# 关闭网页服务后，按需停止专用虚拟机
./scripts/isolated stop
```

网关及可选 JSONL 驱动运行在容器里，不挂载项目、用户主目录或 Docker socket。iOS 模拟器、编译、测试和调试仍在受信任的 Mac 上执行。**请仅构建可信工程**。分离工作区和模拟器不能防御恶意构建脚本。工作区协调服务面向同一信任域，有分支授权和任务租约。公网部署还需要多租户隔离、外部身份管理和独立的 macOS 执行环境。详见[部署图](docs/architecture.md)和[安全边界](SECURITY.md)。

## 贡献与许可

```bash
python3 -m unittest discover -q
./scripts/contracts --check
./scripts/smoke-ios
```

前两项无需启动模拟器。最后一项会在 Mac 新建临时设备并运行真实 LLDB、TouchRig、两轮 UI 验收和 XCTest。见[贡献指南](CONTRIBUTING.md)。

本仓库以 [MIT](LICENSE) 开源。复用了 [TouchRig](https://github.com/dyrouszhluo/TouchRig) 的 MIT 实现，完整归属见[第三方声明](THIRD_PARTY.md)。Limrun 是公开工作流的参考来源。
