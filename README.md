# <img src="simharbor/web/mark.svg" width="34" alt=""> SimHarbor

**Mobile Agent Sandbox Harness · 面向 iOS、Android 和 HarmonyOS 的本地开发沙盒**

从空白工程开始，或把已有项目交给不同的编码 Agent 并行修改。SimHarbor 保存每个版本，按文件分配权限，再把审核过的同一版源码交给三个 Worker 编译、启动、调试和验收。设备回收后，仍能打开离线报告，查看截图、断点与测试结果。

**只需一台开发机。** Docker 负责工作区、队列和检查。受信任的 Mac 使用各端 SDK 驱动临时模拟器。无需云服务器、模型密钥、Codex GUI 或另一个 TouchRig 仓库。Linux 可单独运行协调服务和检查任务。iOS 和 Android 另有可交互的双端网页控制台和 [TouchRig](docs/touchrig.md) 集成。

[English](README.en.md) · [快速上手](#快速上手) · [Agent 工作流](docs/agent.md) · [LLDB 与协议](docs/protocol.md) · [Limrun 能力对照](docs/limrun.md) · [架构](docs/architecture.md) · [实测](docs/validation.md) · [安全边界](SECURITY.md)

![Cutleaf 的 iOS、Android 和 HarmonyOS 编辑器均选中 4:5 画幅](docs/images/cutleaf-canvas.png)

**[跟着案例做一个三端剪辑 App](examples/Cutleaf/SAMPLE.md)**。从一份 8 秒短片开始，把画幅、滤镜和变速分给多个 Agent 开发。教程演示如何授权源码、审查合并、在 `split` 停下来读变量，再对比三个真实 MP4。还可以重放一次 Android 偏色问题的检查，看看为什么只对亮度会漏掉这个错误。

**[先看三条真实成片](examples/Cutleaf/SAMPLE.md#不启动模拟器先看一次验收)**。克隆后打开 [examples/cloud/replay/index.html](examples/cloud/replay/index.html)，同步播放、单独听一条音轨，或从 RGB 曲线跳到差异最大的帧。在仓库根目录运行 `python3 -m examples.cloud.recheck` 就能核对录制文件。安装 FFmpeg 后加 `--decode` 重算画面和声音指标。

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

`cutleaf` 默认将样片裁成 1:1 并转成黑白。加 `--crop 4:5 --look amber` 可检查调色和 RGB 差异。要用同一版本轮流检查 16:9、4:3、1:1、4:5、9:16，可直接运行[五画幅示例](examples/Cutleaf/SAMPLE.md#一次复测五种画幅)。它会生成可离线播放的对照页，支持用已有的批次编号恢复。把完整目录复制到另一台电脑后，还可以[离线复核 15 条成片](examples/Cutleaf/SAMPLE.md#把结果带到另一台电脑)。

## 让自绘控件跟上系统动画

**先看一组能用肉眼检查的实录。** 以下命令只用 Python 标准库，重新计算仓库中 iOS、Android、鸿蒙的样本。打开输出的 `index.html`，拖到同一帧，切换「有偏差」和「逐帧相同」。粉色标出和系统不同的像素。每个平台都能查看时间曲线、独立回放和失败样本，下载 Swift、Kotlin 和 TypeScript 函数。

```sh
demo="$(mktemp -d)"
./scripts/motion-demo --out "$demo/review"
echo "$demo/review/index.html"
```

点「逐轮检查」可以复算校准后的完整实验。三轮 iOS 离屏图层共 63 帧，三轮 Android 原始屏幕区域共 174 帧，在各自的比较区域内逐像素相同。Android 另有 5 次同屏采样证据不足，报告保留了每次尝试。鸿蒙的反例展示了为什么两张卡最后停在同一点，中间仍可能差几十个逻辑像素。命令通过表示存档中的正反例均按预期复现。要检验新设备或自己的代码，请继续做实测。

例如剪辑器的浮层要跟系统滚动一起起步、一起停止。左边放系统控件，右边放自己的实现。SimHarbor 从左边的一次单独录制中估计运动函数，右边只收到开始信号和进度表。它不读取左边的滚动位置。

先用仓库里的 iOS 实录验收。安装 FFmpeg 和 ffprobe 后运行下面两条命令，打开输出目录中的 `index.html`。这一步无需模拟器。只有 Python 时去掉 `--paired --max-paired-px 1 --same-frame`，仍可检查独立录制的属性轨迹。

```sh
sample="$(mktemp -d)"
./scripts/system-motion ios --example --paired --max-paired-px 1 --same-frame --out "$sample/ios"
```

本次 iOS 样本的最大同帧位置差为 0.85 个录像像素。两边起步、经过 25%、50%、75% 行程、进入终点范围都落在同一录像帧。把 `ios` 换成 `android` 或 `harmony`，可看到位置差在 1 像素内、进入终点范围的帧仍不同的实测反例。点击报告里的时间点可逐帧核对。[三端测量值和局限](docs/system-motion.md#系统滚动的实测结果)

下面的例子在新 iOS 模拟器上测量 160 点原生滚动，复测系统本身，检查能否识别匀速反例，再独立测试三次回放。无需 Docker 或模型服务。[Android 和鸿蒙实测命令](docs/system-motion.md)

```sh
./scripts/system-motion ios --out /tmp/scroll-review
```

打开 `/tmp/scroll-review/index.html` 查看偏差。**要查晚启动一帧的情况，加 `--paired`**。同一屏幕左边跑系统控件，右边独立运行拟合函数。点击「定位峰值」，对照放大的白点，按帧查看位置和像素差。加 `--max-paired-px 1`，任一帧中心 Y 相差超过 1 个录像像素就会判失败。`--screens` 另录两段完整的无声屏幕，适合分别慢放。

想区分「动得一样」和「解码像素完全相同」，可以用同一段 Android 实录跑两次。第一个命令检查 1 像素的位置容差，第二个还要求左右区域逐像素相等。第二次预期会返回 1。录像压缩也会影响像素，详见[测量范围](docs/system-motion.md#同帧位置和逐像素比较)。

```sh
d="$(mktemp -d)"
./scripts/system-motion android --example --paired --max-paired-px 1 --out "$d/position"
./scripts/system-motion android --example --paired --max-paired-px 1 --exact-pixels --out "$d/pixels"
```

接入自己的应用后，可用 [Animation Watch](docs/animation-watch.md) 捕获系统控件，导出独立的 Swift、Kotlin 和 TypeScript 函数。要针对同一设备、距离和触发方式细调，试用 [`--calibrate`](docs/system-motion.md#用系统实测值校准)。如果能同时观察两个控件，使用 `--paired-probes` 或 [`harbor motion-sync`](docs/system-motion.md#不用录屏检查同一次刷新) 在原始刷新时刻检查它们，无需录屏权限。结果只对所测场景有效。

**要看自绘控件能否和系统一模一样，可以先试 Android 的[无损验收](docs/system-motion.md#android-无损验收)。** 一次从零录制的实验里，三轮有效同屏采集共 174 帧，中心区域逐像素相同，起步、25%、50%、75% 和到位都同帧。另五次同屏尝试因覆盖不足没计入通过。这个结果限于 API 35、160 dpi、上移 160 dp 的示例。以下第一条命令只用 Python 复查仓库中的一轮真实样本。第二条在本机重做整个实验，需要 Android 工具链。

```sh
src=examples/MotionLab/traces/android/rgb
demo="$(mktemp -d)"
./harbor motion-sync "$src/match-system.json" "$src/match-replay.json" \
  --rgb-frames "$src/match-frames.json" --html "$demo/index.html"
./scripts/system-motion android --calibrate pixel-ms --android-rgb --attempts 6 --out "$demo/live"
```

**iOS 可以逐帧复核系统控件和独立回放的[呈现层](docs/system-motion.md#ios-图层与首次滚动)。** 取上面的离线命令，将 `src` 换为 `examples/MotionLab/traces/ios/layers`，并使用新的输出路径。通过样本含 21 个图层画面，每帧左右各 727,218 个像素。将三个输入文件名中的 `match` 换成 `mismatch`，会看到五个关键时刻同步、16 帧仍有差异的反例。图层离屏绘制无法验证最终屏幕合成。在新模拟器上运行 `./scripts/system-motion ios --calibrate display --ios-layer-rgb --out /tmp/ios-layers` 可重做实验。

**鸿蒙的实测错位**也可以只用 Python 复查。以下命令预期返回 1。打开报告，在采样缺口后逐帧看系统卡片领先 46.57 vp，随后回放追上的过程。

```sh
src=examples/MotionLab/traces/harmony
demo="$(mktemp -d)"
./harbor motion-sync "$src/sync-system.json" "$src/sync-replay.json" --same-frame --peak 1 --html "$demo/index.html"
echo "$demo/index.html"
```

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
| 对比 iOS、Android、HarmonyOS 的动画 | 用 [Animation Watch](docs/animation-watch.md) 从共用规范生成三端动画，按独立基线验收，并排回放实录与曲线，区分超标帧和采集延迟，运行[自动回归](docs/animation-watch.md#自动回归)，导出带截图和曲线的[离线报告](docs/examples/animation-watch-report.html) |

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

[Cutleaf](examples/Cutleaf/README.md) 有 SwiftUI、Android View 和 ArkUI 三个原生实现。内置 8 秒原创短片，可以直接分割、修剪、裁画幅、调色、变速和导出。宿主能把导出的视频与原片对照并逐帧比较三端成片。下面的双端交互控制台用于 iOS 和 Android。鸿蒙和另外两端一起用 [Worker 流程](examples/Cutleaf/SAMPLE.md)验收。[观看 46 秒双端录屏](docs/images/cutleaf.mp4) · [查看实测和改进记录](docs/cutleaf.md) · [查看验收界面](docs/images/cutleaf-acceptance.png)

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
