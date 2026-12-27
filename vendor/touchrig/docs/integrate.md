# 接入已有 App（`apploop integrate`）

把 TouchRig 的套件源码复制进项目（`TouchRigKits/`），之后不依赖 TouchRig 源码目录即可构建。

- `diag`：DiagKit 崩溃与日志，Debug 和 Release 都包含。见 [diagnostics-kit.md](diagnostics-kit.md)。
- `runtime`：RuntimeKit，只进 Debug。
- 默认两个都装（`--kit all`）。

## 步骤

```sh
P=/path/to/app
bin/apploop --project "$P" --json integrate plan            # 只读：diff、手动步骤、planDigest
bin/apploop --project "$P" integrate apply --digest <planDigest>
bin/apploop --project "$P" integrate status                 # 改了哪些、之后是否被改过
bin/apploop --project "$P" integrate remove --digest <planDigest>
```

- `apply` 要带与 `plan` 相同的 `--kit`、`--platform`、`--target`、`--module`。文件有变化就拒绝；任何一步失败都整体回滚。
- 要改的文件在 git 中有未提交改动时拒绝，确认后可加 `--allow-dirty`。
- Android 的构建文件提到 OkHttp 或 Retrofit 时，会一并带上网络拦截器，还需要[加一行代码](inspect.md#android)才能读取网络请求。
- 多个 App target 用 `--target`，多个 app 模块用 `--module`，iOS 和 Android 并存用 `--platform`。
- MCP 同名工具：`apploop_integrate_plan/apply/status/remove`（`all`、`ios`、`android` profile）。
- 回执在 `.touchrig/integrate.json`（含被改文件的原始内容），移除前请保留。
- `remove`：没被改过的文件逐字节还原；改过的只撤销带 `touchrig:begin/end` 标记的部分（pbxproj 按对象 ID）；改过的套件文件保留并在 `kept` 中列出。

## 改了什么

| | iOS | Android |
| --- | --- | --- |
| 工程 | pbxproj 增加本地 Swift 包 `TouchRigKits` 和 target 依赖，写后用 `plutil -lint`、`xcodebuild -list` 校验 | settings 增加模块；app 构建文件末尾追加依赖 |
| 代码 | `App.init()` 或 `didFinishLaunching` 开头启动套件 | `Application.onCreate` 启动 DiagKit，没有 Application 类则新建 |
| RuntimeKit 隔离 | 源码整体在 `#if DEBUG` 内；Release 配置定义了 `DEBUG` 时拒绝 | `debugImplementation`，由套件内 ContentProvider 自启动，不改 App 代码 |
| 其他 | 首次构建需联网获取 KSCrash 2.6.1 | `diag` 会打开 `android.useAndroidX`；依赖 ACRA（mavenCentral） |

检测到 Crashlytics、Sentry、Bugly 等时，DiagKit 只记日志（`captureCrashes = false`）。

RuntimeKit 启动方式不变：iOS 设环境变量 `APPLOOP_RUNTIME=1`，Android 启动 Intent 带 `apploopRuntime=true`。
登记观察项和动作用 `TouchRigRuntime.kit`：iOS 写在 `TouchRigRuntime.start()` 之前；Android 写在 Debug 源码集的 `Application.onCreate`。

## 需要手动完成或不支持

以下情况 `plan` 只复制套件源码，`manualSteps` 给出步骤：

- iOS：`objectVersion` 低于 56、pbxproj 结构不认识、找不到唯一的 SwiftUI `App` 或 `AppDelegate`（含 Objective-C 入口、自定义 `main`）、`init` 带参数。
- Android：根构建看不到 AGP library 或 Kotlin 插件（含纯 Java 项目）、AGP 9、旧 support 库。
- Android：Application 类或清单无法安全修改时，其余照常修改，只有启动调用需手动添加。

以下情况直接报错：纯 Swift Package 或没有 `.xcodeproj` 的生成式工程、iOS 低于 16、`minSdk` 低于 26、已手动接入过。

`.xcconfig` 中的构建设置不会检查。用产品风味（flavor）拆分 Application 或清单的工程请检查 diff。

## 复现验证

复制 `examples/scan-login`，或去掉自带 runtime 依赖的 `examples/android-lab`，到临时目录：`plan`、`apply`，分别构建 Debug 和 Release，再 `remove` 并用 `diff -r` 与原目录对比（只应多出构建产物）。

```sh
xcodebuild -project ScanLogin.xcodeproj -scheme ScanLogin -configuration Release \
  -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO -derivedDataPath /tmp/dd build
gradle :app:assembleDebug :app:assembleRelease
```

单元测试：`python3 -m unittest tests.test_integrate`。
