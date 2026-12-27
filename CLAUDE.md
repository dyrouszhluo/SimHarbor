# SimHarbor · Claude Code

当前版本支持[从一份源码独立启动](docs/standalone.md)和[三端原生 Worker](docs/mobile-workers.md)。先执行 `./scripts/sandbox doctor`。查看已有批次用 `./scripts/sandbox status --recent 3`。下文的交接快照记录的是早期环境，当前能力和实测范围以本分支为准。

通过[远程工作区](docs/cloud.md)参与并行开发时，从分配给你的 MCP 配置或 CLI 凭据开始。先读 `workspace_status`，在授权分支提交并核对指定版本的检查结果。把版本号、任务号和需要操作者验证的内容交回。原生构建、设备验收与跨分支合并由操作者执行。实测流程见[多 Agent 开发记录](docs/validation.md#多个-agent-协作开发-cutleaf)。

接手 `handoff/claude-mobile-sandbox` 时，先读 [完整交接记录](CLAUDE_HANDOFF.md)、[开发约定](AGENTS.md) 和 [实测证据](docs/handoff/EVIDENCE.md)。这是一份暂停开发时的快照。按用户本次指令决定工作范围，待办清单供排期参考。

修改 Harness 本身时参考 [CONTRIBUTING.md](CONTRIBUTING.md)。设备、工具链与复现前提见 [环境记录](docs/handoff/LOCAL_STATE.md)。汇报时请注明验证使用的源码版本、设备和未覆盖的步骤。
