# Cutleaf · 用真实导出验证移动端 Agent

同一段 8 秒的海岸动画，同一个剪辑目标，分别交给 SwiftUI 和 Android 原生应用完成。你可以直接剪自己的视频，也可以从空白 SwiftUI 工程开始，让 Agent 在预先指定的范围内开发，再由宿主检查运行状态和导出的文件。

[双端操作录像](../../docs/images/cutleaf.mp4) · [本次实测](../../docs/cutleaf.md) · [Android 独立运行说明](android/README.md) · [校验脚本](tools/acceptance.py)

![在 SimHarbor 本地网页并排预览 iPhone 和 Android](../../docs/images/cutleaf.png)

## 启动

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

分割、删除和修剪作用于所选片段，最少保留 0.25 秒。修剪的秒数按素材原始时间计算。裁画幅按中心裁切，调色、滤镜、画幅、静音和速度对整条时间线生效。两端都没有持久化草稿。切换素材、重启或跑验收前请保存成片。后续成功导出会替换应用私有的 `Cutleaf.mp4`。

| 能力 | iOS | Android |
| --- | --- | --- |
| 播放和编码 | SwiftUI、AVFoundation、Core Image | Java 17、Media3 ExoPlayer、Transformer |
| 素材 | 单源，至少 0.5 秒。替换清除历史，有编辑时会提示 | 至少 0.25 秒，可替换或追加，最多 32 段 |
| 撤销 | 最多 100 步 | 最多 60 步，支持撤销导入 |
| 速度 | 0.5、0.75、1、1.5、2 倍 | 0.5、1、1.5、2 倍 |
| 画幅 | 原始、16:9、1:1、9:16、4:5 | 16:9、1:1、9:16、4:3 |
| 导出 | 长边最多 1920，30 fps | 1280×720、720×720、720×1280、960×720，帧率随素材和倍速变化 |
| 保存 | 应用 Documents、系统分享和照片 | 应用 files、Movies/Cutleaf |

Android 按每段自己的源范围修剪。分割后向外延伸可能重复相邻片段的内容。iOS 会限制这种延伸。两端切到后台会暂停预览，长时间导出请保持前台。编码能力与设备有关，实测范围见[报告](../../docs/cutleaf.md)。

### 使用自己的素材

```sh
./harbor media cutleaf-xcode /path/to/clip.mp4
./harbor android media /path/to/clip.mp4
```

在 iOS 用顶部导入按钮从照片选择。在 Android 点 **Import** 替换，或点片名旁的 **+** 追加。Android CLI 会把 MP4 导入 Movies 并返回新的文件名。也可以直接使用各自的系统选择器。素材只在本机处理。

## 让宿主验收

**Acceptance** 从内置样片重新开始，运行固定场景，检查新文件，保留截图、报告和 MP4。结果卡片中的回放会核对导出指纹。直接点设备工具栏的 **View export** 可以看后来生成的新文件。

```sh
./scripts/cutleaf --check
./scripts/cutleaf --stop
```

这个命令包含 Xcode XCTest、Android JUnit、15 项 iOS UI 和运行时断言、7 项 Android UI 断言，以及每端 11 项媒体检查。输出 `phase`、各平台分项和本地 `evidence` 目录。`verified` 表示全部通过，`failed` 表示行为或产物不符合预期，`blocked` 表示环境或工具阻塞。验收后设备仍可用于排查。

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
