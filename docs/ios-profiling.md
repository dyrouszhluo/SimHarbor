# iOS 模拟器的本地性能采集

在受信任的 Mac 上，对由 SimHarbor 启动的开发应用执行 `./harbor profile`。将下文的 `demo` 换成你的实例名。先让应用进入需要观察的状态，例如开始播放视频。默认只记录 5 秒 CPU 和常驻内存。

```sh
./harbor profile demo
./harbor profile demo --seconds 10 --include perf,stacks,logs
./harbor profile demo --include memory,heap,lsof,leaks
./harbor profile demo --seconds 5 --include all
```

每次只采集当前应用。运行前要求模拟器已启动，应用仍是本次安装和启动的进程，未附加调试器，且实例没有冻结任务。采集期间会占用实例锁，其他 SimHarbor 操作可能等待或返回 `BUSY`。本命令不启动、停止或重置应用，不接受自选 PID、可执行文件或输出路径。

## 采集内容

`--seconds` 可选 1 到 60 的整数。CPU、栈和日志共享近似相同的时间窗。内存与文件快照随后依次执行，只选快照时无需等待采样窗。符号化、系统权限检查和大进程的内存遍历会增加总耗时。

| `--include` | 本地文件 | 读法 |
| --- | --- | --- |
| `perf` | `perf.json` | 复用 `app.metrics` 的 macOS `ps` 采样。开始时读一次，之后约每秒一次，5 秒共 6 次。以 `samples[].elapsedMs` 为准。`cpuPercent` 是系统估算，繁忙的多核应用可超过 100%。`rssBytes` 为常驻字节，`peakRssBytes` 为本次采样最大值。 |
| `stacks` | `stacks.txt` | macOS `sample` 以 5 毫秒间隔采集线程栈。对照主线程调用树和重复出现的帧，检查耗时工作。 |
| `logs` | `logs.json` | 沿用 `app.logs`，在采样窗结束时查询该模拟器当前 PID 的统一日志，回看指定秒数，最多保留最后 32,000 个字符中的 400 行。系统可省略或遮盖消息，空结果也可能是正常的。 |
| `memory` | `memory.txt` | `vmmap -summary` 的内存区域和占用摘要。先区分映射、堆与其他区域，再定位增长项。 |
| `heap` | `heap.txt` | `heap -noContent` 的堆分配统计，可在重复动作前后比较对象数量。 |
| `lsof` | `lsof.txt` | `lsof -nPl -p` 获取打开的文件、套接字等，禁用主机名、服务名和用户名解析。 |
| `leaks` | `leaks.txt` | `leaks -noContent` 检查不可达分配。`sections.leaks.leakCount` 大于零表示工具报告了疑似泄漏，采集本身仍可成功。零也无法排除仍被引用的多余对象。 |

性能基线建议先单独运行 `perf`，再单独定位问题。栈和内存工具可能短暂暂停目标，影响观测值。[Limrun 的 iOS 性能说明](https://docs.limrun.com/ios/run-simulator)使用物理内存占用和历史数据。本地采集从命令启动后开始，RSS 与物理内存占用口径不同。没有后台历史缓存、全机日志流、应用标准输出重定向或自动卡顿判定。模拟器数值不能推算真机性能。

## 读取报告与排障

成功退出码为 0，JSON 的 `data.report` 指向实例目录内的 `artifacts/profile-…/report.json`。各项的 `file` 相对该报告目录解析。文本工具输出最多读取前 8 MiB，超限时该项标记 `truncated: true`。例如将终端返回的报告路径作为参数，按 CPU 占用查看最忙的三个时间点。

```sh
python3 - "/path/to/report.json" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
perf = json.loads(path.read_text())["sections"]["perf"]
if perf["status"] != "captured":
    raise SystemExit(perf["reason"])
points = json.loads((path.parent / perf["file"]).read_text())["samples"]
for row in sorted(points, key=lambda item: item["cpuPercent"], reverse=True)[:3]:
    print(row["elapsedMs"], "ms", row["cpuPercent"], "%", row["rssBytes"], "bytes")
PY
```

- 若工具缺失、被系统权限拦截、超时或输出无法确认，退出码为 3，`error.code` 为 `PROFILE_BLOCKED`。查看 `error.sections` 中的 `reason` 和 `error.report`。已成功部分仍可使用。栈工具限时为采样秒数加 30 秒，其他原生快照每项 30 秒，日志查询 45 秒。可只选择有权限的项目，无需提权。
- 若应用退出、重启或进程身份改变，本次结果整组丢弃。使用 SimHarbor 重新启动应用再采集。应用、设备或调试器前置条件不满足时不生成报告。
- 仅提供本机 CLI。命令不会通过 MCP、HTTP、事件历史或共享控制台发布报告。目录和文件分别以 0700、0600 权限创建。尽管会过滤常见敏感值，路径、网络端点、日志正文和应用符号仍可能含私密数据。请只在本地分析，向其他人或远端 Agent 提供信息前逐项检查并脱敏。删除实例时也会删除这些报告。
