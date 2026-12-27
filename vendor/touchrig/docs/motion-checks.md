# 动画检查（motion checks）

[动画观测](animation-watch.md)把动画过程录成数字，动画检查在它之上给出结论：用一份 JSON 写明应该发生什么，触发、录制、判定，输出 `passed`、`failed` 或 `inconclusive`。范围与观测相同，仅 iOS 模拟器的 Debug 应用。

原则只有一条：**证据不足就是 `inconclusive`，永远不算通过。**

## 用法

```sh
bin/apploop --project P --json motion list
bin/apploop --project P --json motion run --name sheet --session-id "$SID" --bundled
bin/apploop --project P --json motion check --name sheet --session-id "$SID" --bundled
```

| 命令 / MCP | 参数 | 行为 |
| --- | --- | --- |
| `motion list` / `apploop_motion_list` | 无 | 列出项目和内置的检查文件 |
| `motion run` / `apploop_motion_run` | `name`、`sessionId`，可选 `bundled`、`repeat`（1–10） | 每轮开始录制、触发一次、等 `settleMs`、停止、判定 |
| `motion check` / `apploop_motion_check` | `name`、`sessionId`，可选 `bundled`、`recordingId` | 只判定已有录制（默认最新一份），不触发；会话结束后也可用 |

`run` 中触发失败会先停止录制，再返回原错误，不产生结论。

## 检查文件

项目文件放在 `apploop/motion/<name>.json`，内置示例在 `examples/motion/`。上限 32 KiB，键不可重复，未知字段报错并指出位置。

```json
{
  "version": 1,
  "targets": ["lab-sheet"],
  "trigger": {"action": {"name": "animate", "args": {"scene": "sheet"}}},
  "settleMs": 900,
  "checks": [
    {"id": "slides-down", "type": "moves", "node": "lab-sheet", "channel": "y", "minDelta": 200},
    {"id": "one-way", "type": "noReversal", "node": "lab-sheet", "channel": "y"}
  ]
}
```

| 字段 | 说明 |
| --- | --- |
| `targets` | 1–8 个录制目标（accessibilityIdentifier 或类名） |
| `trigger` | `{"action":{"name","args"?}}` 执行 RuntimeKit 注册的动作，或 `{"tap":"id"}` 点击 |
| `settleMs` | 触发后等待时间，100–5000，默认 1500。要长过动画本身 |
| `checks` | 1–32 项，`id` 不可重复 |

`node` 的写法与观测相同。`channel` 是 `x`、`y`、`w`、`h`、`opacity`、`rotation` 之一。判定只看当前值（presentation）。

| `type` | 字段 | 通过条件 |
| --- | --- | --- |
| `moves` | `channel`、`minDelta`（带符号，非零） | 首末净变化朝该方向且达到幅度 |
| `noReversal` | `channel`、`tolerance`（默认 0.5） | 没有超过容差的回退；去了又回来也算回退 |
| `maxOvershoot` | `channel`、`max` | 越过最终值的量不超过 `max` |
| `noJump` | `channel`（仅 `x`、`y`、`w`、`h`） | 没有单帧突跳（判定同观测的 `jump`） |
| `duration` | `minMs`、`maxMs`（至少一个） | 运动时长在范围内。首帧常缺失，会比代码里写的短约一帧 |
| `settles` | 无 | 结束时当前值等于目标值，且看到了静止 |
| `endsAt` | `rect`（通道的任意子集）、`tolerance`（默认 0.5） | 最终位置符合。静止节点也可判定 |
| `aligned` | `nodes`（两个，代替 `node`）、`tolerance`、`offset` | 两节点逐帧一致；`offset: true` 时只要求间距不变 |
| `smooth` | `maxMissed` | 该节点运动期间错过的显示周期总数不超过上限 |

## 读结果

```json
{"name": "sheet-wrong-way", "outcome": "failed",
 "runs": [{"recordingId": "…", "outcome": "failed",
   "checks": [{"id": "one-way", "type": "noReversal", "node": "lab-sheet",
               "outcome": "failed", "measured": 18.25, "limit": 0.5, "atMs": 1370.92}]}],
 "summary": {"passed": 7, "failed": 1, "inconclusive": 0}, "exitCode": 1}
```

`measured` 与 `limit` 是实测值和阈值，`atMs` 是录制内时间。需要追查时用 `recordingId` 调 `session watch frames`。`inconclusive` 带 `reason`：

| 情况 | 影响 |
| --- | --- |
| 录制中断、应用退到后台、达到上限、有截断帧 | 整份录制的所有检查 |
| `run` 中录制在停止前就自行结束 | 整轮 |
| 节点不存在，或匹配到多个（例如上一次场景的视图还在） | 该项 |
| 没有当前值；节点没有运动（`endsAt` 除外）；所查通道没有变化 | 该项 |
| 录制开始时已经在运动，或中间缺采样、开头缺超过两个采样 | 依赖完整过程的项 |
| 节点消失或录制结束时还在运动，或当前值没到目标值 | 依赖完整过程的项 |
| `aligned`：没有可比采样，或某段时间只有一方有采样 | 该项 |

过程不完整时，已经看到的违例仍判 `failed`（回退、突跳、超过 `maxMs`、错过帧过多、不对齐）；需要看到终点才能下结论的项（`moves`、`maxOvershoot`、`endsAt`、`minMs`）给 `inconclusive`。`settles` 在节点仍在且录制结束时当前值不等于目标值时判 `failed`。

动画结束后要让视图至少保留几帧。结束即移除的视图（多数消失动画）看不到终点，只能得到 `inconclusive`。用 `fillMode` 让当前值长期偏离目标值的动画同样如此。

## 退出码与 CI

| 退出码 | 含义 |
| --- | --- |
| 0 | 全部通过 |
| 1 | 至少一项失败 |
| 3 | 没有失败，但有项目无法判定；会话不可用等错误也可能是 3 |
| 2、4 | 参数或检查文件错误、内部错误 |

```sh
ci/check-motion.sh --project P --session "$SID" --output-dir out --bundled sheet pair
```

依次运行每个名称（之间停 1 秒），写出 `out/<name>.json` 和 `out/motion.junit.xml`（失败记 `failure`，无法判定和出错记 `error`），全部跑完后返回第一个非零退出码。`--output-dir` 必须是新目录。会话需事先启动且处于 running。

## 内置示例

对应 Input Lab 的动作 `animate`。

| 名称 | 预期 |
| --- | --- |
| `sheet` | 通过 |
| `sheet-wrong-way` | `one-way` 失败（先上移约 18 pt） |
| `pair` | 通过 |
| `pair-drift` | `together` 失败（最大相差约 77 pt） |

## 限制

- 继承观测的全部[限制](animation-watch.md#限制)。阈值以下的变化、没录到的视图、颜色和视频内容都不在判定范围内。
- 通过只说明列出的检查在这次录制里成立，不代表动画整体正确。
- `settleMs` 太短时，停顿后才开始的后续阶段可能录不到。
- 录制开销和机器负载会影响 `smooth` 与 `duration`，CI 阈值要留余量。
