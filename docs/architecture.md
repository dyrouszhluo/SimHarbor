# 本地部署和边界

[独立工作区](workspaces.md)保留源码版本、检查点、运行记录和验证证据。设备分配、Docker 命令和已验证变更的采纳由宿主显式触发。工作区 MCP 只访问授权的状态。需要实时操作时，用[配对实验室](touchrig.md)把 iOS、Android 和 TouchRig 连到同一个本地网关。

**v0.2 默认在一台 Mac 上运行。** 一个实例独占一台新建的 iOS Simulator、工作区、构建目录、调试状态和回执数据库。网页、MCP 服务、Python 客户端和 Node 客户端都使用同一份操作契约。默认使用本机实例，无需第三方账号。多 Agent 协作可以另行启动[远程工作区和 Worker](#远程工作区与-worker)。

```mermaid
flowchart TB
    dev[本机开发者] --> cli[宿主 CLI]
    model[任意 MCP 客户端] --> mcp[stdio MCP]
    browser[网页或 HTTP / Python 客户端] -->|127.0.0.1 与临时令牌| gateway[原生或 Docker 网关]
    policy[可选的本地或容器驱动] <-->|JSONL| loop[编程循环]
    cli --> session[Mac 会话校验与实例锁]
    mcp --> session
    gateway <-->|受限操作与媒体分块| session
    loop --> session
    session --> evaluator[任务授权与独立验收]
    evaluator --> builder
    session --> builder[Xcode 或 Bazel]
    session --> broker[实例进程]
    broker --> ui[XCTest 与 LLDB DAP]
    builder --> app[独立 iOS 模拟器]
    ui --> app
    session -->|simctl 与 TouchRig| app
    evaluator --> receipts[工作区、证据、SQLite]
    builder --> cache[本机 Bazel 磁盘缓存]
    cli --> android[本地 Android 执行器]
    session -->|显式配对| android
    mcp -->|实验室连接| gateway
    model -->|独立 stdio MCP| android
    model -->|工作区 MCP| state[(指定分支与授权文件)]
    cli --> state
    state -->|固定版本| session
    state -->|声明输入输出| compute[临时 Docker 进程]
    compute -->|按版本记录结果| state
    android --> gradle[Gradle 与私有 adb]
    gradle --> avd[独立 Android 模拟器]
    avd --> media[导出文件检查]
    app --> media
```

[双端控制台](../scripts/cutleaf) 按工程、包名和已登记的设备进行绑定。iOS 支持多个实例、隔离工作副本、任务和矩阵。Android 每个数据根绑定一台独立 AVD，通过专用 adb 服务工作。Android 构建在指定的可信 Gradle 工程执行，不提供 iOS 的源码写入、任务记忆和矩阵协议。双端验收并发执行，分别保留每个平台的结果。[查看边界和复现方式](cutleaf.md)

## 代码地图

| 模块 | 职责 |
| --- | --- |
| [cli](../simharbor/cli.py)、[host](../simharbor/host.py) | 创建、分支、删除、原生 LLDB、指定验收、补丁导出。只有本地操作者可以直接调用 |
| [contract](../simharbor/contract.py)、[specs](../simharbor/specs.py) | 操作元数据、基本类型和公开 JSON Schema |
| [session](../simharbor/session.py)、[history](../simharbor/history.py) | 固定实例与任务，权限判断，独占锁，写操作回执和状态查询 |
| [devices](../simharbor/devices.py)、[matrix](../simharbor/matrix.py) | 按实际 runtime 分配机型，设备归属校验，临时矩阵执行和证据搬迁 |
| [workspace](../simharbor/workspace.py)、[build](../simharbor/build.py) | 工作区同步，Xcode、Bazel 和外部包，构建日志、dSYM 归档及缓存统计 |
| [状态与版本](../simharbor/workspace_store.py)、[受限编辑](../simharbor/workspace_mcp.py)、[结果采纳](../simharbor/workspace_save.py) | 文件、分支、检查点、验收结果与版本冲突处理 |
| [容器执行](../simharbor/workspace_compute.py)、[原生执行](../simharbor/workspace_native.py)、[双端版本绑定](../simharbor/lab_snapshot.py) | 将指定版本交给对应的执行环境，回收输出和证据 |
| [实验室](../simharbor/lab.py)、[配对](../simharbor/pairing.py)、[中继](../simharbor/console_relay.py) | 跟踪会话，验证设备身份，将授权操作和视频从容器传递到宿主或传回客户端 |
| [TouchRig](../simharbor/rig.py)、[iOS](../simharbor/ios_touchrig.py)、[Android](../simharbor/android_touchrig.py) | 调用随项目分发的工具，复用已绑定应用的实时状态和检查能力 |
| [worker](../simharbor/worker.py)、[xcui](../simharbor/xcui.py)、[video](../simharbor/video.py) | 暂存 XCTest、调试和录制会话，空闲后自动退出，避免每个点击都重新编译 |
| [runtime](../simharbor/runtime.py)、[interactions](../simharbor/interactions.py) | 进程指纹、应用控制、崩溃证据、状态断言、结构化 UI 与 TouchRig 通道 |
| [assignment](../simharbor/assignment.py)、[agent](../simharbor/agent.py)、[flows](../simharbor/flows.py) | 写入范围、不可变任务、验收、复现与故障恢复 |
| [learning](../simharbor/learning.py)、[driver](../simharbor/driver.py) | 本地检索、基准对照、驱动边界和决策预算 |
| [api](../simharbor/api.py)、[gateway](../simharbor/gateway.py)、[mcp](../simharbor/mcp.py) | 同一控制面连接原生网页、容器、MCP 与 SDK |
| [Android](../simharbor/android.py)、[设备](../simharbor/android_device.py)、[MCP](../simharbor/android_mcp.py) | 独立虚拟设备、Gradle、UI Automator、文件提取和调试 |
| [本地控制台](../simharbor/local_console.py)、[可选 CLI](../simharbor/codex_cli.py) | 绑定额外的本机操作，按需解析一条自然语言指令 |
| [交付](../simharbor/delivery.py)、[媒体检查](../simharbor/media_check.py) | 对照验收指纹交付源码，解码并核对导出结果 |

## 启动和隔离选项

| 部署 | 命令 | 实际位置 |
| --- | --- | --- |
| 纯本机 | `./harbor serve demo` | 网关和执行器在 Mac，共享进程内调用 |
| 已有 Docker | `./harbor serve demo --docker` | 网关在容器，Mac 通过容器 stdin/stdout 收发有类型请求 |
| 项目专用虚拟机 | `./scripts/isolated serve demo` | Lima 启动 VZ Linux 虚拟机，在其中运行 Docker 网关。无需 Docker Desktop |
| 隔离编程驱动 | `./scripts/isolated loop repair --example` | JSONL 驱动在断网容器内运行。宿主执行受限操作和验收 |
| 双端交互实验室 | `./scripts/lab up` | Docker 网关经同一管道转发 iOS、Android、TouchRig、验收和视频 |
| 固定版本的双端实验室 | `./scripts/lab up --workspace edits` | 从本地存储创建临时源文件和设备，命令行验收把截图和成片关联回原版 |
| 按需计算 | `./scripts/isolated workspace exec studio -- python -V` | 容器装入完整版本，禁网且不挂载宿主目录，按声明交回结果 |
| 其他 Agent | `./harbor connect demo --device-only` | 客户端在本机启动 stdio 进程，绑定一个沙盒，适用于本地 MCP 集成 |

`./scripts/isolated start` 可预热引擎。`status` 查看虚拟机状态，`stop` 停机但保留虚拟机磁盘。首次使用需联网获取[指定版本的 Lima、Docker CLI、Buildx](../scripts/isolated)、Alpine、Docker Engine 和基础镜像。校验下载摘要，程序位于 `.tools/engine`，虚拟机数据放在当前数据根的 `lima/harbor`。不会写入全局的 Docker context。

新建虚拟机只安装 Docker 引擎和启动服务，命令行工具和 Buildx 使用 Mac 端的副本。已有虚拟机保留自己的配置。首次安装可能超过十分钟，Lima 的最后一次启动探测也可能先于 Alpine 安装结束。若虚拟机仍为 Running，启动器会在本次 30 分钟的时限内继续检查私有 Docker 连接。`status` 分别显示虚拟机状态和引擎版本。若首次启动中断，重新执行 `./scripts/isolated start` 可复用正在安装的虚拟机。

容器镜像另有 30 分钟构建时限。`IMAGE_BUILD_FAILED` 会带上原因和本地日志位置，`TIMEOUT` 时可检查网络后重试。若网络恢复后引擎仍不可用，且本数据根没有其他活跃网关或驱动，可先 `./scripts/isolated stop` 再 `./scripts/isolated start`。脚本不会自动删除虚拟磁盘。

[专用 VZ 配置](../deploy/lima.yaml)提供 2 vCPU、2 GiB 内存、10 GiB 虚拟磁盘，不挂载 Mac 项目目录。容器以非 root 用户、只读文件系统、受限资源和移除额外 capabilities 的配置运行。Docker 网关仅在宿主 127.0.0.1 发布端口。驱动模式禁用容器网络。参见 [Lima VZ](https://lima-vm.io/docs/config/vmtype/vz/)、[Lima Docker](https://lima-vm.io/docs/examples/containers/docker/)、[Docker 运行参数](https://docs.docker.com/engine/containers/run/)和[端口发布](https://docs.docker.com/engine/network/port-publishing/)。

[Dockerfile](../Dockerfile)打包网页、请求代理、示例驱动和工作区执行器，并用 [.dockerignore](../.dockerignore)限制构建上下文。网关通过标准输入接收会话令牌、端口和宿主响应。标准输入和输出也承载工作区版本与产物的单次传输，两种模式使用独立容器。现有 Docker 方式应选本地 daemon。原生工具和 TouchRig SDK 留在 Mac。

**受信任的 Mac 仍是原生构建主体。** Linux 容器中没有 macOS、Apple SDK、CoreSimulator 或编译农场。示例驱动只看到授权的源码，工作区计算会收到整个选定版本。验收构建会执行工程代码。运行不可信代码前请使用专用且可丢弃的 Mac 环境。详见 [SECURITY.md](../SECURITY.md)。

## 数据、并发和故障

```text
~/.simharbor/
  instances/<name>/
    state.json          设备、安装产物和当前任务索引
    work/               mirror 或 copy 的源码
    derived/            Xcode 中间结果
    bazel/              单实例 output base
    artifacts/<id>/     构建日志、应用、符号、测试结果
    captures/           PNG 与已完成的 MP4
    reviews/            冻结页面、控件和评审意见
    flows/              临时重现场景
    tasks/<id>/         冻结任务、初始源码、按尝试分开的报告和补丁
    history.sqlite      幂等回执
  cache/bazel/          同一信任域的共享缓存
  workspaces/state.sqlite  工作区版本、证据和分支
  lab/                  实验室启动记录、私有链接和临时构建
  docker-image.json     镜像输入内容摘要与本地镜像 ID
  evaluations.sqlite    跨实例汇总指标和候选文件路径
  runs/<id>/            矩阵的报告与证据
  lima/                 可选虚拟机
```

- `SIMHARBOR_HOME` 可改数据根。使用短路径，避开源仓库，按信任域划分。`./harbor path NAME` 输出具体目录。
- 本地容器按 [.dockerignore](../.dockerignore) 的显式输入计算摘要。若输入未变且本地仍有同一个镜像 ID，就跳过构建。运行时固定镜像 ID，其他工程重用 `simharbor:local` 标签不会改变已选镜像。
- `./scripts/cutleaf --cross-check` 在 `runs/` 下为本次设备、工作区和构建输出建立独立数据根。使用 Bazel 时，`retain_bazel_cache` 仅在本次调用范围内引用原数据根的磁盘缓存。不同信任域应先设置不同的 `SIMHARBOR_HOME`。设备清理会核对创建时的 iOS 实例 ID 和 Android AVD 名称，发现同名替代设备则保留它并报告阻塞。
- 每个名称使用独占文件锁。写入时检查实例 ID、模拟器 UDID 和创建时的唯一名称。连接还会固定任务 ID。锁内不会同时执行两个修改，独立实例可并发。状态、日志和图像读取允许查看构建中的信息。
- 录屏和 LLDB 等长状态由独立进程维护。默认空闲 180 秒退出，持有调试器时为 900 秒。一个实例只附加一个调试器。重装之前关闭旧 XCTest 代理，启动新 PID 时重新绑定，避免把点击送到旧应用。
- 写请求的去重只能覆盖已提交的回执。遇到断线、进程被杀或部分写入时先检查状态。宿主可通过 `recover` 收尾中断的验收，保留阻塞记录。
- `matrix` 最多接收 32 项机型配置与 4 个并发作业。先冻结一份经过过滤的源码，再分配独立的设备和工作副本。默认只验收。显式传入 JSONL 命令或驱动镜像才会在基线失败的作业上调用它。调用成本可能随作业数增长。
- 矩阵在每个作业结束前归档各次尝试、截图、补丁和驱动操作记录，随后按实例 ID 清理。归档失败时尝试关机保留源码。`removed` 为 false 时查看 `archiveError`、`cleanupError` 或初始化错误，结合名称和实例 ID 核对。`runs` 下的证据可能含业务数据或补丁，需要按项目保留策略自行清理。

## 远程工作区与 Worker

[独立入口](standalone.md)用 `scripts/sandbox up` 启动本地部署。`scripts/sandbox run` 读取操作者选定的任务文件，把一次上传得到的版本或显式批准的版本随 `job.batch` 提交。在一个事务中写入一至三个任务，以批次 ID 实现幂等。操作者端为每个平台启动一个短期进程。每个进程只领取指定的任务号和版本，并持续上报进度。`--workers` 调整的是长期运行的检查容器数量。

每端独立签收结果，失败保留阶段、错误代码和可选的编译位置。断线后可以按批次查询进度或校验已完成的工件。`scripts/sandbox cutleaf` 还要求三端回执属于同一个工作区和版本，随后在操作者机器上解码三份视频，生成[离线对照报告](mobile-workers.md)。设备运行、单端验收和跨端比较各有独立的判定。

`./scripts/cloud` 在私有网络启动一个[协调服务](../simharbor/cloud_server.py)和可伸缩的只读检查进程。服务端使用单独命名卷，客户端可以逐个上传缺失对象并用条件写入发布版本。分支合并同时核对两端 HEAD，合并祖先可追溯到两个父版本。分支历史读取权限仅沿第一父链传播。

[调度器](../simharbor/cloud_queue.py)在 SQLite 事务内选择任务、发放租约和提交结果。运行中的 Worker 在锁外下载、构建和测试。Linux 检查容器只有自身凭据，读不到服务卷。宿主进程按操作者的授权拉取作业，使用隔离的 Linux 容器或临时 Mac 设备。每份结果都指向原输入，`current` 随分支前进而变化。详见[部署、权限与实测](cloud.md)。

[跨卷迁移](../simharbor/cloud_backup.py)在禁网的辅助容器内按固定字段读取一致快照，经标准输入输出传输。原凭据与租约密钥不进入备份。恢复时在新卷重建数据库，校验文件和工件，再按原尝试次数处理尚未结束的任务。启动新服务后重新授权，不会接管旧服务的原生进程。

## 后续扩展边界

当前 [gateway.Pipe](../simharbor/gateway.py) 已将授权后的请求与实例执行分开。容器不能为请求指定另一个实例。若下一步部署到服务器，可以沿用 v1 操作契约，把本地管道替换为由 Mac worker 主动建立的双向认证连接。部署前仍需建设下列部分。

1. 服务端管理用户与组织、短期凭证、按实例授权、审计、撤销、配额和任务租期。管理入口与单设备操作分开。
2. worker 调度基于真实的 Xcode、runtime、硬件与空闲容量。对不可信工程分配可销毁的 macOS 执行环境。退出后清理凭证、临时文件与模拟器。
3. 缓存先按信任域隔离，再评估共享远程缓存和 Bazel RBE。媒体与构建日志单独授权，明确保存期限和删除策略。
4. 其他移动端后端可以复用任务、回执和证据。需要自行实现应用生命周期、语义树、动作、构建、调试及能力发现。当前 Android 执行器仅供本机使用，项目没有公开互联网服务入口。
