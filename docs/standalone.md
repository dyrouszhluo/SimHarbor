# 从一份源码独立运行 SimHarbor

在 Linux 或 macOS 上解压完整源码，进入包含 `scripts/`、`simharbor/` 和 `deploy/` 的目录。准备 Python 3.9 或更高版本。工作区、分支合并和检查任务只需要本机容器引擎，无需 Codex、外部账号、模型密钥、其他 Git 仓库或手机。TouchRig 源码随仓库提供。

**没有服务也能先试。** 用 [PocketStart](sandbox-project.md) 创建应用、同步资源和检查待发布清单。用[系统动画示例](system-motion.md)里的采样文件离线生成 Swift、Kotlin、TypeScript 函数和复验报告。这两步都不需要容器。安装原生 SDK 后可在本机运行 `./scripts/system-motion` 做独立的模拟器实测。

## 生成可搬走的源码包

如果已经拿到完整源码包，可直接跳到[首次启动](#首次启动)。仓库维护者在 Git 工作目录执行以下命令。打包默认读取 `HEAD`，不带尚未提交的文件。可用 `--ref` 指定完整的 Git 提交或树对象 ID。

```sh
bundle=$(mktemp -d)
./scripts/package-sandbox --out "$bundle/SimHarbor.tar.gz"
tar -xzf "$bundle/SimHarbor.tar.gz" -C "$bundle"
cd "$bundle/SimHarbor"
./scripts/sandbox doctor
```

脚本输出 `tree`、`sha256` 和 `bytes`，拒绝覆盖现有文件。将压缩包移到另一台机器后，请用 `shasum -a 256` 或 `sha256sum` 核对从可信渠道取得的摘要。解压目录无须 Git 也能运行工作区命令。打包只包含提交的源码、模板、示例、TouchRig 和文档。SDK、模拟器、私有配置、原有工作区和镜像缓存另行准备。迁移项目历史用[备份与恢复](cloud.md#7-换一套-docker-部署后继续开发)。

## 首次启动

- **Linux** 使用 PATH 上的 Docker CLI 和本地 Docker 服务。先安装 Docker 并启动服务。
- **Mac** 默认通过 `scripts/isolated` 配置专用 Lima 虚拟机。首次启动需要联网下载固定版本的工具和 Linux 依赖，可能耗时数分钟。已有本机 Docker 的 Mac 可以在以下命令前执行 `export SIMHARBOR_CLOUD_ENGINE=docker`。后续操作请保持同一引擎。

在同一个终端中运行以下命令。

```sh
./scripts/sandbox doctor
./scripts/sandbox up --workers 2
./scripts/sandbox status
./scripts/sandbox smoke
```

`doctor` 只检查文件、执行权限和 JDK 版本文件。加 `--json` 可读取结构化报告。退出码 0 表示基础文件齐全，3 表示缺少必要条件。它不会连接 Docker、启动虚拟机、探测设备、安装工具、接受协议或读取连接凭据。可选 SDK 缺失不影响基础服务。实际连通性由 `status` 和 `smoke` 验证。也可直接用 `python3 -B scripts/sandbox doctor` 调用脚本。

默认地址为 `http://127.0.0.1:7429`。首次启动可以用 `up --port 7430` 改端口。默认启动两个常驻检查 Worker，`--workers` 可选 0 到 8。冒烟测试至少需要一个 Worker。看到 `"passed": true` 表明两个客户端分别修改和检查了独立分支，校验了产物、合并和冲突处理。脚本会撤销两个临时授权，保留四个工作区和两条任务记录。测试不会构建或启动移动应用。

验证后可继续按[工作区操作指南](cloud.md)导入自己的项目。升级源码时，先等待在途任务结束，做好备份，再从新目录执行 `up` 更新服务和检查 Worker。服务用完后执行以下命令。

```sh
./scripts/sandbox down
```

`down` 移除部署容器、检查凭据卷和网络，保留工作区数据卷和引擎。再次 `up` 可继续原来的工作。首次部署和重建时可能需要拉取基础镜像。断网前应在目标主机上完整完成一次启动和冒烟测试。已缓存的镜像、Gradle 依赖、SDK 和模拟器镜像不会被打进源码包。

## 将不同安装分开

默认配置目录为 `~/.simharbor-cloud`。独立入口固定使用所选目录中的 `owner.json`，忽略远程客户端变量 `SIMHARBOR_CLOUD_PROFILE`。请保管此文件，不要提交、上传或转发。目录权限应为 `0700`。使用远程授权时请直接运行 `./scripts/cloud --profile <文件> ...`。

如需新建第二套环境，在新终端中选择未使用的短路径和端口，再执行以下命令。下次管理该环境时沿用这两个变量。Mac 新安装默认在 `SIMHARBOR_CLOUD_HOME` 内建自己的 Lima。`SIMHARBOR_ENGINE_HOME` 可以显式选用已有引擎。只有尚未绑定引擎的旧安装才会查找原有共享虚拟机。程序在 `engine.json` 中记录首次连接的 Docker ID，防止切换目录后误用别的卷。参阅[选择引擎和关机](engine.md)。

```sh
export SIMHARBOR_CLOUD_HOME="$HOME/.simharbor-demo"
export SIMHARBOR_ENGINE_HOME="$SIMHARBOR_CLOUD_HOME"
./scripts/sandbox up --port 7430 --workers 2
./scripts/sandbox smoke
./scripts/sandbox down
```

## 可选的原生应用任务

原生 Worker 在受信任的 Mac 上执行项目构建脚本，须由操作者审查源码并授权指定版本。基础服务的检查 Worker 不执行这些脚本。各厂商工具和镜像需自行获取并按适用条款使用。参阅[安全边界](../SECURITY.md)。

| 能力 | 准备工作 |
| --- | --- |
| iOS | 安装完整 Xcode 和 iOS 17 或更新的模拟器运行时，阅读并按需接受许可。非默认位置可用 `DEVELOPER_DIR` 指向 Xcode 的 `Contents/Developer`。LLDB 调试还需可用的 `lldb-dap`。 |
| Android | 准备 JDK 17+、Gradle 8.11.1、API 35 SDK 和匹配架构的模拟器镜像。Apple Silicon 用户阅读 Google 的条款并下载命令行工具后，可运行 `./scripts/android-setup /path/to/tools.zip`。已有安装可设置 `JAVA_HOME`、`ANDROID_HOME` 和 PATH。见 [Android 安装与离线构建](android.md)。 |
| HarmonyOS | 按[官方工具安装指引和本机配置](harmony.md)准备 Command Line Tools、SDK、Hvigor、HDC、Emulator、匹配的手机镜像和 JDK。安装应用依赖时还需 ohpm。 |
| 视频解码与验收 | 安装 FFmpeg 和 ffprobe，或在 Apple Silicon 上运行 `./scripts/setup-media`。 |
| TouchRig | 用 `./scripts/check-touchrig` 离线核验随附版本。应用端还需集成对应的 Debug SDK，见 [TouchRig](touchrig.md)。 |

HarmonyOS Worker 依次检查移动工具目录下的 `harmony/`、`harmony-6.1.1/` 和云端配置目录下的 `toolchains/harmony-6.1.1/`，查找 `command-line-tools/`、`images/` 和本机用户拥有的 `profile/`。因此可以在切换 `SIMHARBOR_CLOUD_HOME` 后继续使用原来的 `SIMHARBOR_MOBILE_TOOLS`。未设置 `JAVA_HOME` 时可使用移动工具目录里的 `android/jdk/Contents/Home`。也可在执行原生任务的终端内显式指定位置。

```sh
export SIMHARBOR_HARMONY_TOOLS="/path/to/command-line-tools"
export SIMHARBOR_HARMONY_IMAGE_ROOT="/path/to/images"
./scripts/sandbox doctor
```

显式设置 `SIMHARBOR_HARMONY_TOOLS` 后，Worker 只在该工具根目录中查找模拟器。如果模拟器另外安装在 DevEco Studio 中，还需设置 `HARMONY_EMULATOR`，指向实际的 `Emulator` 可执行文件。PocketStart 和 Cutleaf 均使用 `installDeps:true`，需要 `ohpm`。

镜像根目录应直接包含 `system-image/`。默认版本为 `HarmonyOS 6.1.1(24)`，其他版本可设置 `SIMHARBOR_HARMONY_VERSION`。需要隔离工具配置时，用 `SIMHARBOR_HARMONY_PROFILE` 指定 Worker 的私有 HOME。仅在 Emulator 要求显示窗口且本机允许时设置 `SIMHARBOR_HARMONY_WINDOW=1`。仅在专用本机模拟器上测试受信任的未签名 Debug HAP 时设置 `SIMHARBOR_HARMONY_UNSIGNED=1`。

## 跨版本复用移动工具链

例如，先把工具安装在自己的 Mac 上，再下载新版 SimHarbor。每次在源码根目录运行下面两行，检查新版本能否找到上次准备的工具。

```sh
export SIMHARBOR_MOBILE_TOOLS="$HOME/.simharbor-cloud/toolchains"
./scripts/sandbox doctor
```

首次安装前也要设置该变量。使用自己控制的绝对路径，放在应用工程之外。已有安装可以直接指向原来的 `.tools` 目录。未设置时仍使用当前源码下的 `.tools`。切换目录不会自动复制 SDK，也不会安装缺失的依赖。

| 目录内的相对位置 | 如何准备 |
| --- | --- |
| `android/sdk`、`android/jdk/Contents/Home`、`android/gradle-8.11.1` | 按 [Android 指引](android.md)安装。显式设置的 `ANDROID_HOME` 和 `JAVA_HOME` 优先。 |
| `android/gradle-home`、`android/offline-maven` | Gradle 缓存需要可写，或用 `GRADLE_USER_HOME` 另选。联网编译和单测通过后用 `./scripts/android-offline` 生成依赖快照。 |
| `media`、`bin/bazelisk` | 可选的 `./scripts/setup-media` 和 `./scripts/setup-bazelisk`。已指定的 FFmpeg、ffprobe 和 PATH 上的 Bazel 命令优先。 |
| `harmony/command-line-tools`、`harmony/images` | 按前述许可和安装流程准备。也可保留已有的 `toolchains/harmony-6.1.1`，或分别指定工具和镜像。 |

诊断只确认离线目录存在，内容能否满足应用依赖需要实际构建。已有的 TouchRig 源码、Gradle 初始化脚本和模板始终随当前源码版本一起使用。工作区数据、Lima 和 Docker 引擎的选择仍遵循[部署配置](engine.md)。使用只读源码目录时，请将待编辑的项目、缓存和 `--out` 放在可写位置。

## 从零开发一个三端应用

先运行 `up`，下面的命令均在同一仓库根目录执行。此例使用仓库自带的空白模板。创建时生成 `sandbox.json`。请先查看 `plan.json` 和源码，确认可以交给服务。需要更改应用名或只运行部分平台时，见[本地项目指南](sandbox-project.md)。

```sh
demo="$(mktemp -d)"
./scripts/sandbox new "$demo/PocketStart" --name PocketStart
./scripts/sandbox check -p "$demo/PocketStart" --files > "$demo/plan.json"
digest="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["digest"])' < "$demo/plan.json")"
./scripts/sandbox run -p "$demo/PocketStart" --expect "$digest" --out "$demo/first" \
  --allow-harmony-window --allow-unsigned-emulator
```

三个原生壳使用同一份本地网页。任务先进入调试器，读取调用栈，恢复并分离，然后等待 Start，点击一次，确认 Ready。只跑 iOS 时请在 `check` 和 `run` 中都加入 `--platform ios`，移除鸿蒙选项。仅启用需要的鸿蒙选项。首次启动该版本的 Emulator 前请按厂商流程自行阅读与接受适用协议，SimHarbor 不代为接受。

用浏览器打开 `$demo/first/index.html`。每台设备的 `receipt.json`、`screen.png` 和可选的 `debug.json`、`touchrig.json` 放在各自子目录。`completed` 表示任务声明的步骤通过，未请求的测试和调试不会计分。没有提供 `steps` 的启动检查不能证明具体功能可用。想验证跨端音画一致性，请运行[完整原生剪辑案例](mobile-workers.md)。

下一轮可以先编辑模板的共享页面，再执行 `./scripts/sandbox sync -p "$demo/PocketStart"`。重新运行上面生成 `plan.json` 和 `digest` 的两条命令。若界面文字或操作变化，记得同步修改对应任务中的断言。复制上面的 `run` 命令，将输出目录换成 `"$demo/second"`。

## 接入已有项目

只需要接入 Android 时，先确认工程根目录下的 `settings.gradle` 或 `settings.gradle.kts`、应用模块名和 Debug application ID。下面使用 `mobile` 模块，预期应用首页有唯一的 `start` 控件，点击后状态显示 Ready。替换路径、包名和断言以匹配自己的工程。

```sh
testdir="$(mktemp -d)"
cat > "$testdir/job.json" <<'JSON'
{
  "kind": "android",
  "module": "mobile",
  "package": "dev.example.app",
  "debug": true,
  "steps": [
    {"op":"ui.wait","args":{"target":"start","timeoutMs":30000}},
    {"op":"ui.tap","args":{"target":"start"}},
    {"op":"ui.wait","args":{"label":"Ready","timeoutMs":15000}}
  ]
}
JSON
./scripts/sandbox run --project /path/to/GradleRoot --spec "$testdir/job.json" \
  --exclude 'private/**' --keep-failure-log --out "$testdir/report"
```

`--project` 将筛选后的项目作为新工作区保存。导入前检查普通文件名下的私密内容，排除真实账号、密钥、签名材料和敏感媒体。可重复传 `--exclude`。将输出放在待测项目之外，`--out` 指向尚未存在的目录。

| 项目 | 任务文件中的选择 |
| --- | --- |
| iOS | 配好可构建的共享 scheme 和 [SimHarbor 配置](onboarding.md)。`profile` 可选 `xcode` 或 `bazel`。`test:true` 需要测试目标，Bazel 工程需声明测试标签。参考 [iOS 任务](../examples/cloud/ios-starter.json)。 |
| Android | `package` 指安装后的应用 ID。`module` 默认 `app`，支持单层模块名，无需前导冒号。`test:true` 运行 `testDebugUnitTest`。`offline:true` 或 `--offline` 要求本机已有兼容的 Maven 快照。参考 [Android 任务](../examples/cloud/android-starter.json)。 |
| HarmonyOS | 受信任的 Stage 工程。`package` 为 bundleName，`module` 默认 `entry`，`ability` 默认 `EntryAbility`。`installDeps:true` 在根目录和模块目录执行 ohpm。使用 HDC 和 UITest 检查应用，没有通用 TouchRig 或原生单测开关。参考[鸿蒙任务](../examples/cloud/harmony-starter.json)。 |
| 所有平台 | 工程不在仓库根时指定 `subdir`。`debug:true` 进行一次调试器观察。`steps` 至多 32 个 `ui.wait`、`ui.tap` 和 `ui.check` 操作，最后一步必须是断言。优先选用唯一的稳定控件 ID。`touchrig:true` 仅适用于已接入 Debug SDK 的 iOS 和 Android 应用。 |

通用调试任务读取一次栈并恢复。指定业务断点的例子见 [Cutleaf](mobile-workers.md)。iOS 交互式 LLDB 另见[调试协议](protocol.md)。普通任务不接受设备序列号、任意 shell 命令或调试器求值表达式。

修改已有项目时，复用同一个工作区可以追踪修复前后两个版本。先从回执取出 `workspace` 和 `revision`，把下一次提交建立在该版本上。也可以交给其他 Agent [按文件授权编辑](cloud.md#3-每个-agent-分配独立权限)。

```sh
./scripts/cloud push "$workspace" -p /path/to/GradleRoot --base "$revision" --exclude 'private/**'
./scripts/cloud status "$workspace"
# 审查修改后将新的版本号赋给 approved
./scripts/sandbox run --workspace "$workspace" --at "$approved" \
  --spec "$testdir/job.json" --out "$testdir/second"
```

## 验证三端剪辑应用

在下方恢复示例的 `cutleaf` 命令上追加 `--crop 4:5 --look amber`，可测有颜色的成片。默认 `--crop 1:1 --look mono` 保留最早的方形黑白流程。另有 `16:9`、`4:3` 和 `9:16`。预览、断点、成片、逐帧偏差和音轨数据都在生成的 `index.html` 中。查看 [Cutleaf 开发教程](../examples/Cutleaf/SAMPLE.md)，了解三个 Agent 如何分支写代码、用真实设备复查和[重跑一组画幅](../examples/Cutleaf/SAMPLE.md#一次复测五种画幅)。

## 恢复中断的运行

提交一个批次时，服务器在同一事务里校验全部平台、当前 HEAD 和任务参数。一个平台提交失败会回滚整批。三个原生 Worker 使用各自的进程、工作副本和设备。构建缓存按当前操作者的信任域复用。

### 选择设备并发数

`run` 和 `cutleaf` 默认允许三台设备，错开冷启动。Mac 同时运行其他应用或模拟器时可以传 `--device-limit 2`，内存紧张时用 `--device-limit 1`。例如运行以下命令。

```sh
trial=$(mktemp -d)
./scripts/sandbox cutleaf --device-limit 1 --out "$trial/review" \
  --allow-harmony-window --allow-unsigned-emulator
```

这个设置限制同时占用设备的本机 Worker 数量。iOS 在准备模拟器之前申请名额，Android 和鸿蒙在编译后申请。每个 Worker 一直持有名额到回收流程结束。退回单台设备后仍可并行领取任务和编译。默认冷启动也会彼此错开，资源充足时可以用 `--parallel-boots` 允许同时开机，设备总数仍受限制。

同一 `SIMHARBOR_CLOUD_HOME` 下的并发命令应使用相同的上限。名额由本机进程锁管理，各命令只申请自己上限内的名额。其他安装、手动启动的模拟器和失去控制的残留进程不计入此限制。它与 `up --workers` 的检查进程数无关。设备名额最多等 60 分钟，冷启动锁最多等 15 分钟。等待期间 Worker 持续续约，发现租约已失效便退出。

### 查看进度和重放

终端的标准错误流显示 `batch`、工作区、固定版本、各端任务号及进入构建、调试、验收、清理等阶段的时间。标准输出是单份 JSON。用另一个终端查询进度。

先看 `phase`。只有 `running` 时，`lastStage` 才表示当前尝试最近上报的进度。`device_wait` 表示正在等设备名额，`boot_wait` 表示正在等另一台设备完成冷启动。取得锁后回到 `device`。等待计入任务耗时，可以用 `cloud events` 里的两个阶段时间计算。若租约到期、任务重新变成 `queued`，按下文重放原批次。

```sh
./scripts/sandbox status --recent 5
./scripts/sandbox status --batch-id "$batch"
./scripts/cloud events "$job"
./scripts/cloud result "$job"
```

若客户端意外退出或取回工件时断线，使用相同的工作区、版本、批次 ID、任务文件和选项执行。更换输出目录可保留上次已发布的结果。

```sh
./scripts/sandbox run --workspace "$workspace" --at "$revision" --batch-id "$batch" \
  --spec "$testdir/job.json" --out "$testdir/recovered"
```

- `queued` 会启动 Worker。`running` 继续由原 Worker 处理。请检查租约和正在清理的设备，等待其完成。`completed` 或 `verified` 会直接取回并校验工件。重放时若更改平台集合或任务内容会收到 `REQUEST_CONFLICT`。
- `failed`、`blocked` 或 `cancelled` 保留原判定。检查 `error`、`stage`、`failedStep`，以及可能返回的 `locations` 和 `debugAction`。只有获得相应源码读取权限的 Agent 才能看到编译位置。修复后去掉 `--batch-id` 提交新的批次。若修改了源码，先审核新 HEAD 并更新 `--at`。`current:false` 表示这份结果对应历史版本。
- 加上 `--keep-failure-log` 可在失败时把部分编译诊断保留到 `$SIMHARBOR_CLOUD_HOME/diagnostics/任务号-尝试次数.json`，权限为 `0600`。默认关闭，诊断可能含源码位置和编译片段。协调服务的任务回执不包含此文件。排查完成后由操作者自行清理。
- `STOP_INCOMPLETE` 表示未能证实设备已经回收。检查与任务号前 12 位对应的 `/tmp/sh-native-前缀-*/` 或 `/tmp/sh-hm-前缀-*/harmony/emulator.json`。先核对原启动器、设备 UUID 和实例目录，避免操作同名设备。保留所有权记录直至确认关机。不要对其他项目的模拟器执行批量停止或删除。

需要撤销某个任务时，先从 `status --batch-id` 核对平台和任务号，把任务号赋给 `job`，再明确选择本机所有者配置。

```sh
./scripts/cloud --profile "${SIMHARBOR_CLOUD_HOME:-$HOME/.simharbor-cloud}/owner.json" cancel "$job"
```

取消使该任务的租约失效，批次中其他平台继续运行。Worker 在排队期间检测到失效会退出。对于已经在操作设备的任务，请继续核对回收状态。[取消实测](mobile-workers.md#取消等待设备的任务)

查看[存储备份和恢复](cloud.md#7-换一套-docker-部署后继续开发)可以将工作区迁移至新部署。恢复的环境需要重新授权，SDK、签名环境、Lima 镜像和编译缓存需要在目标主机另行准备。
