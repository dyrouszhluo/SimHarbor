# SimHarbor 验证记录

## 本地 Docker、TouchRig 与持久工作区

2026-12-27 在一台 Apple Silicon Mac 上实测。Docker 在项目专属 Lima 虚拟机里运行网关和短任务，Xcode、LLDB、Gradle 和两台模拟设备留在 Mac。可按[实验室指南](touchrig.md)与[工作区示例](workspaces.md)重跑。[脱敏 JSON](measurements/touchrig-docker.json)包含每次成片的摘要、逐项检查、原生测试计数和容器计时样本。

### 同一个版本能在两端完成剪辑吗

用 `./scripts/lab up --workspace edits` 固定 Cutleaf 版本，运行 `./scripts/lab verify --inspect --transfer`。两次工作区验收使用相同的源码版本，第一轮运行时在主线上另做了一次写入。切换到普通实验室后，分别在修复网页重连前后从常规终端复测。

| 实验室与 iOS 构建工具 | 界面及媒体阶段 | iOS / Android 断言 | 两端各自的媒体检查 | 写入结果时的版本 |
| --- | ---: | ---: | ---: | --- |
| 工作区 · Xcode | 58.168 秒 | 15 / 7 | 11 / 11 | 旧版本，`current=false` |
| 工作区 · Bazel | 59.170 秒 | 15 / 7 | 11 / 11 | 与该分支当前版本相同 |
| 普通 · Xcode | 57.216 秒 | 15 / 7 | 11 / 11 | 常规会话 |
| 重启网关 · Xcode | 59.168 秒 | 15 / 7 | 11 / 11 | 常规会话 |
| 保留设备，立即复用端口 · Xcode | 59.210 秒 | 15 / 7 | 11 / 11 | 新会话 |

五次均为 `verified`。表中时间不含启动、构建和追加的检查与传输。每轮还核对了真实编辑状态、每端六个检查接口的数据结构、完整下载的 SHA-256、向对端导入以及重复请求的回执。两端输出都是 720 × 720、3.750 秒的 H.264 + AAC。iOS 为 30 fps，Android 为 60 fps。验证覆盖构图、运动时序、黑白效果、音频与同步，不能据此推断像素或文件完全相同。

### 在另一端继续剪辑

另用 `./scripts/cutleaf --cross-check --touchrig` 启动全新设备。整轮耗时约 412 秒，包括 2 项 XCTest、12 项 Android 本地单元测试、双端导出、复剪与回收。保留的媒体摘要能把每一次导入与上游导出对应起来。

| 输入 | 实际动作 | 导出结果 |
| --- | --- | --- |
| iOS 方片 | Android 半速复剪 | 720 × 720，7.533 秒，保留 AAC |
| Android 方片和 8 秒原片 | 撤销、追加、裁竖屏、静音，取消一次导出后继续 | 720 × 1280，11.750 秒，取消后上一份文件摘要保持不变 |
| 上一行竖片 | iOS 半速复剪，保存到照片 | 720 × 900，23.500 秒，静音 |
| 相册内的成片 | iOS 重新导入并原速导出 | 720 × 900，23.500 秒，通过构图与运动时序检查 |

在离线网页上逐项加载七个本地视频，两端方片能同时播放并定位到 1.725 秒。另在 375 像素宽的窗口检查布局。页面未发起外部网络请求。

### 桌面、窄屏与客户端

本地网关容器以 `65532:65532` 运行，根文件系统只读，没有主机目录挂载。发布地址为 `127.0.0.1:7418`。用 Chrome 无头模式测试了 1480 × 905 和 375 × 820 两种布局，依次播放两端的实际导出并取消传片，确认没有发起复制请求。标注后拿到冻结画面和记录。网页录屏下载经 ffprobe 识别为 1206 × 2622 的 H.264。

首次加载时让 `describe` 和 `/local/features` 各失败一次，页面自动重试后出现两台设备。随后刷新、断网、恢复连接，状态回到在线。通过 `client-mcp` 连到同一网关，七种工具共调用 19 次均成功。Node 客户端也取回了两端画面、Android 进程内存和实时状态。

维护者可在仓库根目录运行 `SIMHARBOR_TEST_JDI=1 make test` 和 `make lint`。从提交 `5653b29` 导出的干净源码通过了 508 个 Python 用例和 2 个 Node 用例。类型检查使用 `tsc --module nodenext --target es2022 --strict --noEmit tests/node-types.mts`。通过环境变量指定宿主的媒体工具和 JDK，未省略这两项可选测试。

### 私有目录和连续部署

在 `umask 077` 下解包源码曾导致非 root 的容器无法导入 Python 包。镜像构建现只调整镜像内程序的读权限。实测容器中全部 19 个文件均由 root 持有、不可写，文件摘要与提交一致。严格权限副本的五次 `smoke-workspace` 执行通过。该轮 small 容器的 `readyMs` 中位数为 782 毫秒，反映本机单轮测量的波动。可在已连接本地 Docker 引擎的终端复查。

```sh
(
  umask 077
  tmp="$(mktemp -d)"
  git archive HEAD | tar -xf - -C "$tmp"
  cd "$tmp" && ./scripts/smoke-workspace
)
```

执行 `./scripts/lab stop --keep-devices` 后立即 `./scripts/lab up`，约 13 秒后同一端口恢复服务。旧连接文件已删除，新连接文件权限为 `0600`。真实监听中的端口会在分配设备前被拒绝。该选项仅用于普通会话，固定工作区版本的临时设备随实验室关闭而回收。

### 计算关闭后还剩什么

- 停掉工作区实验室并关闭 Lima 后，分别用六个新进程取回两张截图、两份视频、验收摘要和 TouchRig 状态。六个文件的摘要全部匹配，共耗时 1.297 秒。只读 MCP 可以读历史，原始版本可直接分支，分支操作没有复制源文件内容。
- 仅授权两份文档的 Agent 通过 stdio MCP 完成了一次原子提交。使用旧版本提交或夹带未授权的源码均被拒绝。之后读取两份文档，内容与此前的有效提交一致。
- 对相同版本分别执行 `workspace run`，iOS 通过两项 XCTest，Android 通过 12 项本地单元测试。均拿到新进程的 SDK 状态、保存截图并回收设备。两个初始端口相同的 AVD 并发冷启动时分别取得独立端口，约 21.5 秒后均确认身份，随后回收。
- `./scripts/isolated smoke-workspace` 使用 81 个文件，总计 8,184,812 字节，按内容去重后为 4,343,235 字节。四次 small 容器从检查镜像到就绪的中位数为 386 毫秒，其中版本装载及启动的中位数为 350 毫秒。进程退出到结果可读为 61.5 毫秒。均不含虚拟机冷启动。一个故意延迟的 medium 容器返回后，旧结果未覆盖主线，可从独立分支恢复。

### 调试、缓存与 Agent 修复

- 在独立 iOS 工程 ScanLogin 的副本上规划并应用接入，修改两个工程文件、添加七个 SDK 文件，构建启动后读到当前进程状态。Beacon 的 Xcode 和 Bazel 构建都命中了 `HarborStore.swift` 断点，读取到 `value = true` 并通过两轮各五项断言。Docker 网关也能读取 LLDB 变量并继续。JDI 的本机 JVM 断点用例重复 10 次通过。
- Cutleaf 的相同输入使用两个全新 Bazel output base。空缓存编译用时 45.081 秒，共享本地磁盘缓存用时 6.264 秒，第二次命中 186 项。两份应用内的视频均与源文件一致。未使用远程缓存。
- `./scripts/compare-agents --docker` 的两个确定性示例驱动均在第 6 步复现缺陷，修复后均通过两轮检查。读取提示的一组从读取两次、9,889 字节降至一次、3,065 字节。样本只说明这个用例的读取量，不能用于比较模型能力。另用 `workspace save` 在设备停机后保存了经宿主验收的源码与证据。

### 已观察到的限制

- 早期一次高负载运行中，两个导出界面都超出场景的 30 秒等待限制，结果记为 `failed`。复测保留了原阈值。TouchRig 的一次动画观察采到 87 个样本，31 帧有变化。零丢帧检查测到 3 次未达标，另一条变化检查在最后样本仍有变化，判定为 `inconclusive`。成片通过不代表动画流畅度通过。
- Beacon 用模拟通知验证了授权、前后台接收和打开通知，未连接生产 APNs。Android Cutleaf 未安装可选 OkHttp 拦截器，网络检查返回关闭，通知权限为拒绝。接口能给出这些状态，不意味着捕获过真实请求或收到过远程推送。
- Android 各构建了一组默认和显式启用 TouchRig 的 Debug、Release 包。仅显式启用的 Debug 包包含 SDK 和网络权限。iOS Simulator 的 Release 包没有运行时检查逻辑，保留的 `AppLoopGATT.start()` 在 arm64 和 x86_64 下都只返回。未验证真机签名构建、鸿蒙配对或云端部署。

## 既往版本

双端开发、LLDB 和 Java 断点、Bazel 缓存和媒体检查见 [0.2.1 实测报告](cutleaf.md)。以下是 0.1 版本的原始记录。

以下记录来自本地开发期间的实测。JSON 摘要移除了临时目录、UDID、访问令牌和进程号，保留判定所需的计数与指纹。查看[本机冒烟记录](measurements/smoke.json)、[缓存对照](measurements/bazel.json)、[Bazel 调试](measurements/debug-bazel.json)、[修复对照](measurements/agents.json)、[网络恢复矩阵](measurements/matrix.json)、[编码矩阵](measurements/coding-matrix.json)和[崩溃摘要](measurements/diagnosis.json)。

| 项目 | 验证环境 |
| --- | --- |
| 原生执行 | Apple Silicon，macOS 27.2.1，Xcode 27.3 (27C47)，iOS Simulator 27.3 |
| 机型 | iPhone 18 Pro、iPhone 16、iPad Pro 11-inch (M5) |
| 代码与接口 | Python 3.9.6，Node.js 26.14.0，TypeScript 7.1.2，MCP TypeScript SDK 1.32.3 |
| 构建缓存 | Bazelisk 1.31.0，Bazel 9.4.0，rules_apple 5.5.0，rules_swift 4.4.0 |
| 本地隔离 | Lima 2.3.2，Apple Virtualization.framework，Alpine Linux，Docker Engine 29.5.2 |

旧版 Xcode、其他 iOS 系统版本、Intel Mac、真机、跨主机网络与不受信任的项目未在此轮验证。工程的最低部署版本与实际验证范围应分开理解。首次启动新模拟器、准备 XCTest 通道和初始化照片库可能花几分钟。多设备实验先按单作业执行，下面的数字不能用来推算集群吞吐。

## 一次原生开发循环

在仓库根目录运行。`smoke-ios` 自行创建临时目录与设备，退出时回收。

```bash
make test
./harbor --pretty doctor
./scripts/smoke-ios
```

| 环节 | 观察结果 |
| --- | --- |
| 代码检查 | macOS Python 3.9.6 和隔离的 Alpine Linux Python 3.13.18 各运行 84 项 Python 测试，均通过。macOS 上 2 项 Node 测试也通过。通过 v1 契约一致性、TypeScript strict、浏览器模块语法与 Ruff 检查 |
| 构建运行 | Xcode 构建 Beacon，在新设备安装并启动，成功连接 XCTest、RuntimeKit 和虚拟 GATT。XCTest 摘要为 2 通过、0 失败、0 跳过 |
| 检查 UI | 用可访问性 ID 操作控件，等待稳定、滚动定位、切换横竖屏。注册端点可注入 HTTP 500，虚拟心率特征 `2A37` 通知读到 86 |
| 调试 | 在 `HarborStore.swift:51` 停止，读取 `value=true`，本机 `frame info` 确认 `setSaved`，继续并脱离。还验证了启动时停住和恢复 |
| 验收 | 收藏后冷启动，UI 与业务状态均正确。宿主记录 5 + 5 项断言，MCP 成功按需获取第二轮 PNG |
| 退出 | 设备清理成功。另行验证过设备分支，子设备继承收藏值，重置子设备后父设备仍保留原值 |

![在真实 LLDB 停止点查到逻辑参数](images/debug.png)

控制台实测还包括从第 51 行单步至第 52 行、查看调用栈、继续并脱离。独立终端曾使用匹配的 dSYM 和原生 LLDB 得到 Swift 标量表达式 `2 + 3` 的结果 5。该验证不能覆盖任意工程的 Swift 模块导入或表达式求值。

单独验证崩溃时，在临时计数器副本中用 `fatalError` 制造已知故障。点击后调用 `app.status`，从匹配符号定位到 `App.swift:21`、`SIGTRAP` 和 `EXC_BREAKPOINT`。正常终止则为 `stopped`。这个故障没有写进对外提供的模板。

![进程诊断将已知故障定位到 App.swift 第 21 行](images/crash.png)

## 验证模型可以接入的工作流

```bash
./scripts/compare-agents
./harbor matrix examples/tasks/recovery.json --project examples/Beacon \
  --device 'iPhone 16' --device 'iPad Pro 11-inch (M5)' --jobs 1
```

**持久化修复**。同一份故障代码在两台独立的 iPhone 18 Pro 模拟器上均在第 6 步复现。对照组和检索组最终的源码指纹一致，均通过 5 + 5 项断言。使用历史提示的确定性驱动读取 1 个文件、2,869 字节、做出 3 次决策。关闭检索时分别为 2 个文件、9,693 字节和 4 次决策。具体约束见[如何判断 Agent 真的有进步](agent.md#如何判断-agent-真的有进步)。

**网络恢复**。相同构建输入执行 HTTP 500、超时、成功重试。每轮核对错误提示、请求次数、存储值和最终 UI。iPhone 16 与 iPad Pro 各通过 6 + 6 项断言，均已回收。下方是最后一轮的实际屏幕。

| iPhone 16 | iPad Pro 11-inch (M5) |
| --- | --- |
| <img src="images/iphone.png" width="215" alt="iPhone 恢复成功"> | <img src="images/ipad.png" width="350" alt="iPad 恢复成功"> |

**从需求到新代码**。运行[多设备编码实验](agent.md#多设备编码实验)，从新建的 Tally 工程开始。两个独立副本都因缺少减一按钮而在第 2 步失败，随后各自新增 SwiftUI 视图并引用它。两份修改都通过 5 + 5 项断言，源码指纹相同，导出的两个补丁分别通过 `git apply --check`。另一次通过 Python HTTP 客户端完成相同功能，原项目的 XCTest 也通过。可看[真实计数器录屏](images/counter.mp4)。

以上编码实验使用仓库内的确定性示例。它们验证了读写边界、编译、失败反馈、再验收、证据和指标采集。Ollama 适配器只做过本机模拟 HTTP 应答验证。没有测试真实大模型的修复率、费用或学习效果。

## 检查 Bazel 缓存

```bash
./scripts/setup-bazelisk
./scripts/compare-cache
./scripts/smoke-ios --profile bazel
```

脚本给相同的 Beacon 源码分配两个新的 output base，启用应用 dSYM 输出，第二次复用第一次写入的磁盘缓存。统计取自 Build Event Protocol 中的执行器计数。`--profile bazel` 运行完整的设备和 LLDB 验证，示例未提供单独的 Bazel 测试目标。

| 缓存状态 | 构建耗时 | 磁盘命中 | 远端命中 | 本地增量命中 |
| --- | ---: | ---: | ---: | ---: |
| 空磁盘缓存 | 41.587 s | 0 | 0 | 0 |
| 共享磁盘缓存 | 6.377 s | 186 | 0 | 0 |

另外在已有共享缓存的数据根下建立新输出目录，命中 186 个磁盘条目。归档的 dSYM 与主程序 UUID 和架构匹配。结构化 LLDB 在真实进程上停到第 51 行并读到 `value=true`，独立 LLDB 命令也能解析 `setSaved` 和对应源码。随后冷启动验收通过 5 + 5 项断言。独立运行 `smoke-ios` 使用空临时数据根，不要求命中相同数量。

计时只测了一对构建。依赖下载缓存、系统文件缓存、负载和工具链也会影响时间。实验能说明跨实例命中了磁盘缓存，无法保证其他项目获得相同收益。

## 客户端和隔离边界

| 入口 | 实测行为 |
| --- | --- |
| MCP stdio | 使用官方 TypeScript SDK 连接。编辑配置可见 10 个工具，按需读取补丁和失败截图。设备专用配置可见 3 个工具，拒绝读取源码 |
| HTTP SDK | Python 读取状态、执行功能开发并下载证据。Node.js 读取第二轮报告、取得 5 项断言及 PNG。类型声明与 v1 操作表同步 |
| 浏览器 | 通过本机浏览器检查[桌面](images/console.png)与[窄屏](images/mobile.png)布局、点击与输入、[评审标注](images/review.png)、[错误注入](images/mock.png)、[补丁和截图](images/agent.png)、断点、崩溃报告、录像下载和播放 |
| 媒体 | 真实[收藏录屏](images/bookmark.mp4)来自模拟器。额外将测试图片与短视频导入新模拟器照片库，核对了媒体内容。首次导入等待接近 3 分钟 |
| 虚拟机与容器 | 使用 `./scripts/isolated serve` 连接同一 Mac 的 worker，验证标注、GATT、录屏回放和证据下载。隔离示例驱动在无网络的独立容器运行。前端容器无 Mac 工程挂载 |

任何临时服务的私有链接都不随源码分发。所有示例仅使用为此项目创建的测试应用和设备。更多限制见[安全边界](../SECURITY.md)。
