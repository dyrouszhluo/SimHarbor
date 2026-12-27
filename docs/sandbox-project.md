# 从本地项目到三端验收

在解压后的 SimHarbor 根目录打开终端。Linux 和 macOS 装好 Python 3.9+ 就能执行 `new`、`sync`、`check`，无需 Git、Docker、账号或 SDK。原生构建和设备调试留给受信任的 Mac。已有工程可直接跳到[接入已有仓库](#接入已有仓库)。

## 新建并修改首页

下面用临时目录练习。要保留工程，请把 `work` 换成自己的可写目录。`Garden` 必须尚未存在。

```sh
work="$(mktemp -d)"
app="$work/Garden"
./scripts/sandbox new "$app" --name Garden --bundle dev.example.garden
./scripts/sandbox check -p "$app"
```

用浏览器打开 `$app/shared/index.html`，点击 Start 应变为 Ready。三个原生壳共用这份页面，项目根的 `sandbox.json` 定义三端任务。试着修改标题，保留按钮文字以便继续使用原来的断言。

```sh
python3 - "$app/shared/app.js" <<'PY'
from pathlib import Path
import sys
page = Path(sys.argv[1])
page.write_text(page.read_text(encoding="utf-8").replace("Garden", "My Garden"), encoding="utf-8")
PY
./scripts/sandbox sync -p "$app"
./scripts/sandbox check -p "$app" --offline
```

只改 `shared/`，由 `sync` 更新三份生成文件和 `trio.lock.json`。漏同步会报 `ASSETS_STALE`。若手改了生成文件，先备份并把改动移回 `shared/`，再恢复生成文件并同步。

**所有 `check` 都只读本地文件。** 上面的 `--offline` 将 Android 任务设为离线构建，查看 `data.jobs.android.offline` 即可确认。它要求选中 Android，检查时不会验证 Maven 缓存。实际离线构建需在 Mac [预备依赖](android.md)，鸿蒙的 ohpm 等仍可能联网。

## 接入已有仓库

保留已有目录结构，无需 `new` 或 `sync`。下面假设 Gradle 工程位于仓库根，模块为 `app`。将路径和 Debug 应用 ID 换成实际值。

```sh
work="$(mktemp -d)"
app=/path/to/GradleRoot
cat > "$work/android.json" <<'JSON'
{"kind":"android","package":"dev.example.app","debug":true}
JSON
./scripts/sandbox check -p "$app" --spec "$work/android.json" --exclude 'private/**' --files
```

每个平台可传一个 `--spec`。多端项目也可用一个 `--plan`，格式为 `{"version":1,"jobs":[...]}`，数组中直接放任务对象。两种方式互斥，省略时读取项目根的 `sandbox.json`。例如在上面的 Garden 工程中只选 iOS 和 Android：

```sh
./scripts/sandbox check -p "$app" --plan "$app/sandbox.json" --platform ios --platform android
```

工程在子目录时给对应任务加 `subdir`。参考 [iOS](../examples/cloud/ios-starter.json)、[Android](../examples/cloud/android-starter.json)、[HarmonyOS](../examples/cloud/harmony-starter.json) 和[工程配置](standalone.md#接入已有项目)。任务只接受原生作业，不能指定任意命令或自定义套件。

## 审查后在 Mac 运行

先按[本机服务启动步骤](standalone.md#首次启动)准备 Linux Docker 或 Mac 的 Lima / Docker。在执行 `run` 的 Mac 上启动本机协调服务，配好[各端工具链和镜像](standalone.md#可选的原生应用任务)。从 Linux 复制工程到 Mac 时保留可执行位，再核对摘要。构建脚本会在 Mac 上执行，只运行审查过的可信代码。

以下接续 **Garden** 示例，采用默认三端计划。已有仓库请在 `check` 和 `run` 两处都加上相同的 `--spec`、`--exclude` 等选项。需要离线构建 Android 时两处均加 `--offline`。

```sh
./scripts/sandbox check -p "$app" --files > "$work/check.json"
python3 -m json.tool "$work/check.json"
```

核对任务和文件清单，并检查文件内容。`--platform` 只选任务，**不会缩小上传目录**。扫描可能包含 Git 未跟踪或忽略的文件。用可重复的 `--exclude` 排除项目相对路径，例如 `--exclude 'private/**' --exclude 'secrets.json'`。排除符号链接，移走令牌、签名材料和私人数据。清单本身含文件名，也应妥善保管。

```sh
digest=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["data"]["digest"])' "$work/check.json")
./scripts/sandbox run -p "$app" --expect "$digest" --out "$work/review"
```

`data.digest` 绑定所选任务、筛选后的文件路径、内容和可执行位。`sharedSha256` 仅对应共享页面。遇到 `DIGEST_MISMATCH` 时尚未上传，重新检查变更后再批准。每次 `--out` 都用项目外的新目录。鸿蒙模拟器需要显示窗口时才加 `--allow-harmony-window`，仅在专用模拟器上允许未签名 Debug HAP 时加 `--allow-unsigned-emulator`。

若源码已在协调服务中，从回执取得 `workspace` 和已审查的 `revision`，可锁定该版本。显式指定本地计划或任务文件，不从远端加载任务。此时不用 `-p`、`--exclude` 或 `--expect`。

```sh
./scripts/sandbox run --workspace "$workspace" --at "$revision" \
  --plan "$app/sandbox.json" --out "$work/pinned"
```

## 看结果或恢复下载

打开 `$work/review/index.html`，逐端查看截图、回执和调试记录。`debug:true` 验证调试器暂停、读取调用栈、恢复和分离。Garden 还检查 Start → Ready。未写 `steps` 的任务不验证业务流程。相同页面摘要和各端通过都不能证明画面或行为完全一致。指定业务断点和跨端音画比较见 [Cutleaf 验收](mobile-workers.md)。

中断后从终端记录或 `status --recent 5` 找到批次，将 `batch` 设为对应的 `batchId`。Linux 和 Mac 均可从**本机同一套协调服务**取回已有结果，无需 SDK 或设备。

```sh
./scripts/sandbox status --recent 5
./scripts/sandbox status --batch-id "$batch"
./scripts/sandbox collect --batch-id "$batch" --out "$work/recovered"
```

`collect` 不提交任务或启动设备。它核对批次和回执，校验产物字节数和 SHA-256。`RUN_INCOMPLETE` 时查看各端阶段，运行中可稍后再取，失败则修复后发起新批次。Cutleaf 的 `agreement.passed=false` 会返回非零退出码，即使报告已写出。更多情况见[中断恢复](standalone.md#恢复中断的运行)。全部任务结束后用 `./scripts/sandbox down` 停止服务。
