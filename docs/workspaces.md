# 把进度留在工作区，按需启动计算

本页介绍进程内的本地工作区。要把同一版代码分给多个 Agent，在 Docker 服务里保存版本和调度 Worker，请看[远程工作区实测与接入](cloud.md)。`cloud push --workspace` 和 `cloud pull --workspace` 可在两套独立存储之间复制指定快照。

设想昨天 Agent 把移动编辑器的导出做完，今天你只想看当时的截图、改动和测试结果。用 `workspace result` 就能完成，全程可以关着 Docker、Xcode 和模拟器。要试一个新改法时，从昨天的版本开分支。只在需要编译、执行命令或调试的时候启动对应环境。

设计借鉴 Max Xu 的[《我视野里的下一代存算分离 Agent Sandbox Infra》原帖](https://x.com/maxxu33/status/2136766146883752244)和[全文转载](https://digest.hustwj.com/articles/%E6%88%91%E8%A7%86%E9%87%8E%E9%87%8C%E7%9A%84%E4%B8%8B%E4%B8%80%E4%BB%A3%E5%AD%98%E7%AE%97%E5%88%86%E7%A6%BB%20Agent%20Sandbox%20Infra)。在移动开发里，最容易混淆的是编辑器里的代码、编译进进程的代码、验收证据对应的代码。这三者可以来自不同版本。SimHarbor 给每次执行固定一个输入版本，结果始终指向它。

```mermaid
flowchart LR
  owner[开发者] --> state[(SQLite 工作区)]
  agent[Agent 的受限 MCP] --> state
  state -->|固定版本 r1| linux[临时 Docker /workspace]
  state -->|固定版本 r1| mobile[新建 iOS 或 Android 实例]
  linux -->|声明的输出| runs[按版本保存的运行结果]
  mobile -->|测试、TouchRig 状态、截图| runs
  runs -->|校验版本后显式采纳| state
  runs -->|原版本另开分支| fork[独立工作区]
```

## 不开设备，建立第一个版本

在仓库根目录运行。已有项目可把 `examples/Cutleaf` 换成自己的工程根。只导入可信源文件，先检查保密文件和依赖目录，按需重复使用 `--exclude 'private/*'`。

```sh
./harbor workspace init studio -p examples/Cutleaf
./harbor workspace status studio
./harbor workspace files studio --prefix ios/Sources/
./harbor workspace read studio ios/Sources/Editor.swift
./harbor workspace fork studio try-mono
```

每次写入都要传上一份读操作返回的 `data.revision`。新增文件、替换一个确切片段、仅记录一次计划，分别使用 `write`、`edit`、`checkpoint`。把版本和说明放在同一条命令中，能确保文字说明和改动同时生效。

```sh
revision() {
  ./harbor workspace status "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["revision"])'
}
base="$(revision try-mono)"
./harbor workspace write try-mono plan.md --base "$base" \
  --text '检查黑白成片的时长和音画同步' --note '保留原始剪辑版本'
./harbor workspace edit try-mono plan.md --base "$(revision try-mono)" \
  --before '时长' --after '时长、裁剪'
./harbor workspace diff try-mono plan.md
printf '%s\n' '{"plan.md":"确认黑白滤镜和裁剪","review.md":"核对成片时长、构图和音画同步"}' | \
  ./harbor workspace commit try-mono --base "$(revision try-mono)" --note '一起更新实施与验收计划'
./harbor workspace diff try-mono plan.md --base "$base"
./harbor workspace history try-mono
./harbor workspace checkout try-mono ./Cutleaf-Proposal
```

`commit` 从标准输入读取路径到 UTF-8 全文的 JSON 对象。一次最多写 64 个文件，整个输入上限 1 MiB。路径、内容或版本检查失败时，整批都不会生效。`diff` 默认比较当前版本与父版本，传 `--base REV1 --at REV2` 可比较指定的两个版本。二进制文件和过大的差异仅返回变化信息或截断预览。

`checkout` 只创建新目录。`--at REV` 可以读取本分支的旧版本。不同分支的后续写入互不影响。`read` 每页最多 32,000 个字符，使用返回的 `next` 作为 `--offset`，分页时用 `--at` 固定版本。`files` 每页最多 200 项。工作区保留完整的导入副本，不会自动拉取原工程后续的修改。

## 同一个版本，分别跑双端

```sh
base="$(revision studio)"
./harbor workspace run studio --at "$base" --platform ios --subdir ios --touchrig --test
./harbor workspace run studio --at "$base" --platform android --subdir android \
  --package dev.simharbor.cutleaf --touchrig --test --offline
./harbor workspace runs studio
```

iOS 使用版本内的 `simharbor.json`，可加 `--profile bazel`。Android 的 `--offline` 需要事先准备好[离线 Maven 仓库](android.md)，联网构建可去掉。两个命令都会创建全新设备，安装并启动应用，保存截图，回收本轮设备。`--touchrig` 还要求拿到该次启动的实时 SDK 状态。`--test` 跑 XCTest 或 Gradle 单元测试。交互式视频剪辑、跨端传片和解码验证由 [Docker 实验室](touchrig.md)提供。

用 `runs` 返回的 `runId` 查记录，以下命令只读本地数据库。`--out` 不会覆盖已有文件。`current: false` 表示运行对应旧版本。`completed` 仅说明命令或原生运行完成，只有冻结任务判定的 `verified` 才表示通过了该任务的验收。

```sh
./harbor workspace result studio RUN_ID
./harbor workspace result studio RUN_ID --artifact screen.png --out ./editor.png
./harbor workspace result studio RUN_ID --artifact touchrig.json --out ./editor-state.json
```

## 在同一版剪辑应用上做双端验收

实验室可以把一对临时设备绑定在 Cutleaf 工作区的同一版本。运行以下命令前，先用 `./scripts/lab status` 确认没有正在使用的实验室，切换模式前先保存作品并执行 `./scripts/lab stop`。`./scripts/lab workspace` 与 `./harbor workspace` 共用实现，前者默认使用实验室的 `~/.simharbor-touchrig`，后者默认使用 `~/.simharbor`。要让两者操作同一份数据，可以显式设置相同的 `SIMHARBOR_HOME`。

```sh
./scripts/lab workspace init edits -p examples/Cutleaf
./scripts/lab up --workspace edits
./scripts/lab open
./scripts/lab verify --inspect --transfer
./scripts/lab workspace runs edits
./scripts/lab stop
```

`up` 默认取启动时的最新版本。也可以传 `--at REV` 固定一个历史版本。临时副本只用于构建，验收脚本和参考视频由宿主提供，改副本内的期望值不会改变验收标准。`verify` 会检查副本的文件清单和内容有无变化，将数据归到实际运行的版本。网页 **Acceptance** 仅执行应用验收。需要归档时用上面的 CLI，它还会核对 SDK 状态与整份下载内容，再按需验证跨端传片。`stop` 会删除这一对临时设备和临时构建目录，保留已归档记录。请先取出本地未归档的其他作品。

例如复核一次验收，把返回的 `runId` 替换到下列命令的 `RUN_ID`。成功时可以读取 `ios.mp4`、`android.mp4`、`ios.png`、`android.png`、`touchrig.json` 和 `acceptance.json`。缺失、被替换或校验失败的成片不会入库。单个证据文件上限为 32 MiB。

```sh
./scripts/lab workspace result edits RUN_ID
./scripts/lab workspace result edits RUN_ID --artifact ios.mp4 --out ./ios.mp4
./scripts/lab workspace result edits RUN_ID --artifact android.mp4 --out ./android.mp4
./scripts/lab workspace review edits RUN_ID --out ./cutleaf-review
./scripts/lab workspace mcp edits --evidence
```

`review` 会从那一版提取素材、两份成片和截图，核对内容摘要，并在新目录中生成 `index.html`。直接在浏览器打开即可同步播放或分别试听。它不需要 Docker、模拟器或网络。若只运行了一端，或者有一端没通过，使用 `result` 查看实际留下的证据。分享文件夹前检查截图和应用状态。

最后一条启动只读 stdio 服务，供 Agent 用 `workspace_evidence` 读取截图与剪辑状态。不会开放下载成片、编辑文件或执行命令的权限。若有另一个 Agent 在验收期间改了工作区，`status` 与运行记录中的 `current` 会变为 `false`。可用 `./scripts/lab workspace fork edits previous --at REV` 从验收时的版本开新分支。已经运行的应用不会在中途切换源码。

## 让任意 Agent 接手

为 Agent 配置一个 stdio MCP 进程。文件按精确路径授权。`--read` 和 `--edit` 可重复，写权限包含读。`--evidence` 允许列出本工作区运行摘要、读取保留的截图和已投影的应用字段，可能包含测试数据。默认不暴露原始日志、Docker 命令、主机路径或设备分配接口。

```sh
./harbor workspace mcp try-mono --read ios/Sources/Editor.swift --edit plan.md --edit review.md --evidence
```

`workspace_diff` 只返回指定的获授权文件。上例允许同时编辑两份文档，因此还可调用 `workspace_commit`，传入 `base`、`changes` 和可选的 `note`，原子提交多份文档。只授权一个可编辑文件时，这个工具不会出现在工具列表里。`--evidence` 仅在需要回看工作区证据时开启。

先调用 `workspace_status`。编辑前调用 `workspace_read`，把返回的版本作为 `workspace_edit` 或 `workspace_write` 的 `base`。遇到 `STALE_WORKSPACE` 先重新读取。`workspace_runs` 和 `workspace_evidence` 用于跨进程回看证据。Agent 同时需要实际操控设备时，另接 [SimHarbor 设备 MCP](agent.md)。传统 `--mode copy` 沙盒的 `agent.read`、`agent.context`、`agent.patch`、`agent.diff` 和已保存的验收证据也能在设备关闭时使用，仍受任务范围、编辑阶段和剩余次数约束。

### 让 Docker Agent 修复一个真实缺陷

```sh
./harbor workspace init notebook -p examples/Beacon
./harbor workspace edit notebook Sources/HarborStore.swift --base "$(revision notebook)" \
  --before 'UserDefaults.standard.set(value, forKey: "saved")' \
  --after 'UserDefaults.standard.set(false, forKey: "saved")'
./harbor workspace run notebook --platform ios --touchrig --keep repair
./harbor task repair examples/tasks/bookmark.json
./harbor verify repair
```

首次验收应在第 6 步复现重启丢失收藏。确认失败原因后，再运行下面的命令。`--example` 使用仓库内的确定性示例驱动，无需模型服务。

```sh
./scripts/isolated loop repair --example
./harbor stop repair
./harbor workspace save notebook repair
./harbor workspace runs notebook
```

`--keep` 让这台专用 iOS 设备和工作副本可继续用于 `./harbor serve repair --docker`、LLDB 或 `./harbor connect repair --edit`。`save` 校验实例来源、任务结果、全部项目输入和当前版本。它将获准改动、任务摘要、两轮断言和最后一张可用的验收截图放在一次事务中。源分支已前进时，改用 `./harbor workspace save notebook repair --fork repair-proposal`。确认保存成功后可用 `./harbor rm repair --discard` 删除这个调试副本。保留的任务摘要不含对话全文，也不会把历史验收结果当成新任务的通过记录。

## Linux 计算与冲突恢复

有本地 Docker 时用 `./harbor workspace exec`。Apple Silicon 或 Intel Mac 也可通过 `./scripts/isolated workspace exec` 使用项目专属 Lima 引擎。只有宿主操作者可以运行下面的命令。示例镜像有 Python 3.13 和 Alpine 自带工具，其他工具需单独准备。

```sh
base="$(revision studio)"
./scripts/isolated workspace exec studio --at "$base" --size small --output report.json -- \
  python -c 'import json,pathlib; p=pathlib.Path("ios/Resources/Coast.mp4"); pathlib.Path("report.json").write_text(json.dumps({"bytes":p.stat().st_size}))'
./harbor workspace runs studio
./harbor workspace result studio RUN_ID --artifact report.json --out ./report.json
```

每次执行都从固定版本得到私有 `/workspace`。容器退出时仅回收声明过的文件，发布输出需要额外一步。若主线未变，可运行 `./harbor workspace apply studio RUN_ID --base "$base" --path report.json`。若主线已变，调用 `./harbor workspace fork studio recovered --from-run RUN_ID`，保留旧输入及其输出。失败、输出缺失、输出越界、符号链接均不会自动修改主线。`--size small` 分配 1 vCPU 和 384 MiB，`medium` 分配 2 vCPU 和 1 GiB。容器禁网，使用只读根文件系统和独立临时目录，不挂载 Mac 源码、主目录或 Docker socket。

## 复测容器时延和版本冲突

运行 `./scripts/isolated smoke-workspace`，或在已有本机 Docker 引擎时用 `./scripts/smoke-workspace`。它创建临时数据库，依次用四个 small 容器读取视频并校验摘要。第五个 medium 容器有意延迟 1 秒，在此期间宿主写入下一版本。脚本验证迟到的输出被拒绝、可以在独立分支恢复、主线保持不变。该次延迟不参与前四次的中位数。全程无需移动设备。

`imageMs` 是检查本地镜像或构建镜像的时间，`attachMs` 包含准备版本、传输、启动容器和写入全部文件。两者相加得到 `readyMs`。容器会在启动用户进程前发出准备完成信号。`executionMs` 从准备完成计至进程退出，`handoffMs` 从退出计到清理完成并能从数据库读回结果。`elapsedMs` 计至准备发布结果，包含镜像准备。各项取整会有毫秒级差异。这些数字不包含命令行解析和 Lima 虚拟机冷启动。见[实测样本](measurements/touchrig-docker.json)。

## 实现取舍

- [状态库](../simharbor/workspace_store.py)位于 `$SIMHARBOR_HOME/workspaces/state.sqlite`。原始文件按 SHA-256 去重，每版记录完整路径清单。分支仅创建新引用。文件校验、分支头更新和版本说明在 SQLite 事务中完成。原生或 Docker 计算期间不持有写锁。保留所有版本和运行结果，暂未实现自动清理、远端复制或加密存储。
- 导入上限为 10,000 个常规文件、单文件 32 MiB、项目 128 MiB，文本编辑上限 1 MiB。排除常见缓存、用户配置、隐藏目录、签名密钥和本地凭证。项目中的链接需手动排除或展开。未保留空目录和扩展属性。敏感文件可能使用普通文件名，导入前应主动检查。
- [容器执行](../simharbor/workspace_compute.py)经标准输入发送固定版本，最多回收 32 MiB 的指定文件。原生工作流另报 `materializeMs`，原生 `handoffMs` 包含设备清理。
- [移动端执行](../simharbor/workspace_native.py)固定本机 Xcode、Bazel 或 Gradle 路线，用新进程加载目标版本。现阶段支持冷启动和保留一台交互式 iOS 设备，未实现进程内存快照、microVM 热恢复或鸿蒙的按需调度。鸿蒙仍使用[原有工具链](harmony.md)。本地版本采用文件传输，不维护 FUSE 或自定义块设备。
- [Docker 协调服务](cloud.md)支持对象传输、分支合并、能力匹配、租约回收与结果保留。云端还需补外部身份管理、租户隔离、配额和对象回收。默认仅发布到本机回环地址。
