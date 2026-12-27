# 让自己的控件跟上系统动画

假设你在做视频剪辑器，拖动时间线后，要让自绘的浮层跟系统滚动一起停下。只抄起点、终点和总时长，快的那一段仍可能差几十个像素。这里把系统控件当参照，先量它怎样动，再用一个没有读取滚动偏移的普通视图复现，最后让两者同屏比赛。

能验证的范围是所测系统版本、设备配置、起始速度、移动距离和这一个属性。一次竖向滚动不能推断手势惯性、系统转场或全部动画。换距离、方向、刷新率或系统版本后要重新测量。探针只读取已接入的调试应用中的控件，不能读其他进程或系统私有实现。

## 系统滚动的实测结果

让左卡使用原生滚动，右卡只拿到开始信号和冻结的进度表。分别在三台本地模拟器向上移动 160 个逻辑单位。每端的系统行为都不同。下表列出独立回放的最大属性误差，以及同时播放时，所有有效帧中两张卡的最大中心 Y 差。每个结果取三轮中最差的一轮，见[参数、逐轮误差和文件摘要](measurements/system-motion.json)。

| 原生参考 | 时长 | 拟合函数 | 独立复验峰值 | 同屏峰值 / 默认上限 | 收紧至 1 px 后，归档片段中超限帧 |
| --- | ---: | --- | ---: | ---: | ---: |
| iOS 27.3 | 300 ms | 三次贝塞尔 | 0.338 pt | 5.25 / 8.00 px | 18 / 19 |
| Android API 35 | 200 ms | 黏滞减速 | 1.787 dp | 1.77 / 3.98 px | 4 / 12 |
| HarmonyOS 6.1.1(24) | 752.18 ms | 三次贝塞尔 | 0.288 vp | 0.70 / 5.07 px | 0 / 45 |

- iOS、Android 分别使用 1206 × 2622 和 412 × 892 的模拟器录像。Android 有两段属性轨迹和一次同屏采集覆盖不足，表中用后续完整录制。iOS 另录两段全屏视频的粗检峰值为 15 px，不作为同屏结果。
- 鸿蒙初次实验的属性检查通过，首轮窗口采集不可用，所以该次整体结果仍为证据不足。之后用相同进度表，在另一台临时模拟器单独录了三轮 590 × 1278 的缩放窗口。上表窗口像素不等于设备像素，也不能据此给三个系统排名。显示器休眠时的组件快照实验另算。
- **启动时钟也需要验收。** 在另一次 iOS 对照中固定同一份进度表，以前一帧时间求进度时，三轮峰值为 33.23、40.74、42.00 px。改为按将要显示的时间求进度，三轮分别是 3.20、5.23、3.27 px。右卡在 25%、50%、75% 行程处从每次晚一帧变成每次同帧。仍有残差，因此只应在声明的门槛内判断是否通过。

## 一分钟试用，只有 Python 也能跑

在项目根目录用 Python 3.9+。仓库中的[三组轨迹](../examples/MotionLab/traces)来自不同模拟器的独立录制。文件只保留一个节点、运动段和两端相邻的静止样本。采样时间和数值按原记录保留。

先试一次完整复算。`--example` 不启动设备，不会产生新的渲染。它会确认拟合出来的表和录制时安装的表完全一致，再复验独立采样、重测和反例。有 FFmpeg 和 ffprobe 时加 `--paired`，脚本会校验并重新解码该平台的同屏录像，现场测量每一帧中的两个位置。

```sh
demo="$(mktemp -d)"
./scripts/system-motion ios --example --out "$demo/ios"
echo "$demo/ios/index.html"
```

要按自己的验收标准找出细微差别，可以把容差收紧到一个录像像素。下面这个 iOS 样本应返回 1，打开报告能看到哪几帧超限。去掉 `--example` 可实测新构建。

```sh
./scripts/system-motion ios --example --paired --max-paired-px 1 --out "$demo/strict"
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

**显示器休眠时测鸿蒙。** 本机显示器休眠时，窗口流没有返回图像。命令会报告 `WINDOW_DISPLAY`。不想依赖主机的显示器或录屏权限，可以显式选择以下命令。它按 [ArkUI ComponentSnapshot](https://developer.huawei.com/consumer/en/doc/harmonyos-references/js-apis-arkui-componentsnapshot/) 读取调试应用内的图像。模拟器本身仍可能要求创建一个窗口。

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

### 如何读实验报告

打开每个目录的 `index.html`。主报告 `run.json` 保留完整尝试记录。默认三轮独立重放，`--repeat` 可指定 1 到 6 轮。`--attempts` 默认 3，最多 6。只重试证据不足的属性或同屏采集，已测出偏差的失败不会被换掉。

1. 采一次原生动作，拟合并检查留出的时间点。固定 `playback.json`，把 SHA-256 记入报告。后续观察不参与这次拟合。
2. 用同一个系统控件重跑一次，量出系统自身波动。如果自身就超标，无法确认参照可重复。
3. 相同位移、相同目标时长跑匀速反例，必须检出曲线差异。单纯时长不对不能说明选型有效。
4. 在独立视图上只用时钟和数值表运行。每轮重新取样，分别验方向、行程、时长、同一经过时间的最大位移差和归一化曲线。录屏与这些轮次分开，避免视频编码影响基准。
5. `--paired` 在同一屏幕同时启动左侧原生卡片和右侧回放卡片。两者只共享启动信号，右侧不读取左侧的位置。默认另录三轮，`screen-paired.mp4` 保留最差的一轮，所有尝试也分别保留。离线示例只复算归档的一轮。报告支持逐帧、慢放、点击残差图和跳到最大偏差。每一帧直接减两张卡的中心 Y，包含一端已动另一端未动的时段，不移动时间轴、不拉伸时间或在两帧间插值。用这个检查抓启动延迟。
6. `--screens` 另录两段全屏视频供单独观察。两段在各自第一帧可见位移处对齐，按视频时间戳比较。它能看清单独动作，不能判定触发到起动的相对延迟。两段各自的录屏调度也可能不同。

同屏报告里的 `overLimitFrames` 是运动段中位置差超标的帧数。`crossings` 记录两边第一次到达系统行程 25%、50%、75% 这三个位置的录像帧和时间戳。正值表示右卡较晚，负值表示较早。同帧只说明在这一次采样中同时越过。这里不根据帧数猜刷新率，也不用这些差值抵消验收误差。

属性通过且要求的画面检查也通过，才会返回 `passed`。`failed` 表示检测到确定偏差，`inconclusive` 表示缺数据或对照不成立。对应退出码为 0、1、3。参数错误为 2。对 Agent 而言，先检查 `ok`，再读 `data.outcome`。有视频时分别读 `traceOutcome`、`paired.outcome`、`screens.comparison.outcome`。中断留下的 `incomplete` 不能用于验收。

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

Android 和鸿蒙每个变动节点重发六个值，密集运动时差分字段本身有额外开销。iOS 还会按字段保存变动。脚本也检查了 1,500 个图层的上限和超限拒绝。它测格式、回读和预算，不能推导设备帧率。原生写入压力检查见 `providers/ios-watch/tests/run`、`providers/android-watch/test-host` 和 `node --test providers/harmony-watch/Tests/*.mjs`。

## 从样本求运动函数

`motion-fit` 在客户端或主机离线执行，只需要标准库。单次输入只选一个通道，支持 `x`、`y`、`w`、`h`、`opacity` 和 `rotation`。位置是窗口中点，角度单位为度。需要同时拟合缩放、位移、淡入时分别生成函数，并用共同的触发时刻保留起动延迟。单通道参数本身不包含多通道之间的时间差。

- **先确认能量到完整动作。** 保留起动前最后一个静止样本，到最后一次明显变化为止，前后还要能证实停稳。至少 9 个运动区间采样点（含端点）。进度表要求时长 50 到 5,000 ms。中断、目标消失、已知丢帧或间隔超限都会返回证据不足。回到原点的往返动作请拆成两段。保留带符号的变化量，并计算累计行程、最大采样间隔、峰速所在区间、反向、超调和方向切换次数。
- **归一化。** 用经过时间除以时长，属性改变量除以有符号净变化量。这样可以把同一个时间函数用于上移和下移。报告保留方向和原单位，在验收时重新检查。超调不会被截成 100%。
- **选函数。** 从运动区间下标 2 开始，每隔 4 个点留出一个内部样本。端点用于定标。其余样本做三折交错交叉验证。每折只用该折训练点估计参数，再预测被遮住的点。按 `log(max(1e-12, CV_RMSE²)) + k·log(n)/n` 排序，`k` 为参数数目，`n` 为外层训练点数。默认取最低分，也可以用 `--family` 固定候选。留出点不参与参数求解或排序。
- **复查导出的结果。** 先检查训练和留出误差，再检查真正交给应用的表在实测时间点上的预测值。最后用新录制走 `motion-verify`。同一次录制不能和自己验，跨平台请用 `motion-compare`。上一次的回放不得反过来参与这一轮选型。

| 候选 | 可解释参数 |
| --- | --- |
| `linear`、`cosine`、`smoothstep` | 匀速、余弦和三次平滑插值，无自由参数 |
| `ease-in`、`ease-out` | 幂指数 `power` |
| `exponential` | 归一化时间下的衰减系数 `decay` |
| `cubic-bezier` | 两个控制点。先反解时间分量，再取纵向进度 |
| `spring` | 从静止出发的单位阶跃。求相对角频率和阻尼比，并按实测时长换算单位质量下的刚度与阻尼 |
| `viscous`、`pulse-response` | 恒力驱动后带阻力滑行。前者驱动一个时间常数，后者另拟合驱动占比 |

这些是匹配观测的近似解。即使选中了三次贝塞尔，也不能据此认定系统内部用了同一种算法。参数搜索和计算上限见 [motion_curve.py](../simharbor/motion_curve.py)，判定细节见 [motion_fit.py](../simharbor/motion_fit.py)。

### 如何复用到自己的应用

1. 给自有 Debug 应用接入 [Animation Watch](animation-watch.md#用-cli-录制同一动作)。优先给目标控件一个稳定的可访问性 ID 或登记名。先开始观察，再触发一个系统动作，等停稳后结束。以 `motion-export` 导出单节点文件。
2. 在网页 **Animation Watch → Fit and verify motion** 选择设备和属性，点 **Fit reference** 固定这次录制。面板提供进度表、报告和三个语言的源文件。也可以用上面的 `motion-fit` 命令。先检查结论，失败的拟合只适合诊断。
3. 将生成的 `SimHarborMotion.swift`、`SimHarborMotion.kt` 或 `SimHarborMotion.ts` 放进项目。按经过的毫秒数计算 `SimHarborMotion.progress(elapsedMs)`，或直接调用 `SimHarborMotion.value(elapsedMs, from, to)`。把返回值应用到视图。自绘时要避免框架再做一遍缓动。用刷新时钟计算经过时间，不按回调次数递增进度。示例用数值表在调试应用验证，业务代码可以独立使用生成的函数。
4. 重新录制这次真实渲染，在原面板里选新记录后点 **Verify replay**，或用 `motion-verify` 指向两个文件。重测时锁定相同版本、方向、距离和刷新设置。第一次对照有大幅波动时先检查系统本身的两次测量，再决定是否调整参数。

例如希望把 iOS 测出的时间函数用到三端示例，先按[命令行接入步骤](animation-watch.md#用-cli-录制同一动作)启动专用调试实例。将下面的 `$out/fit/playback.json` 换成已通过的表。每端只接收数据，不执行输入的代码。示例文件名固定，已有文件时先核实归属。

```sh
./harbor files motion-ios put "$out/fit/playback.json" Documents/SimHarborMotion.json
./harbor android file put "$out/fit/playback.json" --name SimHarborMotion.json
hdc -t "$TARGET" file send -b dev.simharbor.motionlab "$out/fit/playback.json" \
  data/storage/el2/base/files/SimHarborMotion.json
```

重新录制 **Fitted scroll**。示例接收 `simharbor-playback/v1`，包含毫秒时长和等间距的进度表。拟合生成 121 到 601 个值，首尾为 0 和 1，支持 −1 到 2 范围内的反向和过冲。中间使用线性插值。iOS 渲染另做物理像素对齐。在同屏场景，滚动从调用时刻启动，右卡按 [CADisplayLink.targetTimestamp](https://developer.apple.com/documentation/quartzcore/cadisplaylink/targettimestamp) 计算下一次显示时的进度。Android 的独立测试在最多 6 次刷新内统一启动毫秒时钟的采样相位，避免毫秒取整带来的重测差异。同屏场景两边使用同一次刷新。鸿蒙按物理像素取整，最后一格留给终点。

### 误差和停止条件

| 证据 | 默认阈值和含义 |
| --- | --- |
| 属性轨迹 | 最大同刻位移差 2 个逻辑单位，归一化曲线差不超过 3%，方向相同，时长差 ≤ 20 ms，净位移量差 ≤ 1。透明度的峰值、净变化量差上限分别为 0.02、0.01 |
| 采样覆盖 | `system-motion` 运动时相邻样本不超过 25 ms。`motion-fit` 与 `motion-verify` 单独运行默认 50 ms，用 `--max-gap-ms` 显式设定 |
| 同屏录像 | 以实测卡宽推算行程。左右中心 Y 同帧峰值差、起点差、终点差均 ≤ 2 px + 行程 × 2/160。前一项留给边缘定位与视频编码误差，后一项与 160 个逻辑单位中允许相差 2 个单位相对应 |
| 两段录像 | 各自按首个可见位移对齐，峰值差 ≤ 2 px + 行程的 10%，起止点位置差 ≤ 2 px + 行程的 1%，可见运动时长差 ≤ 35 ms。只作独立录屏的粗检，起动帧的不确定性较大 |

属性复验不把较慢的一段加速。取两段实测时间点的并集，按邻接观测线性插值，早结束的一侧保持在已测终点。峰值在并集的时间点中求，均方根误差按分段线性残差的平方对时间积分。归一化形状另算一项，用于区分时长偏差和缓动差异。属性轨迹以各自起动为零点，无法发现所有启动延迟。

录像只对示例的蓝色圆角白点卡做像素定位，不尝试识别任意 UI。用 FFmpeg 解码真实帧，按原始显示时间戳读取，检查每边至少 8 个运动样本、前后静止各至少 50 ms、运动中间隔不超过 50 ms。长时间不变的画面不补帧。画面中的卡片大小、起止位置与移动距离也会检查。压缩、视图取整、窗口缩放、合成和漏帧都会影响结果。阈值通过仅表明所选观测在容差内，不能证明每个像素都相同。
