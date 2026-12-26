# <img src="simharbor/web/mark.svg" width="34" alt=""> SimHarbor

**Mobile Agent Sandbox Harness · 本地优先的 iOS 开发沙盒**

让编码 Agent 和开发者操作同一台 iOS 模拟器。从一个工程或一份需求出发，编译、运行、复现问题、下断点、修改代码，再用独立场景验证补丁。CLI、网页、MCP、Python 和 TypeScript 使用同一份 [v1 协议](contracts/operations.v1.json)。

本地 Mac 即可使用。核心依赖 Python 标准库、完整 Xcode 和 iOS Simulator，无需注册、购买云资源或提供模型密钥。可选 Docker 网关和隔离的 Agent 进程。

[English](README.en.md) · [快速上手](#快速上手) · [Agent 工作流](docs/agent.md) · [LLDB 与协议](docs/protocol.md) · [Limrun 能力对照](docs/limrun.md) · [架构](docs/architecture.md) · [实测](docs/validation.md) · [安全边界](SECURITY.md)

![本地控制台连接 iPhone 18 Pro，左侧为构建和模拟器控制，中间为实时画面，右侧为可操作元素](docs/images/console.png)

## 快速上手

在已完成首次启动配置的 Xcode 中安装 iOS 模拟器运行时。需要 Python 3.9+、`rsync` 和 Git。示例工程使用 Xcode 16+ 工程格式、iOS 17+ 和 SwiftUI，已在 Apple Silicon 的 Xcode 27.3 与 iOS 27.3 验证。旧版本兼容性见[验证记录](docs/validation.md)。

在本仓库根目录执行以下命令。

```bash
./harbor --pretty doctor
./harbor demo
./harbor serve demo
```

打开终端输出的私有 URL。可以点按或拖动中间的模拟器，使用右侧 **Inspect** 查看控件 ID，在 **Runtime** 中设置网络失败，在 **Debug** 中用 **Break on Save to journal** 添加断点，再按 **Attach debugger** 并点击收藏。左侧 **Run tests** 运行项目自带的 XCTest。

- 首次创建、启动模拟器和准备 XCTest 通道可能需要几分钟。以后 `./harbor demo` 复用同名设备。
- 链接含本地访问令牌，请保密。按 `Ctrl+C` 关闭网页服务。`./harbor stop demo` 关机并保留数据。`./harbor rm demo` 删除示例设备及其本地产物。
- [查看断点现场](docs/images/debug.png) · [查看真实录屏](docs/images/bookmark.mp4) · [查看手机布局](docs/images/mobile.png)

## 让 Agent 修一个真实可复现的缺陷

```bash
./harbor exercise repair
./harbor context repair
./harbor connect repair --edit
```

`exercise` 在独立副本里植入收藏状态无法跨启动保存的缺陷，用 iOS 模拟器验证第 6 步失败。`connect` 打印可复制到支持 stdio 的 MCP 客户端的 `mcpServers` 配置。配置绑定当前任务和沙盒。换任务后重新生成。

给 Agent 一段简短指令即可开始。

> 先用 harbor_discover 和 harbor_context 读取实际能力及验收条件。复现保存失败，用最小补丁修复持久化问题。不要改验收步骤。只有 harbor_verify 的 phase 为 verified 才能报告通过，并给出两轮证据。

没有配置 Agent 也可以用内置的确定性驱动走完整个流程。下面的命令接着使用上面刚创建、尚未修复的 `repair`。

```bash
./harbor loop repair --example
./harbor --pretty score repair --cohorts
./harbor export repair -o repair.patch
./harbor serve repair --edit
```

打开 **Agent** 页可查看首次失败、修改内容、重试次数和两轮截图。示例补丁针对被注入缺陷的副本。仓库里的 Beacon 源码已经包含正确实现。导出后可用 `./harbor rm repair --discard` 清理副本。

![任务记录与验收证据](docs/images/agent.png)

## 从零创建应用或接入现有工程

```bash
./harbor new ./Tally
./harbor up tally --project ./Tally --mode copy --run
./harbor task tally ./Tally/Tasks/feature.json
./harbor connect tally --edit
```

新工程包含 Xcode、Bazel、SwiftUI、XCTest、TouchRig 和两份验收任务。`feature.json` 要求增加一个独立的减一按钮并保证下界为零。可以用已接入的 Agent 开发，也可运行[示例 Python 客户端](examples/add_feature.py)。[完整命令](docs/agent.md#开发一个新功能)包含验收和补丁检查。

已有工程可以显式选择构建入口，以下各行是独立示例。

```bash
./harbor up inbox --project /path/to/Inbox.xcworkspace --scheme Inbox --mode copy --run
./harbor up buildbox --project /path/to/workspace --bazel //ios:App --mode copy --run
./harbor up preview --app /path/to/Simulator.app --run
```

默认 `mirror` 在每次构建前把原工程同步到沙盒。`copy` 只复制一次，适用于 Agent 可写任务。显式的 `live` 在原工程内构建。接入已有应用无需改源码即可使用 XCTest 交互、日志、截图和调试。声明 [TouchRig Debug 桥](docs/protocol.md#接入-touchrig)后才有业务状态与虚拟外设。

## 接口一览

| 工作 | 命令或入口 |
| --- | --- |
| 发现设备和动作 | `./harbor devices`、`./harbor describe demo --schemas`、`./harbor schema` |
| 构建与运行 | `./harbor build demo`、`./harbor run demo`、`./harbor test demo` |
| 观察与交互 | `./harbor tree demo --compact`、`./harbor tap demo place.save`、`./harbor screenshot demo` |
| 运行诊断 | `./harbor call demo app.status`、`./harbor logs demo`、`./harbor record demo 5`、`./harbor media demo /path/to/test.png` |
| 原生调试 | `./harbor lldb demo -- --batch -o 'bt all'` 或 `./harbor debug demo attach` |
| 接入模型 | `./harbor connect demo --device-only`、[MCP](simharbor/mcp.py)、[Python](simharbor/client.py)、[Node / TS](clients/node/index.mjs)、[JSONL](simharbor/driver.py)、[本地模型示例](examples/ollama_driver.py) |
| 从评审进入任务 | 在网页标注屏幕，运行 `./harbor task BOX spec.json --review ID` |
| 运行对照 | `./scripts/compare-agents`、`./scripts/compare-cache`、`./harbor score` |

## Bazel 与多设备

```bash
./scripts/setup-bazelisk
./harbor demo fast --profile bazel
./harbor --pretty run fast
./scripts/compare-cache
```

脚本把校验过的 Bazelisk 放入仓库内忽略跟踪的 `.tools/bin`。同一个数据根下的实例共享 Bazel 磁盘缓存，每个实例独立 output base。构建时同时生成 dSYM，按可执行文件的 UUID 和架构匹配符号。一次同源、独立输出目录的[本机测量](docs/validation.md)从 41.6 秒变为 6.4 秒，命中 186 个磁盘缓存条目。实际收益取决于工程、工具链和机器负载。

```bash
./harbor matrix examples/tasks/recovery.json --project examples/Beacon \
  --device 'iPhone 16' --device 'iPad Pro 11-inch (M5)' --jobs 1
```

先用 `./harbor devices` 查看本机支持的机型。矩阵从一次源码快照分配临时设备、保存报告，再删除实例。默认串行，最多 4 个并发作业。单台 Mac 初次启动模拟器时开销很大，建议先用一个作业验证。

也可以为每个失败的副本启动一个独立的 JSONL 编程驱动，比较最终代码、断言和补丁。见[多设备编码实验](docs/agent.md#多设备编码实验)。

## Docker 和隔离

已有本地 Docker 引擎可用 `./harbor serve demo --docker`。没有引擎时，可以在 Mac 上创建项目专用的 Lima/VZ Linux 虚拟机。

```bash
./scripts/isolated serve demo
# 关闭网页服务后，按需停止专用虚拟机
./scripts/isolated stop
```

网关及可选 JSONL 驱动运行在容器里，不挂载项目、用户主目录或 Docker socket。iOS 模拟器、编译、测试和调试仍在受信任的 Mac 上执行。**请仅构建可信工程**。分离工作区和模拟器不能防御恶意构建脚本。远程多租户调度、认证和 macOS 整机隔离属于后续工作。详见[部署图](docs/architecture.md)和[安全边界](SECURITY.md)。

## 贡献与许可

```bash
python3 -m unittest discover -q
./scripts/contracts --check
./scripts/smoke-ios
```

前两项无需启动模拟器。最后一项会在 Mac 新建临时设备并运行真实 LLDB、TouchRig、两轮 UI 验收和 XCTest。见[贡献指南](CONTRIBUTING.md)。

本仓库以 [MIT](LICENSE) 开源。复用了 [TouchRig](https://github.com/dyrouszhluo/TouchRig) 的 MIT 实现，完整归属见[第三方声明](THIRD_PARTY.md)。Limrun 是公开工作流的参考来源。
