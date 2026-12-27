# 更新记录

## 未发布

### 读取运行时状态

- 新增 `session inspect`（MCP `apploop_session_inspect`），读取 iOS 模拟器 Debug 应用的内存、CPU、页面、存储、SQLite 数据库、网络请求和推送状态。敏感字段在离开应用前脱敏，数据库只读。
- 新增 `android inspect`（MCP `apploop_android_inspect`），在 Android Debug 应用上读取同样六类状态。网络请求需要给 OkHttp 添加 `NetworkCapture.okHttpInterceptor()`。旧版 Android RuntimeKit 会得到更新提示，连接不受影响。
- 新增 `session push`（MCP `apploop_session_push`），向模拟器中的应用发送测试推送。
- iOS RuntimeKit 增加 `captureNetwork()` 和 `recordPush(_:)`。见[状态读取](docs/inspect.md)。
- 修复 MCP 在读取失败请求的详情时，把这次读取本身标为失败。

### 动画检查

- 新增 `motion list|run|check` 和 `ci/check-motion.sh`，按 JSON 写好的预期判定动画，输出通过、失败或无法判定。证据不足不算通过。见[动画检查](docs/motion-checks.md)。

### 移除商店发布

- 删除签名、审批、TestFlight、App Store、Google Play、上线观察和候选验证：`delivery` 命令、MCP 工具与分组、商店适配器、`ci/check-candidate.sh`，以及 Mac Runner 的 `candidate` 证据。
- 使用 `--profile delivery` 的 MCP 配置需要换成其他分组。原有的发布状态文件不会被读取或删除。

### 动画观测

- 新增 `session watch`（MCP `apploop_session_watch`，`ios` 和 `all` 分组），录制 iOS 模拟器 Debug 应用里选定图层子树的动画过程。
- 逐帧记录目标值和当前值，只保存图层自身的差异；支持观察项报告、逐帧、层级快照和两节点对比。
- RuntimeKit 现在有五个 Swift 文件，新增 `AnimationWatch.swift`、`AppInspector.swift`、`NetworkCapture.swift`。已接入的应用需要一起更新，`integrate` 会一并复制。
- Input Lab 增加动作 `animate`，含正常与故意出错的动画场景。
- 见[动画观测](docs/animation-watch.md)。

### 文档

- 按“给编码 Agent 用的客户端研发工具链”重写 README。
- 新增[功能清单](docs/features.md)。

## 3.5.0

### 画面内圈选评论与气泡

- 圈选之后，输入框直接出现在圈旁边，写完即发送给本机的 Agent 队列。
- 已发送的评论以气泡停靠在选区旁。Agent 用 `review resolve` 标记处理后气泡消失，提出人仍可在走查卡中确认或重开。
- Claude Code 插件的提示钩子让未认领的评论在下一轮对话自动进入 Agent 上下文。

### 整页层级

- 提交评论时一并保存整页控件层级和圈选坐标。
- `review hierarchy`（MCP `apploop_review_hierarchy`）给出圈选命中的节点和祖先链，页面可见文字需单独授权。

### DiagKit 崩溃与日志

- 新增独立于 RuntimeKit 的 DiagKit，可用于 Release。iOS 用 KSCrash，Android 用 ACRA，支持日志和用户行为事件，SDK 不联网。
- 新增 `fault collect`、`list`、`show`、`claim`、`resolve`，在本机收集和处理故障。
- 会话崩溃进入 `project state` 的 `open`。

### 插件与模板

- Claude Code 插件与 marketplace 清单，一次装好 Skill、MCP 服务和评论提醒，见 [插件说明](docs/plugin.md)。
- `apploop new --platform ios|android` 创建 SwiftUI 或 Kotlin 起步工程。
- 新增贡献指南、安全策略和 Issue、PR 模板。

### integrate

- `apploop integrate plan` 只读预览已有 App 的接入改动和摘要值，`apply` 按该摘要写入。
- `integrate status` 查看接入后的改动，`integrate remove` 按项目内的记录移除。
- 可选 DiagKit、RuntimeKit 或两者，RuntimeKit 只进 Debug。识别不了的部分列为手动步骤。

### Studio 内置 Agent

- Studio 作为 Agent Client Protocol 客户端，通过本机适配器连接 Claude Code 或 Codex，TouchRig 不需要模型密钥。见 [说明](docs/studio-agent.md)。
- 页面内对话、逐项处理权限请求、查看改动 diff，走查卡可发送给 Agent。适配器需自行安装并登录。

## 更早版本

| 版本 | 内容 |
| --- | --- |
| 3.3.4 | 旧版 iOS 文件通道在应用替换回执时继续读取，只下发一次操作 |
| 3.3.3 | 区分 LLDB 暂停和进程退出 |
| 3.3.2 | 同一 iOS 测试会话中同时验证相机、麦克风和实时业务状态 |
| 3.3.1 | 多项目并发启动模拟器时分配独立端口，记录意外断线原因 |
| 3.3 | 交接、复测、证据校验、对比和重开 |
| 3.2 | 画布操作、检查、圈选和走查卡 |
| 3.1 | 时间线、LLDB、Android 崩溃与 ANR |
| 3.0 | RuntimeKit 实时状态与断线恢复 |
| 2.0 | 3.x 之前的工具链基线 |
