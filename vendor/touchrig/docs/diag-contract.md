# DiagKit 数据契约 v1

DiagKit 在 App 内记录日志与故障，TouchRig 在 Mac 上收集。它与只限 Debug 的 RuntimeKit 相互独立，不得引用 RuntimeKit，也不得包含 `apploop`、`RuntimeKit`、`APPLOOP_` 等发布扫描标记。默认不联网。

## 目录

| 平台 | 根目录 |
| --- | --- |
| iOS | `<App 数据容器>/Library/Application Support/TouchRigDiag/` |
| Android | `<App 私有目录>/files/TouchRigDiag/` |

`logs/<launchId>-<四位序号>.jsonl` 为滚动日志。`reports/<id>.json` 为已归一化的故障，写临时文件后原子改名。`id`、`launchId` 均为 32 位小写十六进制。SDK 不等待主机回执，主机只读取，不删除 App 内文件。

上限：单个日志文件 256 KiB，日志合计 2 MiB，保留 7 天。最多保留 20 份报告，单份不超过 512 KiB。超限时先删除最旧的。

## 日志行

```json
{"v":1,"seq":12,"ts":1797902716267,"launchId":"…","kind":"log","level":"info","module":"sync","message":"upload finished","fields":{"count":3},"traceId":null}
```

- `kind` 为 `log`（诊断日志）或 `event`（用户行为事件，`message` 为事件名）。
- `level` 为 `debug`、`info`、`warning`、`error`。`ts` 为 Unix 毫秒。`seq` 在一次启动内递增。
- `fields` 最多 16 个，值为字符串、整数、布尔值。`message` 最长 1024 个字符，字段值最长 256 个。
- 写入前脱敏：键名含 password、token、secret、cookie、authorization、email、phone 的值替换为 `[REDACTED]`。文本中的邮箱、`Bearer …`、JWT 和 URL 查询串同样替换。

## 故障报告

```json
{"version":1,"id":"…","platform":"ios","kind":"crash","capturedAt":1797902716267,"launchId":"…",
 "app":{"id":"com.example.app","version":"1.2.0","build":"42"},"os":"27.2","deviceModel":"iPhone19,4",
 "exception":{"type":"EXC_CRASH","signal":"SIGABRT","reason":null},"thread":"main",
 "frames":[{"image":"Example","uuid":"…","arch":"arm64","offset":4096,"symbol":null,"file":null,"line":null,"inApp":true}],
 "logs":[]}
```

- `kind` 为 `crash`、`anr`、`error`（App 主动上报的非致命错误）。`platform` 为 `ios` 或 `android`。
- `frames` 自故障点向外，最多 64 帧。Android Java 帧填写 `symbol`、`file`、`line`，`image`、`uuid`、`arch`、`offset` 为 `null`。
- 只有 iOS 帧需要主机按 `uuid` 用 dSYM 符号化。`offset` 是相对镜像加载地址的偏移，首帧为故障地址，其余为返回地址。
- `logs` 为崩溃所属启动的最后至多 200 行。未知的字段填 `null`，不得猜测。

致命故障可以在下次启动时才生成报告，因此 `launchId` 必须是崩溃那次启动的 ID。

## 主机

主机按大小、类型和格式校验每个字段，不信任 App 写入的内容。指纹由主机计算：`sha256(platform, kind, exception.type, signal, 前 5 个 inApp 帧)`。帧的取值：有源文件时为文件名和 symbol（不含行号，修改代码后复现仍归到原条目），否则为 symbol，再否则为 image+offset。Android 忽略编译器生成的 lambda 桥接帧，并去掉 `$lambda$N` 的序号。相同指纹合并计数。iOS 的同一次崩溃可能由主机（Apple 崩溃报告，只有文件和行号）和 DiagKit（带符号）各看到一次：一方没有符号、类型与信号相同且源文件序列一致（或互为前缀）时，也并入同一条。
