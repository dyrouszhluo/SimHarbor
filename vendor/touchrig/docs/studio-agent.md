# Studio 里的 Agent

画布左下角可展开 Agent 对话框（工具栏的气泡按钮）。TouchRig 是 [ACP](https://agentclientprotocol.com/protocol/v1/overview) 客户端，通过 stdio 启动本机已安装的适配器，本身不需要模型密钥。

## 支持的 Agent

TouchRig 不安装、不下载任何东西。先自行安装适配器，并在终端里完成该 Agent 的登录。

| Agent | 启动命令 | 安装 | 来源 |
| --- | --- | --- | --- |
| Claude Code | `claude-agent-acp` | `npm install -g @agentclientprotocol/claude-agent-acp`（需 Node.js 22+） | [claude-agent-acp](https://github.com/agentclientprotocol/claude-agent-acp) |
| Codex | `codex-acp` | `npm install -g @agentclientprotocol/codex-acp` | [codex-acp](https://github.com/agentclientprotocol/codex-acp) |

适配器从 `PATH` 的绝对目录和常见目录查找，项目目录内的同名文件会被忽略。
其他 ACP Agent 可在启动 Studio 前设置 `APPLOOP_AGENT_COMMAND="命令 参数"`，视为未验证。

## 行为

- 只有点击「启动」才会运行进程，工作目录是当前项目，并自动带上本项目的 TouchRig MCP 服务。
- 每个 Studio 同时只有一个对话。刷新页面可恢复记录；「新对话」结束进程；退出 Studio 时整个进程组被结束。
- 权限请求总是交给你选择，选项来自 Agent。点「停止」或页面断开超过 150 秒，未处理的请求按取消回复。
- 不声明 `fs`、`terminal` 能力；Agent 用自己的工具读写文件。Agent 是否询问权限取决于它自身的设置。
- Agent 忙时发来的走查卡会排队（最多 10 张），本轮结束后依次发送；点「停止」会清空队列。
- 历史只保存在内存中，且有条数和大小上限。Agent 输出一律按纯文本显示。
