# 在命令行运行 Android 沙盒

`./harbor android` 在本机创建独立的 Android 虚拟设备（AVD），支持可信 Gradle 工程和本地 APK，通过私有 adb 控制应用。示例 [Cutleaf](../examples/Cutleaf/android) 用 AndroidX Media3 剪辑和导出视频。全程无需打开 Android Studio。

要查看应用内的编辑状态、运行已注册的 Debug 动作、查询变化和故障时间线，见 [Android TouchRig 接入与授权](android-touchrig.md)。

同一台机器上并发运行多个工作区时，每个实例使用独立的 AVD 和私有 adb。冷启动会重新选择可用的 TCP 端口，在模拟器接管端口前以同编号的回环 UDP 套接字协调并发启动。设备就绪或启动进程退出后该预留自动释放。使用 API 返回的当前设备状态，避免把上次启动的端口写死在脚本里。两个实例同时启动的测量见[本机记录](measurements/touchrig-docker.json)。

## 准备工具

可在安装前设置 [`SIMHARBOR_MOBILE_TOOLS`](standalone.md#跨版本复用移动工具链)。设置后，本文的 `.tools/` 都指这个绝对目录，工具安装脚本、Gradle 缓存和离线 Maven 快照共用此设置。诊断里的 `gradleSource` 用 `external` 标记这一目录下的 Gradle。

先运行 `./harbor android doctor`。它报告已找到的路径、SDK 修订号及缺项。缺少工具时退出码为 3。检查会读取安装文件，并运行 `gradle --offline --no-scan --version`。联网能力、硬件加速和应用依赖需要在首次启动及构建时确认。

- 若已有工具链，设置 `JAVA_HOME` 指向 JDK 17、`ANDROID_HOME` 指向 SDK、把 Gradle 8.11.1 的 `bin` 放入 `PATH`。本机也可以直接用仓库忽略目录中的 `.tools/android/jdk/Contents/Home`、`.tools/android/sdk`、`.tools/android/gradle-8.11.1`。
- 若要在 Apple Silicon 上新装，先在 [Google 命令行工具下载页](https://developer.android.com/studio#command-tools) 阅读条款，下载 macOS Command Line Tools ZIP 并核对校验值。不要解压。在仓库中执行下方命令，替换为实际路径。安装程序仅在 `.tools/android/` 中准备组件，缺少本地 JDK 时会下载 [Corretto 17](https://docs.aws.amazon.com/corretto/latest/corretto-17-ug/downloads-list.html)。脚本核对 JDK 和 [Gradle 的 SHA-256](https://gradle.org/release-checksums/)，由你本人决定是否接受各项 SDK 许可。已配置的外部 SDK 需要自行维护。

```sh
./scripts/android-setup /path/to/commandlinetools-mac-..._latest.zip
./harbor android doctor
```

本项目的复现基线为 Gradle 8.11.1。`doctor` 的 `gradleSource` 和 `versions.gradle` 分别标记来源及实测版本。仓库内的固定版本优先于 `PATH`。版本不同或无法启动时，`ready` 为假。若仅 `PATH` 中版本不符，运行 `./scripts/android-setup` 可以补装仓库专用 Gradle，已有的完整外部 SDK 保持原样。若仓库内的 Gradle 安装损坏，先把 `.tools/android/gradle-8.11.1` 移至单独的备份目录，再重新安装。

`ANDROID_HOME`（其次为 `ANDROID_SDK_ROOT`）和 `JAVA_HOME` 优先于仓库中的 SDK 和 JDK。若它们仍指向旧机器或旧目录，应在当前终端更新，或清除这些变量后使用仓库内的工具。JDK 至少需要 17，建议使用本机验证过的 17。手工配置的外部 SDK 若不完整，需要在其原有位置补齐，安装脚本不修改外部 SDK。

手动安装可使用 [SDK Manager](https://developer.android.com/tools/sdkmanager)。以下版本用于 Apple Silicon 实测，Android Gradle Plugin 8.7.3 和 Media3 1.8.0 由示例的 Gradle 配置引入。首次构建需访问 Google Maven 和 Maven Central，或使用已审核的本地依赖缓存。若要指定缓存则设置 `GRADLE_USER_HOME`，默认使用 `.tools/android/gradle-home`。

```sh
"$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --sdk_root="$ANDROID_HOME" --install \
  "cmdline-tools;19.0" "platform-tools" "emulator" "platforms;android-35" \
  "build-tools;34.0.0" "system-images;android-35;default;arm64-v8a"
```

验证环境采用 JDK 17、Gradle 8.11.1、平台工具 37.0.3、模拟器 37.3.10、API 35 AOSP 镜像修订版 2。SDK 管理器按可用版本安装模拟器与平台工具。x86_64 主机需要同 ABI 的 `default;x86_64` 镜像，本次未实测。

## 本地部署与离线构建

`./harbor android doctor` 返回 `ready: true` 且 `cutleafOffline: true` 时，本机已有工具和本地依赖快照。无需临时目录或环境变量即可在仓库根目录运行示例。

```sh
./harbor android up --project examples/Cutleaf/android --package dev.simharbor.cutleaf --run
./harbor android test
./harbor android verify examples/Cutleaf/android/flow.json
./harbor android pull
./harbor android stop
```

在另一台机器上，先联网成功执行一次 Cutleaf 的 `build` 和 `test`，再运行 `./scripts/android-offline`，将本机 Gradle 缓存中的 Maven 文件复制到 `.tools/android/offline-maven`。请用专用 Gradle 缓存，快照会包含该缓存内其他工程的依赖，不应发布。再次运行 `build` 和 `test`，确认离线依赖齐全。存在快照时，CLI 仅对本仓库的 Cutleaf 工程使用 `--offline` 和本地 Maven 仓库，关闭构建扫描。依赖有变化时先移走快照，联网重建和刷新。离线设置约束 Gradle 解析依赖，不能禁用任意构建逻辑、模拟器或应用的网络。

## 接入已有工程或单个 APK

每个目录只绑定一个应用。以下两组选一种，在新的终端中执行，替换工程、包名和模块名。新建的独立目录可以避免误用默认实例。

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
./harbor android up --project /path/to/project --module mobile --package dev.example.app
./harbor android build
./harbor android install
./harbor android launch
./harbor android app-status
```

工程模式要求顶层应用模块，默认 `app`。支持 Gradle Kotlin DSL 和 Groovy。取 `:<模块>:assembleDebug` 的标准产物 `<模块>/build/outputs/apk/debug/<模块>-debug.apk`，单测运行 `:<模块>:testDebugUnitTest`。已有本地依赖快照时，其他工程可显式运行 `build --offline` 或 `test --offline`，缺少快照时返回 `OFFLINE_MISSING`。快照须包含该工程的全部依赖。安装现有构建可用 `install --apk /path/to/app.apk`，包名必须匹配。无参数的 `install` 在工程模式下会重新构建。

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
./harbor android up --apk /path/to/signed.apk --package dev.example.app --run
./harbor android app-status
./harbor android tree
./harbor android perf
./harbor android down
```

APK 模式支持已签名、适配 AVD 架构和 API 的单个普通文件，最大 512 MiB。没有 Gradle 时检查 `doctor` 中的 `apkReady`，完整工具链的 `ready` 仍可能为假。安装前在私有副本上用 aapt 核对应用 ID。首次注册固定绝对路径和 SHA-256，后续 `run`、`install` 复核摘要。文件改变会拒绝安装，换包时使用新目录。`launch` 直接启动已安装应用。支持独立 `verify PATH`，无工程时不能执行 Gradle 构建、单测或工程固定流程。AAB、分包、多 flavor 和非标准路径请自行生成适配设备的单 APK。只安装来源可信的应用，应用可以自行联网。

### 用签名兼容的新版本更新已安装应用

```sh
./harbor android sync --apk /path/to/signed.apk
./harbor android sync --apk /path/to/signed.apk --watch 60 --launch
```

`sync` 是本机显式更新入口。工程模式可指向已生成的 APK。APK 模式要求原登记路径，而且设备上的单个 `base.apk` 必须仍与上次登记的 SHA-256 一致。请将已完成签名的文件原子替换到指定路径。不要监听其他人可写的目录。监听时每秒左右检查一次文件状态，持续 1 至 600 秒。只在文件变化后重新取私有副本、校验包名并核对设备上的摘要。报告中 `samples` 统计实际核对次数，`updates` 为成功更新次数。

摘要相同会跳过安装和启动。摘要不同则用 `adb install -r -t` 覆盖安装，Android 包管理器负责签名兼容性与版本检查。不会先卸载、强制降级或清空数据。安装成功后再次读取设备上的 SHA-256，匹配才更新 APK 模式的登记摘要，之后按需执行 `--launch`。原有控制台和 MCP 连接会拒绝已变化的 APK 绑定，需要按新版本重新连接。若安装结果无法确认，先检查状态和报告。若已安装版本与原登记无法对上，改用新的测试实例。监听只读取本地成品，不构建工程，也不使用 [Limrun sync](https://docs.limrun.com/reference/cli/android/sync) 的网络增量传输。

## 应用、设备与性能

以下示例要求应用实现对应深链和权限声明。Cutleaf 不声明示例中的 deep link 或相机权限。先用 `app-status` 查看安装状态、按包名识别的进程与 RSS、已识别的运行时权限。

```sh
./harbor android terminate
./harbor android open-url 'myapp://orders/42?from=test&tab=details'
./harbor android wait --id order_details --timeout-ms 8000
./harbor android press --id order_details
./harbor android key back
./harbor android permission grant camera
./harbor android permission revoke camera
./harbor android launch
./harbor android location --latitude 37.78 --longitude -122.4
./harbor android appearance dark
./harbor android appearance light
./harbor android battery set 15
./harbor android battery status
./harbor android battery reset
./harbor android perf
```

- `terminate` 仅停止绑定包。Android 可因撤销权限而停止应用。`permission` 仅支持已声明并能读回状态的 camera、microphone、notifications、photos、videos、coarse-location 和 fine-location。
- `open-url` 解析带主机的应用链接或自定义协议，将 VIEW Intent 限定到绑定包。没有匹配的处理程序时返回 `LINK_UNHANDLED`，不会回退到其他应用。不要在链接里放凭据。用 `wait` 验证落地页面。`press` 长按 700 毫秒。`key` 支持 back、enter、tab、escape、del 和方向键，见 `key --help`。
- `location` 注入一次 GPS 定位。回执表示[模拟器控制台](https://developer.android.com/studio/run/emulator-console)已接受坐标，应用读取位置还需要系统定位和相应权限。`battery set` 模拟拔掉电源并设定 0 到 100 的整数电量，测试完用 `reset` 恢复。深浅色设置可能使应用界面重建。
- `perf` 对主进程采样，读取约一秒间隔的第二次 top CPU 百分比、多核心时可超过 100%，同时从 meminfo 读取 PSS 和 RSS，单位 KiB。gfxinfo 提供累计渲染帧数、卡顿帧数及帧耗时分位数，单位毫秒。没有帧统计时 `frames` 为 null。采样期间主进程改变会返回 `PROCESS_CHANGED`。软件渲染的模拟器只能用于本地比较。

### 性能历史与日志留存

```sh
./harbor android perf --memory
./harbor android perf --seconds 30
./harbor android perf --since 10
./harbor android logs --save --lines 100 --seconds 15
```

- `perf --memory` 跳过 top，`cpuPercent` 为 null。`heapKiB` 按 [dumpsys meminfo](https://developer.android.com/tools/dumpsys) 提供 Native 和 Dalvik 两类堆的大小、已分配与空闲量，缺少对应表时为空。没有导出堆对象、HPROF 或原始进程内存。
- `perf --seconds N` 以 1 Hz 为目标采样 1 至 600 秒。每次读取两次 top，间隔半秒，保留第二次结果。设备忙或有其他命令时可能少于每秒一次。报告包含实际样本数、首末样本相隔时间、CPU 均值和峰值、PSS 与 RSS 峰值。`frameDelta` 是首末帧计数之差，样本不足、无帧或计数重置时为 null。帧统计只覆盖 Android 可以跟踪的视图绘制。
- `perf --since N` 读取当前设备最近一次完整采样末尾 N 秒的汇总，时间窗口以最后一个样本为准。没有后台采样器。对比 [Limrun perf](https://docs.limrun.com/reference/cli/android/perf)，这里需要手动开始采样，没有估算整机耗电。
- `logs` 默认不保存。`logs --save` 保存一次，附加 `--seconds N` 可轮询 1 至 600 秒。每次取绑定主进程最近 1 至 1000 行，按 UID 和 PID 过滤，去掉相邻尾部的重叠部分。第一批可能包含命令启动前的历史。高频日志可能有遗漏。不要在含有账号、令牌或个人数据的设备上留存日志。
- `perf --seconds`、`logs --save` 和 `sync` 都在前台运行，逐次核对绑定并在两次轮询之间释放设备锁。结果中的 `path` 指向逐条写入的 JSONL（单次上限 8 MiB），`report` 指向同目录的汇总 JSON。设备或应用进程被替换会中止相应采样，保留已采集数据。证据保存在 `$SIMHARBOR_HOME/android/artifacts/`，`down` 后仍保留。当前实例的 `--since` 查询索引随实例删除。这些留存和安装选项只在本机 CLI 提供。

## 网络和本地开发服务

```sh
./harbor android network edge
./harbor android network status
./harbor android network full
./harbor android tunnel add 8080 --device-port 18080
./harbor android tunnel list
./harbor android tunnel remove 18080
```

网络预设支持 edge、umts、lte、full，返回模拟器实际报告的上下行速率（bit/s）和延迟范围（毫秒）。full 的零速率表示不限速。速率和延迟分两次设置，失败时先查询再恢复 full。它不能证明所有网络接口的实际吞吐量。

端口映射使用私有 adb reverse，示例让 AVD 上的 `127.0.0.1:18080` 连接本机开发服务的 8080 端口。省略 `--device-port` 时同端口映射。仅允许 1024 至 65535 内的非保留开发端口，拒绝 5037、当前 adb 服务端口和 5554 至 5681。不会替换已有规则，删除前核对本实例记录与实时映射。仅映射可供此测试设备上所有应用访问的服务，测试完成后主动删除映射或停止设备。连接正常与服务健康需要分别验证。

## 录屏和调试文件

```sh
./harbor android record --seconds 8 --out ./preview.mp4
./harbor android record --seconds 30 --flow ./flow.json --out ./interaction.mp4
./harbor android file put ./fixture.json --name fixture.json
./harbor android file get fixture.json --out ./returned.json
```

`record` 要求应用或受支持的视频选择器位于前台，调用设备端 [screenrecord](https://developer.android.com/tools/adb) 录制 1 到 60 秒无声 MP4。全屏内容可能包含通知等私人数据，文件仅保留在本地。默认输出到私有证据目录。命令独占设备，可通过 `--flow` 在录制期间执行已预检的本地断言流程。流程耗时超过录制时限时 `recordingEndedBeforeFlow` 为真，完整流程结果以报告为准。流程失败时保留失败报告，丢弃此次视频。容器检查不能替代解码验收。

`file put/get` 仅适用于可使用 run-as 的调试应用。在应用私有 `files/` 的第一层收发非空普通文件，上限 32 MiB。文件名限 120 个英文字母、数字、点、下划线和连字符，以字母、数字或下划线开头。不覆盖已有目标，收发前后检查 SHA-256。中断后先核实文件状态。大视频的专用命令见下文。

## 剪辑与导出

在仓库根目录执行 `./scripts/android-smoke`，会在临时目录创建独立实例，运行单元测试和示例验收，提取 MP4 并回收 AVD。截图、MP4、验收报告保存在脚本输出的目录。要持续开发或手工排查，可用以下命令保留设备。

```sh
export SIMHARBOR_HOME="$PWD/.simharbor/cutleaf"
./harbor android up --project examples/Cutleaf/android --package dev.simharbor.cutleaf
./harbor android test
./harbor android run
./harbor android status
./harbor android tree
./harbor android screenshot
./harbor android verify examples/Cutleaf/android/flow.json
./harbor android pull --out ./Cutleaf.mp4
./harbor android logs --lines 50
./harbor android stop
```

如果此前使用了默认实例，继续在同一实例执行命令即可。使用独立实例前请先停止不需要的设备。每个 `SIMHARBOR_HOME` 最多绑定一个 Android 工程和一台 AVD，默认目录是 `~/.simharbor`。重复 `up` 仅复用同一工程和包名。可用 `up --run` 一次启动、构建、安装和运行。独立 `build` 只构建并记录 APK 与 SHA-256。`run` 先构建、用 aapt 检查应用 ID，再安装和冷启动。`launch` 冷启动已安装应用，保留应用数据。`logs`（别名 `logcat`）只查当前应用 PID。

`stop` 保留数据，`boot` 再次启动。确认已保存必要产物后，`./harbor android down` 会关闭并删除本实例的 AVD、Android 用户目录、构建记录和 APK。独立的 `android/artifacts/`、Gradle 缓存及项目文件保留。多次 `down` 安全。

关机前必须确认设备和进程归属。停止指令只发送一次。进程退出期间若暂时读不到进程身份，会继续只读检查。等待结束仍无法确认时会返回错误并保留实例数据，先检查 `./harbor android status`。

## 换目录或更换机器

注册记录绑定原工程的绝对路径。移动仓库后，即使包名相同，直接对原实例执行 `up` 也会返回 `ALREADY_EXISTS`。

1. 在原目录、原 `SIMHARBOR_HOME` 和原工具链下，先用 `./harbor android pull` 保存需要的已导出影片，另行备份证据。然后执行 `./harbor android stop`，确认 `status` 为 `stopped`。需保留原应用数据时保留原实例。
2. 在新目录重新运行 `./harbor android doctor`。新机器通常没有 Git 忽略的 `.tools/`，请按安装步骤准备 SDK 和 JDK。独立复制示例工程时必须同时保留相邻的 `Media/`。
3. 选用新的空数据目录，例如 `export SIMHARBOR_HOME="$HOME/.simharbor-cutleaf-new"`，然后执行 `./harbor android up --project examples/Cutleaf/android --package dev.simharbor.cutleaf --run`。这会创建新 AVD，不会迁移原应用数据。若确定无需保留旧实例，可先在原目录执行 `./harbor android down` 释放旧绑定，再使用原数据目录。
4. 如果已经搬迁且旧设备仍在运行，优先恢复原仓库位置、原 SDK 路径和原数据目录，再停止旧实例。不要复制或手改 `device.json` 来重新绑定进程。

## 从本机导入视频

运行 `./harbor android media examples/Cutleaf/Media/Coast.mp4`，将一个本地 MP4（最大 512 MiB）复制到当前专用设备的 Movies，等待 MediaStore 确认索引，并返回随机文件名。`media` 仅供本机 CLI 使用。运行 `./harbor android tap --id media_import` 打开系统视频选择器。查看 `tree` 后运行 `./harbor android tap --label Harbor-xxxxxxxxxxxx.mp4`，名称替换为刚才的返回值。应用外部只允许该应用用 `OPEN_DOCUMENT` 打开的 AOSP 视频选择器。

新 AVD 首次打开“最近使用”时，MediaStore 已收录文件，界面仍可能暂时为空。在英文 AOSP 界面能确认此状态时，`tree` 与等待超时的诊断里会附带 `diagnosis.code = PICKER_EMPTY`。先核对是否仍在目标应用的选择器内。若确认已经完成索引，可返回应用再打开一次导入。仍只选择注入时返回的完整文件名。普通读取和等待不会执行恢复动作。

拖动时间线可用 `./harbor android swipe --x1 850 --y1 1300 --x2 200 --y2 1300 --duration 500`。坐标按原始截图像素计算，拖动时长为 50 至 5000 毫秒。先通过 `tree` 或截图确认实际位置。

## 操作界面与验收

`tree` 展示前台应用的可见节点。资源 ID 去除包名前缀，`label` 优先使用文字，缺少文字时使用内容描述，`value` 为内容描述。`tap --id tool_split` 与 `tap --label Export` 只点击唯一、可用且可点击的控件。普通表单可用 `input --id title "First cut"` 输入至可编辑控件，仅接受 1 至 256 个英文数字、空格及 `._@+-`，不应用于秘密信息。点击或输入超时后先复查界面，避免重复执行。

若 WebView 尚未提供可访问的子节点，`tree` 会额外读取一次界面。仍为空时返回 `diagnosis.code = WEBVIEW_EMPTY`。此时未找到节点无法证明它已消失，`ui.wait` 的 `gone` 断言会继续等待。额外读取不会重复点击或输入。

`verify PATH` 在当前应用上运行 JSON 中的步骤。支持 `app.launch`、`app.terminate`、`app.url`、`device.location`（经纬度必填）、`device.appearance`、`ui.tap`、`ui.press`、`ui.type`、`ui.point`、`ui.drag`、`ui.swipe`、`screenshot`、`ui.wait` 和 `ui.check`。流程的 point 和 drag 使用 0 至 1 的屏幕归一化坐标，swipe 使用 up、down、left 或 right。最后一步必须是后两者之一。Android 暂不支持 `observe`，发现该参数会在任何步骤执行前拒绝整个流程。以下示例断言拆分后有第二段。

```json
{
  "steps": [
    {"op": "ui.tap", "args": {"target": "tool_split"}},
    {"op": "ui.wait", "args": {"target": "clip_1", "timeoutMs": 5000}}
  ]
}
```

`ui.wait` 精确匹配 `target`、`label` 和可选 `value`，可以用 `gone: true` 等待节点消失。默认 5 秒，最多 30 秒，单次 UI Automator 采样本身也耗时。`ui.check` 检查唯一控件的可用性和点击属性。报告 `phase` 为 `verified` 时表示这些本地断言通过。它不包含冻结的任务、尝试预算、远程 MCP 或 HTTP 授权。

`screenshot` 和 `pull` 都可指定未占用的 `--out` 路径，省略时写入私有证据目录。`pull` 通过 `run-as` 读取该调试包的 `files/Cutleaf.mp4`。其他应用可用 `--file NAME.mp4` 指定同目录文件。限普通文件且不超过 512 MiB。读取前后核对元数据，并检查 MP4 容器标识，时长、画面和声音需要另行验证。

## 边界与排障

- 只接入本地可信的 Gradle 工程或 APK。Gradle 和插件直接在原工程运行，拥有当前用户的文件和网络权限。请先审核源码与构建配置。
- 新设备采用随机名称、私有用户目录、独立 adb 端口和无窗口 SwiftShader 渲染。每个设备请求都使用指定的 `emulator-PORT`，校验启动进程与 AVD 名称。SimHarbor 不接管已有用户设备，也不对默认 adb 执行全局关闭。
- `status` 为 `adb-offline` 时，模拟器仍在运行。执行 `./harbor android boot` 恢复私有 adb，或直接执行 `./harbor android stop` 尝试恢复连接并关机。两者都复用已登记的专用端口，并复核 AVD 身份。若返回 `ADB_PORT_BUSY`，等原端口释放后再试，不要操作其他 adb 服务。
- `PROCESS_UNKNOWN` 或 `UNOWNED_DEVICE` 表示无法确认进程已退出或归属不符。程序会保留数据。检查命令运行用户、原 SDK 路径和进程检查权限，确认条件恢复后再试。不要根据登记文件中的旧 PID 直接结束进程。
- 启动异常时检查错误中给出的模拟器日志、虚拟化支持和剩余磁盘空间。构建失败检查返回的 Gradle 日志和 Maven 访问。若应用切至未获准的界面或崩溃，界面操作会拒绝执行。确认状态后可用 `launch` 返回应用。
- 验收报告、截图和日志可能包含私人内容。仅在确认不需要后清理自己的数据目录。不要公开这些文件或直接编辑 `device.json`。

## Android MCP（标准输入输出）

先用本地 `up` 注册并启动设备，再让 MCP 客户端从仓库目录执行 `./harbor android mcp --read-only`。如果使用自定义 `SIMHARBOR_HOME`，启动服务和创建设备时应指定相同的目录。未注册实例时进程以 3 退出，诊断只写入标准错误。服务在启动时固定 AVD 名称、工程和包名。删除重建后需要重新连接。

下面的只读示例发送初始化、工具清单和状态请求，输出为逐行 JSON-RPC。

```sh
./harbor android mcp --read-only <<'JSONRPC'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"android_status","arguments":{}}}
JSONRPC
```

| 可用范围 | 工具和参数 |
| --- | --- |
| 只读和完整模式 | `android_discover`、`android_status`、`android_tree`、`android_screenshot` 无参数。`android_logs` 可传 `lines`，范围 1 至 1000。截图以 MCP 的 `image/png` 图片块返回。 |
| 只读和完整模式 | `android_app_status`、`android_perf` 无参数。`android_wait` 接受 target、label 或两者，可加 value、gone、timeoutMs。 |
| 仅完整模式 | `android_terminate`、`android_open_url`（url）、`android_key`（key）、`android_location`（latitude 和 longitude）、`android_appearance`（style）、`android_network`（profile）。`android_press` 和 `android_type` 接受 target 或 label，输入时另给 text。 |
| 仅完整模式 | `android_tap` 提供 `target` 或 `label` 之一。`android_point` 提供 `x`、`y`，`android_swipe` 提供 `x1`、`y1`、`x2`、`y2` 和可选的 `duration`。使用截图的整数像素坐标。`android_back` 无参数。 |
| 仅完整模式 | `android_launch`、`android_build`、`android_run`、`android_test` 和 `android_verify` 无参数。验收始终读取绑定工程根目录的 `flow.json`，返回断言数量和阶段。 |

APK 模式会隐藏 build、test 和 verify 工具。端口映射、权限写入、电量、文件传输及录屏仅开放给本机 CLI。移除 `--read-only` 才会公开更改界面和构建工程的能力。仅对已审核的本地工程及可信客户端启用。MCP 不接受主机文件路径、APK、设备选择、任意命令或自定义验收步骤。导入素材、导出 MP4、创建和回收 AVD 均在本地 CLI 执行。Android 入口没有源码编辑、LLDB、冻结任务或回滚。只有已授权的 [TouchRig 运行时写请求](android-touchrig.md) 支持按请求 ID 去重。写入结果不明时先观察状态，不要盲目重试。标准输入单条请求上限 1 MiB。截图、界面树和日志仍可能包含敏感信息，请仅连接能接收这些数据的客户端。

## 本地单次 Java 断点

仅限已经绑定、可用 `run-as` 的前台调试应用和带 `jdk.jdi` 的完整 JDK 17。若设备已经运行，先用下列命令重新编译并冷启动示例。应用的示例素材长 8 秒，初始游标位于 4 秒。下面的断点在 `Project.split()` 已计算切分位置后触发。

```sh
./harbor android run
./harbor android debug --at dev.simharbor.cutleaf.Project:120 --tap-id tool_split
./harbor android tree
```

改动代码后，先在 [Project.java](../examples/Cutleaf/android/app/src/main/java/dev/simharbor/cutleaf/Project.java) 找到 `long cut = ...` 的下一条可执行语句，更新行号并重新构建。嵌套类型名带 `$` 时请给 `--at` 的值加单引号。一次命令只为一个已加载的类设置一个行断点。目标控件必须唯一且可点击。点击会实际改变应用。未命中、超时或结果不明时先检查当前界面，尤其留意错误中的 `tapAttempted`。

本机 CLI 核对专用 AVD、前台包、进程号和 UID 后，使用临时回环端口连接目标进程的 JDWP。JDI 只暂停命中线程，读取最多 32 层中的应用包栈帧及最上层最多 32 个可见数值参数或局部变量。它会跳过字符串、对象、字段和部分疑似凭证的变量名。数值本身也可能敏感。没有调试元数据时，数值列表可能为空。命中后自动继续并断开，等待断点的时限为 12 秒，结束时只清理本次精确匹配的转发。强制杀死 CLI 或 adb 失联会妨碍清理，必要时可用 `android stop` 关闭本实例及其私有 adb 服务。

不提供表达式执行、任意调试命令、外部 JDWP 地址或持续暂停。Android MCP 和 HTTP 控制台均不提供该调试能力。可用 `SIMHARBOR_TEST_JDI=1 python3 -m unittest tests.test_android_debug` 在独立本机 Java 进程中验证 JDI，测试不访问 Android 设备。

## 与 Limrun Android 功能的对应关系

[Limrun 的模拟器指南](https://docs.limrun.com/android/run-emulator)和 [Android CLI 参考](https://docs.limrun.com/reference/cli/android)包括应用安装、控制、录屏、性能采样和生命周期管理。SimHarbor 在本地对应提供 `up`、`install`、`launch`、`terminate`、`open-url`、`tree`、`screenshot`、`record`、`perf`、`logs`、`stop` 和 `down`。[本地服务连接](https://docs.limrun.com/android/local-services)在此仅提供显式 TCP 反向映射。没有云实例、公开 ADB 或 shell、任意文件系统访问、域名路由、代理或 CA 配置、云资产、并发录屏、远程签名发布或摄像头和麦克风注入。
