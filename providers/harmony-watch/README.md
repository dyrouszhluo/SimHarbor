# HarmonyOS Animation Watch

用于 Stage 应用的本地 HAR。只记录开发者登记的几何属性。需要可调试的 HAP、已授权的专用测试设备和支持应用沙箱传输的 HDC（API 15+）。示例在 HarmonyOS 6.1.1 API 24 手机模拟器上验证过。

## 运行原生示例

在仓库根目录构建 [Motion Lab](../../examples/MotionLab/harmony)。本地模块路径已写入构建配置，首次需要运行 ohpm 解析依赖。

```sh
./harbor harmony build -p examples/MotionLab/harmony --install-deps
```

按[安装说明](../../docs/harmony.md)在测试设备上安装返回的 HAP。设置 TARGET 为该设备的 HDC 标识。应用在前台时，可以点击四个按钮，也可以从主机触发。每次录制执行一个场景。

```sh
BUNDLE=dev.simharbor.motionlab
./harbor harmony launch --target "$TARGET" --bundle "$BUNDLE"
motion_lab() {
  ./harbor harmony touchrig --target "$TARGET" --bundle "$BUNDLE" "$@"
}
motion_lab watch.start '{"targets":["lab-sheet"]}'
motion_lab watch.animate '{"scene":"sheet-wrong-way"}'
sleep 1.2
RID=$(motion_lab watch.stop | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["recordingId"])')
motion_lab motion '{"recordingId":"'"$RID"'","checks":[{"id":"one-way","type":"noReversal","node":"lab-sheet","channel":"y"}]}'
```

最后一条命令应检出回退并返回失败。换成 `sheet` 可测试同样起终点的单向下移。对于 `pair` 和 `pair-drift`，同时观察 `lab-pair-a` 和 `lab-pair-b`，用 `aligned` 并指定 `"offset":true` 检查初始间距是否保持不变。

## 接入已有工程

1. 将本目录作为本地 HAR 加入 Debug 测试工程。参照示例的 [build-profile.json5](../../examples/MotionLab/harmony/build-profile.json5) 和 [entry/oh-package.json5](../../examples/MotionLab/harmony/entry/oh-package.json5) 调整相对路径。在独立调试模块中引用它，发布包排除此依赖。Motion Lab 本身是独立测试工程，Release 构建中仍包含此 HAR 的代码，但不会启动观察器。
2. 参照 [Index.ets](../../examples/MotionLab/harmony/entry/src/main/ets/pages/Index.ets) 在 `onPageShow` 用 `BuildProfile` 的 `DEBUG` 判断构建模式。运行时 `AnimationWatch.open` 还会检查 `applicationInfo.debug`。同一应用仅开一个观察器。页面隐藏时调用 `close()`，中断中的录制以 `background` 结束。
3. 登记允许观察的名称和取值函数。每个名称以英文字母开头，后续可含数字、下划线、点和短横线，总长不超过 64 字符。默认目标和单次录制均为 1 至 8 个。函数返回 `{value, goal?}`，数组依次为窗口中心坐标 x、y，宽度、高度，有效不透明度和旋转角。几何单位为 vp，角度单位为度。未知终点时省略 `goal`，组件不在场时返回 `undefined`。
4. 在 `AnimatorResult.onFrame` 中先赋完所有相关状态，再统一调用 `watch?.sample()`。开始、停止和到时自动补一次采样。结束后保留静止样本，不要在同一回调中立即移除组件。示例通过 `prepare` 初始化状态，用 `animate` 将四个固定场景映射到本地动作。已有业务动画可以省略这些回调并直接点按触发。

通道只在页面前台轮询应用私有目录 `getApplicationContext().filesDir`，对应 HDC 的 `data/storage/el2/base/files`。每条命令使用独立令牌。录制限 15 秒、2000 个采样、2 MiB。应用状态采样无法证明实际呈现时刻，不能还原任意属性动画的渲染中间值。查迟帧应配合 [DevEco Profiler Frame](https://developer.huawei.com/consumer/cn/doc/HarmonyOS-Guides/ide-insight-session-frame/)。
