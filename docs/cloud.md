# 多个 Agent 如何一起开发一个 App

三个 Agent 可以从同一版 Cutleaf 出发，分别给 iOS、Android 和 HarmonyOS 增加 1.75× 变速和回归用例。每个 Agent 都有独立的分支、可读写文件和检查记录。开发者审查差异和原生分支测试，再合并到同一个工作区。三台临时设备都使用合并后的同一版本，执行分割、修剪、滤镜、变速、导出和调试。[查看本次三端实测、容差和限制](mobile-workers.md)。

下面保留较早的双端速度任务，便于只准备了两套 SDK 的开发者复现。三端新项目和已有工程也可以直接从[独立入口](standalone.md)开始。

[实测记录](validation.md#多个-agent-协作开发-cutleaf) · [任务和输出摘要](measurements/cloud-cutleaf.json) · [本地工作区](workspaces.md) · [安全边界](../SECURITY.md)

| iOS 模拟器 | Android 模拟器 |
| --- | --- |
| <img src="images/cloud-speed-ios.png" width="260" alt="iOS 选中 1.25 倍，时长 6.40 秒"> | <img src="images/cloud-speed-android.png" width="260" alt="Android 选中 1.25 倍，时长 6.40 秒"> |

同一份 8 秒素材切到 0.75× 时应显示 10.67 秒，切到 1.25× 后应显示 6.40 秒。截图来自同一个合并版本的两次原生任务。两端使用各自的原生控件，检查的是行为、界面读数和运行时状态。

## 1. 在本机模拟远程部署

从仓库根目录执行。`./scripts/cloud` 与 `./harbor cloud` 共用一个入口。Python 3.9 及以上版本即可使用客户端。使用 Mac 的项目专用 Lima 引擎时，首次启动可能需要下载依赖。有现成的本地 Docker 时，在启动服务和运行任务的终端里设置 `export SIMHARBOR_CLOUD_ENGINE=docker`。Linux 也可以跑服务、检查和 Linux 计算。只有原生任务需要 Mac 移动工具链。

```sh
./scripts/cloud up --workers 2
./scripts/cloud status
./scripts/cloud workers
./scripts/smoke-cloud --profile ~/.simharbor-cloud/owner.json
```

冒烟测试用两个并发客户端改动一份 Swift 文件的不同位置，校验两次检查的回执，合并后再尝试写入冲突行。`passed` 为真表示检查完成。脚本撤销临时授权，在服务端留下四个随机命名的分支和两个任务，便于检查记录。测试本身无需模型或设备，短任务可能由同一个 Worker 处理。

```mermaid
flowchart LR
  A[CLI 或 MCP Agent] -->|授权路径和预期版本| S[协调服务]
  O[开发者] -->|导入、审核、合并| S
  S --- D[(私有数据卷<br/>版本、对象、任务和证据)]
  I[Docker 检查 Worker] -->|领取与续租| S
  M[可信 Mac Worker] -->|拉取固定版本并交还证据| S
  M --> IOS[iOS Simulator]
  M --> AND[Android Emulator]
  M --> HM[HarmonyOS Emulator]
  M --> G[断网 Linux 临时容器]
```

- 服务默认只发布到 `127.0.0.1:7429`。初次部署可用 `up --port 7430` 选择其他端口。`SIMHARBOR_CLOUD_HOME` 默认是 `~/.simharbor-cloud`，和本地 `SIMHARBOR_HOME` 分开。新部署要选一个独立的私有目录和端口。
- `up` 会复用符合当前源码的镜像和安装。`scale 0` 暂停常驻检查 Worker，`scale 2` 恢复两个。上限为 8。`down` 移除本次部署的容器、检查凭据卷和网络，保留协调服务数据卷。下一次 `up` 使用原来的操作者凭据。不要删除该文件，也不要只备份凭据而丢失数据卷。
- Mac 新安装默认使用当前部署独立的 Lima 根目录。需要复用虚拟机时，在首次运行前用 `SIMHARBOR_ENGINE_HOME` 指定包含 `lima/` 的根目录。只有旧版未绑定引擎的安装会按原顺序查找共享根。`down` 不会关掉其他实验室或共享引擎。参阅[引擎选择与迁移](engine.md)。

## 2. 选择源码和固定版本

新建项目可以先走[工程模板](../README.md#从零创建应用或接入现有工程)。已有项目把 `examples/Cutleaf` 换成受信任的工程目录。下面以新工作区 `film` 为例。命令返回 JSON，后续示例使用同一个终端。

```sh
harbor_cloud() { ./scripts/cloud "$@"; }
harbor_field() { python3 -c 'import json,sys; print(json.load(sys.stdin)["data"][sys.argv[1]])' "$1"; }
harbor_cloud push film -p examples/Cutleaf
base=$(harbor_cloud status film | harbor_field revision)
harbor_cloud fork film film-ios --at "$base"
harbor_cloud fork film film-android --at "$base"
harbor_cloud fork film film-qa --at "$base"
```

每次 `push` 先对照对象摘要，仅上传缺失内容。新建工作区不能覆盖同名分支。再次用目录替换整棵树时必须传 `--base "$base"`，删除的文件会从新版本消失。先检查目录里的私密文件，可重复使用 `--exclude 'pattern'`。常规隐藏文件、构建目录和常见签名材料默认排除，符号链接需显式排除。每棵树最多 10,000 个文件、128 MiB，单个文件最多 32 MiB，在线文本写入每文件限 1 MiB。

已有 `./harbor workspace` 的用户可以直接在两套存储间传递快照。两边各自分配版本号，返回值包含来源版本。下面的命令独立于 `film` 示例。

```sh
./harbor workspace init local-edit -p examples/Cutleaf
harbor_cloud push team-edit --workspace local-edit
harbor_cloud pull team-edit --workspace restored-edit
harbor_cloud checkout team-edit ./checked-out-edit
```

`pull` 创建新的本地工作区。`checkout` 校验每个对象后一次性发布一个新目录，保留可执行位。两者都拒绝覆盖已有目标。要查看某一历史版本，追加 `--at REV`。输入仓库、工作区分支和 Git 分支互相独立。合并工作区不会自动提交 Git。

## 3. 每个 Agent 分配独立权限

把凭据放在项目目录之外。示例使用私有临时目录。只将对应的一个凭据文件放进 Agent 的执行环境。文件权限为 `0600`，归当前用户所有。`--read` 和 `--edit` 都可以重复使用，路径必须精确，编辑权限包含读取。

```sh
grants=$(mktemp -d)
java_src=android/app/src/main/java/dev/simharbor/cutleaf
harbor_cloud grant film-ios --agent ios --check --ttl 3600 \
  --edit ios/Sources/Inspector.swift --read ios/Sources/Editor.swift \
  --out "$grants/ios.json"
harbor_cloud grant film-android --agent android --check --ttl 3600 \
  --edit "$java_src/EditorActivity.java" --edit android/app/src/main/res/values/ids.xml \
  --read "$java_src/Project.java" --out "$grants/android.json"
harbor_cloud grant film-qa --agent qa --check --ttl 3600 \
  --edit android/app/src/test/java/dev/simharbor/cutleaf/ProjectTest.java \
  --read "$java_src/Project.java" --edit README.md --out "$grants/qa.json"

harbor_cloud --profile "$grants/ios.json" connect
harbor_cloud --profile "$grants/android.json" whoami
```

`connect` 输出可放进兼容客户端的 `mcpServers` 配置，启动的是本机 stdio 进程。它引用本地脚本和凭据文件的绝对路径。跨主机使用时，两者都要指向客户端实际可访问的位置。也可直接设置 `SIMHARBOR_CLOUD_PROFILE` 调 CLI。不要给 Agent 使用 `owner.json`。只限制 API 无法限制可以自行读取整个宿主账户的进程。

给 Agent 的任务示例可以直接使用下面这段话。当前示例已经包含分数速度选项，可以换成新的需求，比如将同一个新档位加入两端。

> 先调用 `workspace_status` 获取允许的路径和起始版本。只改分配给你的文件。通过 `workspace_read` 读取源码，后续分页固定 `at`。用 `workspace_edit` 替换唯一片段，或用 `workspace_commit` 一次提交多个文件。每次提交带上最新 `base`，然后用 `workspace_diff` 检查。若收到 `STALE_WORKSPACE`，重新读当前文件并评估改动。通过 `job_submit` 提交检查，带上新版本、稳定的 `requestId` 和 `checks`。报告你的版本号、任务号、检查结果和未验证内容。

CLI 可以完成相同操作。下面的只读检查会在当前 iOS 分支排队，供没有模型的环境演练。

```sh
ios_agent() { harbor_cloud --profile "$grants/ios.json" "$@"; }
pinned=$(ios_agent status film-ios | harbor_field revision)
check=$(ios_agent submit film-ios --at "$pinned" --request-id "speed-$pinned" \
  --spec '{"kind":"inspect","checks":[{"path":"ios/Sources/Inspector.swift","contains":"1.25"}]}' \
  | harbor_field jobId)
ios_agent wait "$check" --timeout 90
ios_agent result "$check"
```

Agent 只能提交 `inspect`，读取和取消本次授权下的检查。`checks` 支持文件存在、`contains`、`excludes` 或 `sha256`。`completed` 说明所列检查通过，空清单只证明快照可以完整传输。检查容器会读取所领版本的整棵树，不能执行工程脚本。检查不会证明界面或导出结果正确。

## 4. 审核并合并

```sh
harbor_cloud diff film-ios ios/Sources/Inspector.swift --base "$base" --at "$pinned"
head=$(harbor_cloud status film | harbor_field revision)
harbor_cloud merge film film-ios --base "$head" --at "$pinned" --require-job "$check" --preview
harbor_cloud merge film film-ios --base "$head" --at "$pinned" --require-job "$check"
```

无改动的分支会得到 `merged=false`。有修改时，预览返回共同祖先、变更文件和冲突。对其余分支分别重新读取目标 HEAD、来源版本和对应检查 ID，再执行同样的两步。可以给一条命令传多个 `--require-job`。每个回执必须已经成功且属于该来源分支的确切版本。合并事务还会复查两个分支的 HEAD。

互不相交的文件和能明确定位的同文件编辑可以自动合并。歧义、相同行改动、二进制冲突以及文件和目录重名会中止合并。遇到 `MERGE_CONFLICT`，保留两边的原版本，从目标 HEAD 另开分支，人工审阅后再提交解决结果。`STALE_WORKSPACE` 表示期间有新的提交，重新预览后再决定。

```sh
harbor_cloud history film
harbor_cloud jobs film-ios
harbor_cloud grants
for role in ios android qa; do
  grant=$(harbor_cloud --profile "$grants/$role.json" whoami | harbor_field grantId)
  harbor_cloud revoke "$grant"
done
```

这段命令会撤销三份授权，等 Agent 结束后再运行。`grants` 分页返回 `next`，需要下一页时使用 `grants --before CURSOR`。收回授权不会删除版本或运行证据。

## 5. 对合并版本运行原生任务

已用 `cloud push` 导入完整的 `examples/Cutleaf`，并已审查合并版本时，可以让本机操作者一次提交三项原生任务。`film` 替换成自己的工作区。先核对 `revision`，只执行受信任的源码。两项鸿蒙授权含义和所需工具见[安装指南](standalone.md)。

```sh
revision=$(harbor_cloud status film | harbor_field revision)
./scripts/sandbox cutleaf --workspace film --at "$revision" \
  --allow-harmony-window --allow-unsigned-emulator --out ./three-editors &&
  ./scripts/sandbox status --recent 3
```

`scripts/sandbox` 只接受本次本地安装的所有者凭据。三端任务共用原子提交的批次 ID。每个 Worker 领取自己的任务，通过租约内的 `stage.*` 事件报告进度。`cloud events JOB_ID` 可看阶段时间，旧 Worker 的过期租约不能写入新进度。若只需要导出已有任务，用 `./scripts/cloud compare IOS_JOB ANDROID_JOB HARMONY_JOB --out ./recheck`。三个输入必须是同一工作区、同一版本、不同平台的 `cutleaf-v1` 验收结果。[对比规则与排错](mobile-workers.md)。

### 分别提交各端任务

下面两个 JSON 文件位于执行方持有的仓库中，分别请求调试、测试和 8 步变速场景。它们要求安装 [Android SDK 与 Gradle](android.md)、完整 Xcode 和可用的 iOS Runtime。Android 默认允许 Gradle 下载依赖。准备好 Maven 离线快照后可在提交任务前加上 `"offline":true`。这些命令在设备上构建并运行受信任的工程。

```sh
revision=$(harbor_cloud status film | harbor_field revision)
iosJob=$(harbor_cloud submit film --at "$revision" --request-id "ios-speed-175-$revision" \
  --spec - < examples/cloud/ios-speed.json | harbor_field jobId)
androidJob=$(harbor_cloud submit film --at "$revision" --request-id "android-speed-175-$revision" \
  --spec - < examples/cloud/android-speed.json | harbor_field jobId)

harbor_cloud job "$iosJob" --spec
harbor_cloud work "$iosJob" --at "$revision" --worker ios-builder
harbor_cloud result "$iosJob"
harbor_cloud artifact "$iosJob" screen.png --out ./film-ios.png

harbor_cloud job "$androidJob" --spec
harbor_cloud work "$androidJob" --at "$revision" --worker android-builder
harbor_cloud result "$androidJob"
harbor_cloud artifact "$androidJob" touchrig.json --out ./film-android.json
```

`submit` 把任务放进队列。`work` 是操作者批准并执行这一个任务的动作，结束后自动撤销一次性 Worker 凭据。`--at` 还会核对所批准的版本。不要把它绑定到来源不明的自动化触发器。工程配置和构建依赖也属于需要审核的代码。

资源足够时，在两个终端分别运行两个 `work` 命令。检查 Worker 可一直并行工作。在同时运行多台模拟器的开发机上，推荐分批做原生测试。没有 Mac 工具链时可以先审查、合并和运行 Linux 检查，把原生任务留在队列里。

| 任务类型 | 能做什么 | 输出 |
| --- | --- | --- |
| `inspect` | 校验固定快照，可选文件存在性、文本或摘要检查 | `report.json`，包含每项是否通过 |
| `exec` | 由可信宿主启动一次性 Linux 容器，禁止网络、宿主目录和 Docker socket | 退出码、截断的进程输出、声明的文件 |
| `ios` | Xcode 或 Bazel 构建，启动临时模拟器，可选原生测试和 UI 步骤 | 测试统计、截图，可选 LLDB、TouchRig 观察 |
| `android` | Gradle 构建，启动临时模拟器，可选模块、离线构建、单元测试和 UI 步骤 | 同类证据、APK 摘要，可选 JDI / JDWP 观察 |
| `harmony` | Hvigor 构建 Stage 工程，核对包名，创建模拟器，安装 HAP，执行 UI 步骤 | HAP 摘要、截图、断言数，可选 Ark / CDP 观察 |
| `cutleaf` | 通过宿主持有的双端场景验证剪辑、导出、实时状态及可选交叉导入 | 两份成片、两张截图、验收报告和 TouchRig 证据 |

一般的 `ios` 和 `android` 工程可以复用这两个示例的结构。`subdir` 指向项目在工作区内的相对位置，工程就在根目录时省略。iOS 使用工程声明的 `xcode` 或 `bazel` 配置。Android 需要准确的 `package`。`test` 运行工程原生测试，`touchrig` 要求应用已接入 [Debug SDK](touchrig.md)。`steps` 可省略或提供最多 32 个 `ui.tap`、`ui.wait`、`ui.check` 操作，最后一步必须是断言。没有测试目标或 SDK 时可以省略相应选项，只检查应用启动和界面。

### 把结果交回 Agent

`debug:true` 只收集有限的调用栈和局部变量数量，记录恢复与分离结果。`harmony` 的任务示例见 [harmony-speed.json](../examples/cloud/harmony-speed.json)，普通任务支持 `module`、`ability` 和 `installDeps`。由宿主选择工具、模拟器镜像、窗口及签名策略。各端配置见[已有项目接入](standalone.md#接入已有项目)。

原生任务结束后，操作者可以只分享指定任务的反馈。下例给一个复核 Agent 读取两个文件的权限，再授权它查看界面、测试计数和 TouchRig 状态。如果任务失败，Agent 可以根据错误码、阶段和失败步骤定位问题。编译器输出能对应到工作区文件时，还会返回该 Agent 可读路径的行号。其他文件位置、编译器原文、调试栈和成片不在该授权范围内。只有显式分配 `--edit` 的文件才可修改。

```sh
harbor_cloud grant film --agent reviewer --ttl 1800 \
  --read ios/Sources/Inspector.swift --read "$java_src/EditorActivity.java" \
  --evidence "$iosJob" --evidence "$androidJob" --out "$grants/reviewer.json"
review_agent() { harbor_cloud --profile "$grants/reviewer.json" "$@"; }
review_agent connect
review_agent result "$iosJob"
review_agent artifact "$androidJob" touchrig.json --out ./review-android.json
```

MCP 客户端先读 `workspace_status` 的 `evidence` 列表，向 `workspace_evidence` 传入 `jobId` 取得摘要。可选的 `key` 指定一份可用工件，例如 `screen.png` 或 `touchrig.json`。查看双端验收时用 `ios.png` 或 `android.png`。若 `current=false`，先比较当前版本和回执版本。复核结束后由操作者执行 `harbor_cloud revoke "$(review_agent whoami | harbor_field grantId)"`。

`--evidence` 最多指定 16 个同分支的已结束原生任务。它不会开放原始日志、执行参数、视频、其他任务或设备控制。每份分享工件上限 10 MiB。截图和 SDK 字段可能包含业务数据，授权前先审阅。要让 Agent 修改代码，建议在它自己的分支上执行原生任务，然后同时给该分支授予编辑和反馈权限。

### 在断网容器执行命令

断网容器也能直接验证指定文件。下例只运行操作者给出的 Python 命令，结果作为工件留存。没有任何步骤会自动把工件写回源码。

```sh
linuxJob=$(harbor_cloud submit film --at "$revision" --spec - <<'JSON' | harbor_field jobId
{
  "kind":"exec",
  "argv":["python","-c","from pathlib import Path; import hashlib; Path('coast.sha256').write_text(hashlib.sha256(Path('Media/Coast.mp4').read_bytes()).hexdigest())"],
  "outputs":["coast.sha256"],
  "size":"small",
  "timeout":60
}
JSON
)
harbor_cloud work "$linuxJob" --at "$revision"
harbor_cloud artifact "$linuxJob" coast.sha256 --out ./coast.sha256
```

`small` 为 1 个 vCPU、384 MiB，`medium` 为 2 个 vCPU、1 GiB。`outputs` 最多声明 64 个文件，每份任务工件合计最多 32 MiB。项目里的敏感文件和命令输出可能进入历史记录，上传前应检查。

### Cutleaf 双端验收

先按[实验室说明](touchrig.md)准备 FFmpeg 和移动工具链。工作区根目录须对应 `examples/Cutleaf`。默认验收覆盖两端编辑、导出、下载、解码和 TouchRig 状态。将 `transfer` 设为 `true` 会让两端分别把导出文件导入另一台模拟设备，并验证重复请求只返回原回执。首次准备照片库可能需要数分钟。

```sh
paired=$(harbor_cloud submit film --at "$revision" --request-id "paired-$revision" \
  --spec '{"kind":"cutleaf","profile":"xcode","transfer":false}' | harbor_field jobId)
harbor_cloud work "$paired" --at "$revision"
harbor_cloud events "$paired"
harbor_cloud result "$paired"
harbor_cloud review "$paired" --out ./film-review
```

`review` 核对两份视频、截图和 JSON 工件的摘要以及任务号、版本号和尝试次数。它只读取原始输入版本。打开 `film-review/index.html` 即可离线对照原片和两份输出。`verified` 专用于这套宿主验收。它和各自运行工程原生测试的 `ios`、`android` 任务分别保留回执。

要进一步验收双向导入和重复请求，可另开任务。保留基础验收的版本与证据，方便区别导出问题和设备导入问题。

```sh
transferJob=$(harbor_cloud submit film --at "$revision" --request-id "transfer-$revision" \
  --spec '{"kind":"cutleaf","profile":"xcode","transfer":true}' | harbor_field jobId)
harbor_cloud work "$transferJob" --at "$revision"
harbor_cloud result "$transferJob"
```

仅对 `transfer=true` 的双端任务，Worker 在两份成片通过校验、iOS 成片成功传到 Android 后，结束本次 iOS 界面测试会话。它会核对设备归属，重启同一台临时模拟器并预先打开“照片”，然后第一次导入 Android 成片。重启保留设备数据。普通实验室和其他模拟器不受影响。

如果返回 `MEDIA_UNCONFIRMED`，不能从超时推断文件一定没有写入。不要在同一设备上重复导入。`UI_NO_RECEIPT` 同样表示某次界面操作的结果未知，先检查返回的阶段。双端下载已通过时，`blocked` 任务仍可用 `artifact` 单独取回已保存的工件用于诊断，但不会通过 `review` 或 `--require-job`。需要重测时换一个 `--request-id` 提交新任务，由 Worker 创建全新的临时设备。

## 6. 持续调度与恢复

`cloud workers` 列出曾经登记的 Worker 及其最近联系时间。`online` 要求上次领取或轮询时使用的授权仍有效，并且最近 10 秒内有联系或仍有生效中的租约。`cloud status` 只显示在线名称。缩容后旧 Worker 留在登记表里，重新授权的同名进程需要先轮询才会上线。检查任务占用时，还应查看 `jobId` 与 `expires`。撤销授权不会提前释放在途任务的租约。每个 Worker 名字对应一个执行槽，不同进程要用不同名字。宿主按需连接，服务不会通过 SSH 登录机器。

```sh
harbor_cloud grant-worker --name film --at "$revision" --kind ios --kind android --kind harmony \
  --worker mac-01 --ttl 3600 --out "$grants/mac.json"
harbor_cloud --profile "$grants/mac.json" worker
```

上例让一个可信进程串行领取此版本的三种任务。还可以给每个平台分别发放一种 `--kind`，使用不同的 Worker 名字并行处理。若只允许一个任务，使用 `grant-worker JOB_ID --worker mac-02 --out FILE`，然后在目标机器执行 `./scripts/cloud --profile FILE worker --once`。`--once` 只尝试一次，未命中时返回空任务。常驻模式会持续轮询，按 Ctrl-C 时让在途任务完成清理。新版本需要单独授权。

- `submit --priority` 支持 −100 到 100，同等优先级按入队顺序分配，过期重试排到同级末尾。`--attempts` 为 1 到 10，默认 3。提交必须指定当前 HEAD。响应丢失时，用同一授权、同一 `--request-id` 和相同参数重发可取回原任务，即使分支已前进。参数变化时须更换标识。
- `queued → running → completed / verified / failed / blocked`。只有租约过期会重新排队，到达尝试上限记为 `blocked`。Worker 默认租约 30 秒，`grant-worker --lease-seconds` 可选 5 到 300 秒。下载、执行和设备清理期间持续续租。交回时服务端同时校验 Worker 身份、租约、输入版本与工件。回执提交后只能重复确认相同结果。
- `cloud cancel JOB_ID` 会使任务作废并拒绝旧结果。已经启动的原生工具可能仍在清理。执行可能发生多次，成功结果只发布一次。`cloud events JOB_ID` 显示各次分配与到期。`cloud wait JOB_ID --timeout 300` 会等待终态，失败或取消退出码为 1，阻塞或等待超时为 3。单独的 `job` 和 `result` 可取回原始状态。
- `current=false` 表示分支已经前进。旧回执仍然有效，但不能证明新 HEAD 通过。使用 `--require-job` 合并时会拒绝错分支、错版本或未通过的记录。`STOP_INCOMPLETE` 时先检查本机 `/tmp/sh-native-任务号前12位-*/`、`/tmp/sh-hm-任务号前12位-*/harmony/emulator.json` 或 `/tmp/sh-cutleaf-*/lab/state.json` 下的所有权记录，核对版本和设备身份后再单独回收。

## 7. 换一套 Docker 部署后继续开发

可以边运行边备份。下面把协调服务的数据复制到本机第二个独立数据卷，以另一个端口启动。只在可信的 Docker 宿主执行，`backup` 和 `restore` 都不通过远程 API 开放。

使用 Lima 时，如果希望两个卷放在同一台 Linux 虚拟机，先将 `SIMHARBOR_ENGINE_HOME` 设为原安装的实际引擎根目录。独立安装通常是 `$HOME/.simharbor-cloud`，已有绑定以 `engine.json` 的 `root` 为准。未指定时新的配置目录会单独准备一台虚拟机。选择不同端口并确认路径足够短。

```sh
backupDir=$(mktemp -d)
archive="$backupDir/team.simharbor-backup.gz"
checksum=$(harbor_cloud backup --out "$archive" | harbor_field sha256)
recovery=$(mktemp -d "$HOME/.simharbor-recovery.XXXXXX")
(
  set -e
  export SIMHARBOR_CLOUD_HOME="$recovery"
  harbor_cloud restore --from "$archive" --sha256 "$checksum" --port 7430
  harbor_cloud up --workers 0
  harbor_cloud status film
  harbor_cloud history film
  harbor_cloud jobs film
  harbor_cloud review "$paired" --out "$backupDir/recovered-review"
  harbor_cloud down
)
```

生产迁移时，先停止向旧环境提交任务并等待在途工作结束。将备份放进受保护的持久存储，通过可信渠道核对 SHA-256，再在目标机器上执行 `restore` 和 `up`。确认服务可用后重新签发授权，最后切换客户端地址。示例中的临时目录只用于本机演练。上面最后一条 `down` 只停止副本，保留数据卷。要继续使用副本，保管好 `$recovery` 并在同一个 `SIMHARBOR_CLOUD_HOME` 下重新 `up`。

- 备份使用单次 SQLite 读事务，保留对象、版本、分支、合并祖先、任务、事件和工件。恢复前检查文件权限、指定的摘要和目标部署，导入时校验格式、每个对象的摘要、引用关系与记录计数。恢复只写全新的卷，完成后保持停机，直到显式 `up`。
- 原有的 Owner、Agent、Worker 凭据及租约密钥不随备份迁移。原有运行记录保留 Worker 名称。尚有尝试次数的在途任务在副本中记为 `restored` 并重新排队，已用完次数的记为 `blocked`。新副本无权终止原服务上的任务。不要从两个环境同时执行会产生外部副作用的工作。
- 备份是未加密的 gzip 文件，包含所有项目源码和历史工件。使用项目外的私有目录，文件归当前用户且权限为 `0600`，仅恢复可信来源的备份。`*.simharbor-backup.gz` 默认排除在源码导入之外。

## 8. 迁移到云服务器前的边界

[协调服务](../simharbor/cloud_server.py)使用 `POST /v1/rpc` 和 `POST /v1/objects/<sha256>`，通过 `Authorization: Bearer …` 鉴权。读取源码和工件也需要权限。客户端默认不跟随重定向。`cloud up` 向 Docker 发送一组明确列出的服务文件，用户源码只通过对象接口上传。只有协调容器挂载 `/data` 数据卷，每个检查 Worker 只读自己的 `/profile` 卷。两种容器均以非 root 用户运行。

现阶段在一台 Mac 上通过容器网络和 HTTP 验证服务拆分及跨卷恢复，每套部署使用单个协调服务和 SQLite 命名卷。没有在外部云服务器上运行。迁移时先保留单写者和持久磁盘，接入私网 TLS 入口和远端 Worker。客户端支持 HTTPS 服务地址。多租户还需要身份管理、配额、审计、加密、清理策略及一次性原生构建环境。当前原生 Worker 以可信 Mac 为执行宿主。三端共享队列，鸿蒙另有[直接操作工具](harmony.md)。

`./scripts/cloud down` 不会撤销手工发放的 Agent 或外部 Worker 授权，使用 `revoke` 或设置较短的有效期。凭据、源码、构建脚本和截图按[安全边界](../SECURITY.md)管理。
