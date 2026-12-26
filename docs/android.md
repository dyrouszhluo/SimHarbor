# 在命令行运行 Android 沙盒

`./harbor android` 在本机创建独立的 Android 虚拟设备（AVD），用 Gradle 构建可信工程，通过 adb 驱动调试包。示例 [Cutleaf](../examples/Cutleaf/android) 用 AndroidX Media3 剪辑和导出视频。全程无需打开 Android Studio。

## 准备工具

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

`verify PATH` 在当前应用上运行 JSON 中的步骤。支持 v1 参数格式的 `app.launch`、`ui.tap`、`ui.type`、`screenshot`、`ui.wait` 和 `ui.check`。最后一步必须是后两者之一。Android 暂不支持 `observe`，发现该参数会在任何步骤执行前拒绝整个流程。以下示例断言拆分后有第二段。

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

- 适用于有 `:app:assembleDebug`、`:app:testDebugUnitTest` 及标准 `app/build/outputs/apk/debug/app-debug.apk` 的本地可信 Gradle 工程。Gradle 和插件直接在原工程运行，拥有当前用户的文件和网络权限。请先审核源码与构建配置。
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
| 仅完整模式 | `android_tap` 提供 `target` 或 `label` 之一。`android_point` 提供 `x`、`y`，`android_swipe` 提供 `x1`、`y1`、`x2`、`y2` 和可选的 `duration`。使用截图的整数像素坐标。`android_back` 无参数。 |
| 仅完整模式 | `android_launch`、`android_build`、`android_run`、`android_test` 和 `android_verify` 无参数。验收始终读取绑定工程根目录的 `flow.json`，返回断言数量和阶段。 |

移除 `--read-only` 才会公开更改界面和构建工程的能力。仅对已审核的本地工程及可信客户端启用。MCP 不接受主机文件路径、APK、设备选择、任意命令或自定义验收步骤。导入素材、导出 MP4、创建和回收 AVD 均在本地 CLI 执行。Android 入口没有源码编辑、LLDB、冻结任务、请求去重或回滚。写入结果不明时先观察状态，不要盲目重试。标准输入单条请求上限 1 MiB。截图、界面树和日志仍可能包含敏感信息，请仅连接能接收这些数据的客户端。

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
