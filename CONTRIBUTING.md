# 参与开发

本项目使用 Python 3.9+ 标准库、原生 Swift/XCTest、无打包步骤的浏览器 ES 模块。运行主项目不需要 npm、pip、Docker 或模型服务。Git 用于补丁兼容性测试。请不要把自己的数据目录或测试令牌提交到仓库。

## 最小检查

```bash
make test
```

会运行跨平台单元测试、协议产物一致性检查，以及在安装 Node.js 时进行前端语法检查。Node.js 18+ 还会运行客户端测试。若已安装 TypeScript，可用 `tsc --module nodenext --target es2022 --strict --noEmit tests/node-types.mts` 检查调用类型。可选的 `make lint` 使用已安装的 Ruff 或通过 uvx 获取固定版本。提交改动前用 `git diff --check` 检查空白字符。

## 原生测试

改动独立入口或 Worker 时，先在空目录解压[源码包](docs/standalone.md#生成可搬走的源码包)，执行 `scripts/sandbox doctor`、`up` 和 `smoke`。三端实机工具就绪后，运行[三端 Cutleaf](docs/mobile-workers.md)。记录批次、版本、断点和导出差异。失败时保留原始判定，重新运行使用新的批次和输出目录。不要提交本机连接配置、私有日志或未审查的录屏。

需要一台安装了完整 Xcode、iOS 17+ 模拟器运行时和 rsync 的受信任 Mac。

```bash
./harbor doctor
./scripts/smoke-ios
./scripts/compare-agents
./scripts/setup-bazelisk
./scripts/compare-cache
./scripts/smoke-ios --profile bazel
```

- `smoke-ios` 建立临时独立数据目录，创建并启动一台模拟器。验证 XCTest 交互、TouchRig RuntimeKit、GATT、LLDB、冻结任务、MCP 图片和项目自带的 XCTest。Bazel 配置使用相同的调试和场景验证，示例未声明 Bazel 测试标签，单独的 XCTest 只在 Xcode 配置运行。若当前 Mac 没有调试权限，可显式使用 `--skip-debug`，请在报告中注明。
- `compare-agents` 创建两个独立实例，验证关闭与开启修复提示的差异。需要数分钟，默认顺序执行。不消耗模型额度。`compare-cache` 不启动设备，使用两套新 output base 和同一临时磁盘缓存。
- 修改网页时测试普通和窄屏布局、断网提示、重载、标注、录像下载。修改调试或运行时入口时，分别验证授权和未授权配置，尤其是重新启动后的 PID 与过期 stopId。

## Cutleaf 回归

没有设备时，先在仓库根目录运行 `python3 -m examples.cloud.recheck`，核对[彩色录制样例](examples/cloud/replay/index.html)。有 FFmpeg 和 ffprobe 时加 `--decode`。本机有 Chrome 并将 `NODE_PATH` 指到装有 `playwright-core` 的 `node_modules` 目录时，还可以用 `node --test tests/web-cutleaf.mjs` 检查逐帧定位、音轨切换、截图和窄屏布局。回放通过只能说明录制文件符合预期。改动剪辑或渲染逻辑后请按[三端示例](examples/Cutleaf/SAMPLE.md)重新运行原生应用。

需有 [Android 工具链](docs/android.md)、模拟器运行时和本地 FFmpeg。使用临时数据根以免覆盖正在编辑的时间线。Gradle 会在受信任的 Android 工程内写入构建缓存。

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
SIMHARBOR_TEST_JDI=1 make test
./scripts/cutleaf --check
./scripts/cutleaf --stop
```

`--ios-only` 仅运行 iOS 部分。修改验收相关代码时至少保留过期文件、错误时长、静止画面、伪静音和回放内容变化的反例。修改双端网页时检查窄屏切换、验收过程中关闭和重开弹窗、从结果页依次回放两端导出、重新导出后拒绝旧的文件指纹。改动传片或导入时，验证取消不写入、同一文件重复复制只返回回执、文件变动后拒绝旧摘要。使用 `./scripts/cutleaf --cross-check` 在全新设备上验证两端复剪和设备清理。需要单独复现时，用 `extra-android --ios-export` 和 `roundtrip-ios` 检查时间线和解码后的文件。只在新建的专用 AVD 或 Simulator 上验收。独立运行见 [Cutleaf](examples/Cutleaf/README.md)。

## 扩展操作

1. 在 [contract.py](simharbor/contract.py)声明参数、权限、provider 和是否有写效果。优先复用现有操作，避免把任意命令、主机路径或凭证变成远程输入。
2. 在 [session.py](simharbor/session.py)补齐可用性判断和执行分派。涉及变更时复用现有的回执机制。会改变设备状态的动作要区分未执行、部分执行和回执不明。
3. 决定它是否适合冻结场景和无权限提升的驱动。新增断言必须检查真实状态。不要把动作返回成功直接计入断言。
4. 更新场景与测试，执行 `./scripts/contracts` 重建文档和 TypeScript 操作类型，再运行 `make test`。如果修改 TouchRig 的适配代码，保留来源、许可并更新 [THIRD_PARTY.md](THIRD_PARTY.md)。

新增协议字段应向后兼容。打破兼容性的更改请提出新版本和迁移方式。提交说明应简述使用场景、变更范围、实测命令及已知限制。
