# 用 Animation Watch 对比三端动画

要让自己的控件跟上系统动画，可以先用网页控制台采集原生滚动，导出进度表，再录制第二次真实渲染。[系统动画实测](system-motion.md)包含三端的原生参考、独立复验和匀速反例。若系统控件和自绘控件能同时放在一个窗口里，优先[采集同一次刷新中的两个控件](system-motion.md#不用录屏检查同一次刷新)。三端分别采集的轨迹在跨端比较时会去掉触发前和停稳后的等待，适合检查曲线形状。

**观察范围限于接入了探针的应用。** 可以记录自己应用内的系统控件动画，无法读取系统进程、其他应用或合成器的内部状态。刷新回调告诉你应用何时采到了哪些属性，不能证明每个样本都上了屏。请用平台性能工具核查实际掉帧和合成耗时。

| 平台 | 刷新与计时 | 可观察范围 |
| --- | --- | --- |
| Android | `Choreographer` 提供帧时间，默认在 `OnPreDraw` 读取 View。对绘制中推进滚动的控件可用 `afterTraversalFor`。首个样本为零点，`startUptimeMs` 使用换算后的 `elapsedRealtime` 时间 | 有资源 ID 的 View、注册的 View 或 Canvas 区域，单位 dp。Compose 内部节点需要另行接入 |
| HarmonyOS NEXT | 启动时采一次，之后由 `UIContext.postFrameCallback` 驱动。用首个回调的设备活动时间对齐零点，之后按帧时间戳之差计时、去重，`startEpochMs` 用于录屏对齐 | ArkUI 登记函数返回的窗口几何，单位 vp。可以读取真实滚动偏移，无法从一个终值推算任意隐式动画的呈现中间值 |
| iOS 模拟器 | 启动时采一次，随后跟随 `CADisplayLink`，用 `CADisplayLink.timestamp` 相对启动时的 `CACurrentMediaTime()` 计时 | 应用窗口中的 Core Animation 图层树，记录模型值和可用的 `CALayer.presentation()` 呈现值，单位 pt |

## 选区、可见性和缺口

开始前可勾选网页的 **Limit sampling area**。依次填 **Left、Top、Width、Height**，或给 `start` 传 `region`。四个数相对于窗口左上角和宽高，范围为 0 到 1，宽高必须为正，选区不能越界。默认 `[0,0,1,1]` 覆盖整窗，`[0,0,1,0.5]` 只看上半窗。窗口尺寸变化时会重新换算。**这个选区只影响接下来录制的属性**。录屏仍包括整个显示区域，回放时的 **Screen diff → Select area** 只改变像素比较范围。

- 目标与选区有正面积交集才算在场。部分进入时保留完整几何，不把裁剪后的尺寸当作缩放。隐藏、有效不透明度为零、移出选区或移除后，记录一次 `remove`，再次进入时发送完整状态。仅按几何和可见属性判断，其他窗口、兄弟节点或不规则遮罩造成的像素遮挡未必可知。
- Android 检查 View 是否已挂载、祖先可见性和透明度，并结合 `getGlobalVisibleRect`、裁剪边界及变换后的目标矩形。鸿蒙按登记矩形判断，业务需要把父级隐藏、透明和完全裁剪反映在返回值中。两端的 `watch.tree` 只含当时在场的登记目标。
- iOS 逐层检查隐藏、透明和 `masksToBounds`。未裁剪的父层即使在选区外，其子层也可能可见。为还原坐标，仍需保留这些祖先和目标路径上的上下文层（`ctx`）。整棵子树退出时只移除根，后代随之退出。重入或更换父层、角色会分配新的图层编号。重名时请在 `tree` 或报告中核对时间和 `#编号`。
- 要比较完整运动，请让选区覆盖起点、整条路径和终点，动作前后各留一段静止时间。跨越缺口的轨迹可能只能得到 **Inconclusive**，不能把目标消失理解成停在原位。

## 刷新采样、保存与开销

v2 在静止期间仍保留刷新样本。每条记录有从 0 连续编号的 `i` 和相对毫秒时间 `t`。第 1、30、60……个样本（`i=0,29,59,…`）以 `full:true` 保存全部在场状态，正好发生在全量帧的退出也会写 `remove`。其余样本只写差分，没变时可只含帧标识和时间。编号连续不代表设备没有漏回调，也不保证固定帧率。

- Android 和鸿蒙保存单个 JSON，`nodes` 中每次更新都包含中心坐标、宽高、不透明度和旋转角六个值。未更新的节点沿用上次状态。更新时省略同名 `goals` 表示清空旧终点。未知终点会限制部分检查，`smooth` 在这两端返回 `inconclusive`。
- iOS 保存 JSONL，快照用 `add` 记录完整树，增量使用 `add`、`set`、`remove`。加载时核验序号、时间和树结构，未完整写入结束行的记录标为 `interrupted`。从已验证的记录随机定位时，找到最近快照后最多再解析 29 条差分，查找行位置仍需扫描文件。
- 现有 v1 原始记录仍可读，旧鸿蒙记录保留 `Animator.onFrame` 来源，旧 iOS 的 `hold` 仍表示保持段。读旧记录不会补出未采集的刷新，也不会追溯应用选区。更新客户端并重新录制才能获得 v2 语义。单节点导出格式 `simharbor-motion/v1` 与原始录制版本分开管理。

每次录制最长 15 秒、最多 2,000 个样本。主线程仍要读取 UI、计算几何或复制属性。Android 会主动请求重绘，iOS 遍历大树和读取呈现层也会占用帧预算。差分和录制数据写入在后台按序执行，停止或收取结果时可能需要等待写完。

| 平台 | 后台保存与排队上限 | 文件上限 |
| --- | --- | --- |
| Android | 独立写线程，最多 32 个待处理样本，另留停止位置。完成后重命名临时文件 | 2 MiB |
| HarmonyOS NEXT | taskpool 每批最多 8 个样本，一次一批，另可排队 64 个。完成后重命名临时文件 | 2 MiB |
| iOS | 私有串行队列最多容纳 120 个样本和合计 12,000 个图层（包括正在写入的样本）。单帧最多 1,500 个图层，按行追加 | 8 MiB |

队列、样本或文件预算用尽时会提前结束，检查 `reason: "limit"` 和最后一个完整样本。iOS 不会把遍历不完整的树当作真实离场。静止状态下差分能减少写入量，密集变化时仍可能很快触顶。优先缩小目标范围、缩短录制，再检查采样间隔。

## 共用设计与独立验收

先选好参照。要跟系统一致，用[系统滚动实验](system-motion.md)里的原生控件。要让三端执行同一个交互设计，用下面的设计规范。它只影响 `sheet`、`sheet-wrong-way`、`pair`、`pair-drift` 四个下移场景。四个上移滚动场景用固定的测量卡，修改设计文件不会改变系统滚动的行程、时钟、卡片尺寸或颜色。

[动画规范](../examples/MotionLab/motion.json) 是三端示例的设计输入。它定义下移距离、时长、线性或二次缓动、反向起步的时间和位置、双卡间距、尺寸及配色。原生代码仍分别使用 Core Animation、ValueAnimator 和 ArkUI Animator。修改 JSON 后生成 Swift、Kotlin、ArkTS 常量并重新构建三端应用。

```sh
./scripts/motion-spec
./scripts/motion-spec --check
python3 -m unittest tests.test_motion_baseline
```

[标准基线](../simharbor/motion-baseline.json) 独立保存版本、设计值、参考曲线和容差。生成器不会覆盖基线。改动产品设计时请单独评审并更新参考值与版本。同一错误同时出现在三端时，仍会触发基线检查。例如三端都变成 1,000 ms 时，相互的时长差为零，但分别比 800 ms 基线慢 200 ms。

在网页选择 **Vertical · Y**。**Baseline · Auto** 自动识别本页新录制且场景相同的预设。历史或手动录制可显式选择 **Ref**，选择 **Baseline · Off** 保留纯跨端比较。三端须选同一个目标，例如双卡追赶场景选择 `lab-pair-b`。界面和 HTML 报告逐端列出偏差。报告灰色虚线为参考曲线。其他属性仍使用跨端比较。

- 录制验收逐端检查有效运动时长、带方向的净位移、归一化位移曲线、宽高。默认容差分别为 80 ms、1 个逻辑单位、8%、1 个逻辑单位。基线采样间隔最多 100 ms。调宽跨端容差不会放宽基线。静止、缺样等不可判的轨迹保留为证据不足。
- 设计回归还检查共享规范的颜色、卡片形状和间距。该检查不测量屏幕颜色。核对实际外观时使用 **Pixel colors**，并先统一设备布局。基线仅适用于示例的 Y 轴动作，自有动画需另行定义参考值。

## 在网页录制和回放

先在专用鸿蒙测试设备上[构建并启动 Motion Lab](#harmonyos-next)，用 `./harbor harmony targets` 核对已授权的 HDC 标识并将其设为 `TARGET`。保持应用在前台。以下命令从仓库根目录启动 Cutleaf 和本机网页控制台。首次运行请选择独立的 `SIMHARBOR_HOME`，从创建设备到启动控制台都使用同一目录。

```sh
./scripts/cutleaf --touchrig --harmony-target "$TARGET" --harmony-bundle dev.simharbor.motionlab
```

如果已有名为 `motion-ios` 的 iOS 实例和已启用 TouchRig 的 Android 实例，使用下面的命令复用设备。独立 Android 数据目录可把 `--android` 换成 `--android-home PATH`。

```sh
./harbor serve motion-ios --android --harmony-target "$TARGET" --harmony-bundle dev.simharbor.motionlab
```

[Docker 实验室](touchrig.md)也接受 `./scripts/lab up --harmony-target "$TARGET" --harmony-bundle dev.simharbor.motionlab`，再运行 `./scripts/lab open`。绑定由启动控制台的 Mac 确定。浏览器只能请求该设备和应用的动画操作，不能更换目标、传入主机路径或执行 HDC 命令。不带鸿蒙参数时仍可使用已配对的设备，`--device-only` 不开放此面板。

1. 打开终端输出的私有网址，点顶部的 **Animation Watch**。窄屏下入口为脉冲图标。每个平台可单独选场景和历史记录。需要限制属性范围时，先设置 **Limit sampling area**。
2. 保持 **Link scenes** 勾选，在任一端选 **Slide down**，其他使用预设的设备会跟随。勾选 **Record screens** 后点 **Record all**。控制台依次在每端开始录制、触发动作并停止，全部完成后自动对比。只选两端时按钮为 **Record selected**。要演示单端异常，取消 **Link scenes**，在一端选择 **Reverse start** 再点该平台的 **Record** 可单独替换一条轨迹。点 **Compare** 重新判定，其他端沿用原记录。
3. 观察自己的应用时，选 **Manual interaction**，填入 1 至 8 个不同的目标 ID，多个 ID 用逗号隔开。点 **Start**，在设备上触发动作，静止后点 **Stop**。也可关闭面板操作模拟器，再打开面板停止。15 秒后自动结束的录制如未收回，点 **Refresh → Collect**。遇到失联或回执未知，先刷新检查状态。
4. 用历史记录和节点下拉框选择同一业务目标。取消勾选可暂时隐藏一端。按播放键同步回放，拖动曲线或滑块定位，也可逐采样前后步进，速度支持 0.25× 到 2×。**Original time** 恢复原始耗时，**Include idle** 显示采样期间动作前后的静止段。未录屏的设备显示根据采样属性绘制的色块。
5. 在 **Tolerances** 设置时长、曲线百分比、可选位移量和最大采样间隔。选择属性后点 **Compare**，按相对进度对齐。点 **Peak at** 跳到该组最大偏差。**Save report** 保存离线 HTML，设备卡片的下载按钮导出单节点 JSON。记录缺失或采样过疏时会标出 **Inconclusive**。只选两端时仍可看这两端的结果，三端综合判定需要三份有效轨迹和对应的录屏。

使用新版示例前请重新构建并安装三端应用。**Slide down** 在浅色背景上绘制带白点的蓝色圆角卡片，大小为 176 × 40，圆角半径为 12。卡片从屏幕中心上方 80 处匀速移动到下方 80 处，标称耗时 800 ms，iOS、Android、鸿蒙分别使用 pt、dp、vp。首次进入 Android 全屏时，如有系统提示请关闭后重录。部分 iOS 模拟器在关闭硬件遮罩后仍会显示灵动岛。不同屏幕的逻辑尺寸和采集时延会影响画面差异。

滚动预设中，**System scroll** 使用各端原生滚动，**Linear scroll** 以进度表的时长匀速上移作为对照（未加载时 iOS 用 300 ms，Android 和鸿蒙用 250 ms）。**Fitted scroll** 需要预先把数值表 `SimHarborMotion.json` 放到回放应用的私有目录。操作见[复现系统动画](system-motion.md)。

预设场景依赖示例应用提供的调试动作。自有 Debug 应用只需接入目标采样即可手动录制。关闭控制台不会关停外接的鸿蒙目标。需要删除测试设备时先导出要保留的记录。

### 录制真实屏幕并逐帧看差异

在 Mac 上安装 FFmpeg 和 ffprobe（可运行 `./scripts/setup-media`），打开控制台，勾选 **Record screens** 再点 **Record all**、单端录制或手动 **Start**。默认只采样属性。录屏会采集整个测试设备的显示内容，包括可能出现的通知，请使用专用设备。每段均为无声 H.264 MP4，三端依次录制，单次属性采样最长 15 秒。

1. 在 **Step by** 选择基准设备。点前后帧按钮，或聚焦播放键、滑块后按左右方向键。每次按该设备下一张或上一张真实画面的显示时间戳移动，其他设备和曲线跟随同一游标。采帧不等速时，其他设备可能停留在同一帧或跨过数帧。切到 **Trace samples** 可逐属性采样点检查。
2. **Original time** 以毫秒对比耗时，默认从各自动作前最后一个静止采样点起算。**Align progress** 按有效动作的相对进度对齐。遇到缺失的曲线片段，实录仍可在原始时间下回放，**Align complete traces** 只对齐有效轨迹。画面判定随时间对齐方式重新计算，属性判定始终使用有效轨迹。
3. 展开 **Video sync** 查看采样起点相对视频起点的偏移，悬停查看时间来源。可逐帧或按毫秒单独微调，正值显示更晚的画面。微调会更新当前回放、画面判定和导出结果，原始文件及属性曲线保持不变。应用采样、界面合成和屏幕更新之间可能有延迟。

| 平台 | 画面来源和计时方式 |
| --- | --- |
| iOS | 模拟器 `simctl recordVideo --mask=ignored`，保留未加设备开孔遮罩的画面，用录屏就绪时间与启动采样请求的中点估算偏移。画面静止后若视频先结束，采样窗口内显示最后一帧并标记 **Held**，保留原帧号与时间戳 |
| Android | `adb shell screenrecord`，优先使用 Winscope 首帧时间和探针的 `elapsedRealtime` 对齐 |
| HarmonyOS | HDC `snapshot_display` 连续采集真实屏幕。按每帧采集区间的中点编码为可变帧率视频，用设备时钟与探针对齐。帧率受设备和 HDC 负载影响 |

旧版 Android 或鸿蒙探针缺少时钟信息时，使用主机采集时间与请求中点估算。界面的 ± 值反映已测得的计时区间，无法覆盖全部显示管线延迟。视频不会补帧。需要保留原始画面时，点每端的 **MP4** 下载。视频保存在本机控制台实例的私有 `motion-movies` 目录，共保留最近 20 段，每段最多 64 MiB。仅在配对关系和原采样记录仍有效时可从控制台读取。

### 自动定位画面差异

选中至少两段带 MP4 的录制后，网页会自动显示 **Screen diff**。解码、逐帧比较和高亮都在当前浏览器内完成。点击橙色时间轴上的菱形或 **Peak**，三个画面和属性曲线会一起停在差异最大的时刻。点击时间轴其他位置可以查看当时的差异。相同的最大值出现多次时定位到第一次。没有可比较的画面时，时间轴显示灰色，缺帧不会用黑屏代替。

- **Motion changes** 默认比较变化区域。每端以共同可见的第一帧为基准，在相同的相对位置上，只有一端发生变化时计入差异。适合排除静态背景、工具栏和字体的影响。两端同时发生变化但颜色不同的区域，在这个模式下不会计入。
- **Pixel colors** 直接比较同一时刻的 RGB 颜色，适合核对相同布局的外观。两种模式都以任一颜色通道相差至少 30（满量程 255）为阈值，显示差异面积占比较区域的百分比。
- **All pairs** 对每个时刻分别比较三组，显示差异面积最大的一对。也可以固定某一对。两张画面的橙色覆盖层标出同一片差异区域。关闭 **Highlight** 可查看底图。
- 点 **Select area**，在任一画面上拖出矩形。三端会按相对坐标应用同一区域，并重新计算百分比和峰值。点 **Reset** 恢复全屏。如果被测页面还有无关变化，建议框选整个动画路径。

时间轴使用各端真实帧显示时间戳的并集。任何一端出现新帧，就检查一次对应画面。切换原始耗时、相对进度或修改 **Video sync** 后会重新对齐。画面按屏幕相对坐标缩放到公共网格，竖屏最高 160 × 320，横屏最高 320 × 160。长录像会降低网格分辨率以限制内存用量，保留每次换帧。悬停当前差异值可查看网格大小。细小像素变化可能被缩放或阈值过滤，录屏采集不到的瞬间也无法恢复。

### 设置画面阈值和导出报告

1. 在 **Limit (%)** 输入 0 到 100 之间的差异面积上限，默认 1%。任意一对时序可信的画面超出上限就标红，恰好等于上限时不超标。调整后立即刷新，无需重新录制。红色标记和计数对应当前查看的组合，计数旁的两个箭头可循环跳到前后超标帧。**Peak** 定位画面峰值，**Peak at** 定位属性曲线峰值。
2. 点 **Compare** 查看综合结果。属性或画面任一项确定失败，综合结果为 **Different**。三对属性和画面都通过才显示 **Consistent**。缺少录屏、解码失败、对齐区间覆盖不足或轨迹不完整，且没有确定失败时，结果为 **Inconclusive**。固定查看一对或关闭高亮不会排除其他组的失败。
3. 点 **Save report** 下载可离线查看的 HTML。报告包含判定、阈值、录屏偏移和手动调整量、属性曲线、画面差异时间轴、全部超标时刻的帧号与显示时间戳，以及最多五组关键帧截图和高亮图层。**即使框选了局部，导出的截图仍包含整个屏幕**，分享前请检查通知和敏感内容。完整 MP4 单独下载。

[下载示例报告](examples/animation-watch-report.html) 后在浏览器打开。示例使用合成数据，三条属性曲线一致，Android 在 600 ms 时重复显示上一帧。画面差异超过 1%，因此综合判定为不一致。

### 为什么有些差异只显示为时序存疑

按真实显示时间戳取帧。帧龄为视频目标时刻减去选中帧的时间戳。出现以下情况时，网页保留原始差异、峰值、帧号及截图，将相应比较标为存疑。

- 该帧显示区间与分析窗口重叠超过 100 ms，或者任一端帧龄超过 50 ms。
- 两端帧龄差的绝对值加上已知的两端时钟不确定度超过 50 ms。某设备未提供估计时，仍检查帧龄和间隔。
- 在 **Motion changes** 模式下，首个共同可见时刻是后续差分的参考。如果它的时间不可靠，这一对的所有相对变化都会受影响。可切到 **Pixel colors** 单独核对其他帧。

例如鸿蒙的相邻帧时间为 2,129 ms 和 2,282 ms，目标为 2,265 ms，选中帧的帧龄达 136 ms。原始峰值仍可定位，但不会仅凭这一帧断言动画失败。黄色标记提示复录。存在存疑时刻时无法确认整段通过。其他可靠画面的超标和属性基线失败仍优先判为不一致。此方法不会自动平移录像掩盖差异，无法恢复未采到的画面，也不能排除所有固定合成延迟。

## 自动回归

[GitHub Actions](../.github/workflows/animation-watch.yml) 在 push 和 pull request 时检查生成物、独立基线、时序处理、浏览器和离线报告。GitHub 托管任务用合成轨迹和视频运行，包括单帧异常、三端同时回退和采集延迟反例。产物 `synthetic-motion-report` 保留七天。需要阻止合并时，在分支规则里将 `Motion spec, baseline and screen replay` 设为必需检查。

原生任务在受信任的独立 Apple Silicon Mac 上执行。使用一次性 runner，标签 `simharbor-motion`，仅限默认分支的推送或手动触发，仓库变量 `SIMHARBOR_NATIVE_CI=true` 才启用。不要让外部 PR 在该设备运行。准备已授权的 Xcode、Android SDK 和 Gradle、HarmonyOS 命令行工具与离线镜像、可用的独立 HDC 服务、FFmpeg、ffprobe、Chrome、Node 和 playwright-core。确保 checkout 内能访问项目约定的工具目录，设置 `NODE_PATH` 和 `SIMHARBOR_HARMONY_IMAGE_ROOT`。仅支持有窗口模拟器时，在已登录的图形会话设置 `SIMHARBOR_WINDOW=1`。

```sh
# 使用一个尚不存在的输出目录。仅对专用、允许安装未签名测试 HAP 的本机模拟器运行。
./scripts/motion-live --allow-unsigned-emulator --image-root "$SIMHARBOR_HARMONY_IMAGE_ROOT" --out /tmp/animation-regression
```

本机执行时，如果 DevEco 只支持窗口模式，可加 `--window`。默认镜像版本为 `HarmonyOS 6.1.1(24)`，可传 `--os-version`。脚本在独立目录创建三端设备、逐端构建和实录单卡下移动画，保存原始证据、`summary.json` 和 `report.html`。

脚本与系统滚动实验共用设备管理和临时工作副本，可以从只读源码包运行。两个实验的 Android 模拟器使用 412 × 892、160 dpi 的画幅，减轻软件渲染和录屏负载。下移场景会在一次性设备上关闭首次全屏提示，以免它遮住测试卡片。普通 `harbor android up` 的配置不变。鸿蒙启动独立端口的 HDC 服务，等冷启动和应用管理服务就绪后再安装 HAP。仅在允许一次性模拟器安装未签名测试包时使用 `--allow-unsigned-emulator`。录制期间如果出现采样空档，保留原始报告并在空闲的 runner 上复测，判定阈值保持不变。

原生任务仅上传指标摘要。判定通过返回 0，确定失败返回 1，证据不足返回 3，后两种都不能通过回归。若设备未能清理，日志中的私有目录供恢复使用。

## 用 CLI 录制同一动作

以下命令在仓库根目录的同一终端执行，使用全新的私有目录。准备好 [Android SDK](android.md)、[鸿蒙工具链和专用测试目标](harmony.md) 以及 Xcode。已有实例可沿用其 `SIMHARBOR_HOME` 并跳过对应的创建命令。每端都先打开示例首页再录制。

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
OUT="$(mktemp -d)"
echo "$OUT"
recording_id() {
  python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["recordingId"])'
}
```

以下示例按整窗录制。如需限制范围，可将 Android 和鸿蒙的 `watch.start` 参数替换为 `'{"targets":["lab-sheet"],"region":[0,0.2,1,0.6]}'`，iOS 在 `start` 命令末尾加 `--region 0 0.2 1 0.6`。只有开始命令接受选区。

### Android

[Cutleaf](android-touchrig.md) 已接入。网页控制台里打开 **Inspect → TouchRig → Android**，先读 **Runtime · App state** 获取示例动作，再选 **Animation watch · Start recording**。目标填 `lab-sheet`，开始后用 **Run scene** 触发 `sheet`，停稳后选 **Stop recording**。从报告进入 **View frames** 拖动查看采样。命令行流程如下。

```sh
./harbor android up -p examples/Cutleaf/android --package dev.simharbor.cutleaf --touchrig --run
./harbor android touchrig watch.start '{"targets":["lab-sheet"]}'
./harbor android touchrig runtime.perform '{"name":"animate","args":{"scene":"sheet"}}'
sleep 1.25
ANDROID_ID=$(./harbor android touchrig watch.stop | recording_id)
./harbor motion-export android --recording-id "$ANDROID_ID" --node lab-sheet --out "$OUT/android.json"
```

要看真实交互，用 `watch.start '{"targets":["timeline","playhead"]}'`，在编辑器内拖动时间线，再停止并查看 `playhead` 的 `x`。时间线是整个 View，播放头是其 Canvas 上的局部矩形。导出后再运行 `./harbor android down` 删除一次性设备，以免丢失录制。

已有应用可参考 [Gradle](../examples/Cutleaf/android/app/build.gradle) 和 [MotionLab.kt](../examples/Cutleaf/android/app/src/touchrig/kotlin/dev/simharbor/cutleaf/MotionLab.kt)。在 API 29+ 的 Debug 源集同时引入 [AnimationWatch.kt](../providers/android-watch/src/main/kotlin/dev/simharbor/watch/AnimationWatch.kt) 和 [WatchStream.kt](../providers/android-watch/src/main/kotlin/dev/simharbor/watch/WatchStream.kt)。确认 `AndroidRuntimeBridge.isOptedIn` 后，在主线程、启动桥之前创建 `AnimationWatch(activity, kit, listOf("sheet"))`，用 `watch.register("sheet", { sheetView })` 注册。也可以直接用应用资源 ID 名。可选 `localBounds` 用局部像素描述子区域，`goal` 按窗口 dp 和角度提供已知终点。每次最多 8 个名称，空列表使用应用默认目标。销毁时调用 `close()`。`animationWatch` 是内部动作名，请使用公开的 `watch.*` 操作。

### HarmonyOS NEXT

[Motion Lab](../examples/MotionLab/harmony) 是原生 Stage 示例。用 `./harbor harmony targets` 核对专用设备，将 `TARGET` 设为其 HDC 标识。需要支持应用沙箱传输的 HDC 和 API 15+。按[签名与安装说明](harmony.md)准备 Debug HAP。仅对自己已确认允许安装未签名包的本地回环模拟器，可以在安装时加 `--allow-unsigned-emulator`。

```sh
BUNDLE=dev.simharbor.motionlab
HAP=$(./harbor harmony build -p examples/MotionLab/harmony --install-deps |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["hap"])')
./harbor harmony install --target "$TARGET" --bundle "$BUNDLE" --hap "$HAP"
./harbor harmony launch --target "$TARGET" --bundle "$BUNDLE"
ark_watch() {
  ./harbor harmony touchrig --target "$TARGET" --bundle "$BUNDLE" "$@"
}
ark_watch watch.start '{"targets":["lab-sheet"]}'
ark_watch watch.animate '{"scene":"sheet"}'
sleep 1.25
HARMONY_ID=$(ark_watch watch.stop | recording_id)
./harbor motion-export harmony --target "$TARGET" --bundle "$BUNDLE" \
  --recording-id "$HARMONY_ID" --node lab-sheet --out "$OUT/harmony.json"
```

鸿蒙录制支持网页、CLI 和 MCP。观察器只在可调试应用的前台工作，通过 HDC 访问该应用私有目录中限定大小的文件。已有工程按 [HAR 接入指南](../providers/harmony-watch/README.md) 注册属性读取函数，在页面显示时调用 `AnimationWatch.open`，页面隐藏时调用 `close()`。v2 会自行跟随刷新，升级时删除旧的手动 `sample()` 调用。独立示例的 Release 仍含 HAR 代码，观察器受构建和运行时检查限制。产品应用应只在调试模块引入 HAR。

### iOS

[Cutleaf iOS](../examples/Cutleaf/ios/Sources/MotionLab.swift) 仅在模拟器 Debug 版本提供测试动作。先用 `prepareMotion` 显示目标并保留静止起点，录制结束后用 `resetMotion` 返回编辑器。

```sh
./harbor up motion-ios -p examples/Cutleaf/ios --run
./harbor call motion-ios runtime.perform '{"name":"prepareMotion","args":{"scene":"sheet"}}'
./harbor watch motion-ios start --targets lab-sheet
./harbor call motion-ios runtime.perform '{"name":"animate","args":{"scene":"sheet"}}'
sleep 1.25
IOS_ID=$(./harbor watch motion-ios stop | recording_id)
./harbor motion-export ios --name motion-ios --recording-id "$IOS_ID" --node lab-sheet --out "$OUT/ios.json"
./harbor call motion-ios runtime.perform '{"name":"resetMotion"}'
```

已有应用可参考 [Cutleaf 的 TouchRig 源码](../examples/Cutleaf/ios/TouchRig) 和 [Editor.swift](../examples/Cutleaf/ios/Sources/Editor.swift)。在模拟器 Debug 目标中引入含 v2 `AnimationWatch.swift` 的配套 RuntimeKit，按 [simharbor.json](../examples/Cutleaf/ios/simharbor.json) 开启 `touchrig` 的 `runtime`。在主线程保留 `RuntimeKit()` 实例，注册测试动作后调用 `try runtime.startIfEnabled()`。给目标 UIView 设置唯一的 `accessibilityIdentifier`，如 `card.accessibilityIdentifier = "lab-sheet"`。CLI 的 `--targets` 最多接受 8 个标识或类名，优先按标识匹配。省略它会遍历应用各窗口的可见图层，开销更大。手动交互不需要注册示例动作。

## 看三端的差别

```sh
./harbor motion-compare --ios "$OUT/ios.json" --android "$OUT/android.json" \
  --harmony "$OUT/harmony.json" --channel y --distance 1 --html "$OUT/comparison.html"
```

用标准场景验收时，给 `motion-compare` 加 `--baseline sheet`，其他预设可用 `sheet-wrong-way`、`pair`、`pair-drift`。

打开生成的 HTML，拖动滑块读出三端在相同相对时间的位移。点选逐对检查中的最大偏差位置，可跳到该时刻。文件内含曲线和录制标识，可离线打开。导出和报告都要求使用新文件名。CLI 的 `motion-compare` 只判定属性轨迹，JSON 结果可直接用于自动化。需要画面判定和截图时请使用网页导出。

- 每端用 `--node` 指定相同业务目标，内部名称可以不同。`--channel` 支持 `x`、`y`、`w`、`h`、`opacity` 和 `rotation`，默认比较 `y`。
- 分别比较净方向、动作时长和相对变化曲线。曲线的横轴按动作时长归一化，纵轴为相对起点的变化量除以净变化量的绝对值。对每对曲线在全部采样时刻做线性插值，取最大偏差。
- 默认 `--duration-ms 80`、`--curve 0.08`、`--max-gap-ms 100`。绝对变化量默认不判定。示例在三端约定下移 160 个逻辑单位，所以额外用 `--distance 1`。pt、dp、vp 的数值相同不能证明物理尺寸相同。
- 缺端、目标缺失、录制中断、终点与已知目标不符、未采到结束后的静止样本或运动中采样空缺过大，会使相关对比证据不足。回到原点的动画请分段采集。缺一端时仍可发现另外两端的确定差异。
- 判断用 `data.outcome`。一致为 `passed`（退出 0），任一确定差异为 `failed`（1），证据不足为 `inconclusive`（3），参数错误为 2。`ok` 只表示命令执行成功。

## 检查单端是否符合设计

三端可能犯同样的错。前四个示例标称 800 ms。改变动作名时同步选择对应目标，每次录制只触发一个场景。

| 场景 | 目标 | 预期 |
| --- | --- | --- |
| `sheet` | `lab-sheet` | 单向下移，`noReversal` 通过 |
| `sheet-wrong-way` | `lab-sheet` | 先向上再向下，到达同一终点，`noReversal` 失败 |
| `pair` | `lab-pair-a`、`lab-pair-b` | 同步下移，`aligned` 配合 `offset: true` 通过 |
| `pair-drift` | 同上 | 第二个目标加速追上第一个，间距检查失败 |
| `system-scroll` | iOS 单选 `lab-sheet`，Android、鸿蒙单选 `lab-scroll` | 调用各端的原生滚动接口向上滚动 160 个逻辑单位 |
| `linear-scroll` | 同上 | 普通卡片匀速上移，作为反例 |
| `fitted-scroll` | 同上 | 普通卡片按导入的进度表回放 |
| `paired-scroll` | 同上，使用 `scripts/system-motion --paired` | 左边原生滚动，右边在同一屏幕独立回放。录屏验收用原始帧，额外属性记录只追踪左卡 |

```sh
./harbor android touchrig motion '{"recordingId":"'"$ANDROID_ID"'","checks":[{"id":"direction","type":"noReversal","node":"lab-sheet","channel":"y"}]}'
ark_watch motion '{"recordingId":"'"$HARMONY_ID"'","checks":[{"id":"direction","type":"noReversal","node":"lab-sheet","channel":"y"}]}'
./harbor motion-check motion-ios --recording-id "$IOS_ID" \
  --checks '[{"id":"direction","type":"noReversal","node":"lab-sheet","channel":"y"}]'
```

Android 和鸿蒙都支持 `watch.status`、`watch.list`、`watch.report`、`watch.frames`、`watch.tree`、`watch.compare` 和 `motion`。自动结束的录制如显示 `retained: false`，执行 `watch.stop` 收回数据。每个实例或绑定保留最近 20 份。未知目标值会限制需要终点的检查。写操作可传 32 位小写十六进制 `requestId`，重试同一请求保留原 ID。遇到回执未知先查询状态。

配对网关的 Android 操作使用 `android.touchrig.watch.start` 等名称。启动 `./harbor android mcp` 或 `./harbor harmony mcp --target "$TARGET" --bundle "$BUNDLE" --touchrig` 后，可分别发现 `android_touchrig_watch_start`、`harmony_touchrig_watch_start` 等工具。加 `--read-only` 可禁用写操作。

自动回归可运行 `./scripts/smoke-android-touchrig`，它会创建并清理独立 AVD。鸿蒙用 `./scripts/smoke-harmony-watch --target "$TARGET" --out "$OUT/ark-run"`，需要事先启动示例并保持前台。高负载时如有采样缺口，先保存原始结果，再降低并发重新录制。

## 在主机验证录制格式

在仓库根目录运行 `./scripts/stress-watch`，或用 `./scripts/stress-watch --samples 61` 快速跨过两个周期边界。脚本生成三端的静止、局部变化、频繁进出和密集变化数据，用实际 Python 读取器检查完整解码、状态重建和抽样定位。看输出的 `ok`、`results` 和 `iosBudget`。大小基线为每次都记录全量的紧凑 JSON，未计算传输压缩。iOS 容量值按合成图层估算。

这个测试无需设备。它测量主机解码，不能说明手机刷新率、采样线程耗时、实际写盘速度或丢帧率。原生编码器的独立测试入口为 `./providers/ios-watch/tests/run`、`./providers/android-watch/test-host` 和 `node --test providers/harmony-watch/Tests/trace.mjs`，分别需要 macOS Swift 工具链、项目 Android 工具链和支持直接运行 TypeScript 的 Node.js。
