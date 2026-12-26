# 实测证据与结论边界

以下为暂停开发前的历史结果。整理交接分支时未重新运行。公开的 JSON 与 JUnit 副本删去了设备标识、本机路径和私有原始日志引用，Daybook 截图使用相对路径。保留 15 张应用区域截图和 5 张差异热图。完整设备屏幕、诊断日志与编译产物仅留本地。回到 [交接主文档](../../CLAUDE_HANDOFF.md)。

## Daybook

验收步骤为看到初始总额 84.20 和 3 笔，点击 Add expense → Travel → 输入 12.50 → Save expense，确认总额 96.70、4 笔、交通占比 21%，冷启动后仍在，删除该记录恢复 84.20，再撤销恢复 96.70。使用真实模拟器的 UI 树标签和原生交互，5 个截图检查点、24 条界面文本断言。早期 iOS 还用 TouchRig 看到了 `cents=9670` 与 `entries=4`。

| 场次 | 结果 | 记录 |
| --- | --- | --- |
| 旧版 iOS + Android 同次构建 | 两包实际内嵌页摘要均等于 A，构建成功与完整 UI 验收分开计 | [build-pair](evidence/build-pair/report.json) |
| iOS 早期 XCTest | 1 项通过，无失败或跳过。只检查 WebView 启动 | [XCTest](evidence/daybook-test.json) |
| 首次 iOS 集成试跑 | 在系统高负载时主动关闭过模拟器，XCTest 再启动时应用不在前台，0 断言，已回收 | [失败记录](evidence/trial-Testledger/ios.json) |
| iOS 27.3 独立项目设备 | A，24 项通过，73.821 秒为流程耗时 | [iOS 记录](evidence/ios-journey/ios.json) |
| Android AOSP 35 临时设备 | A，24 项通过，84.632 秒包含构建、启动和清理 | [Android 记录](evidence/android-journey/report.json) |
| Android 改版后的项目设备 | B，24 项通过，52.094 秒为流程耗时 | [改版记录](evidence/android-revised/android.json) |
| 鸿蒙 | 未进行真实系统验收 | 暂无 HAP 或设备通过记录 |

A 的共享页 SHA-256 为 `0920497adfff159ca04af7005a6dc28a569369927b5b609408fd2a0711d02ee1`。

B 的共享页 SHA-256 为 `24749dc503272480c42984f2da7fafe81307bd5da1f03578a9498a992adbe520`。

### 真实截图及最后一次比较

两次比较均采用 390 × 740 的归一化画面。每通道变化超过 20 计为变化像素，限 4%，平均绝对误差限 5。图像来自各平台独立运行，本表抄录当时已有计算输出，显示值经过舍入。热图是 iOS A 与 Android B 的比较。

| 检查点 | iOS A | Android A | Android B | A 对 A 的变化比例 | A 对 B 的变化比例 | A 对 B 平均误差 | 热图 |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| 首页 | [图](evidence/ios-journey/start.ios.png) | [图](evidence/android-journey/start.android.png) | [图](evidence/android-revised/start.android.png) | 4.374% | 3.184% | 1.782 | [差异](evidence/heat-start.png) |
| 输入金额 | [图](evidence/ios-journey/amount.ios.png) | [图](evidence/android-journey/amount.android.png) | [图](evidence/android-revised/amount.android.png) | 2.532% | 1.387% | 0.866 | [差异](evidence/heat-amount.png) |
| 保存 | [图](evidence/ios-journey/saved.ios.png) | [图](evidence/android-journey/saved.android.png) | [图](evidence/android-revised/saved.android.png) | 4.507% | 3.323% | 1.870 | [差异](evidence/heat-saved.png) |
| 重启 | [图](evidence/ios-journey/reopened.ios.png) | [图](evidence/android-journey/reopened.android.png) | [图](evidence/android-revised/reopened.android.png) | 4.507% | 3.323% | 1.870 | [差异](evidence/heat-reopened.png) |
| 撤销删除 | [图](evidence/ios-journey/restored.ios.png) | [图](evidence/android-journey/restored.android.png) | [图](evidence/android-revised/restored.android.png) | 4.507% | 3.323% | 1.870 | [差异](evidence/heat-restored.png) |

**结论**　同摘要 A 的一组有 4 处未达标。改版后得到了一组全部在容差内的诊断结果，因 B 还没在 iOS 上重跑，不能算同版本正式验收。更不等于严格像素一致。后续须在全新目录由 CLI 生成同一份正式 report.json。

## iOS 通知、支付与诊断

- [Relay 报告](evidence/relay/report.json) 记录 179.452 秒、9 项观测、临时设备已回收。测试的是模拟器注入。其后只调整等待上限及脚本成功条件，未重跑该完整脚本。
- [Storefront 报告](evidence/storefront/report.json) 记录 354.167 秒、6 个通过用例、临时设备已回收。使用宿主测试环境，不涉及真实用户交易。
- [Daybook 性能采集](evidence/ios-profile.json) 的 7 个分项均已采集。`leakCount=52`，原始报告中为 1,664 字节。只能说明工具观察到这一结果，不能直接确定是用户代码或系统框架。如需定位，请在隔离环境中重新采集带分配栈的诊断报告。
- [文件传入回执](evidence/f-put.json) 与 [目录列表](evidence/f-list.json)。实际回读的 33 字节文件已通过 cmp，按完整 SHA-256 删除了测试文件。未接触其他应用。

## Android 与工具链

- [Cutleaf 的 Appium JUnit](evidence/appium/junit.xml)。该次测试先确认无第二个片段，再点击分割并检查第二个片段存在。使用私有 adb 端口和临时 AVD，设备与服务器已回收。
- Android 操作验证使用独立 APK 探针、录屏、文件回读和 Gradle 构建。原始产物与环境数据留在本地。
- [Trio 单测日志](evidence/new-tests.log) 记录 18 项通过。不同时间点其他分片的结果见主文档，不构成当前树最终回归。
- 上个已发布版本的录屏、媒体分析、Bazel、LLDB、JDI、矩阵及 Agent 对照结果保留在仓库 [docs/images](../images) 和 [docs/measurements](../measurements)。
