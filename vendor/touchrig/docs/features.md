# TouchRig 功能清单

按用途列出 TouchRig 能做什么。内容对照 `apploop` 的命令行定义、工具目录和各 provider 整理，版本基线 3.5.0；标注「3.5.0 之后新增」的尚未随版本发布。参数以 `--help` 和 `bin/apploop describe --json` 为准。

**读表方法**

- CLI 省略前缀 `bin/apploop`，MCP 省略前缀 `apploop_`，「—」表示没有对应入口。
- 平台：**模** iOS 模拟器，**真** iOS 真机，**安** Android（模拟器与 ADB 设备，例外另注），**主机** 与目标设备无关。
- 操作已有的个人设备、相机、麦克风和画面，需要逐次显式授权。

## 构建与场景

| 能力 | 做什么 | CLI | MCP | 平台 | 文档 |
| --- | --- | --- | --- | --- | --- |
| 环境检查 | 查本机工具链和可用能力 | `doctor` | `doctor` | 主机 | [使用指南](07-usage.md) |
| 项目状态 | 列未结故障、活动任务和待核对项 | `project state` | `project_state` | 主机 | [交接](agent-handoff.md) |
| iOS 构建 | 构建 Debug 模拟器应用 | `build` | `build` | 模 | [使用指南](07-usage.md) |
| 场景 | 列出、运行 UI 场景，可导出 JUnit | `scenario list\|run` | `scenario_list` `scenario_run` | 模 | [冒烟检查](ios-smoke.md) |
| 运行记录 | 查状态、读报告、取消、取产物 | `run status\|report\|cancel`、`artifact read` | `run_status` `run_report` `run_cancel` `artifact_read` | 主机 | [使用指南](07-usage.md) |
| 严格复验 | 按原失败条件确认回归已消除 | `scenario run --fresh --parent-run --require-fix` | `scenario_run` | 模 | [交接规则](agent-handoff.md) |
| 跨工作树交接 | 导出、核对历史故障信息 | `project handoff export\|inspect` | — | 主机 | [交接规则](agent-handoff.md) |
| 跨端场景 | 同一组业务步骤和断言跑两端 | `journey list\|run` | `journey_list` `journey_run` | 模 安 | [跨端场景](journey.md) |
| 本地 CI | 脚本化跑场景和双端验收 | `ci/*.sh` | — | 模 安 | [双端 CI](mobile-ci.md) |

## 模拟器会话与输入

| 能力 | 做什么 | CLI | MCP | 平台 | 文档 |
| --- | --- | --- | --- | --- | --- |
| 会话管理 | 在专用模拟器上启动 App，查状态、停止 | `session start\|list\|status\|events\|stop` | `session_*` 同名 | 模 | [会话](09-p2.md) |
| 关闭提醒 | 消除异常会话的待办，不代表已修复 | `session acknowledge` | `session_acknowledge` | 模 | [Skill](../skills/apploop/SKILL.md) |
| 点按与控件 | 按无障碍标识点按、列控件 | `session tap\|snapshot` | `session_tap` `session_snapshot` | 模 | [会话参考](../skills/apploop/references/studio.md) |
| UI 检查 | 查控件能否点中、单行文字是否截断 | `session snapshot --check` | `session_snapshot` | 模 | [会话参考](../skills/apploop/references/studio.md) |
| 画面预览 | 读一帧 App 画面 | `session preview --allow-preview` | `session_preview` | 模 | [会话](09-p2.md) |
| 相机与麦克风 | 把合成源或 Mac 设备送进 App | `session devices\|source`、`session authorize` | `session_devices` `session_source`（授权只有 CLI） | 模 | [输入](09-p2.md) |
| Pencil 笔迹 | 向 PencilKit 文档写入、撤销、清除 | `session pencil` | `session_pencil` | 模 | [虚拟 Pencil](09-p2.md) |
| iPad 手写 | 实体 iPad 的笔迹送到模拟器 | `pad` | — | 模 | [原生伴侣](native-pencil.md) |
| 相册导入 | 导入样例或项目内图片、视频 | `session gallery` | `session_gallery` | 模 | [Gallery](../providers/gallery/README.md) |
| 虚拟蓝牙 | 应用内 GATT 外设，不走蓝牙射频 | `session gatt` | `session_gatt` | 模 | [GATT](../providers/gatt/README.md) |

## 运行状态与 Mock

需要应用接入 RuntimeKit（只进 Debug）。`session inspect` 和 `android inspect` 直接读取应用状态；其余只能看到和操作应用主动注册的内容。

| 能力 | 做什么 | CLI | MCP | 平台 | 文档 |
| --- | --- | --- | --- | --- | --- |
| 应用状态读取（3.5.0 之后新增） | 读内存、CPU、页面、存储、数据库、网络、推送状态，自动脱敏 | `session inspect`、`android inspect` | `session_inspect` `android_inspect` | 模 安 | [状态读取](inspect.md) |
| 发送推送（3.5.0 之后新增） | 向模拟器中的 App 发送测试推送 | `session push` | `session_push` | 模 | [状态读取](inspect.md) |
| 状态查询与操作 | 读登录、路由、存储、日志；执行测试动作、设网络 Mock、重置 | `session runtime`、`android runtime` | `session_runtime` `android_runtime` | 模 安 | [Swift](../providers/runtime-kit/README.md) · [Kotlin](../providers/android-runtime/README.md) |
| 实时状态 | 快照、变化、等待某个业务条件 | `session stream`、`android stream` | `session_stream` `android_stream` | 模 安 | [实时状态](runtime-stream.md) |

## 调试与诊断

| 能力 | 做什么 | CLI | MCP | 平台 | 文档 |
| --- | --- | --- | --- | --- | --- |
| 动画观测（3.5.0 之后新增） | 逐帧记录图层的目标值和当前值，查回弹、跳变和两视图是否对齐 | `session watch` | `session_watch` | 模 | [动画观测](animation-watch.md) |
| 动画检查（3.5.0 之后新增） | 按写好的预期触发、录制并判定动画，可进 CI | `motion list\|run\|check` | `motion_*` 同名 | 模 | [动画检查](motion-checks.md) |
| 时间线 | 动作、状态变化、故障前现场 | `session timeline`、`android timeline` | `session_timeline` `android_timeline` | 模 安 | [时间线](timeline.md) |
| LLDB 调试 | 断点、暂停、单步、栈和局部变量 | `session debug` | `session_debug` | 模 | [调试器](debugger.md) |
| 原生 LLDB 命令 | 本机终端里一次性查看已暂停进程 | `session lldb` | — | 模 | [调试器](debugger.md) |
| 崩溃与 ANR | 从 logcat 读限定范围的证据 | `android diagnostics` | `android_diagnostics` | 安 | [Android 诊断](android-diagnostics.md) |
| 故障收集 | 收 DiagKit 报告，合并、认领、标记解决 | `fault collect\|list\|show\|claim\|resolve` | `fault_*` 同名 | 模 安 | [DiagKit](diagnostics-kit.md) |
| 条件编译扫描 | 找出模拟器下被裁掉的代码 | `conditions scan` | `conditions_scan` | 主机 | [条件编译](conditions.md) |

模拟器会话里的崩溃会自动进入 `project state` 的 `open`。

## 评论与 Studio

| 能力 | 做什么 | CLI | MCP | 平台 | 文档 |
| --- | --- | --- | --- | --- | --- |
| 无限画布 | 本机网页里摆设备、看画面、操作 | `canvas` | — | 模 安 | [Studio](09-p2.md) |
| 虚拟 Pencil 面板 | 用鼠标书写到 iPad 模拟器 | `canvas --pencil` | — | 模 | [虚拟 Pencil](09-p2.md) |
| 双端演示 | 内置两个示例并跑回归 | `canvas --mobile-demo AVD` | — | 模 安 | [演示脚本](../integration/studio/mobile.md) |
| 定格与手势 | 冻结画面；在画面上点按、滑动 | `review freeze\|gesture\|release` | `review_*` 同名 | 模 安（限项目模拟器） | [走查](walkthrough.md) |
| 圈选评论 | 圈一处写一句话，进本机 Agent 队列 | `review create\|list\|show\|wait` | `review_*` 同名 | 模 安（限项目模拟器） | [走查](walkthrough.md) |
| 整页层级 | 查圈中的控件和祖先链 | `review hierarchy` | `review_hierarchy` | 模 安 | [走查](walkthrough.md) |
| 留存图 | 读原图或标记图 | `review image` | `review_image` | 模 安 | [走查卡](../skills/apploop/references/reviews.md) |
| 处理与复验 | 认领、绑定基线、回填证据、标记处理 | `review claim\|baseline\|verify\|resolve` | `review_*` 同名 | 模 安 | [走查卡](../skills/apploop/references/reviews.md) |
| Studio 内 Agent | 画布里直接对话 Claude Code 或 Codex | Studio 界面 | — | 主机 | [Studio Agent](studio-agent.md) |

## Android

通用能力（状态、时间线、诊断、评论）见上表。

| 能力 | 做什么 | CLI | MCP | 文档 |
| --- | --- | --- | --- | --- |
| 环境与构建 | 查依赖、用 Gradle 构建 Debug APK | `android doctor\|build` | `android_doctor` `android_build` | [Gradle](gradle.md) |
| 设备与模拟器 | 列设备和 AVD，租用一次性模拟器 | `android devices\|avds\|emulator-start\|emulator-stop` | `android_*`（`-` 换 `_`） | [Android](android.md) |
| 应用控制 | 安装、启动、停止 | `android install\|start\|stop` | `android_*` 同名 | [Android](android.md) |
| UI 操作 | 读层级（去掉文字）、按资源 ID 点按、等待、断言、截图 | `android snapshot\|tap\|wait\|assert\|preview` | `android_*` 同名 | [Android](android.md) |

## iOS 真机

| 能力 | 做什么 | CLI | MCP | 文档 |
| --- | --- | --- | --- | --- |
| 发现 | 列出已知真机，隐去序列号和名称 | `physical devices` | `physical_devices` | [真机](physical.md) |
| 应用控制 | 安装已签名包、启动、停止、查状态 | `physical install\|start\|stop\|status` | `physical_*` 同名 | [真机](physical.md) |
| 测试计划 | 跑预先配置的 Xcode Test Plan | `physical test` | `physical_test` | [真机测试](physical-tests.md) |

## 设备总览、团队与 Runner

| 能力 | 做什么 | CLI | MCP | 平台 | 文档 |
| --- | --- | --- | --- | --- | --- |
| 设备总览 | 一次列出各类本机目标 | `devices list` | `devices_list` | 模 真 安 | [Studio](09-p2.md) |
| 读模拟器屏幕 | 已启动模拟器单次读屏 | `devices preview` | `devices_preview` | 模 | [Studio](09-p2.md) |
| 资源租约 | 设备独占、续租、释放 | `pool list\|acquire\|heartbeat\|release` | `pool_*` 同名 | 主机 | [资源池](pool.md) |
| Mac Runner | 向受管 Mac 提交已评审提交上的场景 | `runner submit\|status\|report\|cancel` | `runner_*` 同名 | 模 | [Mac Runner](mac-runner.md) |
| Runner 接收端 | 在受管 Mac 上经 stdio 接单 | `runner-receive` | — | 主机 | [Mac Runner](mac-runner.md) |

## 安装与接入

| 能力 | 做什么 | CLI | MCP | 平台 | 文档 |
| --- | --- | --- | --- | --- | --- |
| 新建工程 | SwiftUI 或 Kotlin 起步工程 | `new` | — | iOS 安 | [README](../README.md) |
| 接入已有 App | 先预览 diff 再写入，可还原移除 | `integrate plan\|apply\|status\|remove` | `integrate_*` 同名 | iOS 安 | [接入](integrate.md) |
| 崩溃与日志 SDK | 应用内记录，不联网，Release 可用 | 随 `integrate` | — | 模 真 安 | [DiagKit](diagnostics-kit.md) |
| 安装 Skill | 装、升级、卸载，默认只预览 | `setup` | — | 主机 | [安装](setup.md) |
| Claude Code 插件 | Skill、MCP、评论提醒一次装好 | `/plugin install` | — | 主机 | [插件](plugin.md) |

## Agent 接口

| 能力 | 做什么 | CLI | MCP | 文档 |
| --- | --- | --- | --- | --- |
| 工具目录 | 协议版本、项目与引擎 ID、参数 | `describe` | `describe` | [分组](mcp-profiles.md) |
| MCP 服务 | stdio 服务，按任务分组减少工具数 | `mcp serve --profile` | 全部 | [分组](mcp-profiles.md) |
| 生成配置 | 只打印宿主用的 MCP 配置 | `setup --target mcp` | — | [安装](setup.md) |
| Skill | 规定复现、复验和收评论的流程 | — | — | [SKILL.md](../skills/apploop/SKILL.md) |

分组为 `core`、`ios`、`android`、`runner`、`all`（默认）。`review_*` 和 `fault_*` 在 `ios`、`android` 中可用，`core` 只给其中的读取类；`integrate_*` 在 `ios`、`android` 中可用。

## 平台矩阵

✓ 支持，△ 部分支持，— 不支持。

| 能力 | iOS 模拟器 | iOS 真机 | Android |
| --- | --- | --- | --- |
| 构建 | ✓ | △ 只在跑测试计划时 | ✓ |
| 启动与停止 App | ✓ | ✓ | ✓ |
| UI 点按与控件读取 | ✓ | △ 只靠测试计划 | ✓ |
| 场景 / 跨端场景 | ✓ / ✓ | — | — / ✓ |
| RuntimeKit 状态与 Mock | ✓ | — | ✓ |
| 时间线 | ✓ | — | ✓ |
| 断点调试 | ✓ | — | — |
| 崩溃证据 | ✓ | — | ✓ |
| DiagKit 收集 | ✓ | — | ✓ debuggable 包 |
| 圈选评论 | ✓ | — | △ 仅项目租用的模拟器 |
| 相机、麦克风、Pencil、相册、GATT 模拟 | ✓ | — | — |
| 应用状态读取 | ✓ | — | ✓ |
| 发送推送 | ✓ | — | — |
| 动画观测与检查 | ✓ | — | — |

## 限制与缺口

| 限制 | 依据 |
| --- | --- |
| 只在 macOS 上运行，iOS 能力需要 Apple Silicon 和完整 Xcode | [README](../README.md) |
| iOS 真机只有安装、启停、状态和测试计划；没有 RuntimeKit 通道、调试器和故障收集（`fault collect` 在 iOS 只接受会话 ID） | [实时状态](runtime-stream.md)、`apploop/diag.py` |
| 会话命令只有点按，没有文字输入和滑动。滑动用 `review gesture`，文字输入写在 XCUITest 场景里 | `apploop/session_commands.py`、[冒烟检查](ios-smoke.md) |
| 同一 `APPLOOP_HOME` 最多两台专用模拟器，会话默认 20 分钟、最长 2 小时 | [Studio](09-p2.md) |
| 媒体只覆盖部分 AVFoundation 路径，不含 `AVAudioEngine`、`AVAudioRecorder`、原生拍照录像 | [输入](09-p2.md) |
| Pencil 写的是 PencilKit 文档（`nativePencil: false`），不是系统触摸事件；实体 iPad 与 Apple Pencil 尚未实测 | [虚拟 Pencil](09-p2.md) |
| 虚拟蓝牙不使用 CoreBluetooth，应用需接入专用 SDK | [GATT](../providers/gatt/README.md) |
| 视图层级里 SwiftUI、Compose 只能看到平台视图层暴露的内容 | [实时状态](runtime-stream.md) |
| Android 没有断点调试；`android snapshot` 不返回文字；`android tap` 只按资源 ID | [Android](android.md) |
| 动画观测只看图层几何和透明度，见其限制一节 | [动画观测](animation-watch.md) |
| `review resolve`、`fault resolve` 是声明，不是已修复的证明 | [DiagKit](diagnostics-kit.md) |
| Codex 的评论提醒钩子尚未实测 | [插件](plugin.md) |
