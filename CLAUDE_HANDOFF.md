# SimHarbor 交接给 Claude Code

目标是让任何 Coding Agent 在一台 Mac 上完成移动应用的创建或导入、编译、运行、调试、修复和验收，覆盖 iOS、Android、HarmonyOS NEXT。本文记录 2026-12-26 UTC 暂停开发时的进度。整理和推送交接分支期间未继续开发或重跑应用测试。

## 从这里接手

| 项目 | 记录 |
| --- | --- |
| 仓库与分支 | [dyrouszhluo/SimHarbor](https://github.com/dyrouszhluo/SimHarbor)，MIT，`handoff/claude-mobile-sandbox` |
| 停工时主线 | [`0a3948d` · v0.2.1](https://github.com/dyrouszhluo/SimHarbor/commit/0a3948d63dc7e191ac087b559f0d77be96135346) |
| 代码快照 | [`56e12de`](https://github.com/dyrouszhluo/SimHarbor/commit/56e12de0d5a19502480f8ab402cdaa41342b0a7b) 收录全部 23 个修改文件和 100 个新增文件。后一个提交仅添加交接资料。`0.3.0` 仍是候选版本。 |
| 查阅顺序 | [设备实测结果与截图](docs/handoff/EVIDENCE.md) · [复现环境与中断位置](docs/handoff/LOCAL_STATE.md) · [原变更清单](docs/handoff/changed-files.txt) · 本文第 5 节待办及第 6 节复现步骤 |

新机器可以在空目录的上一级运行以下命令。已有该分支的工作区可直接从 `git status` 开始。保留本地改动，不要再叠加旧交接压缩包或补丁。

```sh
git clone --single-branch --branch handoff/claude-mobile-sandbox https://github.com/dyrouszhluo/SimHarbor.git SimHarbor
cd SimHarbor
git status --short --branch
git log -2 --oneline
git diff --stat 0a3948d 56e12de
```

**最优先的验收缺口**　Daybook 在 iOS 和 Android 模拟器上各通过了 24 项界面断言。五处画面均达标的那次比较用了不同版本的共享页面。恢复开发后应从当前模板新建工程，补跑一次同源码的双端 `trio verify`。鸿蒙有工程、驱动及离线测试，尚缺真实 Hvigor 构建、HAP 安装和模拟器验收。iOS 应用管理有未完成的命令，完整回归也待补。三端等效和 Limrun 全量覆盖仍是目标。

**可直接交给 Claude 的第一步**

> 请阅读 CLAUDE_HANDOFF.md、AGENTS.md 和 docs/handoff/ 下的环境及实测记录。先核对当前分支与代码快照，说明哪些能力已在设备上验证、哪些只做了离线测试、哪些仍受阻。等我指定开发范围后再按第 5 节推进。保留原有修改，使用独立的测试设备，不打开 Codex GUI。

## 1. 项目目标与取舍

产品定位为 **Mobile Agent Sandbox Harness**。把移动开发的常规步骤做成开发者与任何模型都能调用、能重放、能验证结果的开源工具。移动端公开能力参考 [Limrun](https://limrun.com/)，已有设备交互能力来自 [TouchRig](https://github.com/dyrouszhluo/TouchRig)。

- **范围只留移动端。** iOS、Android、HarmonyOS NEXT。目标尽量覆盖 Limrun 公开移动端功能和使用体验。以公开文档、公开 SDK/CLI 和可观察行为为依据，自主实现。既没有闭源实现、内部系统提示词或训练数据，也没有 Limrun 云端账号依赖。
- **从零与存量都要好用。** 从一个需求或空项目出发，创建工程、编写代码、编译、安装、操作、调试、复现失败、修复、重新验收、导出结果。已有应用尽量先无侵入接入，可选业务桥。根 README 应写完整示例和读者能看懂的成功标准。
- **Agent 是核心。** 模型应能自主发现真实可用动作、输入格式、权限、工程类型、失败原因和剩余尝试次数。宿主固定验收，失败保留证据，改动能追踪，最终按实际运行结果判定。可比较不同 Agent 和策略的成本、成功率、错因复发情况。其它 Skills 优先级低。
- **不绑特定 AI 产品。** 用户不希望打开 Codex GUI，也不希望引入沉重的 Codex SDK。可选非交互命令行工具。现有 Astra CLI 仅做有限指令翻译，默认关闭。编译交给 Xcode/Bazel、Gradle、Hvigor。网页尽量完成操作，程序接口以 CLI、JSON、MCP 为主。保留 Astra 与 Claude Code 等多 Agent 协作的入口。
- **本地优先。** 当前没有服务器，先让一台 Mac 能跑通，按工程和实例隔离。后续可部署 Docker 控制面和远端 Worker，保留设备池和扩容边界。完整 iOS 工具链仍依赖 macOS 和 Xcode。Bazel 主要为缓存提速。先保留单机可用性，不强制云账号。
- **三端视觉与业务一致。** 用户希望一份需求快速做出三端相同体验。已选择共享离线页面和三个原生外壳作为新增的轻量路线。业务状态、实际包内资源、真实截图分别核验。平台文字栅格化、状态栏、原生控件差异需要报告。用户没有指定必须使用 WebView，此方案是本轮的工程选择。不能把相同 HTML、相同业务结果、像素完全相同混为一谈。
- **两个示例的角色。** 用户点名的视频剪辑 App 是 Cutleaf，保持为有真实媒体处理和原生调试的主案例，已完成 iOS 与 Android。Daybook 是后加的三端最小闭环，用于验证项目生成和一致性。它不取代 Cutleaf。鸿蒙版原生剪辑器尚未写。
- **开源交付。** 独立仓库已建立，停工快照单独交接，主线和版本标签保持不变。

## 2. v0.2.1 基线已经能做什么

先读仓库的 `AGENTS.md`、`CONTRIBUTING.md`、`SECURITY.md`、`README.md`、`README.en.md`。根 README 目前着重 v0.2 双端能力，无法反映本分支的全部新增功能。

| 模块 | 已有能力与代码位置 |
| --- | --- |
| iOS 沙盒 | `simharbor/devices.py`、`session.py`、`workspace.py`、`build.py`。按命名实例固定设备、配置和包。支持 Xcode 工程、工作区、Bazel、预编译模拟器包。`mirror` 构建前同步，`copy` 独立可写副本，`live` 在原工程运行。独立 DerivedData、缓存、dSYM、构建收据和 xcresult。 |
| 交互与调试 | XCTest 可访问性树、等待、输入、手势、截屏录像、日志、启动参数、深链、权限和模拟环境。原生 `harbor lldb` 及受限 DAP 调试，支持断点、单步、线程、调用栈、变量和符号。TouchRig 3.3.4 的 MIT 归属在 `THIRD_PARTY.md`。RuntimeKit 可选接入业务路由、存储、HTTP 故障和虚拟蓝牙。 |
| Agent 工作流 | `agent.py`、`assignment.py`、`driver.py`、`learning.py`、`matrix.py`、`history.py`。冻结任务、白名单文件、按修订修改、操作回执、失败指纹、历史提示、宿主验收、补丁导出、对照评测和多设备矩阵。原有 iOS 编码任务要求同一版本连续两轮通过。Trio 当前按一次指定流程验证，不自动继承这套双轮机制。 |
| 开放接口 | `contract.py`、`contracts/`、`mcp.py`、`api.py`、`clients/node/`、Python 客户端、JSONL 驱动、网页和可选 Docker 网关。iOS 主协议为 `simharbor/v1`。Android 和鸿蒙各有单独 stdio MCP，权限及覆盖面有差异。 |
| Android | 可信 Gradle 工程、独立 AVD 和私有 adb、安装运行、UI Automator、调试和日志。Java 断点用本地 JDI。不能宣称 Android 或鸿蒙完整实现了 iOS 的 LLDB、冻结编辑或矩阵能力。 |
| Cutleaf | `examples/Cutleaf/`、`scripts/cutleaf`、`docs/cutleaf.md`。SwiftUI + AVFoundation 和 AndroidX Media3 双端视频编辑。内置 8 秒原创素材，支持分割、修剪、画幅、调色、滤镜、变速、导出、跨端传片和继续剪辑。FFmpeg/ffprobe 用于宿主媒体检查。实测双向复剪、相册回读、断点及真实 MP4。 |
| 基线证据 | `docs/validation.md`、`docs/measurements/`、`docs/images/`、`docs/protocol.md`、`docs/agent.md`、`docs/architecture.md`。曾验证 iOS/Android 双端控制台、LLDB、JDI、Bazel 本机缓存、矩阵、Docker 和可选 CLI。旧版数据仅代表旧版。 |

## 3. 交接分支新增内容与验证程度

### 新建和接入

- `./harbor scan DIRECTORY` 静态扫描 Xcode、工作区、Bazel、SimHarbor 清单、Gradle 子模块和包名、Stage 工程及 Trio 标记。发现 Flutter、Expo、React Native 线索时提供原生入口或提示缺项。返回依据、歧义、缺项、`commands[].argv` 和 shell 示例。不会主动执行被扫工程。`simharbor/scan.py`、`docs/onboarding.md`。13 个测试通过，实扫 examples 得到 6 个构建候选、12 条命令。动态配置仍需确认。
- `./harbor trio new DIRECTORY` 提供 `ledger` 和 `blank` 模板。`shared/` 为单一页面、样式、JS 和 Manrope 字体。SwiftUI + WKWebView、Java WebView、ArkTS Stage + ArkWeb 各自打包，不依赖网页服务器。`trio.json` 记录身份，`trio.lock.json` 记录共享内容摘要，`acceptance.json` 定义验收。三端本地数据各自独立。
- `trio sync` 将共享资源内联到三个目标，检查手工编辑冲突和符号链接。`trio check` 只检查内容是否一致。`trio build` 构建后读取实际 .app、.apk、.hap 内的共享页，`trio run` 使用项目专属可复用设备，`trio stop` 关机并保留数据。`trio verify` 在新建的 iOS/Android 临时设备上跑语义步骤，回收本轮设备。鸿蒙仅对用户明确指定的测试目标操作，验证后停止应用，未承诺自动卸载或清数据。
- `trio compare` 可离线比对两张或三张已有 PNG，输出热图、JSON、离线 HTML。`--strict` 要求相同尺寸及解码 RGB 完全相同。默认按逻辑视口做面积采样，每个通道容差 20，变化像素比例上限 4%，平均绝对通道误差上限 5，两项都达标才算通过。Trio 截图依据系统报告的 WebView 位置和声明视口裁切，保留原图。输入已有截图时调用方要自行选择可比区域。
- 代码按 `simharbor/trio.py`、`trio_project.py`、`trio_runner.py`、`trio_journey.py`、`trio_report.py` 与 `trio_report.css` 分层，模板在 `templates/Trio`、`templates/Harmony`。Claude Code 在独立工作区开发标准库 PNG 编解码和像素比对。核心实现与测试已并入 `simharbor/pngcodec.py`、`pixelcheck.py`、`tests/test_pngcodec.py`、`tests/test_pixelcheck.py`，调整包导入和格式。早期版 65 项测试通过，后补了类型签名和统计优化。以本分支代码为准。

### iOS

- `./harbor push BOX --file FILE` 支持载荷文件、stdin、JSON、标题与正文，网页亦可触发。用 `simctl push` 向模拟器上已安装的指定应用注入 APNs 格式载荷。`ui.notificationPermission` 与 `ui.openNotification` 支持授权和按精确标题打开通知。`examples/Relay`、`scripts/smoke-notifications`、`docs/ios-notifications.md`。新建 iPhone 18 Pro / iOS 27.3 实测 9 条断言和 4 张截图，先前台收取并点击到 B7，再后台推送并点击到 C2。无 Apple 服务端投递、密钥、VoIP 测试。Darwin `notify` 是另一条本地进程通知路径，已实测。
- `./scripts/storekit-test` 使用独立 `examples/Storefront`、StoreKitTest、SKTestSession 和 StoreKit 2。商品目录、购买恢复、失败、退款、Ask to Buy 同意及拒绝共 6 项 XCTest 通过。可预检用户自有 .storekit 文件。范围是本地非消耗品示例，无真实交易、服务端通知或订阅验证。见 `docs/ios-storekit.md`。
- `route` 多点定位及停止、`appinfo`、`defaults`、`notify`、字号、对比度、生物识别登记、CPU/RSS 有本机验证。剪贴板和真实生物识别挑战未完成端到端实测。`files` 受限操作 Documents、tmp 和 Library/Caches。实测向 Daybook 写 33 字节、列出、回读逐字节一致、核对摘要后删除，目录恢复为空。见 `docs/ios-files.md`。
- `./harbor profile BOX --seconds 5 --include all` 实测 CPU/RSS、栈、日志、vmmap、heap、lsof、leaks 七项均采集成功。`leaks` 对 Daybook 进程报告 52 处共 1,664 字节，无分配栈，根因未定。采集成功与应用无泄漏是两回事。证据见 [性能记录](docs/handoff/EVIDENCE.md) 和 `docs/ios-profiling.md`。
- **中断时的半成品** 为 `simharbor/ios_apps.py` 和 `cli.py` 中的 `list-apps`、`uninstall`、`reset-keychain`。尚未见对应新测试及文档，需优先审查流程、旧进程及安装态、归属、冻结任务和调试互斥。卸载与整台模拟器钥匙串重置有破坏性，本轮没有运行，勿用于存量设备。

### Android 与第三方测试工具

- `android up --project … --module … --package …`、`--apk`、安装、启动、终止、状态、深链、按键、等待、权限、定位、电量、深浅色、网络预设、受限文件收发、反向端口映射、录屏、性能采样、Android MCP 和网页适配。见 `simharbor/android*.py` 及 `docs/android.md`。测试用独立 AOSP 35，已实测一批应用与设备动作、227 帧录屏、531,357 字节文件往返。退出期间 ps 短暂看不到进程身份时增加了只读等待保护。
- `perf --memory`、`perf --seconds N`、`perf --since N`、`logs --save` 与 `sync --apk … --watch …` 已有实现和单测，最新一组未在设备上完整回归。`sync` 的目标是校验包名和新旧摘要，交给包管理器核签，保留安装与启动分别成功或失败的证据。
- `scripts/mobile-test`、`simharbor/mobile_test.py`、`docs/testing-tools.md`、`examples/mobile-tests/`。Appium 3.9.1、UiAutomator2 8.6.0、Node 26.14.0 在真实 AOSP 35 模拟器上通过 Cutleaf 分割测试，1 项约 33.61 秒。Daybook 的 Appium 与 Maestro 用例已写，尚未跑通。Maestro 官方包下载中止，iOS Appium 只做过适配层验证。

### HarmonyOS NEXT

- `simharbor/harmony.py`、`harmony_tools.py`、`harmony_device.py`、`harmony_emulator.py`、`harmony_mcp.py`、`templates/Harmony`、`docs/harmony.md`。实现了 Stage 模板、Hvigor/ohpm 调用、检查新鲜 HAP 与 bundle、指定 HDC 设备、安装启动停止、截图树、触控输入滑动、HiLog、固定流程、stdio MCP、模拟器镜像与生命周期管理。目标允许精确 HDC ID 或已核验的 `@managed`。
- 31 项离线测试通过，覆盖替身、CLI 子进程和 MCP。**未真实编译、签名、安装、启动、点击或对比鸿蒙应用。** 已取得部分 6.1.1 工具并核验 Emulator 组件的签名。完整 SDK、HDC 和手机镜像未就绪。当地镜像可用性、命令格式、窗口要求、签名、UITest 树内容仍需真实验证。具体断点在 [环境记录](docs/handoff/LOCAL_STATE.md)。

## 4. 实际遇到的困难及判断标准

1. Android 冷启动后第一次 UI Automator 可能没有层级，或只出现空 WebView。`trio_journey.expect` 只轮询读取，等同一屏的预期标签同时具备。未知回执的点击不能无条件重发，防止重复记账。iOS TouchRig 的业务观察值也可能晚于进程启动才出现。
2. Android 设备的分数 dp 会被 WebView 取整。初始首页约 4.48% 像素超出容差。改用 visualViewport 后保存页仍为 4.507%。最新 Android 宿主在布局变化和加载完成时把实测宽高按 density 换算，经单向 `simharbor-viewport` 事件通知共享 JS。对旧 iOS 截图，首页降至 3.184%，保存页降至 3.323%。没有调宽阈值。五个检查点和摘要见 [实测证据](docs/handoff/EVIDENCE.md)。
3. 32 GB Mac 多个模拟器冷启动、XCTest 和其他校准任务叠加时产生过非常高的负载。一次临时 iOS 试跑被中途关机，接着 XCTest 重新拉起设备，返回 `APP_NOT_FOREGROUND`。此轮失败且清理成功。改用单个项目实例顺序实测，iOS 通过。代码和测试文件可并行开发，冷启动与重型构建建议串行，不去动其他应用的模拟器。
4. CLI 通常返回 `{"ok":true,"data":…}`，`ok` 只表示拿到结构化结果。判断业务验收要看进程退出码与 `data.phase`、`data.passed`、`data.platforms`、`data.comparisons`。`built`、`running`、`captured` 和 `verified` 各有含义。`check` 的 verified 仅代表工程内共享副本同步。单平台可通过业务断言，但 `consistent` 为空。缺选中平台或缺证据不可当成三端通过。

## 5. 下一步工作与验收顺序

### P0　审查停工快照，补齐双端和三端证据

- [ ] 对照 [原变更清单](docs/handoff/changed-files.txt) 和 `git diff 0a3948d 56e12de` 检查 123 个文件。审查 `cli.py` 多人并行注册、`ios_apps.py` 半成品、`Makefile`、契约和导入。补 iOS 应用管理测试与文档，或暂缓暴露不安全的动作。检查不可用工具、权限、空报告、重复点击、目标被替换、设备关停失败等负例。
- [ ] 从当前模板在全新目录生成 Daybook，执行下面的 iOS/Android 同版流程，核实两包中 `contentSha256` 与共享源一致、两端 24 项断言、5 处截图及全部 5 组比较、设备释放。另测 `--template blank`、Bazel profile、`run/stop` 复用。保留未通过的报告，排查原因，避免为了通过降低门槛。
- [ ] 优先补全华为 CLI 工具，核验官方完整性，先真正编译 HAP，再取得授权测试镜像与 HDC 设备，验证安装、启动、UI 树、语义操作和真实截图。跑同一份 Daybook 流程。三端 5 个检查点应有 15 个两两比较。鸿蒙若受网络、许可、镜像、签名或授权限制，明确说明实际阻塞层，独立保留另两端结果。
- [ ] 追踪 Daybook 小块泄漏。比较同一环境的原生空壳、空白 WebView、Daybook 首屏和反复进入编辑后，必要时启用分配栈及 Instruments。检查 WKWebView 生命周期、KVO 和 RuntimeKit。尚无证据能把泄漏归到某个组件。
- [ ] 在隔离设备上回归新 Android 监控、日志和 APK 同步，包括错误包、签名不兼容、重复摘要与换实例。完成 Daybook Appium/Maestro 的实测。验证 APNs 最新等待逻辑和 iOS 通知页面重载，避免把模拟 HTTP 页面测试写成真实端到端。

### P1　把产品做成用户能上手的开源项目

- [ ] 更新根中文、英文 README。按“能帮你做什么 → 从零建 App → 接现有工程 → 让 Agent 接入 → 运行调试和失败复现 → 验收取证 → 回收设备”组织。保留主案例 Cutleaf，新增 Daybook、Relay、Storefront 与 scan。给出可复制命令、所需工具、预期结果、失败与清理办法。当前 `templates/Trio/README.md` 只有简短接入说明。
- [ ] 新增 Trio 使用文档和真实验收记录，说明流程 JSON 格式、共享资源限制、报告、视觉标准、平台子集、HAP 签名及目标选择。`THIRD_PARTY.md` 补 Manrope 字体的 OFL 来源，许可证已放在 `templates/Trio/shared/Manrope-LICENSE.txt`。更新旧的 `docs/limrun.md`、架构和验证文档。版本号、标签与实测口径对齐。
- [ ] 比对 Limrun 的公开移动端目录，逐条维护“已实测 / 有实现未实测 / 局部支持 / 未实现”。重点检查调试、推送、支付、代理与网络、摄像头和麦克风注入、性能记录、快照、测试工具、动态构建同步、远端会话、签名和交付。区分系统能力、应用内 Mock 与云服务。鸿蒙是自扩展。
- [ ] 收敛 Agent 入口。目前 iOS 有最完整的编辑、复现、双轮评测和学习机制。Android、Harmony 有独立控制能力。Trio 目前是 CLI、共享源码、声明式场景和离线报告。尚未实现统一 `trio connect`、`trio mcp` 或三端实时网页。可优先复用原有 session、MCP 和 web，避免重复建大框架。保持只读、操作、构建和编辑权限可分，目标固定、验收不可被模型临时改写。
- [ ] 汇总全仓回归、真实证据和已知局限，按后续安排决定合并与发布。此前一次中间态 `make test` 运行 434 项 Python 测试，跳过 1 项，另有 2 项 Node 测试及契约通过。随后还有新增改动，没有最终全量绿灯。不同分片有重叠，不可相加。

### P2　较长路线，依用户优先级决定

- [ ] 补齐更多公开本地设备动作与常用框架，扩展 Cutleaf 鸿蒙端和三端媒体结果验收。当前两套原生视频 SDK 的行为要按真实成片验证。
- [ ] Android、鸿蒙对齐 iOS 的复制工作区、冻结任务、逐轮诊断、评分和多设备扩展，明确一条任务可访问的设备、文件和凭据。
- [ ] 远端控制面、分布式 Worker、缓存共享或远程执行、快照、网络和商店发布属于后续路线。现有 Docker 网关、本地缓存和模拟器隔离不能代表完整云端多租户环境。不要声称生产 APNs 已打通、所有第三方框架已实测或三端能自动保证像素相同。

## 6. 推荐复现命令，供接手后按需执行

以下命令在交接阶段没有执行。先看 [环境记录](docs/handoff/LOCAL_STATE.md)，只对可信工程启动构建。用全新的数据根避免与保留实例冲突。

```sh
cd "$(git rev-parse --show-toplevel)"
git status --short --untracked-files=all
git rev-parse HEAD
./harbor --help
./harbor schema
./harbor --pretty scan examples
./harbor --pretty trio doctor --platforms ios,android
./harbor --pretty harmony doctor

work="$(mktemp -d)"
export SIMHARBOR_HOME="$work/home"
./harbor trio new "$work/Daybook" --template ledger --bundle dev.example.daybook
./harbor trio check "$work/Daybook"
./harbor --pretty trio verify "$work/Daybook" --platforms ios,android --out "$work/evidence-pair"
```

如果修改了 `shared/`，先 `./harbor trio sync "$work/Daybook"` 再运行检查。`--out` 需要尚不存在、且位于工程外的目录。`trio verify` 自带编译，不要求提前 `run`。优先看输出目录的 `report.json`、`index.html`、各平台日志和截图。

```sh
# 在安装可信华为工具之后
./harbor --pretty harmony doctor
./harbor harmony build -p "$work/Daybook/harmony"
./harbor harmony emulator doctor
./harbor harmony emulator images --available
./harbor harmony targets
# 确认受管测试目标已就绪、签名满足要求，并使用创建它时相同的 SIMHARBOR_HOME
./harbor --pretty trio verify "$work/Daybook" --harmony-target @managed --out "$work/evidence-trio"
```

如需 `--install-deps`，仅对可信 Hvigor 工程执行。也可传已签名的 `--harmony-hap`。除非核实是专用回环模拟器且系统确实允许，不要开启 `--allow-unsigned-emulator`。不要向存量用户应用默认传 `--replace-harmony`。

```sh
# 分项回归，先跑无需启动设备的检查
make test
./scripts/contracts --check
make lint
git diff --check
SIMHARBOR_TEST_JDI=1 python3 -m unittest -q tests.test_android_debug
# 下面项目逐项跑，及时核对和回收各自临时设备
./scripts/smoke-notifications
./scripts/storekit-test
./scripts/smoke-ios
./scripts/cutleaf --cross-check
```

有 TypeScript 时按 `CONTRIBUTING.md` 执行严格类型检查。改到协议定义后用 `./scripts/contracts` 重新生成并审查差异。新增或修改的页面需看普通、窄屏、重载和错误态。测试目录名称如有变化，以实际仓库为准。

## 7. 公开依据与接手文件

- 对标依据为 [Limrun 文档索引](https://docs.limrun.com/llms.txt)、[iOS 命令](https://docs.limrun.com/reference/cli/ios)、[Android 命令](https://docs.limrun.com/reference/cli/android)、[iOS 自动化](https://docs.limrun.com/ios/automate-apps)、[Xcode](https://docs.limrun.com/ios/build-with-xcode) 和 [Bazel](https://docs.limrun.com/bazel/build-on-limrun)。
- Agent 研究参照 [入门](https://docs.limrun.com/agents/setup)、[远端 MCP](https://docs.limrun.com/agents/remote-mcp)、[隔离 Agent](https://docs.limrun.com/agents/sandboxed-agents)、[公开指引](https://github.com/limrun-inc/skills/tree/be2efc435fc4a735202de05ef23ccf9e0b1b1ace)。公开材料可学习工作流，无法从中证明对方如何训练模型。
- [运行环境与工具断点](docs/handoff/LOCAL_STATE.md) · [设备记录与证据](docs/handoff/EVIDENCE.md) · [停工前的变更清单](docs/handoff/changed-files.txt) · [源码 SHA-256](docs/handoff/source-sha256.txt)。
- 清单中的 ` M` 和 `??` 记录首次提交前的状态，所列内容均已进入 `56e12de`。如需检查完整性，在未修改的分支根目录运行 `shasum -a 256 -c docs/handoff/source-sha256.txt`，它覆盖该提交中的 358 个文件，不含后加的交接资料。
