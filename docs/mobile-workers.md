# 用三个原生 Worker 验收同一个剪辑 App

**[完整示例和可复现实验](../examples/Cutleaf/SAMPLE.md)** 覆盖五种画幅、彩色调参、断点和逐帧检查。下文保留第一次加入 1.75× 的方形黑白实验及其原始记录。比较新输出时请使用[新版数据](measurements/cutleaf-canvas.json)，分清批次、版本、画幅和滤镜。

2026-12-27 在一台 Apple Silicon Mac 上，三个 Astra Agent 分别给 iOS、Android 和 HarmonyOS 的 Cutleaf 增加 1.75× 变速。合并代码后，三个临时设备执行了相同的剪辑。三端都在 2.00 秒处显示播放头，时间线为 3.75 秒，导出的视频均为 720 × 720 的 H.264 和 AAC。三组设备之间的最大视频时长差为 0.14 毫秒。原生控件、字体和部分像素仍有差异。

![三台临时设备的编辑器，均已分成两段并选中 2×](images/native-editors.png)

[实测数据](measurements/mobile-workers.json) · [源码与平台范围](../examples/Cutleaf/README.md) · [从空白工程或已有 App 开始](standalone.md) · [调度器和权限](cloud.md)

## 自己跑一遍

先准备[三个平台的工具和镜像](standalone.md#可选的原生应用任务)，以及 FFmpeg、ffprobe。在受信任的 Mac 上运行。首次运行需要网络和已接受许可的厂商工具。下面两个鸿蒙参数分别允许显示 Emulator 窗口、允许向本次创建的专用模拟器安装未签名 Debug HAP。

```sh
./scripts/sandbox doctor
./scripts/sandbox up --workers 3
run=$(mktemp -d)
./scripts/sandbox cutleaf --out "$run/review" \
  --allow-harmony-window --allow-unsigned-emulator > "$run/result.json" &&
  ./scripts/sandbox status --recent 1
```

用浏览器打开 `$run/review/index.html`。可以同步回放三份成片、逐帧检查、切换音轨，看编辑前后截图和各端调试记录。页面和相对路径下的工件可一起搬走，不需连接协调服务。`comparison.json` 记录每个平台的检查、逐对差异和总体判定。不要把含私有应用数据的报告发布到公共仓库。

- `cutleaf` 默认把仓库中的示例上传到一个新工作区。已有审核过的分支时用 `--workspace <名称> --at <完整版本>`。三个任务共享版本号，设备和构建目录独立。
- iOS 默认用 Xcode 编译并运行 XCTest。改用 `--profile bazel` 前请先[准备 Bazel](validation.md#检查-bazel-缓存)。此案例的 Bazel 配置没有 XCTest 标签。Android 有预先准备的 Maven 仓库时可以传 `--offline`，该参数只控制 Gradle。
- 默认情况下三端并行工作，耗内存的设备启动阶段会轮流占用同一把锁。`--parallel-boots` 允许冷启动也重叠。资源紧张时可以用 [`--device-limit 1` 或 `2`](standalone.md#选择设备并发数)限制同时占用设备的 Worker 数量。`--workers 3` 配置的是 Docker 内的源码检查进程。三个原生进程由本次命令按需要启动。
- 终端标准错误流输出批次、各端任务 ID 和阶段。用 `./scripts/sandbox status --batch-id "$batch"` 查看进度。失败时保留原判定，按[中断恢复](standalone.md#恢复中断的运行)重新取回结果或提交新批次。

### 如何让多个 Agent 修改这个工程

1. 以 `examples/Cutleaf` 为工作区根。按[分支操作](cloud.md#2-选择源码和固定版本)从同一版派生三个分支，每个 Agent 只获得对应源码和测试的 `--edit` 以及 `--check`。交给 Agent 的是临时分支配置文件。操作者保管所有者凭据。
2. 约定同一行为。8 秒素材在 0.75×、1.25× 和 1.75× 下应显示 10.67、6.40 和 4.57 秒。三个 Agent 分别修改三份文件。三个独立检查进程从队列领取任务，共通过 34 个源码检查。
3. 操作者审查每个分支。按平台运行单端原生任务。参考 [iOS](../examples/cloud/ios-speed.json)、[Android](../examples/cloud/android-speed.json)、[HarmonyOS](../examples/cloud/harmony-speed.json)。三份配置均要求调试、8 步操作和 4 个断言。实测时 Android 还使用了本机 Maven 快照，按需给 `sandbox run` 加 `--offline`。在分支合并前，还要确认设备回收成功。
4. 使用 `./scripts/cloud merge` 的 `--preview` 查看差异，同时指定两次 `--require-job`，分别核对静态检查和该版本的原生任务。合并后对完整工作区重新做三端验收。多端视觉和音画问题需要在这一步处理。

| Agent 分支 | 检查 Worker | 匹配项 | 原生实现与调试 |
| --- | --- | ---: | --- |
| `trio-ios` | `inspect-3` | 10/10 | Swift、AVFoundation、LLDB DAP |
| `trio-android` | `inspect-1` | 13/13 | Java、Media3、JDWP 和 JDI |
| `trio-harmony` | `inspect-2` | 11/11 | ArkTS、ArkUI、MediaKit、C++ 和 Ark 调试协议 |

## 怎样算通过

[固定的原生场景](../simharbor/cloud_cutleaf.py)校验素材摘要，操作真实控件。恢复 1× 后在 4 秒处分割，从末尾减 0.5 秒，选方形裁剪和 Mono，亮度加 10 再撤销，切换到 2×，检查播放头、总时长和片段数量，最后导出视频。三个 Worker 各自确认进程身份、暂停、调用栈、恢复和分离。Android 与鸿蒙还会核对端口转发已删除。只保留变量个数，不保存变量值。

**以下数字来自同一个 Xcode 批次 `89ae82d8b6854551ab7e49c634696e22`。** iOS 和 Android 用 TouchRig Debug SDK 复核编辑状态。鸿蒙通过 UITest 和示例应用私有的 Debug 状态文件检查片段、导出与播放进度。鸿蒙的分割断点用本次 HAP 的 source map 把 Ark 生成位置映射回源码。

| 平台 | 分割断点 | 栈帧 / 局部变量 | 操作 / 断言 | 其他测试 |
| --- | --- | ---: | ---: | --- |
| iOS | `Editor.swift:317` | 24 / 5 | 31 / 13 | XCTest 3 项 |
| Android | `Project.java:121` | 6 / 1 | 30 / 12 | Gradle 20 项 |
| HarmonyOS | `Project.ets:100` | 5 / 1 | 31 / 13 | 另行执行 `examples/Cutleaf/harmony/Tests/run` 的 C++ 检查 |

**三个 `verified` 仍不足以证明效果一致。** 每端要通过 11 项[成片检测](../simharbor/media_check.py)。随后[比较器](../simharbor/cloud_compare.py)从服务端取回同一工作区和版本的工件，复核摘要，再在操作者一侧解码。检查 `cutleaf` 的退出码为 0 且 `result.json` 中的 `data.agreement.passed` 为真。直接读 `review/comparison.json` 时，字段是 `agreement.passed`。若成功生成报告但比较不通过，命令输出中会同时出现 `ok:true` 和 `data.agreement.passed:false`，退出码为 1。

| 检查 | 固定素材的容差 | 同一批次实测 |
| --- | --- | --- |
| 编辑器预览 | 初始彩色画面及两段缩略图平均色差 ≥ 20。黑白后预览区 ≤ 5，两段缩略图均 ≤ 8。各区亮度范围 ≥ 32 | 黑白预览色差均为 0，缩略图最高 4.805 |
| 帧率 | 30 ± 0.25 fps，允许末尾不足一帧 | 30.000 到 30.133 fps |
| 音视频轨时长 | 每对设备的视频时长差 ≤ 34 ms，音频 ≤ 24 ms | 最大分别为 0.14 和 6.32 ms |
| 画面 | 每份抽 11 帧，缩至 64 × 64，逐对亮度平均绝对误差 ≤ 10/255，相关系数 ≥ 0.98 | 最大误差 7.884/255，最低相关系数 0.9844 |
| 音量 | 两两均方根电平差 ≤ 1 dB | 最大 0.14 dB |
| 声音时序 | 对照原素材，包络相关系数 ≥ 0.90，偏移绝对值 ≤ 50 ms，最长静音 ≤ 80 ms | 最低相关系数 0.9936，按 10 ms 粒度测得偏移均为 0，最长静音 10 ms |

## 测试揭示了什么

- 初版的三份成片各自通过媒体检查，跨端只有时长一组通过。Android 导出为 60 fps、缩略图仍有颜色，iOS 声音偏移约 170 ms，鸿蒙黑白预览仍有彩色。修复时对齐了时间线、预览、图像处理和音频时间戳。
- 复查截图时，发现鸿蒙未选中的第一段缩略图仍有颜色。把这一区域加入检查后，旧回执的平均色差 19.453 超出上限 8，新版本降至 2.728。原始失败结果保留在[测量摘要](measurements/mobile-workers.json)里。
- 解压源码包后首次重测，鸿蒙在分割断点前偶发 `Index.ts` 的 `Break on start` 暂停。它只有一帧、行号 −1、列号 0，断点命中列表为空。Worker 现在只识别指定模块的这一次启动暂停，确认恢复后继续等真正的分割断点，不重复点击。专用模拟器连续启动应用 5 次，其中 2 次遇到该暂停，5 次均命中映射后的分割行、恢复和分离。单独看到入口暂停无法通过 `sandbox cutleaf`。
- Xcode 批次三个原生作业重叠约 220 秒。换成 Bazel 后首次执行命中 0 次本地磁盘缓存。后续全并发冷启动先后暴露 LLDB 超时、Android 前台状态未确认和 Ark 调试失败。改进调试消息处理和前台等待后，另一个独立批次三端都通过，重叠约 169 秒，Bazel 命中 186 次本地磁盘缓存。重叠时长按三端领取到完成的共同区间计算，包括等待设备的时间。它不能单独衡量编译性能。
- 已有 Android 工程可以使用 `mobile` 模块名。故意引入编译错误后，受限 Agent 修复了一个文件，通过 5 项检查，随后重新构建、进入调试器并操作应用。另一次相同错误的验证中，具有文件读取权的 Agent 收到 `MainActivity.java` 第 82 行，其他 Agent 只能看见失败阶段和错误类型。
- 在已有其他模拟器运行的 32 GB Mac 上，高负载批次 `0215329faa2d4178848e7c1bd490e897` 未通过。iOS 的 LLDB 分离超时，Android 第 30 步未能及时确认导出，鸿蒙关机后未能及时确认回收。事后核对了实例 UUID、进程与监听端口，确认已关机。后续版本增加设备名额、排队阶段和关机状态复查。iOS 会在继续后先从应用确认片段数量，再等待 LLDB 确认分离。独立复测中一次 xcodebuild 在界面操作前退出，下一次新任务 `99b3485eaccf43c6968d6e0336e536f2` 通过了调试、剪辑、成片检查和 3 项 XCTest。原批次仍记为未通过。

### 两台设备怎样接力

同一工作区版本 `0d3e3db0780844579faf8a4d05eb7b14` 上，用 `--device-limit 2` 重新提交了批次 `bf9c76f867d045fbabfe0e91a01cf592`。三个 Worker 从各自领取任务到结束的时间有 245.606 秒重叠。Android 在完成编译与测试后等了 103.979 秒才获得设备名额，随后再等约 9 秒让鸿蒙完成冷启动。三个任务均在第一次尝试中完成，所有设备回收，6 组跨端比较通过。完整事件时间见[测量记录](measurements/mobile-workers.json)的 `verification.twoDeviceLimit`。

| 相对首个任务领取的时间 | iOS | Android | HarmonyOS |
| --- | --- | --- | --- |
| 34 秒 | 编译 | 编译 | 启动模拟器 |
| 150 秒 | 调试 | 等待设备名额 | 启动模拟器 |
| 250 秒 | 已通过 | 等待冷启动 | 启动模拟器 |
| 295 秒 | 已通过 | 安装 | 调试 |
| 380 秒 | 已通过 | 导出 | 导出 |

这次同时改变了 Worker 版本和设备上限，主机上的其他负载也有变化。不能把通过归因于某一个参数。选择并发数时，先看 `status` 的最近阶段和失败记录，再决定是否减少设备数量。

### 取消等待设备的任务

另外提交了一个 iOS 任务，在测试目录中占住唯一的设备名额。确认 `running` 和 `device_wait` 后，用 `job.cancel` 取消任务。调度器记录了提交、领取、等待和取消。Worker 在 4.89 秒后收到 `LEASE_LOST` 并退出，没有启动手机，按原批次重放仍为 `cancelled`。这个测试覆盖等待期间的取消。已经开始执行的构建、输入动作或设备清理可能还在进行，取消回执不能证明设备已回收。

## 范围和限制

### 能独立部署到哪里

在没有开发缓存的源码目录中，用 macOS 的 Python 3.9.6 启动了第二套本机 Docker，检查了 TouchRig 的 576 个文件。配置厂商工具后，空白项目 PocketStart 在三个端都完成启动、调试、点击 Start 和检查 Ready。

在第二套环境里从解压目录执行 `scripts/sandbox cutleaf --offline`，同时传入前述两个鸿蒙许可开关。批次 `3cb3a0d39a6c407891f5514c35bac396` 的三端作业重叠 257.058 秒，都在第一次尝试中通过并回收设备。三个分割断点的源码行与上表相同。92 步操作、38 个界面断言、33 项成片检测和 6 组跨端比较均通过。解压目录里没有 Git 元数据，Android 和媒体工具由本机另行提供，鸿蒙工具链和镜像使用显式路径。

另在不挂载 Mac 目录的 Alpine 虚拟机中解压源码包。用 Python 3.12.16、Docker 29.5.2 和 Buildx 运行 `doctor`、`up`、`smoke`、`down`。不依赖 Git 或任何移动 SDK。将检查 Worker 数量从 3 调至 1、0、2 后重启，在线数量与设置一致，历史登记保留。

把主部署的备份恢复到第二套引擎的独立数据卷，在原授权失效的副本上重新签发权限。再次备份，核对全部 26 个工作区、42 个版本、324 个内容对象、54 个任务和 284 条事件。新环境的 Worker 心跳时间已清零。同一版查看器根据两套服务中的数据生成的 23 个文件逐字节相同。启用两个检查 Worker 后，副本的双 Agent 冒烟测试也通过了。

### 本次验收覆盖的边界

本次覆盖模拟器里的固定素材、固定手机布局和规定的操作。状态栏、控件排布、字体和亮度转换存在差异。采样检查不能保证每一帧相同。鸿蒙示例以内置的 Coast 素材为限，尚未提供与另两端相同的外部素材导入、系统分享和通用 TouchRig 调试。其他应用可用 `scripts/sandbox run` 做自定义验收，需要自行定义画面和功能标准。

Docker 管理工作区、授权、任务和检查。原生编译脚本、模拟器及调试器运行在受信任的 Mac 上。没有验证公网服务、多租户隔离、真机签名及应用商店发布。[安全边界](../SECURITY.md)
