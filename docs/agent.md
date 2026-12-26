# 编程 Agent 如何工作、如何衡量进步

将模型、开发环境、验收者分开，可以在同一任务上替换不同模型或提示策略。宿主提供可重现的起点和通过标准。Agent 负责观察、提出假设并修改允许的源码。测试由宿主重新构建并执行。

## 角色和入口

| 谁在使用 | 建议入口 | 权限 |
| --- | --- | --- |
| 工程所有者 | Mac CLI | 选择可信工程、分配设备和任务、授权文件、导出补丁、清理 |
| 人类评审者 | `./harbor serve NAME` | 观察屏幕和任务，记录标注，运行构建、测试、调试和验收。默认无源码编辑权 |
| 设备测试端 | `./harbor connect NAME --device-only` | 操作设备和已安装应用，读应用或构建日志，触发已授权的运行时动作。不能改源码、构建、调试或换设备 |
| 编程 Agent | `./harbor connect NAME --edit` 或 `./harbor loop` | 在独立副本中读取、替换或创建限定文件，执行冻结的验收 |
| 验收者 | [agent.py](../simharbor/agent.py)、[flows.py](../simharbor/flows.py) | 执行固定步骤并采集证据。没有调用模型决定通过与否的步骤 |

`--device-only` 仍能操作已授权应用、注入测试状态、查看屏幕。它不适合只读旁观。stdio MCP 的权限限制针对工具接口，能直接运行本机 shell 的 Agent 仍有其操作系统账号权限。对隔离的要求见[安全边界](../SECURITY.md)。

## 一次任务如何流转

```mermaid
stateDiagram-v2
    [*] --> baseline : 宿主指定工程、授权和场景
    baseline --> verifying : 首次验收
    verifying --> failed : 编译或业务断言失败
    verifying --> blocked : 环境、调试器或回执异常
    failed --> edited : 写入已授权源码
    edited --> edited : 继续小步修改
    edited --> verifying : 重建和验收
    blocked --> verifying : 查清原因后显式重试
    failed --> verifying : 未修改复测
    verifying --> exhausted : 最后一次仍未通过
    verifying --> verified : 所有场景连续两轮通过
    verified --> [*]
    exhausted --> [*]
```

1. **指定验收**。`harbor task` 只接受 `copy` 工作区。写入原始文件快照、不可编辑输入摘要、场景摘要、任务 ID 和可选评审标注。固定输入范围与 [workspace.py](../simharbor/workspace.py) 的过滤规则一致，依赖缓存和部分生成目录不在指纹里。
2. **先复现**。首次 `agent.verify` 之前不能用编辑接口写代码。第一次就通过会记录为基线通过。`exercise` 更严格，必须在冷启动后得到指定的失败结果才能开始示例修复。
3. **缩小问题**。`agent.context` 返回目标、预算、验收要点、状态、简短失败、重复失败提示、相关文件和建议操作。`agent.scenario` 请求一个完整场景。`agent.reproduce` 可停在指定步骤，方便设断点，结果只用于调查。
4. **进行修改**。`agent.read` 返回 UTF-8 内容与 revision。`agent.patch` 要求 revision 仍匹配且原片段只出现一次。`agent.create` 只能在已授权且不存在的路径上写入。没有自由 shell、任意目录读写或改目标的远程操作。
5. **独立复测**。校验固定输入，在宿主重建、安装并启动。每个场景执行两轮，每轮每个场景都从一次全新进程开始。冷启动保留应用数据。需要确定初值时在场景内显式重置业务数据。验收完成后再次检查源码指纹。
6. **交付证据**。每次尝试分别保存构建 ID、源码指纹、耗时、补丁、逐步观察和截图。异常时尽量保留 PID 状态与近期日志。`agent.evidence` 可取某一轮报告。`harbor_observe` 的 `proof` 参数可取截图。`export` 默认验证源文件仍和通过时相同，只输出新文件，不回写原仓库。

![Web 控制台将屏幕位置和业务控件一起保存](images/review.png)

**从人的反馈生成任务上下文**。使用控制台底部标注按钮，点击控件并说明现象。记录包含 build ID、冻结图、控件语义和可用的业务状态。通过 `./harbor call NAME review.list` 找到记录 ID，再用 `./harbor task NAME spec.json --review ID` 引用。标注可以帮助解释问题，不能覆盖验收条件。若服务已启动，重新生成连接配置或重启服务后再连接新任务。

## 开发一个新功能

下面在新工程上增加一个按钮，整个过程只修改沙盒副本。若已运行 README 的 `new`、`up` 和 `task` 三步，直接从 `serve` 继续。

```bash
./harbor new ./Tally
./harbor up tally --project ./Tally --mode copy --run
./harbor task tally ./Tally/Tasks/feature.json --experiment feature
./harbor serve tally --edit
```

在另一个终端进入仓库根目录，输入刚才的完整私有链接。示例使用 `getpass` 避免把令牌字面量留在 shell 历史中。

```bash
SIMHARBOR_URL="$(python3 -c 'from getpass import getpass; print(getpass("Private URL: "))')" \
  python3 -m examples.add_feature

./harbor --pretty context tally
./harbor test tally
./harbor export tally -o tally.patch
git -C ./Tally apply --check ../tally.patch
```

[示例客户端](../examples/add_feature.py)首先确认 `count.subtract` 缺失，创建 `Sources/SubtractButton.swift`，再修改 `Sources/App.swift`。测试从零开始按减一，确认不会变负，再加到二、减回一，同时检查 UI 与实际存储。`git apply --check` 只检查补丁，不会应用。若用自己的模型进行同一任务，请让它替代此客户端，不要让两个写入者同时修改副本。

## 从需求到完整工程

[Cutleaf](../examples/Cutleaf/README.md#从空白工程开发) 提供空壳、只读测试和运行时、五个可写路径、素材和完整解法。`seed-ios` 不复制解法。真实试跑从找不到 `time.duration` 开始，保存失败的界面和状态。完成后，宿主在相同冻结任务上冷启动两轮，再由独立的文件检查核对视频。`./harbor deliver NAME -o 新目录` 只接受当前指纹仍等于已通过版本的工作副本。`./harbor export NAME -o edits.patch` 可以单独带走补丁。

本次实测把三种工作交给三个 Astra 编码 Agent，分别处理 iOS 应用、Android 应用和 Android 执行器。它们操作不同的代码范围，设备也各自绑定。主流程负责素材、协议、验收、控制台和汇总。评估时把基线和后续修改计入同一个任务。`score --cohorts` 可按相同起点拆分统计，[本次只有一个正式编码任务](cutleaf.md)，无法据此推断模型胜率。

## 用不同 Agent 接入

### 只用命令行翻译一个指令

```sh
./harbor codex cutleaf-xcode '构建并运行这个 iOS 应用' --request-id cutleaf-run-01
./harbor serve cutleaf-xcode --android --movie Cutleaf.mp4 --codex-cli
```

先按[示例](../examples/Cutleaf/README.md)启动设备。上面两行是独立用法，网页服务只需开一次。第一条会执行 iOS 操作。第二条添加本地网页预览和确认，Android 需提前注册。`./scripts/cutleaf --codex-cli` 则负责启动示例并提供双端验收。命令翻译可选，默认关闭。使用 [Codex 非交互 CLI](https://developers.openai.com/codex/noninteractive/) 的 `codex exec`，实测版本 0.180.0，模型固定为 `gpt-6.3-astra`。

[适配器](../simharbor/codex_cli.py) 只翻译编译、编译运行、重新启动、测试和验收中的一项，检查结构化结果后映射到绑定会话。`verify` 在 iOS 需要先分配开发任务，Android 读取固定的 `flow.json`。模型服务不参与编译和结果裁定。需要改代码的 Agent 仍走下方 MCP 或 JSONL 接口。CLI 不写用户配置，也不需要启动桌面应用。

### Android

`./harbor android mcp --read-only` 向 stdio 客户端提供发现、状态、截图、界面树和日志。经授权的完整模式再提供点击、拖动、构建、运行和验收等操作。调用 `android_discover` 确认已绑定的 AVD 和包名。详见 [Android MCP 和 Java 断点](android.md)。



### MCP

`./harbor connect tally --edit` 直接输出可复制的 `mcpServers` 对象。客户端可以用自己的配置格式承载其中的 command、args 和 env。`command` 是本仓库的绝对路径，移动仓库后重新生成。无需注册全局插件或写入系统设置。

| 工具 | 什么时候用 |
| --- | --- |
| `harbor_discover` | 先看已启用的操作及 App 动作参数。传 `{"op":"debug"}` 才获取某项工具的详细约束 |
| `harbor_context` | 了解当前任务、目标、前一次失败和剩余预算 |
| `harbor_observe` | 默认返回紧凑元素树。`{"image":true}` 增加 JPEG。`{"proof":"/v1/proof/1/1-cold-launch"}` 请求首次失败图片，也可以按 review ID 读取冻结图 |
| `harbor_call` | 调用任一获授权操作，参数为 `op`、`args` 和可选 `requestId` |
| `harbor_read`、`harbor_patch`、`harbor_create`、`harbor_diff` | 仅在编辑授权内处理代码。使用 `harbor_call` 调用 `agent.files` 了解边界 |
| `harbor_debug` | 结构化 LLDB。先看 status，按当前 stopId 查询 |
| `harbor_verify` | 触发宿主验收。`isError` 和 `phase` 一起判断，只有 `verified` 代表通过 |

MCP 运行在标准输入输出上，遵循 [MCP stdio 传输](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)及[工具调用协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)。工具描述和具体业务能力按需发现，避免每次请求附带完整目录、长截图或全部源码。

### JSONL

```bash
./harbor exercise experiment --experiment my-driver
./harbor loop experiment --steps 30 --timeout 120 -- python3 /path/to/driver.py
```

每次决策读取一行 JSON，写回一行并 flush。标准错误可记录不敏感的诊断。下例为裁剪后的宿主输入，首轮还会列出允许的操作名。

```json
{"protocol":"simharbor/v1","step":1,"remainingSteps":30,"context":{"phase":"failed","editable":["Sources/HarborStore.swift"]},"previous":null}
```

驱动只返回一个操作，或者用 `{"stop":"需要宿主检查"}` 停止。它无权自己填写通过结论。

```json
{"op":"agent.read","args":{"path":"Sources/HarborStore.swift","start":40,"lines":30}}
```

下一轮的 `previous` 包含 `op` 和 `data` 或 `error`。驱动每轮收到更新后的任务摘要，宿主分配唯一请求键。`agent.verify` 负责构建和验收。驱动协议不开放单独的 run、build、test、资源销毁等入口。单行决策上限 128 KiB，默认 30 步，每步等待 120 秒。任务验收次数另算，默认 5 次，最多 20 次。

- [确定性示例](../examples/bookmark_driver.py)只认识示例缺陷，适合回归测试协议。
- [Ollama 适配器](../examples/ollama_driver.py)使用本机的 [chat 接口](https://docs.ollama.com/api/chat)及[结构化输出](https://docs.ollama.com/capabilities/structured-outputs)。只向 `127.0.0.1` 的指定端口发请求。需提前运行可信本地服务且已有本地模型，不自动安装、拉取模型或请求外部 API。模型输入可能包含授权源码和业务信息，请核对服务自己的网络配置。

```bash
./harbor exercise modelrun --experiment local-model
./harbor loop modelrun --steps 20 --timeout 240 -- \
  python3 examples/ollama_driver.py --model "$LOCAL_MODEL"
```

该适配器限制可用工具、截短历史、按需读取源码、记录读到的 revision、阻断重复写入或无回执的操作。自动测试使用本地模拟 HTTP 应答验证接口。未使用真实模型跑基准。直接执行 `-- COMMAND` 的本地进程具备当前用户权限，不能交给不受信任的脚本。

### 隔离驱动

```bash
./harbor exercise isolated
./scripts/isolated loop isolated --example
./scripts/isolated stop
```

已有本地 Docker 可以使用 `./harbor loop isolated --docker --image my-driver:local`。镜像需事先存在于该引擎中，入口实现同一 JSONL 协议，只有 stdin/stdout 通道。驱动容器没有网络，也不能直接访问 Mac 上的 Ollama。网络型模型客户端建议由可信主机的 MCP 客户端接入。

## 多设备编码实验

`matrix` 默认只验证当前代码。加入 `-- COMMAND` 可让同一套编码策略在多个独立副本上工作。下面的确定性驱动和 Python HTTP 示例复用同一份代码。两个任务都从最初生成、尚未实现减一的工程开始。若已有未修改的 Tally，可跳过第一行。

```bash
./harbor new ./Tally
./harbor matrix ./Tally/Tasks/feature.json --project ./Tally \
  --device 'iPhone 16' --device 'iPad Pro 11-inch (M5)' \
  --jobs 1 --experiment counter-fixture --no-recall -- \
  python3 -m examples.add_feature --jsonl
```

- 先运行 `./harbor devices` 选择本机具备的机型。可重复指定同一机型来测试策略的稳定性。先串行，确认有足够 CPU 和内存后再增加到 `--jobs 2`。每项都有自己的模拟器、源码副本、构建目录、任务预算和驱动进程。
- 宿主先运行基线。只在 `phase=failed` 且有验收预算时启动驱动。已经通过、环境阻塞或耗尽预算的作业不会请求模型。可用 `--steps` 和 `--timeout` 限制每个驱动，模型费用仍由调用者控制。
- 把末尾的命令替换成自己的 JSONL 适配器即可换模型。使用镜像时删除 `--` 和后面的命令，改传 `--docker --image my-driver:local`。镜像必须在所用引擎内，并能在断网和只读根文件系统下运行。不能给未经审核的宿主命令授予本机权限。
- 对比策略时用不同的 `--experiment` 名称和相同的输入。默认的历史检索可能受先完成的兄弟作业影响。独立对照使用 `--no-recall`，需要完全隔离历史与缓存时另设 `SIMHARBOR_HOME`。

**阅读结果**。输出的 `report` 指向 `runs/<id>/matrix.json`。先看 `sameInputs` 确认每台设备都接收了同一份源码。每项的 `last` 给出最后一次验收，`evidence` 下保留所有尝试，`driver.trace` 记录操作与耗时。驱动在编辑后提前停止时，可查看 `unverifiedPatch`，不可将它当成通过的修改。

`passed` 要求同一起点、每份副本均通过且已清理。另看 `sameSolution` 判断最终源码指纹是否相同。不同补丁各自在一台设备通过，并不能证明任一补丁兼容所有设备。选定补丁后，应在新的临时工程中应用，再去掉驱动参数跑一遍纯验证矩阵。归档中包含补丁和截图，请按源码同级保护。参见[实测](validation.md)。

## 如何判断 Agent 真的有进步

**优化单位是一次完整任务**。在 `score` 里，把同一任务的所有尝试合并统计。分别报告首次通过、复现后修复、最终阻塞、重复失败、验收耗时、缓存命中等。`sourceReads` 和 `sourceBytes` 统计任务关闭前通过任一入口成功返回的 `agent.read` 次数和 UTF-8 文本字节。重复读取会累计，人工调用也算在该任务。`hintFirst` 统计第一次读取就选中提示路径的任务数。`driverTasks` 和 `driverSteps` 只记录 JSONL 驱动。`meanDurationMs` 是每任务累计验收时间，不含模型推理或初始化。`hintAvailable` 表示出现过建议，不能推断模型采用了建议。

**可迁移的记录只有候选文件**。当第一次验收明确失败、代码摘要已改变、补丁非空且两轮通过时，才记录有效修复。后续任务必须匹配工程标识、冻结场景摘要、失败指纹和相同失败源码摘要，才提示先前改过的授权文件。最多查最近 30 个匹配记录，返回最多 4 个路径。不会注入历史指令、业务日志、截图或旧补丁。没有修改模型参数。基础实现见 [learning.py](../simharbor/learning.py)。

```bash
./scripts/compare-agents
./harbor score
./harbor --pretty score --cohorts
```

`compare-agents` 自建临时数据根，退出时打印两组对照后清理。`score` 查询当前数据根中至少执行过一次验收的任务。默认按工程、场景摘要和实验名汇总。`--cohorts` 进一步按起始源码指纹、机型、系统、构建配置与检索开关分组，适合比较模型版本。还要自行控制机器负载、依赖、提示和外部 API。

[原始对照记录](measurements/agents.json)使用两个独立沙盒、同一确定性驱动和相同缺陷。脚本校验起始源码、失败指纹、机型、系统、构建方式、冻结任务和最终源码一致。两组都必须通过两轮断言。

| 实验 | 读取文件 | 读取源码字节 | 决策步数 | 两轮通过断言 |
| --- | ---: | ---: | ---: | ---: |
| 关闭检索 | 2 | 9,693 | 4 | 5 + 5 |
| 开启检索 | 1 | 2,869 | 3 | 5 + 5 |

这是同一故障的重复任务演示，每组各一次。它证明历史文件提示能让这个驱动少读一个文件。没有证明模型泛化能力、平均修复率或其他项目的速度提升。测试新模型时，用 `--experiment` 标记版本，独立控制 `--no-recall`，固定源码和机型，另留从未用于提示的任务，分别统计环境阻塞与真实失败。

## 失败后怎么办

| 现象 | 下一步 |
| --- | --- |
| `BUILD_FAILED` | 取 `build.log` 末尾和诊断对应的文件。保留最后一次成功运行的应用用于对照 |
| `ASSERTION_FAILED` | 对比 expected 与 actual，按轮次取 `agent.evidence`，检查实际 UI 和运行时状态 |
| 同一失败连续出现 | 读取 `agent.scenario`，用 `agent.reproduce` 和 `through` 运行到故障前，设断点调查 |
| `DEBUGGER_STOPPED` | 查看当前 stopId 和局部变量，继续或脱离后再做 UI 操作。之前的点击可能已经送达 |
| `written=unknown` 或 `OUTCOME_UNKNOWN` | 先查看状态、事件和屏幕。相同请求键可读取已落盘回执。禁止换键盲重试 |
| `BUSY` | 一个实例有其他写入者。等待本次执行结束或分配另一实例 |
| 异常退出后仍为 `verifying` | 宿主确认已无运行中的验收后执行 `./harbor recover NAME`。它重新取锁，将该次尝试记为阻塞并保留部分证据，不重放动作 |
| `STALE_SOURCE`、`TASK_CHANGED`、`INSTANCE_CHANGED` | 分别重读源码、重新确认任务、重新生成连接配置 |
| `exhausted` | 查看失败证据，决定是否修改任务并重新分配。不能用重启驱动重置预算 |
