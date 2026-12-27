# 接入已有 App

想先生成一个能运行的工程，可以直接[从零开发一个三端应用](standalone.md#从零开发一个三端应用)。对已有项目，先做下面的只读扫描，再参考[任务文件示例](standalone.md#接入已有项目)选定一至三个平台。用 `./scripts/sandbox run` 保存一次测试的源码版本、断点观察和截图。

在受信任的 SimHarbor 仓库中运行扫描，把要检查的源码根目录作为参数。可以先试仓库里的示例。

```sh
./harbor --pretty scan examples/Cutleaf
./harbor --pretty scan "/absolute/path/to/My App"
```

扫描不启动设备、不执行工程代码、不安装依赖，也不修改工程。不需要先安装 Xcode、Android SDK 或 DevEco Studio。扫描通过只代表读到了工程结构，无法证明源码安全、工具链齐全或构建成功。

## 读结果，选一个目标

1. 先看 `data.truncated` 和 `data.warnings`。超出上限或有元数据无法读取时会收起全部命令。换到更具体的工程目录重试。
2. 在 `data.projects` 中按 `platform`、`kind`、`root` 和 `evidence` 找到准备接入的应用。路径相对 `data.root`。多个方案是备选项，选择一个即可。检查 `missing`，缺少必需字段的候选不会给出构建命令。
3. 审查选中工程的依赖、构建脚本和配置，确认信任后再逐条运行它的 `commands`。前一步成功后再继续。`shell` 适合在 SimHarbor 目录下的 POSIX shell 中复制执行。程序调用优先使用 `argv` 参数数组和 `shell=False`。不要在被扫描的目录下执行来源不明的 `./harbor`，也不要批量执行所有候选。

例如，扫描 Cutleaf 后可以选择以下任意一条路径。示例中的 iOS 实例名可换成未占用的名字。Android 操作会绑定当前 `SIMHARBOR_HOME` 下的专用模拟器，已有绑定时请使用新的独立数据目录。

```sh
./harbor doctor
./harbor up cutleaf-review --project examples/Cutleaf/ios --profile xcode --mode copy
./harbor run cutleaf-review
```

```sh
./harbor android doctor
./harbor android up --project examples/Cutleaf/android --module app --package dev.simharbor.cutleaf
./harbor android run
```

## 判断工程还缺什么

| 类型 | 扫描依据 | 需要核对 |
| --- | --- | --- |
| iOS | 优先读取同目录的 `simharbor.json`，否则列出 Xcode 工程和工作区内的共享 scheme，或 Bazel 工作区内可直接识别的 `ios_application` 标签 | 确认 scheme 可运行 iOS App。若工作区借用工程的 scheme、Bazel 使用宏或依赖在工程外，建议在共同源码根目录显式声明 profile。检查复制模式能否包含所有依赖。 |
| Android | Gradle settings 的 `include` 和顶层应用模块脚本中的字面量 `applicationId` | 核对实际 debug 包名。动态值、后缀、flavor 和目录重映射需要人工核实。嵌套模块或非标准 APK 输出可先自行构建单个 APK，再用 [Android 接入方式](android.md)。 |
| HarmonyOS | `AppScope/app.json5` 中的包名，根目录的 Hvigor 文件标记，模块的 `src/main/module.json5` | 核对模块与目录同名、默认 product/target 可用。扫描仅建议构建，部署需另行选择授权目标。详见 [HarmonyOS](harmony.md)。 |
| Trio | `trio.json` 标记 | 优先运行 `trio check` 检查共享资源，通过后再运行 `trio build`。扫描不校验资源一致性。 |

`data.frameworks` 单独列出 Flutter、Expo 和 React Native 标记以及常规 `ios/`、`android/` 目录下发现的宿主。缺少宿主时，先按对应框架的流程准备原生工程。已有宿主仍可能需要 Flutter SDK、CocoaPods、JavaScript 依赖或 Metro。SimHarbor 不会自动执行框架生成器、启动打包服务或解析所有构建变体。

## 读取边界

扫描使用普通目录和文件，不跟随符号链接，包括目录参数的父路径。在 macOS 上可用物理路径如 `/private/tmp/...`。扫描跳过隐藏项、常见依赖目录和构建产物。仅打开识别所需的构建声明与清单，不打开源码、工程密钥、环境配置、签名用的 `build-profile.json5` 或 Xcode 的工程内容。声明文件本身可能含有私有信息，输出也会包含本机路径、包名和构建目标，对外分享前请检查。

扫描最多深入 16 层目录，检查 600 个目录和 12,000 个目录项。单个元数据文件上限 128 KiB，合计 2 MiB，项目和框架各最多 64 项。扫描使用静态规则识别常见 Gradle、Bazel 和 JSON5 写法。空结果时检查目录层级、缺失清单与自定义构建逻辑。
