# HarmonyOS Animation Watch

这是用于 Stage 应用的本地 HAR。它跟随 ArkUI 刷新采集应用登记的属性，支持网页、CLI 和 MCP。需要可调试的 HAP、已授权的专用测试设备和支持应用沙箱传输的 HDC（API 15+）。[Motion Lab](../../examples/MotionLab/harmony) 示例使用 HarmonyOS 6.1.1 API 24 工具链构建。

## 运行原生示例

在仓库根目录执行以下命令。首次构建用 `--install-deps` 解析本地 HAR 依赖。用 `./harbor harmony targets` 核对设备，把 `TARGET` 设为其 HDC 标识，按[签名和安装说明](../../docs/harmony.md)安装 Debug HAP。

```sh
./harbor harmony build -p examples/MotionLab/harmony --install-deps
```

启动后保持应用在前台。可在页面上点按钮预览。录制预设时页面会隐藏按钮，请用网页或主机命令触发，每次录制只执行一个场景。

```sh
BUNDLE=dev.simharbor.motionlab
./harbor harmony launch --target "$TARGET" --bundle "$BUNDLE"
motion_lab() {
  ./harbor harmony touchrig --target "$TARGET" --bundle "$BUNDLE" "$@"
}
motion_lab watch.start '{"targets":["lab-sheet"]}'
motion_lab watch.animate '{"scene":"sheet-wrong-way"}'
sleep 1.25
RID=$(motion_lab watch.stop | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["recordingId"])')
motion_lab motion '{"recordingId":"'"$RID"'","checks":[{"id":"one-way","type":"noReversal","node":"lab-sheet","channel":"y"}]}'
```

最后一条命令应检出回退并返回失败。改用 `sheet` 可检查同样起终点的单向下移。对于 `pair` 和 `pair-drift`，同时观察 `lab-pair-a` 和 `lab-pair-b`，用 `aligned` 并指定 `"offset":true` 检查初始间距。

三个上移场景请单独指定 `"targets":["lab-scroll"]`，默认目标不包含它。开始后等视口完成布局再触发，停稳后再收取结果。

- `system-scroll` 通过 `Scroller.scrollTo` 的 `animation: true` 启用 ArkUI 默认弹簧动画，读取 `currentOffset().yOffset`。
- `linear-scroll` 以 250 ms 匀速移动另一张普通卡片，作为对照。
- `fitted-scroll` 让普通卡片按等间隔数值表插值。先将有效的 `SimHarborMotion.json` 放入应用私有 `filesDir`。文件缺失或校验失败时无法启动这个场景。详见[复现系统动画](../../docs/system-motion.md)。

## 接入已有工程

1. 将本目录作为本地 HAR 加入 Debug 测试工程。参照 [build-profile.json5](../../examples/MotionLab/harmony/build-profile.json5) 和 [entry/oh-package.json5](../../examples/MotionLab/harmony/entry/oh-package.json5) 调整相对路径。产品发布包请排除此依赖。Motion Lab 是独立测试工程，Release 构建仍含 HAR 代码，但不会启动观察器。
2. 参照 [Index.ets](../../examples/MotionLab/harmony/entry/src/main/ets/pages/Index.ets)，在 `onPageShow` 检查 `BuildProfile` 的 `DEBUG` 后调用 `AnimationWatch.open(ctx, hooks)`。运行时还会检查 `applicationInfo.debug`。页面隐藏时调用 `close()`，正在录制的会话以 `background` 结束。请在同一 UI 线程使用一个观察器。新页面调用 `open` 时会关闭旧观察器，之前的页面再调用 `close` 不会影响新页面。
3. 在 `hooks.targets` 里用 `Map<string, () => Observation | undefined>` 注册名称和读取函数，并在 `hooks.defaults` 提供默认名称。每个名称以英文字母开头，后续可含数字、下划线、点和短横线，总长不超过 64 字符。每次选择 1 至 8 个不同的名称。可用 `prepare` 初始化状态、用 `animate` 将预设映射到本地动作、用 `finish` 恢复界面。手动交互可以省略这些回调。
4. 读取函数返回 `{value, goal?, visible?}`。`value` 和可选的 `goal` 都是六个数，依次为相对于窗口的中心 x、y，宽度、高度，有效不透明度和旋转角。几何单位为 vp，角度单位为度。未知终点请省略 `goal`，隐藏或被父级完全裁剪时设 `visible: false`，组件不在场时返回 `undefined`。读取函数在 UI 线程执行，请避免 I/O 和昂贵计算。

升级到 v2 时删除业务回调里的 `watch?.sample()`。观察器会在开始时记录零点，随后通过 `UIContext.postFrameCallback` 续订刷新，包括动作前后的静止样本。同一刷新时间戳只采一次。首个刷新用 `getUptime(ACTIVE)` 对齐启动零点，后续采用 ArkUI 帧时间戳之差，`startEpochMs` 供录屏对齐。主机仍能读取旧版 v1 文件。

## 可见区与保存

网页录制前可勾选 **Limit sampling area**，也可用 `motion_lab watch.start '{"targets":["lab-sheet"],"region":[0,0,1,0.5]}'` 只观察窗口上半部。选区按窗口左、上、宽、高归一化到 0 至 1，宽高须为正，不能超出窗口，默认为整窗。窗口尺寸变化时重新换算。录屏仍包括全屏。

请登记变换后的窗口轴对齐包围框。与选区有正面积交集时保存完整几何。目标移出、隐藏、透明或移除时写一次 `remove`，重入后重新写完整值。探针不会自动遍历 ArkUI 的父级裁剪或识别像素遮挡，也不能读取其他进程。应用提供的状态无法还原任意隐式动画的渲染中间值或证明实际显示时间。查迟帧应配合 [DevEco Profiler Frame](https://developer.huawei.com/consumer/cn/doc/HarmonyOS-Guides/ide-insight-session-frame/)。

录制保存为 v2 JSON。第 1、30、60……个样本（`i=0,29,59,…`）写全量快照，其他样本保存序号、毫秒时间和变化的节点。更新节点时没有同名 `goals` 表示清空旧终点。在全量帧离开的目标也会出现在 `remove` 中。

录制期间 UI 线程读取并复制登记值和窗口尺寸。taskpool 按序计算差分并追加到临时文件，每批最多 8 条，一次只处理一批，另可排队 64 条。队列满或达到 2,000 条、2 MiB 上限时以 `limit` 提前结束，保留已写入的完整样本。默认最长 15 秒。写完后原子重命名，停止响应等待发布完成。观察器在页面前台轮询私有目录 `getApplicationContext().filesDir`，对应 HDC 的 `data/storage/el2/base/files`，每条命令使用独立令牌。

切页时，旧页面会把尚未消费的请求留给新页面，已消费的请求由旧页面完成应答。若在消费请求期间失去页面，尚未执行的启动和动作请求会返回 `WATCH_UNAVAILABLE`。新页面可用原 `recordingId` 收取上次结果，开始下一次录制前也会等待上次写入结束。共享状态仅在同一进程的 UI 线程中有效。应用挂起可能延迟写入，进程在重命名前被终止会丢失未发布的录制。

## 主机验证

在仓库根目录用 Node.js 22.18+ 运行 `node --test providers/harmony-watch/Tests/*.mjs examples/MotionLab/harmony/Tests/playback.mjs`。生命周期测试用模拟文件系统检查切页、命令应答和后台写入交接。再用 `./scripts/stress-watch` 检查三端合成录制的解码和定位。两项均不启动设备，不能据此推断设备帧率或实际 I/O 负载。网页操作和三端限制见 [Animation Watch 使用指南](../../docs/animation-watch.md)。
