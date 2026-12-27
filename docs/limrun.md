# 从 Limrun 到 SimHarbor

研究依据为 Limrun 的[公开文档索引](https://docs.limrun.com/llms.txt)、[公开 CLI 与 TypeScript SDK](https://github.com/limrun-inc/typescript-sdk)和[官方 skills 源码](https://github.com/limrun-inc/skills/tree/be2efc435fc4a735202de05ef23ccf9e0b1b1ace)。本文按 2026-12-26 查阅到的公开行为分析。未访问 Limrun 的私有代码、内部调度器、提示词服务或训练数据。SimHarbor 自行实现本地工作流，不依赖 Limrun 账号，也没有承诺兼容它的命令行参数或 API。

## 结论

本分支已经把[工作区、检查队列和原生 Worker](cloud.md)接到[独立入口](standalone.md)。在本机 Docker 配合可信 Mac 的环境里，实际运行了[同一个剪辑应用的三端验收](mobile-workers.md)。下面的对照表保留最初版本的范围。

最值得复用的是三个接口。工程决定怎么构建，设备决定当前能观察和操作什么，验收结果决定一次修改是否有效。这让不同模型能接手同一任务，手机端开发者也能在同一处重现问题。第一个版本把这些接口做成 [JSON 契约](../contracts/)、[MCP 工具](../simharbor/mcp.py)和[本地调试台](../simharbor/web/)。云端调度、账号和分发留在边界之外。

> 下表记录 v0.1 设计时的对照。v0.2 增加了[本地 Android 执行器](android.md)、双端控制台、可选 Astra CLI 和[视频剪辑案例](cutleaf.md)。下表关于单平台的描述仅适用于 v0.1。

| 流程 | Limrun 已公开的能力 | SimHarbor v0.1 的实现与边界 |
| --- | --- | --- |
| 工程与编译 | [Xcode 构建](https://docs.limrun.com/ios/build-with-xcode)将源码同步到远端 Mac，复用环境，回传构建日志。能选择[Xcode 工具链](https://docs.limrun.com/ios/xcode-and-tools) | 本地 Xcode 工程或 workspace、显式 scheme、可选配置和 flags。每实例独立 DerivedData。保留每次日志、最后成功的产物和可用符号。依赖以本机环境为准 |
| Bazel | [独立构建服务](https://docs.limrun.com/bazel/build-on-limrun)支持跨机器缓存和远程执行。旧版还有[绑定 Xcode 实例的路径](https://docs.limrun.com/ios/build-with-bazel) | 每个实例独立 output base，共享本机磁盘缓存。读取构建事件文件统计命中。没有远程执行集群 |
| 获取设备 | [iOS 模拟器](https://docs.limrun.com/ios/run-simulator)按标签创建、复用，关联编译实例，成功后安装、启动 | 以名称复用固定机型、系统、构建配置。每个沙盒分配独立 UDID，按实例 ID 校验。`run` 负责构建、安装和冷启动。`build` 仅产生可安装产物 |
| 并行与复用 | [构建磁盘快照](https://docs.limrun.com/ios/snapshots)复用工作区状态 | `fork` 复制关机设备的数据和当前代码副本，独立注册应用。`matrix` 按机型复制同一份源码快照，分配临时设备，可独立运行编程驱动，保留证据与补丁并释放资源。未实现远端磁盘快照服务 |
| 设备操控 | [可访问性树与触控](https://docs.limrun.com/ios/automate-apps)支持元素匹配、滚动查找、坐标和输入 | 由 XCTest 获取屏内元素、按 ID 或标签唯一匹配，支持等待、长按、输入、查找、旋转、手势、前后台切换。覆盖目标 App，不提供通用系统级自动化 |
| 运行检查 | [启动、日志、屏幕和录像](https://docs.limrun.com/ios/run-simulator)便于在开发和远程评审中提供上下文 | 支持启动参数、环境、深链、模拟通知、定位、权限、外观、固定状态栏、进程状态、崩溃归因、PNG、MP4。浏览器展示连续采样的 JPEG，未做公网直播或相机注入 |
| 调试 | [原生 LLDB](https://docs.limrun.com/reference/cli/ios/lldb)和 [iOS 实例说明](https://docs.limrun.com/ios/run-simulator) | 受信任终端使用原生 LLDB。Web、CLI 与 MCP 通过独立的 LLDB DAP 会话设置断点、单步、检查栈和局部变量。详见下文 |
| 测试 | [XCTest](https://docs.limrun.com/testing/xctest)、[Maestro](https://docs.limrun.com/testing/maestro)、[Appium](https://docs.limrun.com/testing/appium)、[Detox](https://docs.limrun.com/testing/detox) | Xcode test、xcresult 摘要、项目声明的 Bazel tests、宿主冻结的 JSON 场景。未打包后三类第三方测试框架 |
| 业务状态 | 可连接[本地服务](https://docs.limrun.com/ios/local-services)、测试 [StoreKit](https://docs.limrun.com/ios/in-app-purchases) | 在本机网络运行，TouchRig 为注册端点注入 HTTP 500、超时等结果，能读取应用声明的路由、存储、登录别名和虚拟 BLE 事件。无全局流量代理、云隧道或 StoreKit 服务器 |
| 交付 | [签名与分发](https://docs.limrun.com/ios/sign-and-distribute)以及云端预览 | 本地标注、验收截图、补丁导出。不会自动签名、上架、推送到 GitHub 或创建公开链接 |
| 平台 | [官方目录](https://docs.limrun.com/)覆盖 iOS、Android 等多种执行环境 | 当前 worker 只实现 iOS Simulator。可运行已为模拟器编译好的应用，未承诺 React Native、Expo、Flutter 工具链或 Android 原生适配 |

## 编程 Agent 实际在做什么

### 先确定调用权限和成本

[Agent 初始化指南](https://docs.limrun.com/agents/setup)把流程教给已有编码工具。它通过环境中的 CLI 和可选指引执行真实操作。[Claude Code Web 的接入](https://docs.limrun.com/agents/claude-code-web)展示了在没有 Xcode 的 Linux 会话里完成开发的方式。编译和模拟器在另外的 Mac 执行。公开资料不足以判断其内部是否使用专门训练的模型。

| 模式 | 公开机制 | 本地设计 |
| --- | --- | --- |
| 资源管理 | [远程 MCP](https://docs.limrun.com/agents/remote-mcp)使用 OAuth 或 API key，工具显式接收 instanceId，可创建和删除实例。文件上传和构建仍交给 CLI | 资源分配、删除、换任务、导出补丁单独留给本机操作者。Agent 没有任意选取设备的参数 |
| 用一台设备 | [单实例 MCP](https://docs.limrun.com/agents/mcp)和[沙盒内 Agent](https://docs.limrun.com/agents/sandboxed-agents)只获取实例级地址与凭证 | `connect` 生成绑定实例和任务的 stdio 配置。HTTP 每次运行生成独立凭证。`--device-only` 适合执行步骤的测试端 |
| 自建 Agent | [Vercel AI SDK 接入](https://docs.limrun.com/agents/ai-sdk)可绑定设备工具和限制调用步数，[Argent 接入](https://docs.limrun.com/agents/argent)为特定 Agent 适配其本地工具预期 | 优先维护同一套有类型的操作。提供 MCP、Python、TypeScript、HTTP、JSONL。模型每次只选一步，超时、预算、输入权限和通过标准由宿主控制 |

### 把编译、操作、检查和反馈连起来

1. **识别工程**。从实际工程文件选择 Xcode 或 Bazel。Limrun 的 [Xcode 指引](https://github.com/limrun-inc/skills/blob/be2efc435fc4a735202de05ef23ccf9e0b1b1ace/skills/limrun-xcode/SKILL.md)包含构建和排错流程。这里用 `simharbor.json` 对应到指定工程、scheme、target 与可选插件。Agent 无须猜测可用的构建命令。
2. **复用设备**。Limrun 按 issue 等标签关联编译环境与设备。一个问题分配一份工作区，重复操作保持应用数据。SimHarbor 对同名实例校验原配置和所有权，冲突会返回错误。需要隔离分支时关机再复制。
3. **优先读语义**。官方 [iOS 交互指引](https://github.com/limrun-inc/skills/blob/be2efc435fc4a735202de05ef23ccf9e0b1b1ace/skills/limrun-ios-simulator/SKILL.md)强调稳定 ID、标签、坐标的选择顺序。列表有懒加载，点击后需要重新观察。这里用 `ui.tree`、`ui.scrollTo`、`ui.wait` 和 `runtime.wait`。当输入回执不明时先查看现状，不能盲重试。
4. **让测试独立**。官方 [device tester](https://github.com/limrun-inc/skills/blob/be2efc435fc4a735202de05ef23ccf9e0b1b1ace/agents/limrun-device-tester.md)接收平台、应用、步骤、预期，独立执行并回传精简结果，清理临时设备。它的职责不含修代码。我们的 tester 是固定场景执行器。只有宿主能改测试和授权文件。测试端报告区分失败和阻塞，截图、日志分开保留。
5. **让人复核**。Limrun 可以给人可交互的共享设备。这里提供本机网页截图标注，锁定 build、控件 ID 和运行状态。链接含私有令牌，禁止当作公共预览发给他人。任务引用标注后，模型可以按需看原图。
6. **迭代工具**。公开[目录和版本机制](https://github.com/limrun-inc/skills/tree/be2efc435fc4a735202de05ef23ccf9e0b1b1ace)及问题反馈可以帮助改进接入方法。无法据此推断私有模型训练策略。SimHarbor 自行增加了经两轮实测验证的文件提示、同任务对照、失败指纹和重复错误检测，默认只记在本地。详见 [Agent 设计与实测](agent.md)。

## LLDB 能力核对

Limrun 的[模拟器调试说明](https://docs.limrun.com/ios/run-simulator)写明，LLDB 在目标环境执行，可从其他系统通过 CLI 或 SDK 操作，按 PID 或 bundle ID 附加。支持交互、脚本、批处理、回溯、断点、单步、局部变量、Objective-C 表达式和 Python。一个模拟器同时运行一个会话。其文档明确指出 Swift 表达式及 Swift 值的 `po` 仍有限制。自动加载符号覆盖已有 Xcode 构建的特定路径，其他产物可指定 dSYM。

SimHarbor 把这部分拆成两种权限。代码见 [Mac 上的目标校验和原生入口](../simharbor/runtime.py)、[LLDB DAP](../simharbor/touchrig/debugger.py)及[调试面板](../simharbor/web/debug.js)。

- **给本机开发者**。`harbor lldb BOX -- …` 透传当前 Xcode 的 LLDB，支持交互、stdin、`--batch -o`、断点、watchpoint、寄存器、反汇编、Python 和表达式。会尝试附加已记录的进程并加载归档 dSYM，可显式传入 `--dsym`。实际表达式取决于目标、编译选项和当前工具链。实测该 Mac 的 Debug 构建能计算简单 Swift 表达式。
- **给 Agent**。`debug` 只接受结构化动作。启动等待、符号与文件断点、暂停、继续、单步、进出函数、线程、栈、局部变量使用同一会话。每次停住会更新 stopId，旧索引不能跨暂停点使用。结构化视图过滤敏感内容。`harbor inspect` 允许本机在这个暂停点执行白名单原生命令或显式求值。
- **目标限制**。只连接该沙盒已记录的应用进程。使用设备、容器、可执行文件摘要和进程启动标识校验。附加后先脱离再重装或重启。禁止 MCP 任意传入系统 PID 或执行 LLDB 脚本。原生会话与 DAP 是互斥入口。Bazel 的调试信息经常使用相对源码路径。这里会请求 dSYM、匹配镜像 UUID 和架构，并把相对路径映射到当前工作区。详见[Bazel 运行记录](validation.md#检查-bazel-缓存)。

## Bazel 的取舍

[当前 Bazel 服务](https://docs.limrun.com/bazel/build-on-limrun)针对 Bazel 8+ 与相应 rule 集，能在远端执行 action，同一区域复用组织缓存。早期的[关联 Xcode 的 RBE](https://docs.limrun.com/ios/build-with-bazel)另有一套使用流程。[官方 Bazel 指引](https://github.com/limrun-inc/skills/blob/be2efc435fc4a735202de05ef23ccf9e0b1b1ace/skills/limrun-bazel/SKILL.md)还要求把生成的模拟器产物同步到设备。

当前没有服务器，采用 [Bazel disk cache](https://bazel.build/remote/caching)。每个沙盒独立构建进程和 output base，缓存目录在同一用户的 SimHarbor 数据根下。一次性构建输出基目录能排除同一目录增量编译造成的误判。共享缓存和 [remote execution](https://bazel.build/remote/rbe) 可以分开上线。首版直接用本地安装路径，不引入额外上传步骤。

## TouchRig 的取舍

本项目使用的是公开 [TouchRig 3.3.4](https://github.com/dyrouszhluo/TouchRig/tree/0370ab0f626336cd7aa410e8bef16111a7765b3f)，其工具名称仍可见 `apploop`。保留了 [MIT 归属和变更说明](../THIRD_PARTY.md)。

| 场景 | 选择与原因 |
| --- | --- |
| 构建、设备、任务、补丁、验收 | 统一由 SimHarbor 管理，避免两套进程各自认为它拥有同一模拟器 |
| 不可改源码的现有应用 | 用 TouchRig 的独立 XCTest 通道做黑盒操作，直接连接原生 CoreSimulator。无需业务 SDK |
| 定位崩溃和断点 | 复用 TouchRig 进程检查、退出诊断、LLDB DAP 和变量脱敏，补充本机完整终端入口及符号处理 |
| 登录、存储、网络与业务动作 | 选择 TouchRig RuntimeKit 供应用主动声明。加入动作参数枚举，模型可发现合法值，无需上传完整业务数据 |
| 蓝牙边缘条件 | 选择 TouchRig GATT 在 App 内模拟外设，不需要真实硬件。无法据此判断真机无线链路质量 |
| 其他 Skill | 不作为执行依赖。优先保证操作契约、证据和错误能跨客户端复用 |

下一阶段的云化边界见[架构文档](architecture.md)。控制端可使用容器，运行完整 iOS 工具链的 worker 仍需可用的 macOS 与 [Xcode](https://developer.apple.com/support/xcode/)。
