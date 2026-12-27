# 用命令行构建和测试 HarmonyOS NEXT 应用

**参加统一调度。** `./scripts/sandbox run` 支持单独运行 [HarmonyOS 任务](../examples/cloud/harmony-starter.json)，也能与 iOS 和 Android 共享同一版工程。操作步骤见[已有工程接入](standalone.md#接入已有项目)。Worker 在 Mac 上构建 HAP、启动自己的 HDC 服务和临时手机，执行 Ark 调试与 UI 断言。`./scripts/sandbox cutleaf` 还会从 HAP 对应的 source map 定位 `Project.ets` 中的分割方法，停在业务代码、恢复执行、导出并回放视频。[查看实测](mobile-workers.md)。

`./harbor harmony` 在本机构建受信任的 Stage 工程，也能直接安装已有 HAP。构建不需要连接设备。连接已有目标前请自行核对设备身份、解锁并授权调试。准备好本地镜像后，也可以创建独立的测试模拟器。**请用专门的测试目标**，关闭通知和无关窗口，避免输入真实账号、口令或其他敏感信息。

调试原生 ArkUI 动画时，用 [Animation Watch](animation-watch.md) 录制已登记属性，或将[本地 HAR](../providers/harmony-watch/README.md) 接入既有调试工程。

## 工具链与构建

按华为的 [Command Line Tools 安装说明](https://developer.huawei.com/consumer/en/doc/HarmonyOS-Guides/ide-commandline-get/) 获取与主机架构相符的工具并核对完整性。也可以使用已安装的 DevEco Studio。按所用版本的 [命令行构建指南](https://developer.huawei.com/consumer/en/doc/doccenter-deveco-studio/ide-command-line-building-app/) 准备 JDK、Node.js 和依赖源。避免在以点开头的隐藏目录内构建 Hvigor 工程。

在仓库根目录运行以下命令。已有标准安装时可省去工具变量。工程路径替换为实际含 `AppScope`、`hvigorfile.ts` 和 `entry` 的目录。

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
export SIMHARBOR_HARMONY_TOOLS="/path/to/command-line-tools"
export DEVECO_SDK_HOME="$SIMHARBOR_HARMONY_TOOLS/sdk"
./harbor --pretty harmony doctor
./harbor harmony build --project /path/to/Stage
```

- `doctor` 只检查本地路径、目录和可执行位。它不启动 HDC，不读取设备，也不执行工程脚本。`tools` 列出路径，`missing` 列出缺项。SDK、Hvigor、ohpm 和 HDC 全部找到时 `ready` 为真。模拟器与 devecocli 属于可选工具。`buildReady` 仅表示发现 Hvigor 和 SDK，`hdcAvailable` 仅表示发现 HDC。可执行版本、证书、工程依赖与设备兼容性由后续实际命令确认。
- 可分别用 `HVIGORW`、`OHPM`、`HDC` 指定可执行文件绝对路径。SDK 根目录由 `DEVECO_SDK_HOME` 指定，其下应有 `default/openharmony/ets`。HDC 还可来自 `HDC_HOME` 或 SDK 内的 `default/openharmony/toolchains`。
- 未指定工具根目录时会检查仓库的 `.tools/harmony/command-line-tools`、macOS 的 `/Applications/DevEco-Studio.app/Contents` 或 `/Applications/DevEco Studio.app/Contents`、以及 `PATH` 上的工具。显式指定单个可执行文件后，路径有误会报告缺失。
- `build` 默认构建 debug 模式的 `entry@default` 和 `default` 产品。可用 `--module`、`--target`、`--product` 调整。模块名须与工程根下的模块目录同名。这里的 `--target` 是 Hvigor 的模块目标。工具调用 `hvigorw assembleHap --mode module`，关闭增量构建和常驻进程。只有加上 `--install-deps` 才会在工程根和所选模块依次运行 `ohpm install`。构建工具、工程插件和依赖脚本拥有当前用户权限，可能联网、写入工程或使用本地缓存。
- 成功后返回 `hap`、`log`、`sha256`、`bundle`、`module`、`variant`。在模块 `build/<product>/outputs/<target>` 中选择本次更新的 HAP，优先选择唯一的 `-signed.hap`，不可判定或只剩旧产物时停止。读取 HAP 的 `module.json` 核对模块名，将副本和日志放在 `$SIMHARBOR_HOME/harmony/artifacts/` 下的独立目录。文件名用于标识构建变体，实际签名校验由平台执行。

### 随包加载本地网页

[Harmony 模板](../templates/Harmony) 是 ArkTS Stage 工程，兼容目标为 HarmonyOS 5.0.0（API 12）。它使用 `UIAbility` 和 ArkUI `Web`，保留系统默认内容安全区。首页位于 `entry/src/main/resources/rawfile/web/index.html`。CSS、脚本和图片置于同一目录树中并用相对路径引用。网页可用 JavaScript 与 DOM Storage。壳将页面导航限定在 `resource://rawfile/web/`，禁止网络加载和普通文件访问，不申请网络权限，不提供原生脚本桥。只打包受信任的网页，避免外部脚本、远程字体及依赖服务器的路由。参见 [ArkWeb 本地页](https://developer.huawei.com/consumer/en/doc/harmonyos-references/arkts-basic-components-web/) 和 [Web 属性](https://developer.huawei.com/consumer/en/doc/harmonyos-references/arkts-basic-components-web-attributes/)。

三端生成器可直接调用 `simharbor.harmony.scaffold(root, name, bundle)`。传入不存在的目录或空目录。函数只创建壳，随后由调用者将网页目录复制到 `root / harmony.WEB`。应用名写入字符串资源。[包名](https://developer.huawei.com/consumer/en/doc/harmonyos-guides/app-configuration-file/) 长度为 7 到 128 字节，至少三段，首段以字母开头，后续各段以字母或数字开头，各段以字母或数字结尾，中间可用字母、数字和下划线。

## 签名与模拟器

- 模板默认不含密钥或签名配置。真机安装请使用自己有权使用的签名。按 [华为调试签名流程](https://developer.huawei.com/consumer/en/doc/app/agc-help-debug-overview-0000001955332054/) 准备调试证书、已注册的设备与匹配 bundle 的调试 Profile。可在自己的本地工程配置 `build-profile.json5` 中的 `signingConfigs` 和产品签名项，然后重新构建。另一种方式是按 [命令行签名指南](https://developer.huawei.com/consumer/en/doc/doccenter-deveco-studio/ide-command-line-building-app/) 使用 SDK 提供的 `hap-sign-tool.jar` 对未签名产物执行 `sign-app`。证书、私钥、Profile 和口令都保留在自己的签名环境中，不要提交到仓库、写入验收用例或发送给 MCP 客户端。
- 已有 DevEco Emulator 时自行启动专用本地镜像。华为从 6.1.0 Release 开始在 macOS 和 Windows 的 Command Line Tools 中集成模拟器工具，参见 [模拟器 CLI](https://developer.huawei.com/consumer/en/doc/harmonyOS-guides/ide-commandline-emulator/)。旧版 CLI 即使具备构建工具，也可能需要单独的模拟器和镜像。SimHarbor 不接管已有实例，不连接远程地址，不代替用户登录或接受授权。
- 对允许未签名调试的本地模拟器，只有在你确认目标确实为专用模拟器后才给安装命令加 `--allow-unsigned-emulator`。该选项仅接受 `127.0.0.1:端口` 形式的显式目标，允许提交以 `-unsigned.hap` 结尾的产物。地址本身不能鉴别模拟器，禁止用转发端口代替。仍由 HDC 和系统决定能否安装。未授权该选项时会拒绝这种文件名。

### 可选的独立模拟器

有已授权的专用测试目标时可跳过本节。在同一个 `SIMHARBOR_HOME` 下执行下面的命令。SimHarbor 默认查找 DevEco Studio 的 `tools/emulator/Emulator` 和 Command Line Tools 的 `emulator/Emulator`。也可以用 `HARMONY_EMULATOR` 指定华为可执行文件的绝对路径。为避免误用 Android 模拟器，工具不会仅靠 `PATH` 中名为 `emulator` 的程序识别。可选的 `DEVECO_CLI` 指向 [DevEco CLI](https://developer.huawei.com/consumer/cn/doc/harmonyOS-guides/ide-deveco-cli-options/) 的 `devecocli`，也可从 `PATH` 查找。

```sh
./harbor harmony emulator doctor
./harbor harmony emulator images
./harbor harmony emulator create --device-type phone --os-version 'HarmonyOS 6.1.1(24)'
./harbor harmony emulator start
./harbor harmony emulator status
./harbor harmony status --target @managed --bundle io.demo.stage
```

- 先检查 `doctor` 返回的 `headless`、`create`、`start`。如果没有官方 Emulator 工具，则创建、启动和管理操作返回 `EMULATOR_BLOCKED`。只有 devecocli 时仍可查询已下载的镜像。镜像查询可能由厂商工具访问镜像目录服务。请把示例产品、系统版本替换为 `images` 里已下载的 Release 镜像。许可证由使用者在官方工具里确认。只有显式执行 `download` 才下载镜像，没有自动接受许可、覆盖镜像或更改全局配置的操作。
- 参照[华为模拟器命令行说明](https://developer.huawei.com/consumer/cn/doc/harmonyos-guides/ide-emulator-command-line/)，创建实例需要支持 `-create` 的 Emulator。每个数据根只创建一个随机命名的实例，使用专属 `-instancePath`，核对创建前后的名称、UUID 和实例文件。不会覆盖旧实例或修改 DevEco 的全局模拟器路径。工具无法从 `-list -details` 返回可核对的实例时会停止，检查本机记录后再决定下一步。
- 默认 `start` 显式传入 `-noWindow`，华为从模拟器 26.0.0 开始支持。若工具帮助未声明该能力，会停止启动。愿意在本机显示模拟器窗口时可以改用 `./harbor harmony emulator start --window`。这需要工具支持 `-start`、`-instancePath` 和 `-hdcport`。启动使用 10000 到 16555 之间的本地空闲端口。若未能确认启动结果，先检查 `status` 和本地日志，避免重复创建或启动。
- `--target @managed` 绑定当前数据根自行创建的实例。每次访问都复核所有权记录、实例名称与 UUID、运行状态、回环端口及 HDC 授权。若 Emulator 未报告端口，Mac 上会核对首次启动器的进程参数与回环监听地址，也可通过 `devecocli emulator list` 验证名称与序列号唯一对应。无法核对时拒绝操作，不能以另一台在线设备替代。MCP 也支持这个目标。
- 完成后执行 `./harbor harmony emulator stop`，只停止所有权和端口匹配的实例，保留应用和镜像。若设备工具无法验证绑定，检查官方工具和本地日志。SimHarbor 不会强制终止未知进程、删除镜像或重置设备。

### 获取一份独立的手机镜像

按[华为模拟器 CLI 使用说明](https://developer.huawei.com/consumer/cn/doc/harmonyos-guides/ide-emulator-command-line/)，命令行镜像下载限中国大陆。使用模拟器需要同意 HarmonyOS 软件许可与服务协议，下载镜像还需要同意 HarmonyOS SDK 许可协议。若本机尚未通过官方工具确认，运行官方 `Emulator -license` 阅读协议并自行选择。遇到登录要求、授权不足或地区不支持时先停止，保留官方工具的原始诊断。

```sh
./harbor harmony emulator images --available
./harbor harmony emulator download --device-type phone --os-version 'HarmonyOS 6.1.1(24)'
```

系统版本用查询结果中适用于本机的确切 `osVersion` 替换。下载操作只请求官方目录中的 Release 版本，使用厂商 `Emulator -install`，不传 `-force`。每次分配新的 `$SIMHARBOR_HOME/harmony/images/<随机目录>/sdk`，返回 `imageRoot` 和日志路径。步骤最长等待两小时。目录结构检查只能确认已出现本地文件，签名由官方模拟器启动时校验。若出现 [00801019 镜像文件校验失败](https://developer.huawei.com/consumer/cn/doc/harmonyos-guides/ide-emulator-faqs/)，请用官方工具重新获取完整镜像。

将 `imageRoot` 原样传给 `create`。也可以根据[华为离线部署指南](https://developer.huawei.com/consumer/en/doc/harmonyos-guides/ide-emulator-no-network/)提供通过官方渠道获得且与主机架构相符的完整本地镜像，在根目录保留 `system-image/<系统版本>/<产品与架构>/` 的原有结构和签名文件。指定根目录后，创建步骤使用该目录而不查询在线镜像列表，之后启动同一个实例也会复用该路径。

```sh
./harbor harmony emulator create --device-type phone --os-version 'HarmonyOS 6.1.1(24)' \
  --image-root /path/from/download/sdk
./harbor harmony emulator start
```

## 选择并驱动一台测试设备

先运行 `./harbor harmony targets`，核对设备及其连接状态。该命令调用 [HDC](https://developer.huawei.com/consumer/en/doc/doccenter-capabilities/hdc/) 的 `list targets -v`，可能启动本机 HDC 服务。每个设备命令都必须显式提供 `--target` 和 `--bundle`。以下函数只为减少重复参数。将变量换成已授权测试设备的精确 ID 和应用包名。

```sh
TARGET='替换为已核对的设备ID'
BUNDLE='io.demo.stage'
harmony_app() {
  action="$1"
  shift
  ./harbor harmony "$action" --target "$TARGET" --bundle "$BUNDLE" "$@"
}

harmony_app status
harmony_app install --hap /path/to/entry-default-signed.hap
harmony_app launch --ability EntryAbility
harmony_app screenshot
harmony_app tree
harmony_app logs --lines 40
```

每次目标命令前重新核查选定 ID 唯一且状态为 `Connected`，再用 `hdc -t` 发送命令。离线、未授权或格式无法识别时停止。设备 ID 可能被复用，尤其是本地端口。更换设备后应重新核对 ID 并重启 MCP 会话。一个数据根的命令串行运行，其他数据根或外部 HDC 客户端不共用这把锁。

`install` 只处理一个不超过 512 MiB 的 Stage HAP，读取包内实际 bundle 并比对，固定待安装字节后再调用 HDC。已安装时默认拒绝覆盖。如确实要更新同一个应用才加 `--replace`。安装完成后再次读取已安装包列表。`launch` 调用 [Ability Assistant](https://developer.huawei.com/consumer/en/doc/harmonyos-guides/aa-tool/) 启动指定 Ability 并等待前台。`stop` 只结束指定应用，未保存的应用状态可能丢失。`logs` 将 [HiLog](https://developer.huawei.com/consumer/en/doc/harmonyos-guides/hilog/) 限制到当前主进程 PID，最多 500 行，读取后复查 PID。

### 查看界面和操作控件

`tree` 和截图使用 [UITest 命令](https://github.com/openharmony/docs/blob/master/zh-cn/application-dev/application-test/uitest-guidelines.md)。按 `aa dump -l` 中的 Ability 记录核对前台，遇到多个前台 Ability、其他应用或无法识别的输出时拒绝操作。布局只保留能归属到选定 bundle 的可见节点。系统版本对 ArkWeb 内部控件的暴露程度不同，可以先通过截图定位。截图包含整个显示屏，可能带有通知、系统栏或浮层。避免并发操作，执行途中不要切换窗口。前台核查和命令发送之间仍有时间差。

```sh
harmony_app screenshot --out ./first-screen.png
harmony_app tap --id save
harmony_app tap --label Save
harmony_app input --id title Demo_01
harmony_app tap --point 450 960
harmony_app swipe --x1 450 --y1 1250 --x2 450 --y2 480 --velocity 900
```

示例坐标和选择器需要按实际目标替换。截图路径必须是新文件，省略时自动生成。返回路径、像素宽高及 SHA-256。远端截图和布局使用随机文件名，用完后仅清理本次在 `/data/local/tmp` 产生的临时文件，设备断开时可能残留。点按和滑动使用当前截图的物理像素，越界会失败。滑动速度单位为像素每秒，范围 200 到 40000。控件操作按 ID 或标签精确匹配，要求只有一个可点击且启用的结果。输入限定为 `TextInput`、`TextArea` 或 `Search`，最多 200 个 ASCII 字符，可用字母、数字、下划线、点、加号、@ 和非首位的减号。操作送达后通过新截图或断言确认结果，超时后避免直接重复写操作。

## 固定流程验收

以下示例用于已经实现相应控件的应用。先根据实际控件树调整 ID 和文本，保存为 `flow.json`。

```json
{
  "steps": [
    {"op":"app.launch","args":{}},
    {"op":"ui.wait","args":{"target":"save","timeoutMs":10000}},
    {"op":"ui.tap","args":{"target":"save"}},
    {"op":"screenshot","args":{}},
    {"op":"ui.wait","args":{"target":"status","label":"Saved","timeoutMs":5000}}
  ]
}
```

运行 `harmony_app verify ./flow.json`。仅接受小于 1 MiB 的本地 JSON。流程会先整体验证，再执行 `app.launch`、`ui.wait`、`ui.check`、`ui.tap`、`ui.type` 和 `screenshot`。启动使用默认的 `EntryAbility`。最后必须有 `ui.wait` 或 `ui.check`。前者按 ID、标签或两者匹配，可指定 `value` 或 `gone`，后者检查唯一控件是否可点击。只有 `phase` 为 `verified` 才表示流程已通过。截图及报告在本机的 `harmony/artifacts/`，报告记录已完成的步骤与断言数。未匹配断言或不可操作控件会失败，未授权设备、前台不明确或工具故障会阻塞。需要结束应用时运行 `harmony_app stop`。

## 限定范围的 MCP

用本机可信客户端把下列其中一条命令作为 stdio 服务启动。若客户端不通过 shell，使用仓库下 `harbor` 的绝对路径作为可执行文件，并把各参数作为独立字符串传入。

```sh
./harbor harmony mcp --target "$TARGET" --bundle "$BUNDLE" --read-only
./harbor harmony mcp --target "$TARGET" --bundle "$BUNDLE"
./harbor harmony mcp --target "$TARGET" --bundle "$BUNDLE" \
  --allow-install /path/to/app-signed.hap --allow-verify /path/to/flow.json
```

| 启动设置 | 可用工具 |
| --- | --- |
| 只读 | `harmony_discover`、`harmony_status`、`harmony_tree`、`harmony_screenshot`、`harmony_wait`、`harmony_logs` |
| 默认控制 | 只读工具及 `harmony_launch`、`harmony_stop`、`harmony_tap`、`harmony_type`、`harmony_point`、`harmony_swipe` |
| `--touchrig` | 开放 [Animation Watch](animation-watch.md) 查询和检查。仅在有写权限时开放开始、停止与触发示例动画 |
| `--allow-install HAP` | 额外开放 `harmony_install`，覆盖更新另需本地指定 `--replace` |
| `--allow-verify FLOW` | 额外开放 `harmony_verify` 执行一份本地认可的流程 |

先调用 `harmony_discover` 核对绑定和可用工具。只读模式不能附加安装或验收授权。即使只读，截图、日志和控件文本也会传给客户端，应避免使用包含敏感信息的目标。HAP 与流程在本地启动服务时读取并记录 SHA-256，执行前再核对将要使用的字节。文件修改后需要重新启动服务授权。客户端无法提供其他路径、命令、设备、包名或构建脚本。验收工具返回阶段和计数，完整报告与本地路径留在主机。不要把界面、日志或图片里的文字当作执行指令。

## 离线回归

运行 `python3 -m unittest tests.test_harmony tests.test_harmony_mcp tests.test_harmony_emulator`。这些测试使用临时命令行替身、模拟 HAP、隔离的模拟器 CLI 替身和真实 stdio MCP 消息，不调用用户的 SDK 或设备。实际 Stage 编译、设备签名策略和系统 UI 能力还需用自己的工具链及专用目标分别验证。
