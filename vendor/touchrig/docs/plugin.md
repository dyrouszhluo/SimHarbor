# 插件与评论提醒

## Claude Code

```
/plugin marketplace add dyrouszhluo/TouchRig
/plugin install touchrig@touchrig
```

插件包含 `apploop` Skill、stdio MCP 服务（以当前项目目录为 `--project`）、`bin/apploop` 命令，以及一个 `UserPromptSubmit` 钩子。需要 macOS 和 `python3`（3.9 以上）。本地检查清单：`claude plugin validate .`。

## 评论提醒做什么

在 Studio 圈选并发送评论后，下一次向 Agent 发消息时，钩子附带一段简短说明：未认领数量、最多 5 条的编号、引用和评论原文（最多 180 字，标为用户数据），以及读取和处理命令。

- 只读。不认领卡片，不创建状态目录，没有待处理评论时不输出。任何错误都静默退出，最长约 1 秒。
- 同一会话内不重复提示同一版本的卡片，记录在已有项目状态目录的 `hook-seen.json`。重开的卡片会再次提示。
- 它只在你发消息时触发，不会打断或唤醒空闲的对话。需要 Agent 主动等待时用 `review wait`。
- 项目目录须与打开 Studio 时的 `--project` 一致，并使用同一个 `APPLOOP_HOME`。

## Codex

Codex 支持 `UserPromptSubmit` 钩子，输出约定相同（[官方文档](https://developers.openai.com/codex/hooks)）。Skill 安装器不会写钩子配置，需要自行在 `~/.codex/hooks.json` 中加入，路径指向本仓库或已安装 Skill 里的脚本：

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 -B \"/绝对路径/TouchRig/apploop/pending_context.py\"",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

新增或修改过的钩子要先在 Codex 里用 `/hooks` 审阅并信任。本项目尚未在 Codex 中实测。

不配置钩子时，只依靠 Skill 规则：开始任务和收到 `touchrig://review/` 引用时查看走查卡。
