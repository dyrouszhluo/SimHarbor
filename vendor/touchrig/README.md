# TouchRig

**给编码 Agent 用的客户端研发工具链。** 在你的 App 里集成一个 Debug SDK，Agent 就能自己构建、运行、操作 App，读到它的运行时状态，定位问题、改代码并验证修复，不用你截图、复制日志或转述现象。

TouchRig 在 macOS 上运行，目前支持 iOS 模拟器和 Android，[Chrome 和鸿蒙在计划中](#平台支持)。命令行、MCP 和 Agent Skill 共用一套实现，运行它不需要模型密钥。项目原名 AppLoop，命令仍叫 `apploop`。

## Agent 能看到什么

| Agent 想知道 | 用什么 | iOS 模拟器 | Android |
| --- | --- | :---: | :---: |
| 内存、CPU、线程、发热 | `session inspect SID process` | ✓ | ✓ |
| 当前页面、控制器层级、视图树 | `session inspect SID screen` | ✓ | ✓ |
| UserDefaults、沙盒文件、缓存 | `session inspect SID storage` | ✓ | ✓ |
| 数据库的表和内容 | `session inspect SID database` | ✓ 只读 SQL | ✓ 只读 SQL |
| 网络请求、响应、耗时、错误 | `session inspect SID network` | ✓ | ✓ 需 OkHttp |
| 推送权限、收到的推送 | `session inspect SID push`，发送用 `session push` | ✓ | 只读，不能发送 |
| 登录态、路由等业务状态 | `session stream`、`android stream` | ✓ | ✓ |
| 断点、调用栈、局部变量 | `session debug`（LLDB） | ✓ | — |
| 动画每一帧的位置 | `session watch`、`motion run` | ✓ | — |
| 崩溃、ANR 和崩溃前的日志 | `fault list`、`android diagnostics` | ✓ | ✓ |
| 出故障前发生了什么 | `session timeline`、`android timeline` | ✓ | ✓ |

命令都以 `bin/apploop` 开头，`SID` 是会话 ID。Android 读取状态用 `android inspect --kind process`，类别名相同，见[状态读取](docs/inspect.md#android)。每一项都有对应的 MCP 工具，见[功能清单](docs/features.md)。

## 怎么工作

TouchRig 分两端：App 内的 SDK 负责采集和发送，Mac 上的主机端负责接收，再交给 Agent。

```mermaid
flowchart LR
    subgraph app[你的 App · Debug 包]
        S[RuntimeKit<br/>采集、脱敏、发送]
    end
    subgraph mac[Mac · TouchRig]
        H[会话<br/>接收、校验、保存]
        T[构建 · 模拟器 · LLDB · 回归]
    end
    A[编码 Agent]
    S <-->|本机认证通道| H
    H <-->|CLI / MCP| A
    T <-->|CLI / MCP| A
```

- **发送端**只编译进 Debug 包，并且只在 TouchRig 启动 App 时才工作。密码、令牌、Cookie 等字段在离开 App 之前就被替换。
- **接收端**启动专用的一次性模拟器，结束后回收，不碰你已有的模拟器。

## 快速开始

需要 Apple Silicon Mac、完整 Xcode 和 iOS Simulator runtime，Python 3.9 以上。Android 另需 [SDK、AVD 和 JDK 17](docs/android.md)。

**1. 先用内置演示跑通**

```sh
bin/apploop --json session start --demo
bin/apploop --json session status "$SID"
bin/apploop --json session inspect "$SID" process
```

第一条命令返回会话 ID，把它设为 `SID`。状态变成 `running` 后就可以读取。用完执行 `bin/apploop session stop "$SID"`。

**2. 接到你的 Agent**

Claude Code 用插件，Skill 和 MCP 会一起装好：

```text
/plugin marketplace add dyrouszhluo/TouchRig
/plugin install touchrig@touchrig
```

Codex 和其他宿主：

```sh
bin/apploop setup --target codex            # 先预览，加 --apply 才写入
bin/apploop --project "$PROJECT" setup --target mcp --profile ios   # 打印 MCP 配置
```

**3. 集成到你的 App**

```sh
bin/apploop --project "$PROJECT" --json integrate plan      # 只看改动，返回 planDigest
bin/apploop --project "$PROJECT" integrate apply --digest "$PLAN_DIGEST"
```

集成会加入 SDK 文件和启动代码，可以随时用 `integrate remove` 还原，见[接入说明](docs/integrate.md)。没有现成工程时，用 `apploop new` 生成一个。

然后直接把任务交给 Agent：

> 用 $apploop 查一下为什么保存后列表没有刷新。看网络请求有没有发出、数据库里写了什么，修好后重跑同一个场景给我看结果。

## Agent 的完整流程

| 阶段 | 做什么 | 入口 |
| --- | --- | --- |
| 构建 | 编译 Debug 包，返回结构化的错误 | `build`、`android build` |
| 运行 | 启动专用模拟器和 App | `session start`、`android emulator-start` |
| 操作 | 点按控件、执行测试动作、设置网络 Mock | `session tap`、`session runtime` |
| 观察 | 上表的各种运行时状态 | `session inspect` 等 |
| 定位 | 断点、时间线、崩溃报告 | `session debug`、`fault show` |
| 验证 | 重跑原来失败的场景，核对断言没有被改弱 | `scenario run`、`journey run`、`motion run` |

需要你指出界面问题时，打开 `bin/apploop canvas`，在运行中的画面上圈一下，写一句话。Agent 会收到截图、选区和视图层级，处理完评论自动消失，见[走查说明](docs/walkthrough.md)。

![在运行中的 App 上框选按钮，在旁边的输入框写下要改什么](docs/images/review-comment.png)

## 增强的模拟器

普通 iOS 模拟器给不了的输入，TouchRig 可以送进 App，让 Agent 不用真机也能调试：

| 能力 | 用途 |
| --- | --- |
| [相机与麦克风](docs/09-p2.md) | 送入合成画面和声音，或在你授权后使用 Mac 的设备 |
| [相册](providers/gallery/README.md) | 导入图片和视频 |
| [Apple Pencil](docs/native-pencil.md) | 向 PencilKit 画布写入带压力和角度的笔迹 |
| [蓝牙外设](providers/gatt/README.md) | 应用内虚拟 GATT，不经过真实蓝牙 |
| 推送 | 不经过 APNS 服务器，直接向模拟器发送推送 |

这些能力作用于应用内的特定接口，各自的限制见对应文档。

## 平台支持

| 平台 | 状态 |
| --- | --- |
| iOS 模拟器 | 主要支持平台，上面的能力都可用 |
| Android | 构建、模拟器、UI 操作、运行时状态读取、Mock、崩溃与 ANR 可用；断点调试、动画观测和发送测试推送还没有 |
| iOS 真机 | 只有安装、启停和运行测试计划，没有 SDK 通道 |
| Chrome | 计划中，尚无实现 |
| 鸿蒙 | 计划中，尚无实现 |

SDK 与主机之间的读取协议不绑定平台，新平台实现同一组消息即可接入。

## 安全边界

- SDK 只进 Debug 包，Release 编译时整体排除。通道只在本机回环地址上，每次会话使用新密钥。
- 数据库只读。不读取 Keychain 和 Keystore。脱敏按字段名判断，写在普通字段里的敏感内容仍可能被读到，请使用测试账号。
- 读取画面、使用 Mac 的相机和麦克风、操作已有设备，都需要你逐次授权。
- 构建会执行项目自己的脚本，只对可信的源码使用。

## 文档

- **使用**：[功能清单](docs/features.md) · [运行时读取](docs/inspect.md) · [动画观测](docs/animation-watch.md) · [动画评测](docs/motion-checks.md) · [调试器](docs/debugger.md) · [崩溃与日志](docs/diagnostics-kit.md) · [Android](docs/android.md)
- **接入**：[集成到已有 App](docs/integrate.md) · [RuntimeKit API](providers/runtime-kit/README.md) · [MCP 分组](docs/mcp-profiles.md) · [安装与卸载](docs/setup.md)
- **回归**：[场景](docs/07-usage.md) · [跨端场景](docs/journey.md) · [本地 CI](ci/README.md) · [故障交接](docs/agent-handoff.md)
- **项目**：[架构](docs/01-architecture.md) · [更新记录](CHANGELOG.md) · [参与贡献](CONTRIBUTING.md)

## 开发

```sh
tools/check-host.sh
python3 tools/package_skill.py /absolute/new/path/apploop
```

主机测试需要 Xcode、Swift、Node.js 和 Git，不需要设备。分层验证见[验证手册](docs/verification.md)。

[MIT 许可证](LICENSE) · Copyright (c) 2026 AppLoop contributors
