# 接手环境与中断位置

[返回交接记录](../../CLAUDE_HANDOFF.md) · [实测记录](EVIDENCE.md)

本页用于从 Git 分支重建测试环境。历史进度截至暂停开发时，以下命令供恢复工作后使用。仓库只携带源码和可公开的证据。原开发机若仍保有 `.tools/handoff-0a3948d/LOCAL_STATE.md`，可在本地查阅专用设备、缓存和下载断点。那份记录早于分支推送，Git 状态以本分支为准。

## 工具和机器

| 环境 | 上次使用情况 |
| --- | --- |
| 主机 | Apple Silicon，32 GB 内存，Python 3.9.6，Node 26.14。重型构建和模拟器冷启动建议串行。 |
| iOS | 完整 Xcode 27.3，iPhone 18 Pro，iOS Simulator 27.3。构建用 Xcode 或 Bazelisk。 |
| Android | 独立 SDK、JDK 17+、Gradle 8.11.1、AOSP API 35、私有 adb。参阅 [Android 指南](../android.md)。 |
| HarmonyOS NEXT | 仅有部分 6.1.1.280 Emulator 组件。尚缺可运行的完整工具链、手机镜像和受管测试目标。 |
| 第三方 UI 工具 | Appium 3.9.1 和 UiAutomator2 8.6.0 的 Cutleaf 分割测试曾通过。Maestro 2.14.0 下载中止。 |
| 容器 | 基线版本曾验证 Lima/VZ 和 Docker。此分支新增功能没有完成容器回归。完整 iOS 工具链仍需 macOS。 |

原开发环境在仓库内使用被忽略的 `.tools/`。全新克隆请按各平台文档准备工具，使用实际安装位置。仅当本机目录布局相同时，可在仓库根目录临时设置以下变量。

```sh
export JAVA_HOME="$PWD/.tools/android/jdk/Contents/Home"
export ANDROID_HOME="$PWD/.tools/android/sdk"
export GRADLE_USER_HOME="$PWD/.tools/android/gradle-home"
export PATH="$JAVA_HOME/bin:$PWD/.tools/android/gradle-8.11.1/bin:$PWD/.tools/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
```

本机还曾使用 `.tools/android/offline-maven`。全新环境可能需要读取 Gradle 的远端依赖。早期 Playwright 检查只覆盖共享网页，真实 UI 验收要看各平台应用内的结果。Claude Code 曾在独立目录进行图像校准，已集成的代码以本分支为准。

## 设备与工程状态

- 暂停时并行开发任务和本轮后台下载均已停止。早期 Daybook 临时测试设备已删除，后期 Testledger 工程的 iOS 和 Android 专用实例已关机并保留数据。鸿蒙设备尚未启动。
- 旧 `Daybook` 和后来的 `Testledger` 目录都用过 Daybook 这个显示名。后者的应用 ID 为 `dev.example.daybook`，本地共享页摘要前缀为 `24749dc50327`。`Testblank` 仅生成过。复验应从现有模板重新生成工程，避免混用早期副本。
- `trio verify` 从干净的 iOS / Android 实例按场景验收，检查各自的 `released`、截图和断言。复用设备可能已保存 96.70，会破坏初始金额 84.20 的条件。鸿蒙需要明确选定目标，停止应用后可能仍有数据。
- `trio run` 和 `trio stop` 用同一个父 `SIMHARBOR_HOME` 和工程路径。`run` 的 `data.home` 是该工程的专属子目录。单平台的状态、CLI、MCP 和 Appium 需指向这个子目录。iOS 实例名为 `trio`。Android 要按本轮输出核实实例标识。
- 停机后保留沙盒数据。核实目标再做卸载、销毁或重置。不要按名称推断设备所有权，也不要对所有模拟器或全局 adb 服务器执行清理。含临时令牌的控制台 URL 仅限本地使用。

[主文档第 6 节](../../CLAUDE_HANDOFF.md) 给出全新环境的验收命令。如果需要保留设备进行调试，可使用同一节中的 `work` 和 Daybook 工程，按需运行下面的单端示例。

```sh
SIMHARBOR_HOME="$work/home" ./harbor --pretty trio run "$work/Daybook" --platforms ios
# 从上一步成功返回的 data.home 取得项目目录，填入 DEVHOME 后再查看状态
SIMHARBOR_HOME="${DEVHOME:?set DEVHOME to data.home}" ./harbor status trio
SIMHARBOR_HOME="$work/home" ./harbor trio stop "$work/Daybook" --platforms ios
```

Android 使用 `--platforms android`，再用本次返回的 `data.home` 运行 `SIMHARBOR_HOME="$DEVHOME" ./harbor android status`。修改共享资源后先 `trio sync`。双端控制台 `./harbor serve trio --android` 需要两端已在同一工程的子目录绑定。

## 鸿蒙工具链断点

从 6.1.1.280 包单独提取的 32 个 Mach-O 通过了 `codesign --verify --strict`。完整安装包和 SDK 尚未核验。下载分块、稀疏 ZIP、SDK、厂商协议副本和本机签名材料都未入库。原机上的许可授权仅针对当时的本地任务，工具实际登记情况仍待确认。

1. 参考 [官方安装说明](https://developer.huawei.com/consumer/en/doc/HarmonyOS-Guides/ide-commandline-get/)、[构建与签名](https://developer.huawei.com/consumer/en/doc/doccenter-deveco-studio/ide-command-line-building-app/) 和 [模拟器命令](https://developer.huawei.com/consumer/cn/doc/harmonyos-guides/ide-emulator-command-line/)，按版本准备 Node、JDK、SDK、HDC、Hvigor、ohpm 和手机镜像。
2. 将 `SIMHARBOR_HARMONY_TOOLS` 指向完整命令行工具根目录，`DEVECO_SDK_HOME` 指向相应 SDK。参阅 [鸿蒙指南](../harmony.md)。先核对 `harmony doctor`、`harmony emulator doctor` 与可用镜像，再检查工具是否要求 `--window`。尚未确认无窗口启动。
3. 在可信的非隐藏工程目录验证 Stage 模板的 `5.0.0(12)` 兼容版本、依赖安装、构建参数、HAP 内清单与 `resources/rawfile/web/index.html`。再验证签名、HDC 身份、ArkWeb 资源加载和存储、UITest 树、语义操作、截图及清理。逐项记录阻塞位置。

## 第三方测试与诊断

- 先按 [测试工具指南](../testing-tools.md) 运行 `./scripts/mobile-test config --android`，核对本轮私有 adb 和设备标识。旧 Cutleaf 测试使用的限定设备脚本指向已删除的 AVD，不能直接复用。Daybook 的 `examples/mobile-tests/daybook.test.mjs` 和 Maestro 场景仍待真实执行。
- 原始性能样本、系统进程信息和日志留在开发机。公开 [性能摘要](evidence/ios-profile.json) 保留各项采集结果。后续需要对照空壳、空白 WebView 与 Daybook 多次编辑，定位 52 处小块泄漏的来源。
- 新的结果应关联提交号、共享页摘要、平台版本、实际包内资源、断言和释放结果。提交前剔除签名资料、个人路径、设备 ID、会话令牌和私有日志。
