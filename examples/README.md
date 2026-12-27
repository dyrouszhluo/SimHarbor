# SimHarbor 示例

## 从一个真实的剪辑应用开始

**[Cutleaf 完整开发教程](Cutleaf/SAMPLE.md)** 讲解多个 AI Agent 怎样在同一个工作区的独立分支修改代码，以及操作者如何复查版本、驱动三台临时设备和验证导出。成品包括 [iOS](Cutleaf/ios)、[Android](Cutleaf/android) 和 [HarmonyOS](Cutleaf/harmony) 三个原生工程，使用同一段[海岸短片](Cutleaf/Media/Coast.mp4)。可以随仓库一起运行。

[![Cutleaf 的五种画幅控件](../docs/images/cutleaf-canvas.png)](Cutleaf/SAMPLE.md)

| 目标 | 从这里开始 | 验收依据 |
| --- | --- | --- |
| 不启动设备先看成片 | [离线回放](cloud/replay/index.html) 和[复核命令](Cutleaf/SAMPLE.md#不启动模拟器先看一次验收) | 三条可播放的 MP4、截图、断点与颜色误差 |
| 第一次接入一个 App | [建工程或接入已有应用](../docs/sandbox-project.md) | 文件清单、源代码摘要、界面和调试器回执 |
| 在旧工程上开发功能 | [重放一次编辑](Cutleaf/SAMPLE.md#用-cli-重放一次开发) | 修改范围、检查结果、原生设备测试和合并版本 |
| 只调一个平台的界面 | [JSON 任务](cloud) 和[运行示例](Cutleaf/SAMPLE.md#单独验证菜单撤销和调色) | 实际点击、状态断言和截图 |
| 比较三端剪出的 MP4 | [剪辑验收](Cutleaf/SAMPLE.md#怎样判断三端一致) | 画幅、断点、视频帧、颜色和音频 |
| 批量复测不同画幅 | [五画幅脚本](cloud/cutleaf_matrix.py) 和[命令](Cutleaf/SAMPLE.md#一次复测五种画幅) | 同版本的 5 个批次、15 条成片和本地对照页 |
| 换一台手机接着剪 | [双向复剪](Cutleaf/SAMPLE.md#在另一端接着剪) 和[相册回读](Cutleaf/SAMPLE.md#为什么在相册多了-003-秒) | 传输前后的摘要、变速后的音轨、取消导出和回读结果 |
| 对齐系统动画 | [系统运动测量](../docs/system-motion.md) 和 [MotionLab](MotionLab) | 轨迹、重放、实际显示帧和独立的误差判定 |

原生任务需要具备对应工具链和镜像的 Mac。Docker 承担工作区、调度和检查。完整准备步骤见[独立部署](../docs/standalone.md)。只读示例和实测记录无需运行服务。
