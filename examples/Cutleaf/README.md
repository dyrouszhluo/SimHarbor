# Cutleaf · 用真实导出验证移动端 Agent

**[阅读完整开发示例 SAMPLE.md](SAMPLE.md)** · [三端的实测数据](../../docs/measurements/cutleaf-canvas.json)。从空工程和旧版源码出发，演示怎样用 AI 分工、按文件授权、验证修改、合并工作区，再用同一份素材检查三端的视频与声音。

同一段 8 秒海岸动画，分别交给 SwiftUI、Android View 和 ArkUI 三个原生应用剪辑。通过同一版源码，可以对比分割位置、剪辑时间线、调试器停点和实际导出的画面与声音。iOS 和 Android 也能导入自己的素材。

[三端实测](../../docs/mobile-workers.md) · [双端操作录像](../../docs/images/cutleaf.mp4) · [双端历史数据](../../docs/cutleaf.md) · [Android 独立运行说明](android/README.md) · [校验脚本](tools/acceptance.py)

![三台临时设备在相同输入上选中 4:5](../../docs/images/cutleaf-canvas.png)

**先看回放**　克隆整个仓库后用浏览器打开 [4:5 Amber 对照页](../cloud/replay/index.html)。三条成片支持同步播放、按帧定位和音轨切换。按[复核步骤](SAMPLE.md#不启动模拟器先看一次验收)可以重新解码和检查断点，无需模拟器。

## 在同一批次跑三端

从完整的 SimHarbor 仓库根目录执行。先按[独立部署指南](../../docs/standalone.md)准备各端 SDK、模拟器镜像和 FFmpeg。以下命令允许显示鸿蒙模拟器窗口，也允许在本次新建的模拟器中安装未签名的 Debug HAP。请只对已审核的本地工程使用这些选项。

```sh
./scripts/sandbox doctor
./scripts/sandbox up --workers 3
./scripts/sandbox cutleaf --out ./cutleaf-review \
  --allow-harmony-window --allow-unsigned-emulator
```

本机的三个原生 Worker 从 Docker 协调服务取回同一版本，分别构建、启动并调试应用。在 `split` 断点读取调用栈、恢复运行和断开调试器后，执行裁切、滤镜、调参、撤销、变速与导出。成功后打开 `cutleaf-review/index.html` 查看原始截图和同步成片。复跑请换一个新的输出目录。已准备 Maven 快照可加 `--offline`，只约束 Android 依赖解析。完整步骤和差异标准见[三端验收](../../docs/mobile-workers.md)。

默认用 Xcode 跑 XCTest。`--profile bazel` 会构建同一个 iOS 应用并复用磁盘缓存，样例 Bazel 工程没有 XCTest 标签。两种构建都运行 UI 步骤、业务断点和媒体检查。Android 执行 Gradle 单元测试。鸿蒙另有不依赖 SDK 的 [C++ 测试](harmony/Tests/run)，用 `examples/Cutleaf/harmony/Tests/run` 运行。

### 选择复测范围

| 开发时需要回答的问题 | 运行方式 |
| --- | --- |
| 方形成片能剪到 3.75 秒吗 | 上面的默认命令。CLI 返回 `agreement.passed`，页面可逐帧检查三条成片 |
| 竖版 HD 是否居中且无变形 | 给上面的命令加 `--crop 9:16`，目标 720×1280 |
| 三个编码器的暖色输出是否一致 | 加 `--crop 4:5 --look amber`。检验三个调色值和每一帧的 RGB 差异 |
| 哪些按钮或撤销操作坏了 | 用 [crop 和 grade 任务](SAMPLE.md#单独验证菜单撤销和调色)驱动单端或三端 |
| 五种画幅有没有回归 | [复测全部画幅](SAMPLE.md#一次复测五种画幅)，输出 15 份成片和离线索引 |

## 手动操作 iOS 和 Android

以下命令均从 **SimHarbor 仓库根目录** 执行。只下载 Cutleaf 独立源码包时，请使用下方的原生构建方法。要在同一网页操作两台设备，需要完整仓库。

```sh
./harbor doctor
./harbor android doctor
./scripts/setup-media
./scripts/cutleaf
```

- iOS 使用已完成首次配置的 Xcode、iOS 17+ Simulator、Python 3.9+ 和 rsync。只有 iOS 工具链时运行 `./scripts/cutleaf --ios-only`。
- Android 需要 JDK 17、Gradle 8.11.1、AOSP API 35 系统镜像和 Android SDK。详见[本机安装和离线构建](../../docs/android.md)。第一个 Gradle 构建需要下载依赖或已有完整缓存。
- FFmpeg 和 ffprobe 仅用于宿主检查和生成样片。已安装时可以略过 `setup-media`。Apple Silicon 上该脚本可用 npm 安装经散列校验的本地工具。也可设置 `FFMPEG`、`FFPROBE` 指向现成可执行文件。
- 首次启动会创建 `cutleaf-xcode` 和一个专用 Android 虚拟设备。已有同名工程时严格检查绑定。换目录或另起一组实验可先设置 `export SIMHARBOR_HOME="$(mktemp -d)"`。新终端要继续使用同一数据根。
- 在浏览器打开终端输出的私有链接。桌面用 **Side by side** 同时预览，窄屏用 **iOS** 和 **Android** 切换。点击或拖动屏幕操作真实模拟器。`--port 0` 自动选择空闲端口。
- 用 `Ctrl+C` 关闭控制台，在同一目录执行 `./scripts/cutleaf --stop` 关闭设备并保留数据。启动时用了 `--profile bazel` 或 `--ios-only`，停机时也要带上。关闭网页不会自动关闭模拟器。

### 需要自然语言构建指令时

```sh
./scripts/cutleaf --codex-cli
```

这会多显示一个 **Astra CLI** 入口。需本机已登录的 `codex` 命令和可用的 `gpt-6.3-astra`。选择目标平台，输入“只编译，不安装”或“运行工程测试”。点击 **Preview command** 检查动作，确认才执行。模型只负责选择一个已知操作，编译、安装和测试均由宿主工具完成。不同设备、任务和配置能用的动作不同。示例的整体验收请点 **Acceptance**。不传该开关即可完全离线操作已准备好的环境。

## 试一次剪辑

1. 打开样片，播放头已在 4 秒。点 **Split**，选中第二段，在 **Trim** 里用 **Out −0.5s** 去掉末尾半秒。现在总长为 7.5 秒。也可以拖动时间线和两侧手柄。
2. 在 **Crop** 选 **1:1**，在 **Filter** 选 **Mono**。去 **Adjust** 增加亮度，按撤销恢复。原色、黑白、鲜艳、暖色和褪色都可预览。
3. 在 **Speed** 选 **2×**，预期时长为 `(8 − 0.5) / 2 = 3.75` 秒。播放确认后点 **Export**。iOS 可分享或存入照片，Android 可存入 Movies。网页 **View export** 可回放、下载或检查当前文件的音视频轨道。

在 iOS 或 Android 上打开未修剪的 8 秒样片，点 **Speed**。选 **1.25×** 时，播放时长为 6.40 秒。切换到 **0.75×** 后，时长约为 10.67 秒。选 **1×** 即可恢复原速。

分割、删除和修剪作用于所选片段，最少保留 0.25 秒。修剪的秒数按素材原始时间计算。裁画幅按中心裁切，调色、滤镜、画幅、静音和速度对整条时间线生效。三个编辑器都不保存草稿。切换素材、重启或跑验收前请保存成片。后续成功导出会替换应用私有的 `Cutleaf.mp4`。

三个应用都提供 0.5、0.75、1、1.25、1.5、1.75、2 倍速。变速导出时音高随速度变化。iOS 会为选中的有声片段暂存 PCM，按双声道 48 kHz 估算每分钟需要约 11.5 MB，完成或取消后清理。

| 能力 | iOS | Android | HarmonyOS |
| --- | --- | --- | --- |
| 播放和编码 | SwiftUI、AVFoundation、Core Image | Java 17、Media3 ExoPlayer、Transformer | ArkUI、Media Kit、N-API、C++ |
| 素材 | 单源，至少 0.5 秒。替换清除历史，有编辑时会提示 | 至少 0.25 秒，可替换或追加，最多 32 段 | 内置 Coast，最短片段 0.25 秒 |
| 撤销 | 最多 100 步 | 最多 60 步，支持撤销导入 | 最多 60 步 |
| 画幅 | 原始、16:9、1:1、9:16、4:3、4:5 | 16:9、1:1、9:16、4:3、4:5 | 16:9、1:1、9:16、4:3、4:5 |
| 调色 | 五种滤镜，亮度、对比度、饱和度 | 同左，SDR 使用立方查找表 | 同左，NV12 导出，实时预览为近似 |
| 导出 | 长边最多 1920，30 fps | 样片按五种画幅导出，其他素材的帧率可能不同 | 样片按五种画幅导出，系统编码不可用时使用软件编码 |
| 保存 | 应用 Documents、系统分享和照片 | 应用 files、Movies/Cutleaf | 应用私有目录，可在应用内回放，Worker 取回成片 |

Android 按每段自己的源范围修剪。分割后向外延伸可能重复相邻片段的内容。iOS 会限制这种延伸。两端切到后台会暂停预览，长时间导出请保持前台。编码能力与设备有关，实测范围见[报告](../../docs/cutleaf.md)。

### 使用自己的素材

```sh
./harbor media cutleaf-xcode /path/to/clip.mp4
./harbor android media /path/to/clip.mp4
```

在 iOS 用顶部导入按钮从照片选择。在 Android 点 **Import** 替换，或点片名旁的 **+** 追加。Android CLI 会把 MP4 导入 Movies 并返回新的文件名。也可以直接使用各自的系统选择器。素材只在本机处理。

### 把成片送到另一端

用 `./scripts/cutleaf` 启动两台设备后，打开任一端的 **View export**。先核对预览，再按下面的步骤复制。

| 来源 | 在预览中确认 | 去目标设备继续编辑 |
| --- | --- | --- |
| iOS | **Copy to Android** → **Copy to Movies** | 在 Android 点 **Import** 或 **+**，在 Movies 里选择页面返回的 `Harbor-….mp4` |
| Android | **Copy to iOS** → **Copy to Photos** | 在 iOS 点顶部导入按钮，从照片选择新视频。已有剪辑时按提示确认替换 |

两端均在本机处理。复制不会自动替换正在剪辑的内容。每次请求只接受当前预览的文件摘要，内容有变化时必须重新打开。单个控制台进程按来源和内容去重，最多记录 128 次不同的传输。同一份视频再次复制时显示原回执。导入结果不明时先检查目标媒体库。重新启动服务后去重记录会清空。该功能无需 FFmpeg，在 iOS 单端模式、普通 `harbor serve` 和 Docker 网关中关闭。

### 一条命令验收双向复剪

从仓库根目录运行。需要完整的两端工具链、FFmpeg 和 ffprobe。首次运行要创建两台设备，通常需要数分钟。无需模型账号，也无需预先运行控制台。

```sh
./scripts/cutleaf --cross-check
```

命令在 `$SIMHARBOR_HOME/runs` 下创建独立的工作目录。未设置时使用 `~/.simharbor/runs`。它复用两端的构建工具和缓存，用新的模拟器及 AVD 运行以下步骤。已登记的日常开发设备和媒体库会保留。回收时逐台核对创建时记录的身份，同名的替代设备会保留。使用 `--profile bazel` 时，临时 iOS 工程继续使用调用方信任域的磁盘缓存，应用输出和设备状态保留在独立目录。

| 报告字段 | 成功条件 | 要看的文件 |
| --- | --- | --- |
| `paired` | 原生测试和两端剪辑场景通过，两个 3.75 秒方形文件均为本轮新导出 | `paired.evidence` 下的 `ios/Cutleaf.mp4` 和 `android/Cutleaf.mp4` |
| `append` | Android 保存、导入、撤销和重做后拼接，取消一次导出时仍保留原成片，再导出彩色接黑白的 9∶16 视频 | `append/portrait.mp4` |
| `iosToAndroid` | Android 导入已核对摘要的 iOS 方形成片，半速导出并检查音视频 | `ios-to-android/roundtrip.mp4` |
| `androidToIos` | iOS 导入 Android 竖屏视频，裁为 4∶5 并以半速导出，存入照片。取消另一次导出后重新导入，按原速输出并复验画面和时序 | `android-to-ios/roundtrip.mp4` 和 `android-to-ios/reimported.mp4` |

通过后打开 `preview` 所指的 `index.html`，即可查看原片、同步对照两端的导出、预览两次复剪与相册回读。双端成片页使用每个文件实测的平均帧率。页面不联网，移动报告时须保留目录结构。若仅查看器写入失败，报告会附带 `previewError`，仍可查阅 `cross-check.json` 和各份影片。可对照[实测结果](SAMPLE.md#在另一端接着剪)核对文件摘要和时长。

![同步查看 iOS 和 Android 实际导出的同一画面](../../docs/images/cutleaf-compare.png)

终端标准输出和 `evidence` 下的 `cross-check.json` 含相同结果。Agent 先看 `phase` 和 `stage`。`verified` 返回 0，行为或产物不符的 `failed` 返回 1，环境或回收阻塞的 `blocked` 返回 3。失败停止后续剪辑，保留已完成的证据。`cleanup.removed` 表示临时设备已回收。若回收失败，可用报告中的 `evidence` 作为 `SIMHARBOR_HOME` 检查这组设备。请勿把本地报告中的私有路径原样公开。

以下两项独立脚本可用来定位单向问题或复测指定文件。

### 在 Android 上再剪辑 iOS 成片

在[专用测试 AVD](android/README.md#run-the-sample)上启动 Cutleaf，保留启动时显式指定的 `SIMHARBOR_HOME`。选用 `./scripts/cutleaf --check` 输出的 `evidence` 目录中的 `ios/Cutleaf.mp4`，或示例包中的 `Cutleaf-iOS.mp4`。要复测最初触发问题的文件，可用示例包中的 `Cutleaf-AAC-Regression.mp4`。脚本会重启 Android 应用并替换私有导出，先保存当前编辑。

```sh
examples/Cutleaf/tools/extra-android --ios-export /path/to/Cutleaf-iOS.mp4
```

脚本先解码确认样片，再用系统选择器按新文件名导入。它要求时间线先显示 3.75 秒，选择 1∶1 和 0.5 倍速后显示 7.50 秒。最后检查新生成的 `roundtrip.mp4`，包括变速后的声音、画面和运动时序。Android 优先读取播放器的展示时长，让 AAC 编码填充留在剪辑范围之外。读取失败、超时或未得到有效时长时使用系统元数据。

### 在 iOS 上再剪辑 Android 成片

使用示例包里的 `Cutleaf-Portrait.mp4` 或 [Android 扩展验收](tools/extra-android)生成的 `portrait.mp4`。将路径换成实际位置。以下两条命令任选一条，分别用源码和已构建的 iOS 模拟器软件包验证。

```sh
examples/Cutleaf/tools/roundtrip-ios /path/to/Cutleaf-Portrait.mp4
examples/Cutleaf/tools/roundtrip-ios /path/to/Cutleaf-Portrait.mp4 --app /path/to/Cutleaf-iOS-Simulator.zip
```

脚本在单独的数据目录创建新模拟器。先安装并授予向模拟器相册添加视频的权限，再冷启动应用。从系统选择器导入约 11.75 秒的竖屏成片，裁为 4∶5，降到 0.5 倍速，导出、保存到相册，再取消另一次导出。最后从相册选回新视频，确认时间线匹配存入时的播放时长，再以原速导出，比较回读与存入前的画面和运动时序。

半速导出的预期时长由实际输入轨道乘二得到。比如 Android 时间线长 11.75 秒，编码后有 353 帧、每秒 30 帧，则视频轨长约 11.767 秒，半速目标为 23.533 秒。在报告中，`presentationDuration` 是按 MP4 电影头、轨道头和编辑列表核对的播放时长，`media.duration` 是 ffprobe 测得的视频流时长。[相册复剪的时长差](SAMPLE.md#为什么在相册多了-003-秒)给出了实测和反例。

结束后自动移除这台临时模拟器，输出目录保留截图、MP4 和 JSON。需要 FFmpeg、ffprobe 和受信任的样片。系统照片选择器的辅助功能 ID 在 iOS 27.3 上验证过，其他系统若不匹配会停止，不猜测点击位置。

## 让宿主验收

**Acceptance** 从内置样片重新开始，运行固定场景，检查新文件，保留截图、报告和 MP4。结果卡片中的回放会核对导出指纹。直接点设备工具栏的 **View export** 可以看后来生成的新文件。

```sh
./scripts/cutleaf --check
./scripts/cutleaf --stop
```

默认 Xcode 配置的双端验收命令执行 XCTest、Android JUnit、UI 和运行时断言，以及每端 11 项媒体检查。输出 `phase`、各平台分项和本地 `evidence` 目录。`verified` 表示全部通过，`failed` 表示行为或产物不符合预期，`blocked` 表示环境或工具阻塞。验收后设备仍可用于排查。上面的三端 Worker 流程会在任务结束时回收设备。

如果需要提取和单独验证刚才的成片，请在停机前运行，输出文件必须尚不存在。

```sh
out="$(mktemp -d)"
./harbor pull cutleaf-xcode --file Cutleaf.mp4 -o "$out/ios.mp4"
./harbor android pull --out "$out/android.mp4"
for file in "$out/ios.mp4" "$out/android.mp4"; do
  ./harbor check-video "$file" --ratio 1:1 --duration 3.75 --audio --mono --motion \
    --reference examples/Cutleaf/Media/Coast.mp4 --speed 2
done
```

`examples/Cutleaf/tools/record-edit` 可在两台已启动的示例设备上同步操作并录制对照视频。它重新启动两端，执行 14 次点击，重新检查两份输出。日志和视频在 `$SIMHARBOR_HOME/runs` 或 `~/.simharbor/runs`。演示使用竖屏 iPhone 和默认 AVD，需要带 libx264 的 FFmpeg，输出的合成录像静音。Android 额外的素材追加、竖屏和取消导出回归见[独立说明](android/README.md)。

### 断点与多设备

使用内置样片并保存现有工作后，在保留的设备上运行。iOS 的脚本重置示例并检查 LLDB 断点、局部变量、单步和恢复。Android 从冷启动开始，检查 Java 分割函数再自动恢复。

```sh
./harbor launch cutleaf-xcode
examples/Cutleaf/tools/debug-ios cutleaf-xcode
./harbor android launch
./harbor android debug --at dev.simharbor.cutleaf.Project:120 --tap-id tool_split
```

iOS 的另一种构建方式使用 Bazel 及其本地磁盘缓存。示例的 Bazel 配置不包含单独的 XCTest 标签。两种构建方式共用同一套行为和媒体检查。

```sh
./scripts/setup-bazelisk
./scripts/cutleaf --ios-only --profile bazel --check
./scripts/cutleaf --ios-only --profile bazel --stop
./scripts/compare-cache --project examples/Cutleaf/ios --resource Resources/Coast.mp4
```

复测完成版时，用 `replay-task` 把原任务中“待新建”的文件改为“已存在”，保留所有断言。机型以本机 `./harbor devices` 为准。

```sh
cases="$(mktemp -d)"
examples/Cutleaf/tools/replay-task > "$cases/replay.json"
./harbor matrix "$cases/replay.json" --project examples/Cutleaf/ios \
  --device 'iPhone SE (3rd generation)' --device 'iPad Pro 11-inch (M5)' --jobs 2
```

## 从空白工程开发

```sh
work="$(mktemp -d)"
examples/Cutleaf/tools/seed-ios "$work/Cutleaf"
./harbor up editlab --mode copy --project "$work/Cutleaf"
./harbor task editlab "$work/Cutleaf/Tasks/edit.json" --experiment cutleaf --no-recall
./harbor verify editlab
```

预期第一次失败。空白应用还没有 `time.duration`。不要改动验收场景。执行 `./harbor context editlab` 获取预算和允许的文件。用 `./harbor connect editlab --edit` 接入支持 stdio MCP 的编码 Agent，或用 `./harbor serve editlab --edit --movie Cutleaf.mp4` 查看任务、调试和验收。Android 设备正在运行时可再传 `--android`。两种入口均不需要打开模型客户端 GUI。

通过 `agent.read` 获取源文件版本，再调用 `agent.patch` 或 `agent.create`。允许修改 `Sources/App.swift` 和创建四个编辑器源文件。任务在宿主执行，必须通过两轮冷启动。完成开发后可用以下命令复测和交付。已由 Agent 验证通过时直接交付即可。

```sh
./harbor verify editlab
./harbor deliver editlab -o "$work/Finished"
./harbor export editlab -o "$work/Cutleaf.patch"
./harbor stop editlab
```

`deliver` 核对当前源码与通过验收时的指纹，把独立工程交付到新目录。`export` 只交付补丁。Android 在本次版本提供单独的运行、交互、调试和验收接口，源码开发使用常规工程工具。参见 [Agent 工作流](../../docs/agent.md)。

## 独立构建应用

以下命令从本目录运行。保留 `android` 同级的 `Media` 目录。原生工程不需要安装 SimHarbor。请使用受信任的 Mac 和已配置的 SDK。

```sh
xcodebuild -project ios/Cutleaf.xcodeproj -scheme Cutleaf \
  -destination 'generic/platform=iOS Simulator' -configuration Debug build
gradle -p android :app:testDebugUnitTest :app:assembleDebug
```

`Media/Coast.mp4` 是随项目发布的原创测试素材。`ios/Resources/Coast.mp4` 是独立 iOS 工程内的同一份文件。生成器使用 Canvas 绘制海岸、灯塔和帆船，以噪声合成海浪声，不含音乐。重建需要 Node.js 和 FFmpeg，指定一个新的文件名。

```sh
toolsdir="$(mktemp -d)"
npm install --prefix "$toolsdir" --ignore-scripts @napi-rs/canvas@1.2.1
NODE_PATH="$toolsdir/node_modules" node tools/coast.cjs "$toolsdir/Coast.mp4"
```

应用代码和原创素材使用 [MIT](LICENSE)。iOS Debug 桥包含 [TouchRig](ios/TouchRig/LICENSE)。Android 依赖和许可证见 [NOTICE](android/NOTICE.md)。
