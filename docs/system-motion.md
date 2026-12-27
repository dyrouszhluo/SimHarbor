# 让自己的控件跟上系统动画

假设你在做视频剪辑器，拖动时间线后，要让自绘的浮层跟系统滚动一起停下。只抄起点、终点和总时长，快的那一段仍可能差几十个像素。这里把系统控件当参照，先量它怎样动，再用一个没有读取滚动偏移的普通视图复现，最后让两者同屏比赛。

能验证的范围是所测系统版本、设备配置、起始速度、移动距离和这一个属性。一次竖向滚动不能推断手势惯性、系统转场或全部动画。换距离、方向、刷新率或系统版本后要重新测量。探针只读取已接入的调试应用中的控件，不能读其他进程或系统私有实现。

## 系统滚动的实测结果

让左卡使用原生滚动，右卡只拿到开始信号和冻结的进度表。分别在三台本地模拟器向上移动 160 个逻辑单位。每端的系统行为都不同。下表列出独立回放的最大属性误差，以及同时播放时，所有有效帧中两张卡的最大中心 Y 差。每个结果取三轮中最差的一轮，见[参数、逐轮误差和文件摘要](measurements/system-motion.json)。

| 原生参考 | 时长 | 拟合函数 | 独立复验峰值 | 同屏峰值 / 默认上限 | 收紧至 1 px 后，归档片段中超限帧 |
| --- | ---: | --- | ---: | ---: | ---: |
| iOS 27.3 | 300 ms | 三次贝塞尔 | 0.215 pt | 0.85 / 8.00 px | 0 / 18 |
| Android API 35 | 200 ms | 黏滞减速 | 0.747 dp | 0.80 / 3.98 px | 0 / 9 |
| HarmonyOS 6.1.1(24) | 752.18 ms | 三次贝塞尔 | 0.288 vp | 0.70 / 5.07 px | 0 / 53 |

- iOS、Android 分别使用 1206 × 2622 和 412 × 892 的模拟器录像。Android 有两段属性轨迹覆盖不足，表中用后续完整录制。
- 鸿蒙初次实验的属性检查通过，首轮窗口采集不可用，所以该次整体结果仍为证据不足。之后用相同进度表，在另一台临时模拟器单独录了三轮 590 × 1278 的缩放窗口。上表窗口像素不等于设备像素，也不能据此给三个系统排名。显示器休眠时的组件快照实验另算。
- **启动时钟也需要验收。** 另一次 iOS 对照中固定同一份进度表，以前一帧时间求进度时，三轮峰值为 33.05、40.96、42.00 px。改为按将要显示的时间求进度，三轮分别是 2.93、5.05、3.05 px。右卡在 25%、50%、75% 行程处从每次晚一帧变成每次同帧。上表的新试验还提前预热显示回调、把触发时刻对齐到最近的显示时钟并保留小数位移。

**在 1 px 内的两个控件仍可能先后到位。** 九段录像的起步与三个中间位置都落在相同帧。以下是右卡进入终点范围并保持的第一帧相对左卡的偏差，负数表示右卡较早。帧率可变，毫秒值直接取视频时间戳。

| 录像来源 | 第 1 轮 | 第 2 轮 | 第 3 轮 | 五个时刻都同帧 |
| --- | ---: | ---: | ---: | ---: |
| iOS | 0 | 0 | 0 | 3/3 |
| Android | −1 帧，−7.24 ms | −2 帧，−42.27 ms | −1 帧，−42.34 ms | 0/3 |
| 鸿蒙缩放窗口 | +2 帧，+33.35 ms | +5 帧，+51.67 ms | +1 帧，+8.75 ms | 0/3 |

编码后的最后一个像素很敏感。Android 第三轮有一帧距离各自终点约 1.05 和 0.92 px，恰好分处 1 px 检测半径两边。两者相差约 0.13 px，不能据此推断平台调度慢了 42 ms。再要求左右全部解码像素相等，三个归档片段均未通过。

**另一次 Android 无损实测**使用新录制的系统参考和整数像素校准。独立回放三轮位置误差为 0 dp。同屏的三轮有效检查共 174 个原始画面，中央两半逐像素相同，五个关键时刻同步。另有五次同屏采样不足，完整记录和边界见[无损验收](#android-无损验收)。这是新的渲染实验，上方压缩录像的结果保持不变。

## 一分钟试用，只有 Python 也能跑

从仓库根目录运行 `./scripts/motion-demo --out /tmp/motion-review`，使用一个新目录。打开 `index.html` 可直接对比两组 iOS 图层。慢放保留采样间隔的比例，切换样本保持当前帧号。选择下方任一平台，可以检查系统原始参考、复测、匀速反例和独立渲染。点「函数与参数」可复制本次重新生成的数值表和源文件。

这个入口完全离线。它从原始轨迹和无损图像重算结果，`summary.json` 标记 `source: example`。退出 0 表示预期的通过和失败都被正确识别。若更改采样或算法造成判定变化，程序会报错，保留已生成的证据。对自己的应用，使用下方的实测命令。

**复算完整校准实验。** 在 iOS 或 Android 卡片上点「逐轮检查」。脚本从[一组 iOS 原始输入](../examples/MotionLab/traces/ios/calibrated)和[一组 Android 原始输入](../examples/MotionLab/traces/android/calibrated)各自重建进度表，核对表的摘要，再重测原始文件中的系统复测、匀速反例、三轮独立回放和三轮同屏验收。它和实测共用判定规则，只在证据不足时允许下一次尝试。生成报告后还会比对每个录制标识、文件摘要、顺序和判定，漏掉一次未通过的尝试也会报错。

| 同屏样本 | 三轮完整采集 | 逐像素不同 | 另有证据不足的同屏尝试 |
| --- | ---: | ---: | ---: |
| iOS 离屏图层 | 21 + 21 + 21 帧 | 0 帧 | 0 次 |
| Android 原始屏幕区域 | 56 + 57 + 61 帧 | 0 帧 | 5 次 |

Android 独立回放另有两次采样不全。点击报告中的每一行可检查原始证据。要将这次校准用到自己的应用，选「导出校准函数」，文件在各平台的 `calibrated/reference-1/` 下。上方「函数与参数」对应另一组未校准的基础实验。

在项目根目录用 Python 3.9+。仓库中的[三端基础轨迹](../examples/MotionLab/traces)来自不同模拟器的独立录制。基础样本只保留一个节点、运动段和两端相邻的静止样本。校准实验保留完整导出。采样时间和数值按原记录保留。

先试一次完整复算。`--example` 不启动设备，不会产生新的渲染。它会确认拟合出来的表和录制时安装的表完全一致，再复验独立采样、重测和反例。有 FFmpeg 和 ffprobe 时加 `--paired`，脚本会校验并重新解码该平台的同屏录像，现场测量每一帧中的两个位置。

```sh
demo="$(mktemp -d)"
./scripts/system-motion ios --example --out "$demo/ios"
echo "$demo/ios/index.html"
```

装有 FFmpeg 与 ffprobe 时可以检查起步、行程里程点和到位的录像帧。第一条命令在 iOS 实录上应通过，第二条要求测得的中心位置完全相等，应返回 1。去掉 `--example` 可实测新构建。

```sh
./scripts/system-motion ios --example --paired --max-paired-px 1 --same-frame --out "$demo/strict"
./scripts/system-motion ios --example --paired --max-paired-px 0 --out "$demo/zero"
```

`--max-paired-px` 同时约束左右卡片在起点、运动中和终点的中心 Y 差。传入较大的数字不会放宽默认标准。传 0 可以检查所有测得的中心位置是否相等。即使中心一致，也要单独检查颜色、透明度、尺寸和其他视觉细节。

如果只需要单独生成函数，或已有两份轨迹，请使用下面的命令。

```sh
out="$(mktemp -d)"
ref=examples/MotionLab/traces/ios
./harbor motion-fit "$ref/system.json" --channel y --max-gap-ms 25 --out "$out/fit"
./harbor motion-verify "$ref/system.json" "$ref/replay.json" --max-gap-ms 25 --out "$out/verify"
echo "$out"
```

打开 `fit/index.html` 看曲线、候选模型、留出的样本及残差峰值。`verify/index.html` 显示第二次实际渲染测到的偏差。两页中的示意卡片根据属性绘制。把 `ios` 换成 `android`、`harmony` 可以重跑另两端。下面的匀速反例应返回退出码 1，且 `data.reasons` 包含 `curve`。

```sh
./harbor motion-verify "$ref/system.json" "$ref/linear.json" --max-gap-ms 25 --out "$out/linear"
```

## 用本机新模拟器复现

只需安装所选平台的[工具链](standalone.md)。属性实验无需 Docker 或模型服务。加 `--paired` 或 `--screens` 还需要 FFmpeg 和 ffprobe，可先运行 `./scripts/setup-media`。全屏录制只用一次性模拟器，请注意正常的录屏隐私风险。脚本自己创建、启动、回收设备，从独立工作副本构建，不接管已打开的手机。每次使用新输出目录。

```sh
lab="$(mktemp -d)"
./scripts/system-motion ios --paired --attempts 6 --out "$lab/ios"
./scripts/system-motion android --paired --attempts 6 --out "$lab/android"
./scripts/system-motion harmony --allow-harmony-window --allow-unsigned-emulator \
  --paired --harmony-window-video --attempts 6 --out "$lab/harmony"
echo "$lab"
```

鸿蒙示例允许显示临时模拟器窗口和仅向它安装未签名 Debug HAP。`--harmony-window-video` 使用 macOS 14+ 和 Xcode，要求已有录屏权限。工具核对沙盒归属、进程路径、端口、应用前台和唯一模拟器窗口。通过 ScreenCaptureKit 只录该窗口的手机区域，不录桌面、声音和光标。窗口应保持可见，录制中不要缩放或切换界面。拒绝授权或未识别窗口时只保留可用证据。省略这个选项时走 HDC `snapshot_display`，低频抓图可能无法评价快速运动。去掉两个视频选项可仅跑属性实验。

**显示器休眠时测鸿蒙。** 主机锁屏或显示器休眠时，窗口采集会报告 `WINDOW_LOCKED` 或 `WINDOW_DISPLAY`，不会解锁或唤醒屏幕。找不到对应窗口为 `WINDOW_WINDOW`，对应多个为 `WINDOW_AMBIGUOUS`。可改用下文的 `--paired-probes`，也可显式选择以下命令。它按 [ArkUI ComponentSnapshot](https://developer.huawei.com/consumer/en/doc/harmonyos-references/js-apis-arkui-componentsnapshot/) 读取调试应用内的图像。模拟器本身仍可能要求创建一个窗口。

```sh
sample=$(mktemp -d)
./scripts/system-motion harmony --allow-harmony-window --allow-unsigned-emulator \
  --paired-from examples/MotionLab/traces/harmony/system.json \
  --harmony-component-video --attempts 6 --out "$sample/arkui"
```

这个模式只拍「左右同屏」的容器。左右卡在同一张真实组件快照里，计算两者位置差时不读滚动值。画面为 0.3 倍缩放，单位是快照像素。它可以验证应用内的相对运动，无法验证最终屏幕合成和显示延迟。命令不会在窗口采集失败时自动改用组件结果。

ArkUI 刷新回调在布局开始 32 ms 后启动采集，使用原场景的 200 ms 静止准备时间。最多同时等两张快照，忙时跳过并计数，顺序错误、尺寸变化或超出 120 张、60 MiB 上限就丢弃这一轮。结束后异步写像素，主机用本次采集 ID 核对元数据和字节数，取回并清理应用内临时文件。编码只在容器外添加纯色边距，逐张使用请求时间戳，校验解码顺序和数量。报告的 `component` 包含逐张请求时间、耗时和跳过次数。运动时请求间隔、返回间隔或单次耗时超过 50 ms 时不能判为通过。

| 平台 | 参照动作，无外部曲线和时长 | 观察量和回放 |
| --- | --- | --- |
| [iOS Cutleaf](../examples/Cutleaf/ios/Sources/MotionLab.swift) | `UIScrollView.setContentOffset(animated: true)` | `lab-sheet` 的呈现层，单位 pt。独立 UIView 由 CADisplayLink 驱动 |
| [Android Cutleaf](../examples/Cutleaf/android/app/src/touchrig/kotlin/dev/simharbor/cutleaf/MotionLab.kt) | `ScrollView.smoothScrollBy` | `lab-scroll` 在绘制前的窗口位置，单位 dp。独立 View 由 Choreographer 驱动。使用 412 × 892、160 dpi 的轻量 AVD |
| [HarmonyOS Motion Lab](../examples/MotionLab/harmony/entry/src/main/ets/pages/Index.ets) | `Scroller.scrollTo({animation: true})` | `lab-scroll` 读取卡片带变换的窗口坐标，单位 vp。独立节点随 ArkUI 帧回调移动 |

三端卡片均为 176 × 40，从屏幕中央下方 80 移到上方 80。每端学习它自己的系统。跨端设计要统一时，可把同一份数值表用于三端，然后用 [motion-compare](animation-watch.md#看三端的差别) 比较三次新采集的结果。逻辑单位相同并不保证物理像素相同。

### 用保存的系统曲线回归测试

如果属性基准已经录好，只想看今天的实现能否跟上系统，可以用 `--paired-from`。输入为同平台、向上滚动 160 个逻辑单位的 `motion-export` 文件。可以使用原实验的 `reference-N.json`，或先用仓库里的样本。

```sh
folder="$(mktemp -d)"
./scripts/system-motion ios --paired-from examples/MotionLab/traces/ios/system.json --out "$folder/now"
```

工具先校验参考，重新拟合并冻结数值表，再在一台新模拟器同时播放系统滚动与回放。报告的 `source` 为 `paired-from`。`fitOutcome` 对应旧参考，`paired.outcome` 对应新录像。这里没有 `traceOutcome`，没有执行系统重测、匀速反例或独立属性复验。用 `playbackSha256` 核对两次实验所用的函数是否相同。这个模式不能替代完整回归。

### 不用录屏检查同一次刷新

仅用 Python 即可复算。下面的命令读仓库里的两个目标。打开 HTML 点击「定位峰值」即可检查相邻采样点。换成 `android` 可看另一份通过样本。换成 `harmony` 是压力下的失败反例，应返回退出码 1。三份样本和上表的录像分开采集。

```sh
p=ios
src="examples/MotionLab/traces/$p"
out="$(mktemp -d)"
./harbor motion-sync "$src/sync-system.json" "$src/sync-replay.json" \
  --peak 1 --same-frame --html "$out/index.html" --out "$out/points.json"
echo "$out/index.html"
```

| 采样来源 | 已观测的最大差值 | 判定 |
| --- | ---: | --- |
| iOS · `CALayer.presentation` | 0.00544 pt | 位置和五个关键时刻都通过 |
| Android · `UIThread.afterTraversal` | 0.775 dp | 位置和五个关键时刻都通过 |
| 鸿蒙 · `UIContext.postFrameCallback` | 46.57141 vp | 64 ms 缺口后系统卡片已上移约 64.29 vp，回放只移动约 17.71 vp。下一帧追上仍判失败 |

**Android 的读取阶段。** `ScrollView` 在绘制过程中还可能推进偏移。首次在 `OnPreDraw` 比较，三轮都显示回放早一帧，最大差 47.08 dp。用 `watch.afterTraversalFor("lab-replay")` 登记后，只要本轮包含这个目标，全部目标就在同一次遍历返回后的主线程任务里读取。任务执行时若新刷新已到，旧样本记为漏采。三轮峰值分别为 0.775、0 和 0.775 dp。结果中的 `source` 区分这两个阶段。默认关闭，不会修改时间戳或调用原生滚动的更新方法。

在已有的应用里，让原生控件和复现控件在同一屏幕并排出现，保持两者的起止高度相同。给两个节点不同的稳定标识。在同一个 Watch 会话里同时登记，稳定几帧后只触发一次共同动作，停稳后结束。选择覆盖两条路径的区域。参考系统录制和回放验证必须分开，这次同时录制只用来检查两者的同步情况。

在示例中，下面的命令重新拟合归档轨迹，再在一台新模拟器上只做双控件属性复验。默认三轮，不需要录屏权限和 FFmpeg。去掉 `--paired-from` 和它后面的参数可重做系统参考、独立复验和匀速反例。再加 `--paired` 可另录视频，视频和双控件属性分别采集。

```sh
out="$(mktemp -d)"
./scripts/system-motion ios --paired-from examples/MotionLab/traces/ios/system.json \
  --paired-probes --same-frame --calibrate display --out "$out/ios"
./scripts/system-motion harmony --allow-harmony-window --allow-unsigned-emulator \
  --paired-from examples/MotionLab/traces/harmony/system.json \
  --paired-probes --attempts 6 --out "$out/harmony"
```

每次尝试保存 `probes-轮次-尝试-system.json`、`-replay.json` 和逐帧比较结果。用下面的命令复算，或将输入换成自己的两个 `motion-export` 文件。

```sh
./harbor motion-sync "$out/ios/probes-1-1-system.json" "$out/ios/probes-1-1-replay.json" \
  --channel y --peak 1 --same-frame --out "$out/rows.json" --html "$out/rows.html"
```

**换设备后重新取系统参考。** 鸿蒙可用 `--harmony-compact` 创建 720 × 1280、320 dpi 的临时手机，启动后核对截图尺寸，默认仍用原机型。完整重测可运行下面的命令。留出样本的误差、独立回放和同屏误差分别判定。

```sh
out="$(mktemp -d)"
./scripts/system-motion harmony --allow-harmony-window --allow-unsigned-emulator \
  --harmony-compact --paired-probes --same-frame --calibrate display --attempts 6 --out "$out/compact"
```

在一次小屏试验中，原生控件经过约 682 ms 到位。沿用默认机型约 752 ms 的表，两边最大只差 0.5 vp，却相差 5 帧才到位。重新拟合这条 682 ms 的系统轨迹，换一台同配置模拟器，前八次观测到的终点同步，但中途有缺帧。后两次在运动开始附近实测到 46.5 vp 的偏差，分别是回放领先和落后。整轮失败。缩小分辨率可能改变取整和实际到位时刻，不能靠它保证流畅度。

`motion-sync` 要求同平台、同来源、相同录制 ID、两个不同节点和完全相同的刷新时间戳。逐帧比较绝对值，保留启动延迟和固定偏移。时间轴不变，两边任一仍在运动就继续检查。输出 `points` 每行依次是原始毫秒、系统值、回放值。`--peak` 按属性单位设定。换成 `x`、`w`、`h`、`opacity`、`rotation` 可复验其他属性。两个空间位置不同的控件只比较预期相同的通道。

属性检查以第一次和最后一次可测变化定义起步和到位，用 `--same-frame` 同时检查这两次变化和三个行程点。`run.json` 的 `probeAttempts` 逐次记录位置、时刻和帧差，`probeOutcome` 给出总体结论。刷新缺口使通过证据不足。若已有同一时刻的真实样本超限，仍记为失败并保留 `observedPeak`。即使属性完全相同，也要用录屏检查最终合成。

### 如何读实验报告

打开每个目录的 `index.html`。主报告 `run.json` 保留完整尝试记录。默认三轮独立重放，`--repeat` 可指定 1 到 6 轮。`--attempts` 默认 3，最多 6。只重试证据不足的属性或同屏采集，已测出偏差的失败不会被换掉。

1. 采一次原生动作，拟合并检查留出的时间点。固定 `playback.json`，把 SHA-256 记入报告。后续观察不参与这次拟合。
2. 用同一个系统控件重跑一次，量出系统自身波动。如果自身就超标，无法确认参照可重复。
3. 相同位移、相同目标时长跑匀速反例，必须检出曲线差异。单纯时长不对不能说明选型有效。
4. 在独立视图上只用时钟和数值表运行。每轮重新取样，分别验方向、行程、时长、同一经过时间的最大位移差和归一化曲线。录屏与这些轮次分开，避免视频编码影响基准。
5. `--paired` 在同一屏幕同时启动左侧原生卡片和右侧回放卡片。两者只共享启动信号，右侧不读取左侧的位置。默认另录三轮，`screen-paired.mp4` 保留最差的一轮，所有尝试也分别保留。离线示例只复算归档的一轮。报告支持逐帧、慢放、点击残差图和跳到最大偏差。每一帧直接减两张卡的中心 Y，包含一端已动另一端未动的时段，不移动时间轴、不拉伸时间或在两帧间插值。用这个检查抓启动延迟。
6. `--screens` 另录两段全屏视频供单独观察。两段在各自第一帧可见位移处对齐，按视频时间戳比较。它能看清单独动作，不能判定触发到起动的相对延迟。两段各自的录屏调度也可能不同。

同屏报告里的 `overLimitFrames` 是运动段中位置差超标的帧数。`crossings` 记录两边第一次到达系统行程 25%、50%、75% 这三个位置的录像帧和时间戳。正值表示右卡较晚，负值表示较早。同帧只说明在这一次采样中同时越过。这里不根据帧数猜刷新率，也不用这些差值抵消验收误差。

`paired.timing` 另记起步与到位。检测半径取 1 个像素与卡宽的 0.3% 中较大值。首次离开起点范围视为起步。从最后一帧往前找，一直留在最后位置范围内的第一帧视为到位。加 `--same-frame` 后，五个时刻必须分别在同一原始帧，缺项不能通过。报告可跳到左、右各自的时刻。读 `paired.centerOutcome` 可以单独检查位置。

属性通过且要求的画面检查也通过，才会返回 `passed`。`failed` 表示检测到确定偏差，`inconclusive` 表示缺数据或对照不成立。对应退出码为 0、1、3。参数错误为 2。对 Agent 而言，先检查 `ok`，再读 `data.outcome`。有视频时分别读 `traceOutcome`、`paired.outcome`、`screens.comparison.outcome`。中断留下的 `incomplete` 不能用于验收。

### 同帧位置和逐像素比较

**如何读取变帧率录屏的片尾。** 以 [iOS 样例](../examples/MotionLab/traces/ios/paired.mp4)为例，FFprobe 4.4.1 和 Ubuntu 24.04 的 6.1.1 都能读到 21 个视频包。两者报告的容器时长分别为 3.740 秒和 1.661667 秒。最后显示的图像从 3.723333 秒开始，持续 0.016667 秒，它在文件中还排在另一帧之前。若容器时长覆盖不了最后一帧的显示起点，[索引器](../simharbor/motion_video.py)用最晚显示时间戳加上**这个包自己的**有效时长核对片尾。保留原时间戳，按显示时间排序。对缺少补充证据、时间戳重复、起点非零或总时长超限的录屏，仍然停止验收。

左边跑系统控件，右边独立播放函数。点击「定位峰值」后，上下两条边缘和白点最容易看出差异。放大图对两张卡使用相同的纵向裁剪范围，细线穿过左卡中心。若分别把两个白点居中，真正的延迟就会被抹掉。播放器在选中帧的显示区间内定位，读数和曲线保留实际时间戳。

**位置**。检测器截取视频中央正方形，仅把水平方向缩到 192 列。保留原始每一行，用颜色、尺寸、圆角和白点排除其他物体。H.264 录像可能让相邻像素共用色度，边缘定位使用亮度近似值，沿卡片上下边缘积分部分覆盖的像素。两条边的中点是中心 Y。由此得到的小数是估计值。不同编码、遮挡与窗口缩放会影响读数。

**像素**。在原始分辨率再次解码同一段，取相同的中央正方形，直接按垂直中线分成左右两半。使用实际帧顺序和原始时间戳，包含运动前最后一帧，以及编码器若有记录，运动后的第一帧。对应像素只要一个 RGB 通道不相等就计一次。没有空间配准、颜色补偿或容差。两侧背景、压缩噪声和抗锯齿也会计入。报告中 `paired.pixels.samples` 按时间列出不同的像素对数量。解码上限为边长 4,096 和总计 9,600 万对像素，超过时写入 `pixel-budget`。

```sh
demo="$(mktemp -d)"
./scripts/system-motion android --example --paired --max-paired-px 1 --out "$demo/position"
./scripts/system-motion android --example --paired --max-paired-px 1 --exact-pixels --out "$demo/pixels"
```

普通同屏验收使用位置和采样覆盖，像素只作观察。第二条命令再要求像素相同。用仓库里的 Android 样本，位置应通过，严格验收应返回 1。查看 `paired.centerOutcome`、`paired.pixels.outcome` 和 `paired.outcome`。像素证据不足时严格验收不能通过。即使只捕获到位置超限也会保留失败。

### iOS 图层与首次滚动

系统滚动和独立控件可以用同一条时间线验收。系统侧是 `UIScrollView`，回放侧根据下一次呈现的时间读取进度表，按屏幕倍率落到物理像素。卡片单独布局，水平中心相差屏幕宽度的一半。两边只共享开始信号和时钟，回放不读取系统的实时位置。

**为什么要把启动和采样分开。** 一次图层绘制会占用主线程，短动画的起步对这个耗时很敏感。现在实验控件先准备少量位图缓冲区，将触发放在单独的一次主线程调度中。根据 `CADisplayLink` 的当前刷新间隔，预留至少半个刷新周期，再请求系统滚动。这个模拟器上的滚动在下一次刷新建立初态，所以把下一次呈现作为回放函数的零点。实验中直接用请求时刻作零点，回放曾提前整整一帧，最大偏差达 45 px。

这个选择只用于示例控件生成新画面。验收读取原始时间，绝不把一条曲线挪动一帧来抵消误差。换设备、系统版本或触发方式，需要重新测量。要判断某个系统 API 在实际业务中的第一次调用，请单测首次滚动。

两个反例解释了为什么需要同时检查时钟和内容。将读取推迟到下一次主线程调度，六次采集共 139 帧，两侧像素都相同，但图层位置与同一时刻的探针对不上。跨一次提交保留呈现层对象再绘制，另外六次共 140 帧，画面里没有可识别的卡片。两组全部判为证据不足。

**最终采用的时序。** Watch 始终覆盖准备、移动和停稳。离屏绘制单独等到预定初态首次呈现时才开始，再在每次刷新中先画当前呈现层，后更新下一帧。这样启动前的位图绘制不会抢占原生滚动的准备时间。首帧判定允许半个刷新周期的调度余量，验收时仍要求原始时刻完全一致。即使前后有相同的静止图像，也不能代替运动两端的实际样本。

在同一个模拟器配置下，启动阶段同步绘制的三轮中有 38 / 72 帧不同，改用独立显示回调仍有 66 / 133 帧不同。改成从初态开始绘制后，复用旧参考的六轮共 125 帧全相同。再从一条新系统轨迹出发，匀速反例最大相差 18.002 pt，三轮独立回放的峰值小于 0.012 pt，三轮图层共 63 帧全部相同。另录的三段屏幕录像里，五个时刻同帧，最大中心差为 0.1181 px，但解码颜色仍有差异。各组都在[逐轮数据](measurements/ios-layers.json)中单列。

**先检查图层。** 在项目管理的 402 × 874 pt、3 倍倍率模拟器上运行以下命令。第一组会录制新的系统参考，再做系统复测、匀速反例、三轮独立回放和三轮图层检查。第二组复用已有参考，检查每次重启应用后的首次滚动。采用上面的最终时序，六次重启后的首次滚动共 123 帧，图层无像素差。

```sh
work="$(mktemp -d)"
./scripts/system-motion ios --calibrate display --ios-layer-rgb --out "$work/live"
./scripts/system-motion ios --paired-from examples/MotionLab/traces/ios/system.json \
  --calibrate display --ios-layer-rgb --ios-start cold --repeat 6 --attempts 1 --out "$work/first"
```

`--ios-layer-rgb` 会额外打开双探针，要求起步、25%、50%、75%、停稳五个时刻同帧。仅在 Cutleaf 模拟器 Debug 实验中，[图层采集器](../examples/Cutleaf/ios/Sources/MotionLayerProbe.swift) 从当前 Watch 取得同一个记录标识和计时起点，每次刷新先读取整个实验界面的呈现层，再更新下一帧回放。两侧在同一次离屏绘制中生成。保留中央 1206 × 1206 的 sRGB 画面，逐帧检查左右各 727,218 个像素，颜色容差为零。只合并连续、字节相同的区域，保留每一次采样的时间。

图层时刻必须和运动区间内的每个 Watch 时刻一一对应，取整到 0.01 ms 后直接比较。探针位置按 3 倍倍率换算后，必须和两侧画面的位置分别相符。原始时间不进行平移。出现漏帧、超出 28 帧容量或缺少文件时，不能据此通过。已经观测到的超限会保留。PNG 压缩和文件写入在运动结束后转到后台，渲染仍有主线程开销，默认关闭。

**再检查屏幕。** [Apple 对图层绘制的说明](https://developer.apple.com/documentation/quartzcore/calayer/render%28in%3A%29)指出 `render(in:)` 不会替你重现渲染树中的动画。这里用 `presentation()` 取当前状态，并用双探针交叉核对。这个实验只能说明样本中两张卡片的图层表现。屏幕合成和视频编码属于另一次测量，使用 `--paired` 录制，`--exact-pixels` 检查解码后的 RGB。

```sh
for start in cold warm; do
  ./scripts/system-motion ios --paired-from examples/MotionLab/traces/ios/system.json \
    --calibrate display --ios-start "$start" --repeat 6 \
    --max-paired-px 1 --same-frame --out "$work/screen-$start"
done
```

两个启动条件都会在每次同屏尝试前重启应用。`cold` 采集这个进程的第一次滚动，`warm` 先让系统控件滚动一次，重置后再开始采样。默认沿用当前进程。录像和图层验收分开计数，不能把不同录制中的帧拼在一起。

[逐次测量和校验值](measurements/ios-layers.json)区分了下面的原始样本、调试期间的八组录像和后续的调度实验。在一组六次重启的试验里，四次图层全部像素相同，另外两次的最大高度差都是 1 个物理像素。两次共有 17 帧不相同，整组仍然失败。这里的通过次数是实测计数，不能当作其他设备或系统的通过率。

**已录制的反例。** 一次从新系统参考开始的试验中，三次独立回放峰值都低于 0.012 pt。双探针的五个事件也全部同帧。但打开逐像素验收，图层只有第二轮 21 帧全部相同，第一轮和第三轮各有 16 帧不同。三轮合计 64 帧，32 帧不同，整次实验未通过。每轮保留实际画面、采样时间和差异数量。

```sh
src=examples/MotionLab/traces/ios/layers
work="$(mktemp -d)"
./harbor motion-sync "$src/match-system.json" "$src/match-replay.json" \
  --rgb-frames "$src/match-frames.json" --html "$work/pass.html"
./harbor motion-sync "$src/mismatch-system.json" "$src/mismatch-replay.json" \
  --rgb-frames "$src/mismatch-frames.json" --html "$work/fail.html"
```

第二条命令应返回 1。打开报告，点「差异像素最多」，可见 4,976 个像素不同。上方显示真实的离屏区域与差异遮罩，下方是两个节点在相同显示时钟上的轨迹。点击 50% 事件或拖动画面时，图层和轨迹按同一时间同步定位。将图层时刻整体移动 0.1 ms，即使图像保持完全相同，`clockMatched` 也会变为 `false`。

### Android 无损验收

这是对一个明确目标的验收。在 Android API 35、412 × 892、160 dpi 的临时设备上，让两张 176 × 40 dp 的卡片并排向上移动 160 dp。左侧由原生 `ScrollView` 滚动。右侧是另一个视图，仅使用开始信号、经过时间和冻结的数值表。测试窗口和时钟由命令管理。

```sh
out="$(mktemp -d)"
# 从零开始，先录系统，再拟合、复测、检查反例和同屏回放
./scripts/system-motion android --calibrate pixel-ms --android-rgb --attempts 6 --out "$out/new"
# 另一次试验从仓库的同机型系统参考开始，只做同屏验证
./scripts/system-motion android --paired-from examples/MotionLab/traces/android/system.json \
  --calibrate pixel-ms --android-rgb --attempts 6 --out "$out/frozen"
```

**为什么另外采原始画面。** 同一帧的两半经过视频压缩，可能只因所在位置不同而有色差。`--android-rgb` 从 [Android screenrecord](https://android.googlesource.com/platform/frameworks/av/+/master/cmds/screenrecord/screenrecord.cpp) 的 `frames` 输出取 RGB888，保留原始尺寸和顺序。按 [AOSP 帧格式](https://android.googlesource.com/platform/frameworks/av/+/master/cmds/screenrecord/FrameOutput.cpp) 检查每帧的大小、宽高、行跨度和格式。结束后再无损压缩传输。只归档画面中心 412 × 412，左右分别为 206 × 412，每帧直接比较 84,872 对像素，不做缩放、空间对齐、插帧或颜色容差。任意通道差一个色阶就计为不同。只有连续且字节相同的中心画面合并保存，记录了原始帧数。

**为什么还要测属性。** 原始帧流没有时间戳，不能从帧号推算毫秒。`--android-rgb` 同时启用两个绘制后探针并强制检查五个时刻。检测两张卡的蓝色边缘和白点，把画面里经过的位置与原始刷新记录逐项核对，两边必须按同一顺序从 526 到 366，至少经过九组不同的相邻位置。连续相同的位置只用于一次顺序核对，每一帧仍须检查 RGB。漏采、画面不全、双探针未通过时不会报告一致。两侧像素即使在一次缺帧试验中存在确定差异，仍判失败。此项和 `--exact-pixels` 的压缩录像检查可以单独运行。

| 输入 | 三轮通过的原始帧数 | 另有多少次同屏采样不足 | 通过轮次中不同像素 |
| --- | --- | ---: | ---: |
| 全新系统参考 | 56、57、61 | 5 | 0 |
| 仓库保存的系统参考 | 67、65、64 | 7 | 0 |

新参考单独复验还保留了两次覆盖不足的重试。匀速反例最大差 74.6 dp。上表原始帧包括静止首尾。每轮只重试证据不足，测出真实偏差就记失败。见[各次记录与参数](measurements/android-rgb.json)。即使三轮通过，也不能据此认定所有设备、整个屏幕或两个刷新之间都相同。

**离线复核。** 只需 Python 即可重新解码仓库里的原始区域。第一组来自上表的固定参考试验，第二组取自此前的整数取整实验。第二组所有关键时刻都同步，中心误差也没超过 1 px，但有一帧偏了整整 1 px，486 对像素不同。它必须返回退出码 1。

```sh
src=examples/MotionLab/traces/android/rgb
out="$(mktemp -d)"
./harbor motion-sync "$src/match-system.json" "$src/match-replay.json" \
  --rgb-frames "$src/match-frames.json" --peak 1 --html "$out/pass.html"
./harbor motion-sync "$src/mismatch-system.json" "$src/mismatch-replay.json" \
  --rgb-frames "$src/mismatch-frames.json" --peak 1 --html "$out/fail.html"
```

打开任一报告，拖动画面滑块，或直接跳到差异最大的帧。右侧的粉色遮罩标出全部不同位置。下方轨迹图根据原始采样时间绘制。只在自管的 Debug 模拟器上使用采集命令，原始帧录制期间可能包含应用外的内容。

## 采样原理

刷新率会变，渲染也可能错过刷新。固定间隔的计时器容易重复采到同一画面或错过最陡的一段。探针在平台刷新或绘制回调读取可观察属性，连静止时刻也记录，保留时间戳和已知的漏采信息。主线程只做必须在这里做的读取、裁剪与复制，再把值交给有界后台队列，按序生成差分、编码和写盘。观察本身仍有成本，属性成功也不能证明合成器显示了每一帧。

- 第 1、30、60……个样本是完整快照，其余只保存变动，静止刷新可以只有序号和时间。30 是限制随机回放成本的间隔，与 30 fps 无关。定位到最近快照后最多还要回放 29 个增量。
- 节点与选区不再有正面积交集、被隐藏或有效透明度变为零时，写一次 `remove`。重入发送完整状态。iOS 保留还原子节点坐标所需的祖先，整棵子树离开时只移除根。没有记录的时间不能推断成静止。布尔可见性与真实像素遮挡的边界见[选区规则](animation-watch.md#选区可见性和缺口)。
- 追踪整段运动时选区要覆盖全部路径，避免退出后又重入。队列过载就截断并标记，不能用缺口填补运动。参见[三端保存格式与内存上限](animation-watch.md#刷新采样保存与开销)。

```sh
./scripts/stress-watch
```

主机合成压力测试按平台覆盖静止、少量变化、频繁离场重入、所有节点移动。每组 2,000 次刷新，12 组共 24,000 次，372 次随机或边界定位。基准是同样 JSON 封装下每帧写全量，不启用传输压缩。下表正数为相对节省的字节百分比。

| 模拟输入 | 静止 | 稀疏变化 | 频繁离场 | 全变 |
| --- | ---: | ---: | ---: | ---: |
| Android、鸿蒙各 8 个目标 | 92.33% | 90.13% | 74.74% | −1.89% |
| iOS 24 个图层 | 95.13% | 94.78% | 83.20% | 41.86% |

要覆盖结束点刚好落在检查点或紧邻检查点的情况，可运行下面的测试。每个刷新都对比完整状态，每次跳转都从最近的完整快照重建。固定随机种子的 144 组测试合计检查 89,160 次刷新、4,272 次定位、29,687 次移除，最长回放链为 29 个增量。

```sh
dest="$(mktemp -d)"
for n in 60 61 89 90 91 120 121 599 600 1799 1800 2000; do
  ./scripts/stress-watch --samples "$n" > "$dest/$n.json" || exit 1
done
```

Android 和鸿蒙每个变动节点重发六个值，密集运动时差分字段本身有额外开销。iOS 还会按字段保存变动。脚本也检查了 1,500 个图层的上限和超限拒绝。它测格式、回读和预算，不能推导设备帧率。原生写入压力检查见 `providers/ios-watch/tests/run`、`providers/android-watch/test-host` 和 `node --test providers/harmony-watch/Tests/*.mjs`。

## 从样本求运动函数

`motion-fit` 在客户端或主机离线执行，只需要标准库。单次输入只选一个通道，支持 `x`、`y`、`w`、`h`、`opacity` 和 `rotation`。位置是窗口中点，角度单位为度。需要同时拟合缩放、位移、淡入时分别生成函数，并用共同的触发时刻保留起动延迟。单通道参数本身不包含多通道之间的时间差。

- **先确认采到了完整动作。** 保留起步前最后一个静止样本，到最后一次明显变化为止，前后还要能证实停稳。至少 9 个运动区间采样点（含端点）。进度表要求时长 50 到 5,000 ms。目标已变化而画面尚未移动时也检查丢帧。曾经在鸿蒙上看到 32.02 ms 的间隔，首次可见位移从约 17.7 vp 跳到 34.57 vp，若把这段当成触发前静止会误判运动参数。中断、目标消失、已知丢帧或间隔超限都会让拟合证据不足。回到原点的往返动作请拆成两段。保留带符号的变化量，并计算累计行程、最大采样间隔、峰速所在区间、反向、超调和方向切换次数。
- **归一化。** 用经过时间除以时长，属性改变量除以有符号净变化量。这样可以把同一个时间函数用于上移和下移。报告保留方向和原单位，在验收时重新检查。超调不会被截成 100%。
- **选函数。** 从运动区间下标 2 开始，每隔 4 个点留出一个内部样本。端点用于定标。其余样本做三折交错交叉验证。每折只用该折训练点估计参数，再预测被遮住的点。按 `log(max(1e-12, CV_RMSE²)) + k·log(n)/n` 排序，`k` 为参数数目，`n` 为外层训练点数。默认取最低分，也可以用 `--family` 固定候选。留出点不参与参数求解或排序。
- **复查导出的结果。** 先检查训练和留出误差，再检查真正交给应用的表在实测时间点上的预测值。最后用新录制走 `motion-verify`。它要求两次录制来自同一平台、使用相同的采样阶段。例如 Android 的 `OnPreDraw` 与 `UIThread.afterTraversal` 不能混用。同一次录制中的两个控件请用 `motion-sync`，跨平台请用 `motion-compare`。上一次的回放不得反过来参与这一轮选型。

| 候选 | 可解释参数 |
| --- | --- |
| `linear`、`cosine`、`smoothstep` | 匀速、余弦和三次平滑插值，无自由参数 |
| `ease-in`、`ease-out` | 幂指数 `power` |
| `exponential` | 归一化时间下的衰减系数 `decay` |
| `cubic-bezier` | 两个控制点。先反解时间分量，再取纵向进度 |
| `spring` | 从静止出发的单位阶跃。求相对角频率和阻尼比，并按实测时长换算单位质量下的刚度与阻尼 |
| `viscous`、`pulse-response` | 恒力驱动后带阻力滑行。前者驱动一个时间常数，后者另拟合驱动占比 |

这些是匹配观测的近似解。即使选中了三次贝塞尔，也不能据此认定系统内部用了同一种算法。参数搜索和计算上限见 [motion_curve.py](../simharbor/motion_curve.py)，判定细节见 [motion_fit.py](../simharbor/motion_fit.py)。

### 用系统实测值校准

先用默认参数估计函数。若要在同一设备、同一行程复现细微的像素台阶，可以试一次校准。先冻结原模型及留出误差，只有通过拟合后才生成校准表。随后把这一次系统参考的全部属性观测当作锚点，按拟合函数在相邻锚点内的相对进度插值。平台保持静止时保留平台期。在局部运动方向相反或模型进展接近零时使用线性插值。最后重新采样为最多 601 个等距表值，三个语言的导出函数使用同一张表。

| 模式 | 适用情况 |
| --- | --- |
| 默认 | 只用训练集求得的模型，适合先验收可迁移的函数 |
| `--calibrate display` | 保留观测间隔，适用于按显示时间计算进度的实现 |
| `--calibrate milliseconds` | 将表内锚点的经过时间取到最近整毫秒，适用于整数毫秒时钟。若多个观测折叠到同一时刻则拒绝 |

```sh
lab="$(mktemp -d)"
./harbor motion-fit examples/MotionLab/traces/ios/system.json --max-gap-ms 25 \
  --calibrate display --out "$lab/calibrated"
./scripts/system-motion android --calibrate milliseconds --paired-probes --paired \
  --same-frame --max-paired-px 1 --out "$lab/android"
```

网页里的 **Fit and verify motion** 可选 **Fitted curve**、**Calibrate · display ticks** 或 **Calibrate · whole ms**。图中曲线、`model.holdout` 和 `errors` 始终保留校准前的结果。校准使用了留出点，`calibration.referencePeak` 只表示在同一参考上重建的误差，实际效果必须另录。旧视频无法验证新表，`--example` 不接收校准选项。

在一次额外的 iOS 实验中，校准后三次独立属性误差都在 0.006 pt 内，但同屏录像有一帧测到 1.0474 px 偏差，严格位置检查失败。同一系统控件重测的差值也达到了 0.33 pt。另一次 Android 实验中三次独立回放的属性差为零，但三段有效录像仍有一次提前一帧进入终点范围。只看曲线拟合分数会漏掉这些情况。

#### 把整数像素的读数还原成区间

Android 的这个滚动用整数毫秒推进，终点附近的多个回调可能显示在同一像素。若已测到 141 px，取整前的位置可以在 140.5 到 141.5 px 之间。强行穿过整数中心容易让下一个时刻提前跳一格。例如在 60 Hz 下，从触发帧开始的第五个间隔可能对应 83 或 84 ms。只在 83 ms 读到数值时，还要验证 84 ms 的预测。

`motion-fit --calibrate pixel-ms` 仅用于每 dp 一个像素、单调、50 到 600 ms 的 Android 横向或纵向黏滞滚动。先正常选型和留出验证。模型通过后，用各个整数读数构成半像素区间，求每个候选衰减参数允许的渐近位移交集。取可行衰减区间的中点，再取相应位移区间中点。逐毫秒求值并四舍五入，必须逐一还原全部测量值。找不到一致解会拒绝导出。不会放宽原先的留出误差上限。

在归档系统参考中，归一化衰减的可行区间约为 6.38647 至 6.40912，所选值约 6.39780，渐近位移约 160.173 px。渐近位移允许略大于名义行程，因为能观察到的最后一个整像素可能先于曲线完全停稳。参数和区间保存在 `calibration.pixelModel`，只说明哪些解能解释这些样本。导出的 201 个值要按整数毫秒查表。换屏幕密度、行程、时钟或系统版本后重新测量。

### 如何复用到自己的应用

1. 给自有 Debug 应用接入 [Animation Watch](animation-watch.md#用-cli-录制同一动作)。优先给目标控件一个稳定的可访问性 ID 或登记名。先开始观察，再触发一个系统动作，等停稳后结束。以 `motion-export` 导出单节点文件。
2. 在网页 **Animation Watch → Fit and verify motion** 选择设备和属性，点 **Fit reference** 固定这次录制。面板提供进度表、报告和三个语言的源文件。也可以用上面的 `motion-fit` 命令。先检查结论，失败的拟合只适合诊断。
3. 将生成的 `SimHarborMotion.swift`、`SimHarborMotion.kt` 或 `SimHarborMotion.ts` 放进项目。按经过的毫秒数计算 `SimHarborMotion.progress(elapsedMs)`，或直接调用 `SimHarborMotion.value(elapsedMs, from, to)`。把返回值应用到视图。自绘时要避免框架再做一遍缓动。用刷新时钟计算经过时间，不按回调次数递增进度。示例用数值表在调试应用验证，业务代码可以独立使用生成的函数。
4. 重新录制这次真实渲染，在原面板里选新记录后点 **Verify replay**，或用 `motion-verify` 指向两个文件。重测时锁定相同版本、方向、距离和刷新设置。第一次对照有大幅波动时先检查系统本身的两次测量，再决定是否调整参数。

要复查三种语言的导出函数，在装有 Swift、Node、TypeScript 编译器 `tsc` 和 Kotlin 的机器上运行 `python3 tests/check_motion_players.py`。如果没有独立的 Kotlin 命令，可以复用 `scripts/android-setup` 安装的编译器。脚本从三端的真实参考重新拟合，分别构建普通和校准版本，执行每个采样点、中点和区间外的 `progress`、`value`，与 `playback.json` 比较。该检查只验证计算结果，显示时钟和控件渲染还需上面的设备复验。

例如希望把 iOS 测出的时间函数用到三端示例，先按[命令行接入步骤](animation-watch.md#用-cli-录制同一动作)启动专用调试实例。将下面的 `$out/fit/playback.json` 换成已通过的表。每端只接收数据，不执行输入的代码。示例文件名固定，已有文件时先核实归属。

```sh
./harbor files motion-ios put "$out/fit/playback.json" Documents/SimHarborMotion.json
./harbor android file put "$out/fit/playback.json" --name SimHarborMotion.json
hdc -t "$TARGET" file send -b dev.simharbor.motionlab "$out/fit/playback.json" \
  data/storage/el2/base/files/SimHarborMotion.json
```

重新录制 **Fitted scroll**。示例接收 `simharbor-playback/v1`，包含毫秒时长和等间距的进度表。默认拟合生成 121 到 601 个值，首尾为 0 和 1，支持 −1 到 2 范围内的反向和过冲。中间使用线性插值。iOS 同屏场景在静止准备阶段就开启显示回调，预留至少半个刷新周期再触发，右卡按 [CADisplayLink.targetTimestamp](https://developer.apple.com/documentation/quartzcore/cadisplaylink/targettimestamp) 计算下一次显示时的进度，按屏幕倍率取整到物理像素。Android 对当前和起始时间分别取整毫秒后相减。独立测试在最多 6 次刷新内统一启动毫秒时钟的采样相位，同屏测试直接在同一回调启动两边。鸿蒙按物理像素取整，最后一格留给终点。

### 误差和停止条件

| 证据 | 默认阈值和含义 |
| --- | --- |
| 属性轨迹 | 最大同刻位移差 2 个逻辑单位，归一化曲线差不超过 3%，方向相同，时长差 ≤ 20 ms，净位移量差 ≤ 1。透明度的峰值、净变化量差上限分别为 0.02、0.01 |
| 采样覆盖 | `system-motion` 运动时相邻样本不超过 25 ms。`motion-fit` 与 `motion-verify` 单独运行默认 50 ms，用 `--max-gap-ms` 显式设定 |
| 同屏录像 | 以实测卡宽推算行程。左右中心 Y 同帧峰值差、起点差、终点差均 ≤ 2 px + 行程 × 2/160。前一项留给边缘定位与视频编码误差，后一项与 160 个逻辑单位中允许相差 2 个单位相对应 |
| 两段录像 | 各自按首个可见位移对齐，峰值差 ≤ 2 px + 行程的 10%，起止点位置差 ≤ 2 px + 行程的 1%，可见运动时长差 ≤ 35 ms。只作独立录屏的粗检，起动帧的不确定性较大 |

属性复验不把较慢的一段加速。取两段实测时间点的并集，按邻接观测线性插值，早结束的一侧保持在已测终点。峰值在并集的时间点中求，均方根误差按分段线性残差的平方对时间积分。归一化形状另算一项，用于区分时长偏差和缓动差异。属性轨迹以各自起动为零点，无法发现所有启动延迟。

录像只对示例的蓝色圆角白点卡做像素定位，不尝试识别任意 UI。用 FFmpeg 解码真实帧，按原始显示时间戳读取，检查每边至少 8 个运动样本、前后静止各至少 50 ms、运动中间隔不超过 50 ms。长时间不变的画面不补帧。画面中的卡片大小、起止位置与移动距离也会检查。压缩、视图取整、窗口缩放、合成和漏帧都会影响结果。阈值通过仅表明所选观测在容差内，不能证明每个像素都相同。
