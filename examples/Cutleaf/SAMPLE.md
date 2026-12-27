# 用 AI 和 SimHarbor 开发三端视频剪辑应用 Cutleaf

拿一条八秒的海岸短片，在第四秒切开，去掉最后半秒，裁成适合信息流的 4:5，加黑白滤镜，再以两倍速导出。iOS、Android 和 HarmonyOS 应该在哪里分割，应该输出多大的视频，音轨有没有提前？这篇教程给出一次实际开发的代码、操作和验收方法。

[直接看成片](#不启动模拟器先看一次验收) · [运行一轮](#先拿到三个真实的-mp4) · [从空项目开始](#从空项目开始) · [分工和合并](#三个-agent-怎样协作) · [实现](#三个编辑器怎样得到同一条时间线) · [验收标准](#怎样判断三端一致) · [复测五种画幅](#一次复测五种画幅) · [双向复剪](#在另一端接着剪) · [实测记录](../../docs/measurements/cutleaf-canvas.json)

![在三台临时手机上依次切换五种画幅，撤销再重做，最终选中 4:5](../../docs/images/cutleaf-canvas.png)

图中是实际应用截图。从左到右分别是 SwiftUI、Android View 和 ArkUI。观察灯塔和帆船的位置、播放头、时间线、工具栏和高亮画幅。系统状态栏、操作入口和控件间距仍有差异。

## 不启动模拟器先看一次验收

[![离线页暂停在第 1.5 秒，可在三条成片下方看到亮度和 RGB 差异](../../docs/images/cutleaf-amber.png)](../cloud/replay/index.html)

仓库里保存了一次真实的 [4:5 Amber 录制结果](../cloud/replay/index.html)。GitHub 的文件页只显示 HTML 源码。请克隆或解压整个仓库，从根目录操作。用本地浏览器打开页面就能看，不依赖 Docker、账号或网络。

```sh
open examples/cloud/replay/index.html    # macOS，其他系统可直接双击文件
python3 -m examples.cloud.recheck        # Python 3.9+，检查文件、断点和项目状态
python3 -m examples.cloud.recheck --decode   # 另需 FFmpeg 和 ffprobe
```

1. 先看原片，再拖动三端成片。从静音切到单独一条音轨，听同一段海浪。选择「2× 剪辑」，观察两段缩略图和画面色温。
2. 点一条 RGB 差异曲线，定位到两端差异最大的那一帧。用上一帧、下一帧查看附近画面。页面按三条媒体时间戳共同覆盖的区间定位，避免在边界上落入前一帧。
3. 展开「查看逐项检查与运行证据」，跟着链接查看每个平台的 `debug.json`、状态记录和原始成片。对照 [comparison.json](../cloud/replay/comparison.json) 的 SHA-256。每端有一条视频、三张屏幕截图、一个状态文件和一个断点文件。
4. `recheck` 核对这 18 个文件与记录是否相符。`--decode` 会从头解码视频、截图和声音，用与 Worker 报告相同的规则重新判定。不同解码器的舍入可能略有不同。这两条命令都不会运行手机，也不能证明当前工作树已通过设备测试。

想知道当前工程和录制版有无变化，可再运行 `python3 -m examples.cloud.recheck --sources`。它对 `ios`、`android`、`harmony`、`Tests` 和 `Media` 五个目录按 Workspace 的导入规则取清单，比较相对路径、内容摘要、大小和可执行位。录制版有 136 个文件。修改代码或给应用增加未被排除的文件后，`sourcesMatch` 会变为 `false`，退出码为 1。更新教程不会改变这项检查。该摘要不涵盖宿主、工具链和原生构建缓存。

下一节在自己的机器上重跑剪辑。为方便第一次排查，它先用黑白预设。想复现上面的彩色版本，见[调色验收](#一次看见偏色的回归)。

## 先拿到三个真实的 MP4

### 分清各自负责的事

| 角色 | 这次由谁承担 | 可以做什么 |
| --- | --- | --- |
| 编码 Agent | 三个 Astra Agent，按平台分工 | 阅读指定源码、修改自己的分支、排队检查、回报版本号和证据 |
| 协调服务 | 本机 Docker，Mac 可用独立 Lima 虚拟机 | 保存文件对象、版本、授权、队列和作业回执，运行源码检查 |
| 操作者 | 持有 owner 凭据的宿主 | 审计完整差异、选择运行版本、分配设备、核对断点和媒体，再决定合并 |
| 原生 Worker | Mac 上三个按需启动的进程 | 取回同一版本，编译、安装、启动临时设备、调试、驱动真实控件、取回文件并回收设备 |
| 独立验收 | 宿主的 FFmpeg、ffprobe 和 SimHarbor | 校验来源和摘要，重新解码三份成片，逐帧、逐轨比较并生成离线报告 |

只复测成品时，无需安装任何编码 Agent、启动 Codex GUI、配置模型密钥或另行克隆 TouchRig。操作者可以用其他模型，通过同一套 CLI 或 stdio MCP 交互。Docker 可以单独在 Linux 运行。以下完整流程使用受信任的 Mac 和本地 SDK。原生构建脚本拥有宿主账号的权限，请先审查要执行的代码。

### 在仓库根目录操作

准备 Python 3.9+、可运行的 Docker 环境、Xcode 和 iOS 模拟器、LLDB、JDK 17、Gradle 8.11.1、Android API 35 模拟器、DevEco 命令行工具和手机镜像、FFmpeg 和 ffprobe。安装和许可说明见[独立部署](../../docs/standalone.md#可选的原生应用任务)。

这次实测用的是 Apple Silicon Mac，macOS 27.2.1，Python 3.9.6。Docker Engine 29.5.2 在本地虚拟机里运行。iOS 用 Xcode 27.3（27C47）和 27.3 模拟器 SDK，Android 用 JDK 17.0.21.1、Gradle 8.11.1 和 API 35 系统镜像，鸿蒙用 6.1.1.125（API 24）SDK。Mac 解码工具是 FFmpeg 4.4 和 ffprobe 4.4.1。这份清单记录复现条件，其他版本可以按相同验收步骤验证。

先在一个终端里执行下列命令，后文继续使用 `$lab`。

```sh
lab="$(mktemp -d)"
./scripts/sandbox doctor
./scripts/sandbox up --workers 3
./scripts/sandbox smoke
```

`doctor` 检查文件和工具准备情况。`smoke` 让两个客户端在 Docker 服务里改代码、检查、合并并制造一次冲突。看到 `passed: true` 后，再启动移动端任务。这里的 `--workers 3` 指容器内的源码检查进程数。

下面两个鸿蒙选项分别同意显示本次模拟器窗口、在本次临时模拟器安装未签名 Debug HAP。只在已获授权的本地测试机上使用。已准备好 Android Maven 快照时可以追加 `--offline`，该选项仅约束 Android 的依赖解析。

```sh
./scripts/sandbox cutleaf --crop 4:5 --device-limit 2 \
  --allow-harmony-window --allow-unsigned-emulator \
  --out "$lab/feed" > "$lab/feed.json"
open "$lab/feed/index.html"
```

默认使用 Xcode。不传 `--crop` 时跑 1:1。`--device-limit 2` 允许最多两个原生设备会话同时占用名额，其他 Worker 仍可做准备工作。冷启动还有单独的排队锁。资源紧张时可改成 `1`。进度写到标准错误，结构化结果写到标准输出。每次使用新目录。

1. 在对照页切到变速界面，应看到 1.75× 和 `00:04.57`。再切到剪辑界面，检查两段素材、黑白缩略图、2× 和 `00:03.75`。
2. 播放三条成片，在 2 秒附近暂停，逐帧检查分割处。逐一选择三个端的声音。点击两端之间差异最大的帧，检查误差发生在海浪、边界还是整幅画面。
3. 在证据表找到三个 `split` 断点。若只有打开应用的截图，无法据此确认分割逻辑执行过。
4. 成片位于 `$lab/feed/{ios,android,harmony}/Cutleaf.mp4`。复制整个目录即可离线回看，目录里的 HTML 依赖相对路径。三个文件保留各自编码器的输出。

也可以让下一位 Agent 只读取 JSON。以下代码遇到任何一端缺失、尺寸不符或跨端比较失败都会返回非零。

```sh
python3 - "$lab/feed.json" <<'PY'
import json, sys
reply = json.load(open(sys.argv[1]))
assert reply["ok"], reply.get("error")
d = reply["data"]
assert d["crop"] == "4:5" and d["agreement"]["passed"]
print(d["workspace"], d["revision"], d["batchId"])
for os_name in ("ios", "android", "harmony"):
    p = d["platforms"][os_name]
    m = p["media"]
    assert p["passed"] and (m["width"], m["height"]) == (576, 720)
    assert p["debug"]["top"]["name"] == "split" and p["frames"]["count"] == 113
    print(os_name, p["jobId"], p["debug"]["top"], m["duration"], p["sha256"])
PY
```

## 从空项目开始

### 第一步，先跑通空壳

如果你刚安装好工具链，先用小工程验证从建项目到回收的路径。三个原生容器共用一个本地页面。改 `shared/index.html` 后，执行 `sync`、重新检查清单，再用新的摘要运行。这里的工程用于验证接入，Cutleaf 另有三个原生编辑器和渲染器。

```sh
./scripts/sandbox new "$lab/PocketStart" --name PocketStart
./scripts/sandbox check -p "$lab/PocketStart" --files > "$lab/plan.json"
python3 -m json.tool "$lab/plan.json"
```

审查文件列表和计划，再授权所见的这一版。

```sh
digest="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["digest"])' < "$lab/plan.json")"
./scripts/sandbox run -p "$lab/PocketStart" --expect "$digest" --device-limit 2 \
  --allow-harmony-window --allow-unsigned-emulator --out "$lab/start"
```

三端要启动、连接调试器、恢复、点击 Start 并等到 Ready。真实项目可以把 `-p` 指向已有工程，按平台传入 `--spec`。先用一个可以观察到的业务动作确认环境，详见[新项目与现有工程](../../docs/sandbox-project.md)。

### 第二步，冻结剪辑任务

Cutleaf 最早的 iOS 实验从一个 SwiftUI 占位界面开始。用下面的命令可以重新生成当时那种空工程，里面已有样片、构建配置、TouchRig 和测试。它还不会剪视频，第一次验收应在找不到 `time.duration` 时失败。

```sh
examples/Cutleaf/tools/seed-ios "$lab/BlankEdit"
./harbor up cutleaf-learning --project "$lab/BlankEdit" --mode copy --run
./harbor task cutleaf-learning "$lab/BlankEdit/Tasks/edit.json"
./harbor verify cutleaf-learning
```

模板会把 MotionLab 的三个模拟器探针与 TouchRig 一起固定下来，编辑器可以直接引用它们。`cutleaf-learning` 是独立的本机 iOS 沙盒名，请使用未占用的名字。检查 `./harbor context cutleaf-learning`，用 `./harbor connect cutleaf-learning --edit` 取得当前任务的 MCP 配置。把它交给允许编辑该任务的本地客户端。结束时如需保留成果，先执行 `./harbor deliver --help` 查看交付方式，再清理自己创建的临时副本。

[固定任务](Tests/ios-task.json)把核心动作和可写路径预先确定。Agent 只改 `App.swift`，按需新建编辑模型、渲染、时间线和检查器四个 Swift 文件。先建立能稳定显示片长的第一屏，再做分割、修剪和撤销，然后实现预览及导出。每一步可以反复编译和调试。正式的 `agent.verify` 会从干净状态重跑不可修改的场景。

[早期开发记录](../../docs/cutleaf.md)保留了空壳首轮失败、通过沙盒写入五个源文件、两轮共 30 条断言通过的过程。后续才逐步补上 Android、鸿蒙和跨端验证。下面复盘的是在这三个工程上继续开发画幅和调色功能的实操。

### 第三步，重放从空壳到成品的改动

想自己写就让 Agent 在上一节给出的权限内迭代。想核对完整闭环，可以在**刚跑完失败基线且尚未修改**的空工程上运行下列重放。脚本把仓库里的已完成源码当成 Agent 的输出，所有写入都通过沙盒，原始空工程保持不变。已有修改时不要执行。中途断开应先查看 `./harbor context cutleaf-learning` 和 `./harbor diff cutleaf-learning`。

```sh
python3 - "$lab/BlankEdit" <<'PY'
import json, subprocess, sys
from pathlib import Path

name = "cutleaf-learning"
blank, app = Path(sys.argv[1]), Path("examples/Cutleaf/ios")
def call(op, **args):
    res = subprocess.run(["./harbor", "call", name, op, "-"],
                         input=json.dumps(args), text=True,
                         stdout=subprocess.PIPE, check=True)
    return json.loads(res.stdout)["data"]

task = json.loads(subprocess.check_output(["./harbor", "context", name]))["data"]
spec = json.loads((app / "Tasks/edit.json").read_text())
if (task["name"] != "cutleaf" or task["phase"] != "failed" or task["edits"]
        or task["editable"] != spec["editable"] or task["creatable"] != spec["creatable"]):
    raise SystemExit("请使用刚跑完失败基线且尚未修改的 Cutleaf 空工程")
entry = "Sources/App.swift"
original = call("agent.read", path=entry)
if original["truncated"] or original["text"] != (blank / entry).read_text():
    raise SystemExit("占位文件已经变更，请先检查")
for path in spec["creatable"]:
    call("agent.create", path=path, text=(app / path).read_text())
call("agent.patch", path=entry, revision=original["revision"],
     before=original["text"], after=(app / entry).read_text())
PY
```

检查改动后再运行验收。只有状态为 `verified` 才交付源码。确认交付目录正确后，可以删除这次创建的设备和私有副本。

```sh
./harbor verify cutleaf-learning &&
  ./harbor deliver cutleaf-learning -o "$lab/Delivered"
```

保留交付结果，最后执行 `./harbor rm cutleaf-learning --discard` 清理本次练习。下一节使用独立的 Docker 工作区。

## 三个 Agent 怎样协作

### 先写共同的验收条件

第一次并行改动是补齐 1.75× 倍速。后来验收发现，方形导出已经通过，三个画幅菜单仍然不同。iOS 没有 4:3，Android 和鸿蒙没有 4:5。三端的 9:16 还分别会给出 406×720、720×1280 和 396×704。我们把问题写成同一条业务规则，再分别交给三个 Agent。

> 从同一版 Coast 工程开始，只改授权路径。三端共享的按钮按 16:9、1:1、9:16、4:3、4:5 排列。选择 4:3 后改成 4:5，撤销应回到 4:3，重做回到 4:5。片段、播放头、速度和总时长不得变化。预览、导出面板、运行时字段和真实 MP4 必须描述同一种画幅。只报告你实际做过的检查，返回修订号、检查作业号以及还需在设备验证的部分。

| Agent | 要读的实现 | 主要修改和独立检查 |
| --- | --- | --- |
| iOS | [Inspector.swift](ios/Sources/Inspector.swift)、[Editor.swift](ios/Sources/Editor.swift)、[Render.swift](ios/Sources/Render.swift) | 画幅枚举、窄屏换行、HD 竖屏、导出摘要和运行时字段。[XCUITest](ios/Tests/CutleafUITests.swift) 同时检查撤销和导出尺寸 |
| Android | [Project.java](android/app/src/main/java/dev/simharbor/cutleaf/Project.java)、[EditorActivity.java](android/app/src/main/java/dev/simharbor/cutleaf/EditorActivity.java)、[Media.java](android/app/src/main/java/dev/simharbor/cutleaf/Media.java) | 画幅卡片、比例图标、资源 ID 和 [Debug 观测](android/app/src/touchrig/kotlin/dev/simharbor/cutleaf/CutleafDebug.kt)。[JUnit](android/app/src/test/java/dev/simharbor/cutleaf/ProjectTest.java) 检查五种尺寸和不变的修剪范围 |
| HarmonyOS | [Index.ets](harmony/entry/src/main/ets/pages/Index.ets)、[Project.ets](harmony/entry/src/main/ets/editor/Project.ets)、[edits.h](harmony/entry/src/main/cpp/edits.h) | 预览比例、NV12 裁剪与插值、独立的 Y 和 UV 行步幅、主机像素测试和软件编码测试。调色阶段再把 ArkUI 和 C++ 分给两个独立分支 |

### 用 CLI 重放一次开发

以下练习保留 Git 工作树原样。需要含历史的克隆，起点为加入新画幅前的 [2dd308b](https://github.com/dyrouszhluo/SimHarbor/commit/2dd308bfec95372033ce766656d6e851873ee541)。用源码压缩包或浅克隆时可以直接运行上面的成品，或用自己的旧工程代替 `$lab/before`。演练用独立的 Workspace 名，重复执行时换新名字。

```sh
umask 077
mkdir "$lab/before" "$lab/access"
git archive 2dd308b:examples/Cutleaf | tar -xf - -C "$lab/before"
harbor_field() { python3 -c 'import json,sys; print(json.load(sys.stdin)["data"][sys.argv[1]])' "$1"; }
./scripts/cloud push edit-demo -p "$lab/before"
base="$(./scripts/cloud status edit-demo | harbor_field revision)"
for os in ios android harmony; do
  ./scripts/cloud fork edit-demo "edit-demo-$os" --at "$base"
done
```

每个分支都指向同一棵文件树。下面完整展示 iOS 这条路径。操作者保管所有者配置，只向 Agent 提供独立的临时凭据。可写文件同时可读。完整工程、构建脚本、任务定义和评分代码保持在权限范围之外。

```sh
./scripts/cloud grant edit-demo-ios --agent canvas-ios --check --ttl 3600 \
  --edit ios/Sources/Inspector.swift --edit ios/Sources/Render.swift \
  --edit ios/Sources/Editor.swift --edit ios/Tests/CutleafUITests.swift \
  --edit Tests/CutleafUITests.swift --read ios/Cutleaf.xcodeproj/project.pbxproj \
  --out "$lab/access/ios.json"
ios_agent() { ./scripts/cloud --profile "$lab/access/ios.json" "$@"; }
ios_agent whoami
ios_agent status edit-demo-ios
ios_agent read edit-demo-ios ios/Sources/Render.swift --at "$base"
```

`whoami` 列出授权路径，`status` 返回分支头。长文件按下一页偏移量读，始终带同一 `--at`。使用 MCP 时运行 `ios_agent connect`，客户端通过 `workspace_status`、`workspace_read`、`workspace_commit` 和 `job_submit` 做相同操作。**API 授权限制的是 API 调用**。如果 Agent 也能任意读取宿主文件，请另用受限操作系统账号或容器隔离。

真正接模型时，让模型根据任务写出 `路径 → 完整文件文本` 的 JSON 映射。想先检验接入是否通畅，可以按下面的方式从本仓库的完成版生成同一输入。这个步骤是确定性重放，不会调用模型。

```sh
python3 - <<'PY' > "$lab/ios-change.json"
import json
from pathlib import Path
root = Path("examples/Cutleaf")
files = ["ios/Sources/Render.swift", "ios/Sources/Inspector.swift",
         "ios/Sources/Editor.swift", "ios/Tests/CutleafUITests.swift",
         "Tests/CutleafUITests.swift"]
print(json.dumps({p: (root / p).read_text(encoding="utf-8") for p in files}))
PY
rev="$(ios_agent commit edit-demo-ios --base "$base" --note "Align canvas presets" \
  < "$lab/ios-change.json" | harbor_field revision)"
ios_agent diff edit-demo-ios ios/Sources/Render.swift --base "$base" --at "$rev"
check="$(ios_agent submit edit-demo-ios --at "$rev" --request-id "canvas-$rev" \
  --spec '{"kind":"inspect","checks":[{"path":"ios/Sources/Render.swift","contains":"4:3"},{"path":"ios/Tests/CutleafUITests.swift","contains":"testPortraitHDExport"}]}' \
  | harbor_field jobId)"
ios_agent wait "$check" --timeout 120
```

实际开发还会检查测试文件摘要和完整变更清单。若写入遇到 `STALE_WORKSPACE`，重新阅读最新内容再合并自己的修改。`inspect` 成功只说明列出的事实成立。编译前，操作者要检查整个差异，尤其是模型是否改了断言、夹带新的脚本或者仅返回固定的显示值。

```sh
for file in ios/Sources/Inspector.swift ios/Sources/Editor.swift \
            ios/Tests/CutleafUITests.swift Tests/CutleafUITests.swift; do
  ./scripts/cloud diff edit-demo-ios "$file" --base "$base" --at "$rev"
done
./scripts/sandbox run --spec examples/cloud/ios-crop.json \
  --workspace edit-demo-ios --at "$rev" --device-limit 1 \
  --out "$lab/branch-ios" > "$lab/branch-ios.json"
native="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["platforms"]["ios"]["jobId"])' < "$lab/branch-ios.json")"
headrev="$(./scripts/cloud status edit-demo | harbor_field revision)"
reviewed_merge() {
  ./scripts/cloud merge edit-demo edit-demo-ios --base "$headrev" --at "$rev" \
    --require-job "$check" --require-job "$native" "$@"
}
reviewed_merge --preview
```

预览确认没有冲突，且两张回执对应的是同一个来源分支和版本，才真正合入。若有疑问，先打开 `$lab/branch-ios/index.html` 检查原生截图和测试结果。

```sh
reviewed_merge
./scripts/cloud revoke "$(ios_agent whoami | harbor_field grantId)"
```

Android 和 HarmonyOS 分别使用 [android-crop.json](../cloud/android-crop.json) 和 [harmony-crop.json](../cloud/harmony-crop.json)。授权清单以该平台实际改到的文件为准。可以用 `git diff --name-only 2dd308b HEAD -- examples/Cutleaf/android examples/Cutleaf/harmony` 找出候选文件，审核后去掉 `examples/Cutleaf/` 前缀。鸿蒙使用前文两个模拟器选项。每次合并都重新读取目标分支头，传入该端自己的两张回执。只有三端改动全部集成后才运行跨端比较。

**失败也能交回 Agent。** 用 `--evidence JOB_ID` 给这个分支签发新的短期授权。Agent 运行 `result JOB_ID` 或调用 `workspace_evidence`，可读取获准的失败阶段、位置或图像。我们给 iOS Agent 的一次反馈只有 `TEST_FAILED` 和 `ios/Tests/CutleafUITests.swift:102`，没有原始日志和当时的标签。Agent 于是给导出尺寸加上稳定标识并在断言失败时记录实际显示文字。下一份修改需要新的检查和原生作业。

**Workspace 与 Git 分开管理。** 先读取合并后目标分支的版本，再检出完整树。最后一位 Agent 的版本只代表其来源分支。

```sh
merged="$(./scripts/cloud status edit-demo | harbor_field revision)"
./scripts/cloud checkout edit-demo "$lab/merged" --at "$merged"
```

把检出的文件和受信任的 Git 工作树逐项比对，只带回审过的改动。确认测试和 Git 差异，再提交源代码。私有凭据、编译缓存、手机镜像、诊断日志都留在本机。

## 三个编辑器怎样得到同一条时间线

### 素材和时间

固定输入是 [Coast.mp4](Media/Coast.mp4)，8 秒，1280×720，30 fps，带 48 kHz 立体声。Android 的 [Gradle 工程](android/app/build.gradle)直接打包 `Media`。iOS 和鸿蒙各有一份随包资源。Worker 会在构建前对照宿主原片，检查三处文件的字节。换素材时，应建立适合新内容的验收合同。

**保留源片时间，最后换算播放时间。** 分割、修剪和删除操作都发生在源时间里。两倍速播放不会把源素材永久缩短。连续调整速度时，从源时间重新计算，可以避免每次都把屏幕上的百分之一秒读回来累积舍入误差。

| 动作 | 源片段或算法 | 能从外部看到什么 |
| --- | --- | --- |
| 冷启动 | 一段 [0, 8000) 毫秒 | 当前 4 秒，总计 8 秒 |
| 试三档速度 | 8000 除以 0.75、1.25、1.75 | 10.67、6.40、4.57 秒。最后一档内部为 4571 毫秒 |
| 还原 1× 后 Split | [0, 4000) 和 [4000, 8000) | 出现两段，选中第二段，断点只命中一次 |
| 第二段末尾减 0.5 秒 | [0, 4000) 和 [4000, 7500) | 总时长 7.50 秒，片段最短 0.25 秒 |
| 画幅、Mono、亮度 +10、撤销 | 只撤销最后一次亮度修改 | 保持 Mono 和所选画幅，亮度回到 0 |
| 选 2× 并导出 | 7500 ÷ 2，分割点为 4000 ÷ 2 | 总时长 3.75 秒，播放头 2.00 秒 |

### 画幅和像素

假设原片宽高为 `W、H`，目标宽高比为 `r`。先求 `h = min(H, W/r)`，再求 `w = h × r`。从居中位置取这个矩形，等比缩放到画布。这样不会把帆船拉宽，也不会在成片里烧进预览区域的黑边。

| 画幅 | Coast 成片 | iOS 控件 | Android 与 HarmonyOS 控件 | 预览上报的比例 × 1000 |
| --- | --- | --- | --- | --- |
| 16:9 | 1280×720 | `crop.landscape` | `crop_wide` | 1778 |
| 4:3 | 960×720 | `crop.classic` | `crop_classic` | 1333 |
| 1:1 | 720×720 | `crop.square` | `crop_square` | 1000 |
| 4:5 | 576×720 | `crop.feed` | `crop_feed` | 800 |
| 9:16 | 720×1280 | `crop.portrait` | `crop_portrait` | 563 |

例如 4:5 的左右各去掉 `(1280 − 576) ÷ 2 = 352` 列。9:16 应保留原片全部 720 行，中间取 405 列的视野，再放大到 720×1280。NV12 里每个 UV 对由 2×2 个亮度像素共用，直接移动奇数个字节会破坏颜色。鸿蒙按像素中心对亮度平面和半分辨率 UV 平面分别双线性插值，允许解码和编码缓冲区使用不同的行跨度。放大画布不会增加源素材细节。iOS 对小于 HD 的原始裁剪区保留原有尺寸策略。

早期只有 `square` 标记，4:3 和 4:5 都会得到假。现在三端额外报告 `cropRatioMilli`。9 ÷ 16 × 1000 恰好是 562.5，三个客户端都会得到 563，Python 默认的 `round` 会得到 562。验收器显式按正数半入计算，再独立检查视频的显示尺寸。旧方形成片仍能复核。

### 每端各做什么

- **iOS** 用 SwiftUI 和可撤销的项目快照驱动时间线。AVFoundation 组合源片段、调整时长和音轨，Core Image 负责方向、中心构图和颜色。预览和导出使用相同的画布计算。XCTest 从真实界面读回导出尺寸。供建工程的 [测试模板](Tests/CutleafUITests.swift) 和 Xcode 工程引用的 [测试文件](ios/Tests/CutleafUITests.swift) 必须一致。
- **Android** 用 Java 17 的不可变 `Project` 保存源、入出点、画幅和颜色。Media3 ExoPlayer 预览，Transformer 生成 MP4。按显示矩阵处理竖屏方向。源片段可以来自多个文件。导入成片时要考虑 MP4 编辑列表和 AAC 编码延迟，见[双端复剪实验](../../docs/cutleaf.md)。
- **HarmonyOS** 用 ArkTS 维护播放头和选中段，ArkUI 驱动操作面板，Media Kit 预览。通过 [N-API](harmony/entry/src/main/cpp/binding.cpp) 把片段和参数传给 [C++ 导出器](harmony/entry/src/main/cpp/export.cpp)。它按每个输出时间戳查找源帧、重采样 PCM 并封装 MP4。在系统编码器不可用时使用软件 H.264 编码。当前适配内置 Coast 的格式和时长。
- **颜色** 采用 Original、Mono、Vivid、Amber、Fade 五组预设，叠加亮度、对比度、饱和度。编码用线性 RGB 计算。Mono、Vivid 的基础对比度分别为 1.22、1.10，Amber 同时降低饱和度并调整红蓝增益。鸿蒙编码器使用查找表，将共享色度的四个像素一并算完再写回 UV。

预览还要考虑设备的绘制能力。Android 13 及以上的主画面走 `RuntimeShader`。旧系统和缩略图只有颜色矩阵可用，[SdrGrade.java](android/app/src/main/java/dev/simharbor/cutleaf/SdrGrade.java) 在 5×5×5 个色点上拟合一次当前效果，避免每次刷新重新逐像素运算。该路径是近似值。鸿蒙播放时和缩略图也使用近似效果。暂停时由 [Still.ets](harmony/entry/src/main/ets/media/Still.ets) 请求距播放头最近的 1280×720 原帧，复用 `gradeFrame` 和导出器的调色公式。两种解码格式可能带来色差。

这里有一个常见竞态。用户连续换三个滤镜，第一次解码可能在最后一次之后返回。鸿蒙只缓存一帧**未调色**的数据，每次更换时间点或参数就让当前请求过期，连续点击停下 70 毫秒后再取帧。解码、调色、创建 PixelMap 后分别核对版本。只有最新请求能替换画面。播放、离开编辑器或改回原始配色时移除静帧。
- **音频** 三端按片段的真实时长拼接并变速，音高随速度改变。验证既检查音轨是否存在，也检查是否静音、静音间隙和相对原片的延迟。静音开关会改变输出合同，本例要求保留声音。

## 怎样判断三端一致

### 点击一次，验证三层证据

[场景代码](../../simharbor/cloud_cutleaf.py)按“变速 → 时间线 → 导出”驱动真实可访问控件。iOS 通过 LLDB DAP，Android 通过 JDI/JDWP，鸿蒙通过 Ark 调试协议，在三个模型的 `split` 函数停住。调试器负责触发本次点击，记录调用栈和可见变量，再恢复并分离。若暂停中丢失响应，先查应用的状态。三个编辑器都会防止在片段起点再次分割，仍应先确认选中段和播放头位置，再决定下一步动作。

1. **人看到的界面**。检查总时长、当前时间、第二段和亮度数值。保存原色、剪辑和导出画面。主预览和两段缩略图都应从彩色变为黑白。这样可以发现“主播放器已变色，缩略图还在显示原片”。
2. **应用的只读状态**。iOS 和 Android 读 TouchRig 的 Debug 观测。鸿蒙使用应用私有的 [Debug 快照](harmony/entry/src/main/ets/editor/DebugState.ets)，还检查新成片已实际开始回放。三端结果先分别验证，再统一为 2 段、3750 毫秒、200%、Mono 和所选画幅。
3. **用户真正收到的文件**。先确认本轮导出位置为空，取回新文件并记录 SHA-256。比较端会重查作业、版本、工件大小和摘要，独立解码。把上一轮视频留在设备上或只改调试字段都过不了这一层。

默认 Mono 用例中，每种画幅三端合计执行 92 步，其中有 38 个断言。每个成片做 11 项检查，覆盖 H.264、可见内容、时长、比例、黑白、运动、AAC、可听声音、音视频同步、居中构图和运动时序。单文件通过后还有六组跨端门槛。

| 比较项 | 本样片的通过条件 |
| --- | --- |
| 预览 | 原图三处平均色差至少 20，黑白预览最多 5，左右缩略图均不超过 8，各区亮度范围至少 32 |
| 帧节奏 | 平均帧率与 30 相差不超过 0.25，每端 113 帧。相对时间网格和两两对齐的最大误差均不超过 1 毫秒 |
| 轨道时长 | 任意两端的视频时长差不超过 34 毫秒，音轨时长差不超过 24 毫秒 |
| 画面 | 11 个均匀采样点的合并比较和逐帧比较都须达到亮度相关系数 ≥ 0.98，亮度平均绝对误差 ≤ 10，取值范围 0 到 255 |
| 响度 | 任意两端音频 RMS 电平差不超过 1 dB |
| 声音时序 | 对照两倍速参考，音频包络相关系数 ≥ 0.90，偏移绝对值 ≤ 50 毫秒，最长静音 ≤ 80 毫秒 |

**为什么是 113 帧？** 3.75 秒 × 30 帧/秒 = 112.5。最后半帧仍有画面，它从约 3.733 秒开始，显示到片尾。三个编码器可能给出不同的平均帧率数值。比较器解出每一帧和显示时间戳，双向寻找最近时间点，防止漏掉某一端多出来的尾帧。它把帧缩小到 64×64 比较亮度，保留最差帧的位置。声音按 10 毫秒的窗口寻找相对参考的延迟。

[单文件解码](../../simharbor/media_check.py) · [逐帧匹配](../../simharbor/cloud_frames.py) · [音频对齐](../../simharbor/cloud_audio.py) · [预览取样](../../simharbor/cloud_preview.py) · [最终判定](../../simharbor/cloud_compare.py)

`completed` 表示自定义流程里的步骤成功。标准剪辑验收要求三个原生作业全为 `verified`，还要求 `agreement.passed` 为真。CLI 的 `ok` 仅代表请求执行成功。比较超出容差时，CLI 保留报告并以非零退出。固定布局的取样区针对本例手机设置，不能直接用来验收任意 App 的 UI。

## 单独验证菜单、撤销和调色

标准验收只走一种剪辑路径。下面两条 `run` 任务覆盖标准场景里没有的菜单和状态转换。它们共用第一轮的源码版本。这里的 `$lab/feed.json` 是 `sandbox cutleaf` 的标准输出，包含 `data.batchId`、预览和报告位置。离线的 `comparison.json` 只存比较数据，没有这层 `data` 包装和批次编号。恢复时请保留命令的标准输出。

```sh
workspace="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["workspace"])' < "$lab/feed.json")"
at="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["revision"])' < "$lab/feed.json")"
for task in crop grade; do
  ./scripts/sandbox run --workspace "$workspace" --at "$at" \
    --spec "examples/cloud/ios-$task.json" \
    --spec "examples/cloud/android-$task.json" \
    --spec "examples/cloud/harmony-$task.json" \
    --device-limit 2 --allow-harmony-window --allow-unsigned-emulator \
    --out "$lab/$task" > "$lab/$task.json" || break
done
```

| 用例 | 实际走过的路径 | 报告中该看什么 |
| --- | --- | --- |
| `crop` | 顺序切换五种画幅，再撤销、重做 | 打开 `crop/index.html`。对比三端选中态、海岸线构图和保持在 8 秒的素材时长。检查两端 `touchrig.json` 的 `cropRatioMilli` |
| `grade` | 从中间分割，删掉第二段，选 2×、4:5，依次切换五种滤镜，调节三个参数，撤销再重做，导出 | 打开 `grade/index.html`。导出前时间线应显示 **00:02.00**。iOS 和 Android 回读一个片段及最终参数，鸿蒙断言视频就绪 |

![三台模拟器在删除第二段、调整参数并导出后的真实屏幕](../../docs/images/cutleaf-grade.png)

两项自定义任务都不取回 MP4。请人工复核最后一张截图及可用的运行时字段，再用下面的标准场景独立验收编码结果。这两项可以在修改某个控件时单独执行。例如只开发 Android，就只保留对应的 `--spec`。每端的步骤用 JSON 声明，见 [iOS](../cloud/ios-grade.json)、[Android](../cloud/android-grade.json) 和 [HarmonyOS](../cloud/harmony-grade.json)。Android 在同一面板上显示三个调整项，其他两端多两步选择调整项。对齐时应比较手势造成的实际变化。

### 让测试等真实的预览

按钮高亮时，异步静帧不一定已经就绪。可以单独跑[鸿蒙暂停预览任务](../cloud/harmony-still.json)。它使用 `player_graded_still` 等待调色后的真实图像，连续切换预设，再撤销、重做一次饱和度。在播放头为 4 秒时确认新的静帧已经显示。这个 ID 用来检查就绪状态，实际颜色仍由下面的截图和成片判定。

```sh
./scripts/sandbox run --workspace "$workspace" --at "$at" \
  --spec examples/cloud/harmony-still.json \
  --allow-harmony-window --allow-unsigned-emulator \
  --out "$lab/harmony-still" > "$lab/harmony-still.json"
```

### 一次看见偏色的回归

早期三台设备的黑白导出都通过了。加上彩色流程后，Android 的海面却偏绿。原来的 Android 渲染器只在 Mono 上先转入线性空间，其他效果把矩阵直接作用在编码后的 RGB 上。编码值的两倍并不表示光强的两倍。因此三端即使用同一组矩阵系数，也会得到不同的颜色。

[Android 调色器](android/app/src/main/java/dev/simharbor/cutleaf/SdrGrade.java)把 SDR 变换预计算成每轴 33 点、共 35,937 个采样的立方体，由 GPU 插值。API 33 及以上的暂停预览也使用相同变换。iOS 使用 Core Image。鸿蒙在导出时对 NV12 做转换。下面的验收专门检查彩色结果。它**保留分割后的两段并修剪末尾**，因此仍是 **3.75 秒**，便于和相同构图的黑白版本做对照。

```sh
./scripts/sandbox cutleaf --workspace "$workspace" --at "$at" \
  --look amber --crop 4:5 --device-limit 2 \
  --allow-harmony-window --allow-unsigned-emulator \
  --out "$lab/amber" > "$lab/amber.json"
open "$lab/amber/index.html"
```

1. **看状态。** 选 Amber 后设置亮度 +10、对比度 −10、饱和度 +20，撤销到 +10，再重做到 +20。各端必须回报完整参数。预览、两段缩略图和解码后的成片应保有颜色。原片也有颜色，所以还要检查 Amber 的暖色变化。将采样区域内的红色减蓝色取平均。主预览和两段缩略图的平均红蓝差、平均色度都至少为 8。主预览红蓝差相对原片增加至少 12。两段缩略图各自满足红蓝差增加至少 8 或色度下降至少 12。这样既能排除没应用滤镜的海面，也能容纳原本偏红又被压暗的灯塔。
2. **看三端的差异。** 除黑白流程的时序、亮度、声音等检查外，每对成片每帧都算 R、G、B 三个通道的平均绝对差。各通道跨帧均值应 ≤ 10，任一帧的任一通道都应 ≤ 12。点报告里的 RGB 曲线，可跳到最差的对应帧，再用前后帧键检查偏色是否持续。
3. **排除三端一起做错。** 从原片同样裁切、取 11 帧，单独算出参考颜色。将每个通道除以 255 后取 `1/0.51` 次方，求加权亮度 `Y = 0.2126R + 0.7152G + 0.0722B`。对通道 `x` 计算 `0.92 × gain × (0.66x + 0.34Y) + 0.0576`，红绿蓝增益分别为 1.3、1、0.7。裁到 0 至 1 后转回 sRGB。每端与参考的各通道平均绝对差应 ≤ 12。这是对海岸短片的 SDR 近似，先缩小再调色会引入差异。

[反例测试](../../tests/test_cloud_frames.py)只改变最后一帧的两个通道。红色加 61、绿色减 18，在比较器的整数亮度权重下，`54 × 61 − 183 × 18 = 0`。亮度测量看不到变化，RGB 检查仍能找出第 113 帧。

## 一次复测五种画幅

[cutleaf_matrix.py](../cloud/cutleaf_matrix.py) 只调用公开的 `sandbox cutleaf` 和 `sandbox collect`。脚本不直接操作模拟器，也不需要模型或额外的 Python 包。每个画幅对应一个独立批次。批次之间顺序运行，批次内部的三个 Worker 可以并行准备，避免一次启动十五台手机。

若已经按第一节跑完 4:5，可以直接复用。这些命令在同一个终端里执行。

```sh
workspace="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["workspace"])' < "$lab/feed.json")"
at="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["revision"])' < "$lab/feed.json")"
feed_id="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["batchId"])' < "$lab/feed.json")"
python3 examples/cloud/cutleaf_matrix.py run \
  --workspace "$workspace" --at "$at" --batch "4:5=$feed_id" \
  --allow-harmony-window --allow-unsigned-emulator --device-limit 2 \
  --out "$lab/edits" > "$lab/edits.json"
open "$lab/edits/index.html"
```

想从头跑，去掉 `--workspace`、`--at`、`--batch` 三项，指定新的 `--out`。脚本会上传一次 `examples/Cutleaf`，用第一次返回的 Workspace 和版本继续其余四轮。也可以只跑某个尺寸，比如 `./scripts/sandbox cutleaf --crop 9:16 --device-limit 1 --allow-harmony-window --allow-unsigned-emulator --out "$lab/portrait"`。iOS 切换到 `--profile bazel` 可复用配置好的构建缓存，仍然会运行调试、交互和成片检查。样例的 XCTest 目标只在 Xcode 配置中声明。

每轮完成后，终端会打印可复用的 `--batch` 和版本，`matrix.json` 也会保存进度。出错时先看失败批次和已有结果，不要覆盖原目录。只复用已通过的 Mono 批次，混入其他版本、素材、画幅或 Amber 会被拒绝。若重新改了应用代码，应重新测五种画幅。

### 恢复和复查

```sh
./scripts/sandbox status --recent 5
./scripts/sandbox status --batch-id "$feed_id"
./scripts/sandbox collect --batch-id "$feed_id" --out "$lab/feed-again"
```

`collect` 会重新下载、核对并解码完成的结果，不会启动构建或设备。若一轮中某台设备失败，先看错误发生在哪一步。生成任务遇到进程中断，只有在确认没有活跃 Worker 后，才能用原始参数、`--workspace`、`--at` 和 `--batch-id` 接回已排队的同一批任务。已终结的失败需要新批次。详情见[独立运行](../../docs/standalone.md)。

### 从进度文件接着跑

每通过一个画幅，脚本就将新的进度写到临时文件，再替换 `matrix.json`。写入被打断时可以沿用上一次完整记录。下面两条命令按情况选一条，输出目录必须还不存在。

**已有一至四项通过。** 先核对进度文件里的 `workspace` 和 `revision`。用审核过的两个值明确授权后续原生构建，脚本沿用先前的 Xcode 或 Bazel 配置。

```sh
python3 examples/cloud/cutleaf_matrix.py run \
  --from-matrix "$lab/edits/matrix.json" --workspace "$workspace" --at "$at" \
  --allow-harmony-window --allow-unsigned-emulator --device-limit 2 \
  --out "$lab/resumed"
```

**已有五项通过。** 下面只连接原服务重新读取批次，无需授权原生构建。若上一条命令刚补完剩下的画幅，使用 `$lab/resumed/matrix.json`。

```sh
python3 examples/cloud/cutleaf_matrix.py collect \
  --from-matrix "$lab/edits/matrix.json" --out "$lab/recovered"
```

进度文件只提供批次编号和构建配置，里面的分数不参与新的判定。脚本逐项向服务取回原始回执和文件，校验版本、重新解码，再决定是否运行缺失项。服务卷丢失时，批次编号无法用于恢复，请保留完整输出目录。

第一轮失败时还没有 `matrix.json`。若任务已提交，可从标准输出的 `error.batchId`、`error.workspace`、`error.revision` 和 `error.failures` 判断下一步。例子中的 `STREAM_UNAVAILABLE` 表示没拿到可确认的状态。先看运行报告，确认设备已清理，再用原版本创建新批次。若需要本地诊断，可加 `--keep-failure-log`。连接配置、日志和未经检查的应用数据都不要放进公开仓库。

### 把结果带到另一台电脑

可以把 `$lab/edits` 整个目录和同版源码交给下一位开发者。五个子目录里都有各自的原片、三端视频、截图、状态、断点和对照页。只复制 `matrix.json` 无法在离线环境下重算。下面两种检查都不连接 Docker，也不需要 Worker、模拟器或凭据。

```sh
python3 -m examples.cloud.recheck --matrix "$lab/edits"
python3 -m examples.cloud.recheck --matrix "$lab/edits" --decode
```

- 第一条检查五份报告是否对应同一个工作区、源码版本、构建配置和原片，核对五个画幅、十五个作业号、断点位置、测试结果和 **90 个产物**的字节数与摘要。每个作业有 1 个 MP4、3 张截图、1 份应用状态和 1 份调试记录。`decoded: false` 表示只核对了记录和文件。
- 第二条还需 FFmpeg 和 ffprobe。它重新解码 **15 条视频、1,695 帧**，检查截图、画面、帧时间和声音。看最终 `passed` 和各画幅的 `agreement.checks`。缺文件、记录不符、超出容差都会让进程以非零状态退出。
- 只对信任的素材和报告执行解码。离线检查可以发现文件丢失、拿错批次和记录不一致。它不能证明记录来自哪台机器，不能保证页面脚本没被改过，也不会查询服务端当前版本。要确认原始批次和任务回执，请用上节的 `collect`。

### 把五个批次恢复到另一套 Docker 服务

如果需要连同工作区和历史任务一起迁移，应先完成在途任务，再[备份和恢复](../../docs/cloud.md#7-换一套-docker-部署后继续开发)。备份包含源码和工件，只能保存在私有位置。下面演示在同一台 Mac 上使用第二个数据卷，`7430` 要换成空闲端口。若使用 Lima，请先按[引擎绑定说明](../../docs/engine.md)把 `SIMHARBOR_ENGINE_HOME` 指向已有引擎根目录，并保留原来的 `SIMHARBOR_MOBILE_TOOLS`。

```sh
umask 077
archive="$lab/cutleaf.simharbor-backup.gz"
./scripts/cloud backup --out "$archive" > "$lab/backup.json"
sum="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["sha256"])' < "$lab/backup.json")"
copy_home="$(mktemp -d "$HOME/.sh-copy.XXXXXXXX")"
(
  set -e
  export SIMHARBOR_CLOUD_HOME="$copy_home"
  ./scripts/cloud restore --from "$archive" --sha256 "$sum" --port 7430
  ./scripts/cloud up --workers 0
  python3 examples/cloud/cutleaf_matrix.py collect \
    --from-matrix "$lab/edits/matrix.json" --out "$lab/from-copy"
  diff -qr "$lab/edits" "$lab/from-copy"
  ./scripts/cloud down
)
```

这次从同一份源码版本恢复，两个环境都用相同的 FFmpeg。新服务没有启动检查 Worker，也没有派发原生任务。五个批次的 **118 个文件逐字节一致，15 个作业的事件序列没有增加或改变**。可在[实测记录](../../docs/measurements/cutleaf-canvas.json)里查看 `dockerRecovery`。其中的 44 个分支、72 个版本和 101 份任务记录包括此前的开发实验。这里没有使用外部云主机。换了解码器或报告模板，结果文件可能不同，应先核对原始成片和回执，再比较指标。

`diff` 发现差异会提前退出。保留两套结果以便排查。需要手动关停副本时，在原终端运行 `SIMHARBOR_CLOUD_HOME="$copy_home" ./scripts/cloud down`。副本仍有自己的凭据和数据卷，旧凭据不会随备份恢复。

## 这一次实际跑出了什么

完整的 [JSON 记录](../../docs/measurements/cutleaf-canvas.json)保留了作业号、所测的源码版本、构建与断点信息、文件摘要和每对成片的最差值。没有发布设备标识、凭据、原始诊断日志或本机路径。工作区版本由本地服务分配，你的运行会得到不同的编号。

### 从第一次失败到提交代码

| 轮次 | 实际结果 | 结论的范围 |
| --- | --- | --- |
| iOS 空壳 | 71.189 秒后在 `timeline` 第 1 步等不到 `time.duration`。通过 5 次授权写入补齐代码，第二次 161.991 秒，两个冷启动轮次合计 30 个断言通过 | `deliver` 交付 27 个文件，与仓库的 `ios` 目录逐个比对一致。这个练习演示重放已有答案 |
| AI 并行开发 | 画幅、竖屏尺寸、调色、预览共 14 份分支检查回执，163 项内容或摘要匹配 | 只证明对应版本交付了预期源码。原生验收由独立作业完成 |
| 归档版重放 | 用旧版 `2dd308b` 和完成版的五个 iOS 文件演示一次小范围补丁。画幅场景 15 步、7 个断言，5 个 XCTest 通过 | 两张回执都绑定来源分支修订号。该练习只重放 iOS 修改 |
| 切换画幅、调色和删除 | 版本 `62d27509dfad`，画幅 45 步、21 个断言，调色 92 步、28 个断言 | 查三个菜单的手势和编辑结果。它们使用暂停预览优化前的版本 |
| 暂停预览 | 版本 `3766eabb63f2`，鸿蒙 30 步、11 个断言，Android 29 步、9 个断言 | 验证新静帧、调色和撤销，另跑三端真实导出 |
| 接回主工作区 | 审查 10 个文件的差异，要求一份内容检查、两份预览任务和三份彩色任务回执才允许合入 | 合并所得 `3d967d3acc79` 的 151 个文件与被测 Workspace 完全一致。Git 上随后又补了教程、空壳生成工具和双端回放页，原生工程仍可用 `--sources` 核对 |

### 彩色批次

[可离线查看的三个 MP4](../cloud/replay/index.html) 来自批次 `50600d7c2128427fb468a97c05e916ec`，版本 `3766eabb63f24a2e8dda3d951e3b52f1`。三个 Worker 的作业时间有 284.812 秒重叠，设备上限为 2。Android 先运行 Gradle 测试，等待其他平台释放设备名额后再启动模拟器。每台设备都在首次尝试通过并完成回收。

| 平台 | 构建和测试 | `split` 实际停点 | 步骤 / 断言 | 与独立调色参考的 R / G / B 平均差 |
| --- | --- | --- | ---: | --- |
| iOS | Xcode，5 个 XCTest | [Editor.swift 第 331 行](ios/Sources/Editor.swift#L331)，LLDB DAP | 40 / 16 | 4.834 / 5.116 / 1.694 |
| Android | Gradle，27 个 JUnit | [Project.java 第 122 行](android/app/src/main/java/dev/simharbor/cutleaf/Project.java#L122)，JDI | 37 / 15 | 2.569 / 1.595 / 2.236 |
| HarmonyOS | Hvigor，ArkUI 场景，另有[独立 C++ 检查](harmony/Tests/run) | [Project.ets 第 104 行](harmony/entry/src/main/ets/editor/Project.ets#L104)，Ark 调试协议 | 41 / 17 | 3.307 / 2.129 / 1.451 |

三个调试器都记录到业务栈，读取了变量，恢复执行并分离。三条视频全为 **576 × 720、3.750 秒、113 帧**。七组比较通过。最小单帧亮度相关系数为 **0.994918**。最差的单帧通道平均绝对差是 **4.383301 / 255**，出现在 iOS 和 Android 第 3.500 秒的绿色通道。音频偏移测得 0 毫秒，测量步长是 10 毫秒。

### 五个黑白批次

![在同一剪辑时间线的第 2 秒查看五种画幅和最差单帧数据](../../docs/images/cutleaf-matrix.png)

五轮使用彩色批次的同一份原生源码和原片。Xcode、Gradle 和 Hvigor 可以同时准备，但这次把设备上限设为 1。每个画幅都实际完成 92 步和 38 个断言。表里列出批次号前 12 位，按每组的最差一帧列亮度相关系数与平均绝对误差，时间戳和音频取最大绝对差。

| 画幅 | 像素 | 批次 | 最低相关系数 | 最大亮度误差 | 帧时间差 ms | 音频偏移 ms |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 16:9 | 1280 × 720 | `661497e875e5` | 0.996984 | 5.490723 | 0 | 0 |
| 4:3 | 960 × 720 | `d6221f32ae2d` | 0.995870 | 5.569092 | 0 | 0 |
| 1:1 | 720 × 720 | `ff1ccbd84275` | 0.995046 | 5.565430 | 0 | 0 |
| 4:5 | 576 × 720 | `5dbf453b0180` | 0.994911 | 5.546875 | 0 | 0 |
| 9:16 | 720 × 1280 | `f7325c190986` | 0.994689 | 5.556641 | 0 | 0 |

以上五轮和一轮 Amber 共完成 **578 步、238 个断言**。18 个原生作业均在 `split` 暂停、恢复和分离，交回可解码的 MP4 后完成设备回收。每条 113 帧，共 **2,034 帧**。这些计数只包含表中的成功批次，独立菜单测试和失败尝试另记。

复核时我们把恢复出来的五画幅目录、随仓库提供的彩色录制和源码复制进一个断网的 Ubuntu 24.04 容器。用 FFmpeg 6.1.1 重新读了 **108 个产物**，完整解码上述六轮视频。各轮最低亮度相关系数、单帧最大亮度误差和最大音频偏移与 Mac 的记录一致，彩色批次的 RGB 峰值也一致。记录见 `offlineRecheck`。这个步骤验证了录像和结果文件的可移植性。原生构建、模拟器和断点仍由 Mac 完成。

### 两次没通过的竖屏尝试

把设备上限设为 2 时，第一批 `befb03160b2f` 的 iOS 在导出阶段返回 `STREAM_UNAVAILABLE`。第二批 `d91129724354` 卡在调试阶段，返回 `SDK_UNAVAILABLE`。两次 Android 和鸿蒙都通过，整个批次仍然失败。没用其他轮的 iOS 文件补齐。

下一步先区分两种情况。

- **只需知道当前状态。** 若完整快照是新的，但较早的增量记录已经被淘汰，[Worker](../../simharbor/workspace_native.py) 可以再读一次。只有进程、序号、最新游标一致，连接仍新鲜且中间没有事件缺口，才能使用这份快照，并标出 `snapshotResynced`。若要证明一次变化经过了哪些状态，不能用快照补历史。
- **刚恢复断点。** 调试器回复「继续」时，应用主线程可能还没处理完分割。[调试流程](../../simharbor/cloud_debug.py) 最多用 30 秒等到 `storage.parts == 2` 才分离。等待只读状态，不能再点一次 Split。测试同时覆盖连接断开、暂停、进程更换和游标前进。

第三次先降低并发，用原 App 版本跑通 9:16，保留两个失败批次的阶段和错误码。成功时读到的 iOS 快照没有用到重同步分支。仅凭这些结果无法区分负载、连接状态和调试器等待各自的影响。

### 在另一端接着剪

三端导出一致，还要检查编辑器能否读进别的编码器生成的文件。这里单独试 iOS 和 Android 的外部素材路径。使用两台新建的模拟器、真实系统选择器和各端自己的导出器。鸿蒙的内置样片验收在前面的六轮里完成。

```sh
./scripts/cutleaf --cross-check > "$lab/exchange.json"
python3 - "$lab/exchange.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    d = json.load(f)
assert d["phase"] == "verified" and d["cleanup"]["removed"]
assert d["paired"]["platforms"]["ios"]["sha256"] == d["iosToAndroid"]["inputSHA256"]
assert d["paired"]["platforms"]["android"]["sha256"] == d["append"]["inputSHA256"]
assert d["append"]["cancelPreserved"] and d["androidToIos"]["savedToPhotos"]
assert d["append"]["outputSHA256"] == d["androidToIos"]["inputSHA256"]
assert d["androidToIos"]["cancelPreserved"] and all(d["androidToIos"]["reimport"]["checks"].values())
print(d["preview"])
PY
```

浏览器打开输出的 `preview` 路径，可以选择六个场景。脚本在独立目录中完成测试，最后移除本轮设备。使用步骤和故障排查见[双向复剪](README.md#一条命令验收双向复剪)。这次从建机到回收用了 552.6 秒。表里的时长是实际文件的视频流时长，下面另列系统播放器的时长。

![本轮复剪离线对照页，左侧是两条同步成片，右侧列出原片、拼接、跨端剪辑与相册回读](../../docs/images/cutleaf-exchange.png)

| 输入 | 动作 | 结果 |
| --- | --- | --- |
| Coast | 两端独立剪出方形视频 | 5 个 XCTest、27 个 JUnit，两端平均帧率分别是 30.00 和 30.13 fps |
| 原片和 Android 方形成片 | Android 从系统选择器打开、撤销和重做，追加、取消一次导出，再导出静音竖屏 | 720 × 1280、11.767 秒，第 8 秒从彩色切到黑白。两段色度分别为 82.55 和 0。取消后原文件摘要不变 |
| iOS 方形成片 | Android 导入并以半速导出，保留声音 | 720 × 720、7.533 秒，113 帧，15.00 fps，保留 AAC 声音 |
| Android 竖屏拼接 | iOS 从照片导入，居中裁成 4:5，半速导出并保存，取消另一轮导出 | 720 × 900、23.500 秒，取消后保留此前成片 |
| 刚存进照片的成片 | iOS 重新选取，以原速再导出 | 720 × 900、23.500 秒，播放时长 23.533 秒，复核构图与运动时序 |

[本次复剪数据](../../docs/measurements/cutleaf-exchange.json)保留了各轮的输入输出摘要。交接同一个文件时，检查两端 SHA-256 相等。即使同一份素材执行相同的剪辑，不同批次的导出摘要也可能变化。再次编码后通过解码确认内容，避免把历史摘要当成新文件的标准答案。单看文件名和视频时长，无法确认选中的视频来自上一步。

### 为什么在相册多了 0.03 秒

第一次跑到最后一步时，`ui.wait` 等待 `time.duration = 00:23.50`，屏幕却显示 `00:23.53`。先留下失败回执和原片，用 `examples/Cutleaf/tools/roundtrip-ios /path/to/portrait.mp4` 只重放出错的最后一段。下面这段提示词也适合定位别的复剪偏差。

> 复现 `androidToIos` 的时长差，先核对输入文件摘要。分别给出编辑计划、编码样本、系统播放器和重新导出文件的时间依据。列出哪一个预测与界面冲突。保持媒体验收阈值，写出至少一个必须失败的反例。修复后从新设备重跑整个流程。

这台 Android 模拟器把 11.75 秒的拼接时间线编码成 353 帧，帧率为 30 fps。播放时按文件的旋转元数据把 1280 × 720 的编码画面转为 720 × 1280。iOS 取 `353 ÷ 30 ÷ 0.5`，给出 23.533 秒的编辑计划。

| 测量对象 | 实际值 | 用来检查什么 |
| --- | --- | --- |
| iOS 输出的 H.264 视频流 | 705 个样本，时间基 1/600，14,100 个刻度，共 23.500 秒 | 用于判断再次编码后的视频样本跨度 |
| 同一 MP4 的电影头、轨道头和单段编辑列表 | 14,120 个刻度，共 23.533 秒 | [编辑器](ios/Sources/Render.swift)按 AVFoundation 的 `timeRange` 打开。界面应显示 `00:23.53`，运行时应报告 `23533` 毫秒 |
| ffprobe 报告的 `format.duration` | 同一文件在 Mac 的 4.4.1 上为 23.533 秒，在 Ubuntu 的 6.1.1 上为 23.500 秒 | 解码器对这个字段的估算有差异。单看它会让相同测试随环境改变 |

[时长读取](tools/movie_clock.py)只用于本例的单轨静音成片，检查电影和轨道的时间是否一致，如有编辑列表还要检查它的区间和速率。[相册脚本](tools/ios_edits.py)要求整帧的播放时长与剪辑计划相差不超过 1 毫秒。若末尾只占一帧的一部分，重编码允许在同一帧内取整。画面可以在最后一个 30 Hz 样本后继续显示至多一帧。[媒体检查](../../simharbor/media_check.py)分别核对再编码的样本和容器，在这段整帧素材上仍用 10 毫秒的样本误差上限。将轨道时长改短一帧、替换成两段编辑，或造成两帧的样本缺口，都会触发[失败测试](../../tests/test_cutleaf.py)。

修正了验收脚本后，保留第一次失败的输入做了针对性复测，又从头重建两台设备运行完整场景。最后将竖屏片、存入照片前的文件和相册回读后的文件交给断网的 Ubuntu 容器。两套解码器复核出相同的播放时长和样本数。数据中的 `photosRegression` 对应第一次失败和定向复测，顶层 `independentReadback` 对应最后一轮。

## 把方法用在自己的 App 上

1. **先选一个能从外部验证的结果。** 例如记账应用新增 12.50 元支出，列表、余额和导出的 CSV 都应变化。写出初始余额、币种、舍入单位和错误输入的预期结果。最好让团队成员能在手工操作时也看懂。
2. **给三端同一个业务动作。** 将「保存一笔」映射到各端的可访问标识。先跑默认入口，再增加校验失败、取消、返回、冷启动等分支。避免用固定坐标和固定睡眠。用于计分的脚本、对照素材和导出解析器归操作者维护。
3. **把任务和修改分开。** 在 [项目检查](../../docs/sandbox-project.md)里确认打包清单，按实际目录调整构建参数。每个 Agent 拿到一个分支、必要文件和验收条件。先回传最小失败步骤、工作区版本和作业号，再修改源码。新版本需重新取得回执。
4. **比较用户结果和机器结果。** 如果金额显示正确，CSV 却多了一行，应先定位重复写入。断点返回不确定时读取现状，别再按一次保存。若交互的运动手感也在验收范围内，可以另用 [MotionLab](../MotionLab) 在相同输入下采集系统控件并对照独立实现。视频帧的判定不能代替界面动画的测量。
5. **把这次修复留给下一位 Agent。** 保留最小重现用例、修订号、允许的误差和一份会失败的反例。实例中的 Android 偏色就留下了亮度一致、颜色错误的单帧反例。下一次换剪辑引擎时，可以先运行回归检查，再投入三台设备。

### 如果浮层也要跟上系统动画

视频按每秒 30 帧导出，界面跟随屏幕刷新。假设新任务是「时间线滚动时，让悬浮提示和系统控件同时停住」，需要另设一项检查。两段成片完全相同，也可能在松手后晚一帧才显示提示。

可从仓库根目录运行 [MotionLab](../MotionLab) 的独立实验。它使用归档的系统滚动轨迹和同屏录像。这里演示验证手法，测量对象是系统滚动控件，不包含 Cutleaf 时间线。

```sh
./scripts/motion-demo --out "$lab/scroll"
open "$lab/scroll/index.html"
```

1. **先录参考。** 按真实刷新回调采集时间和位置，后台保存第 1、30、60……个样本的完整快照。其余帧只记变化，节点移出选区写 `remove`。静止时仍保留时间，便于分辨停顿和漏采。每次从最近快照开始，最多重放 29 次增量。这个 30 是存储间隔，与视频帧率无关。
2. **再求参数。** 在相同的触发方式和滚动距离下，拟合参考的位置随时间如何变化。逐平台比较候选函数，冻结进度表和时长。另一个控件只接收开始信号并独立计算位置，不能每帧跟读参考坐标。
3. **用新录制查偏差。** 同屏比较起步、25%、50%、75% 和停住的时刻，再看中间每一帧。归档 Android 样本里，中心间距始终小于一个录像像素，仍可早一至两帧到位。交给 Agent 的下一步应是检查触发时钟和停止条件。只放宽位置阈值会漏掉这类错误。见[系统运动实测](../../docs/system-motion.md#系统滚动的实测结果)和[采样原理](../../docs/system-motion.md#采样原理)。

### 目前的边界

- 三端对齐覆盖内置短片、文中指定的剪辑组合和模拟器。界面共享菜单、主要交互和视觉层级，平台系统栏、导入入口和部分布局仍有差别。误差检测会缩小画面，不能证明逐像素相同。
- iOS 和 Android 能导入外部素材，鸿蒙示例目前只处理内置 Coast。没有在真机、HDR、长素材或所有编解码器上证明一致性。编辑器不保存草稿，修改素材前请先保存需要的版本。
- 这次 Docker 模拟云端协调服务。原生 Worker 在 Mac 上调用各平台工具，iOS 需要 Xcode。传入未签名许可只针对临时鸿蒙模拟器。要把服务迁到其他主机，参考[备份和恢复](../../docs/cloud.md#7-换一套-docker-部署后继续开发)与[信任边界](../../SECURITY.md)。

### 收尾

保留工作区版本号、批次号和完整报告目录。先查看 `./scripts/sandbox status --recent 5`，确认任务结束。只在本机专用实例上执行 `./scripts/sandbox down`。这个命令保留 Docker 数据卷。若演练中途停止，记得撤销发出的授权，确认没有需要保留的文件再清理临时目录。
