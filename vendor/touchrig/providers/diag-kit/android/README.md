# DiagKit（Android）

在 App 内记录日志和故障，写入应用私有目录 `files/TouchRigDiag/`，格式见 [数据契约](../../../docs/diag-contract.md)。
可用于 Release 包。不联网、不上传、不申请任何权限。minSdk 26。

- `core/`（`diag-core`）：纯 JVM。脱敏、滚动日志、报告模型与 JSON、ANR trace 解析、退出记录去重。
- `android/`（`diag-android`）：入口 `DiagKit`、ACRA 挂钩、系统退出记录读取、可选的 Timber 适配。

## 接入

推荐用 Gradle composite build，依赖会自动带齐。在 App 的 `settings.gradle.kts` 中：

```kotlin
includeBuild("<本目录的路径>")
```

模块中：

```kotlin
dependencies {
    implementation("dev.touchrig.diag:diag-android:1.0.0")
}
```

App 工程需在 `gradle.properties` 中开启 `android.useAndroidX=true`。如果改为直接引用 AAR，必须同时引入
`diag-core` 的 jar、Kotlin 标准库和 `ch.acra:acra-core:5.12.0`（排除 `com.google.auto.service:auto-service`）。

在 Application 中尽早启动，然后在清单的 `android:name` 中登记该类：

```kotlin
class App : Application() {
    override fun onCreate() {
        super.onCreate()
        DiagKit.start(this, DiagConfig(minLevel = DiagLevel.INFO))
    }
}
```

`start` 之前发生的崩溃不会记录；之前的日志调用会被丢弃。需要更早时放在 `attachBaseContext` 的 `super` 之后。

## API

| 调用 | 说明 |
| --- | --- |
| `DiagKit.start(application, config)` | 幂等，只有第一次生效 |
| `DiagKit.log(level, module, message, fields, traceId)` | 诊断日志 |
| `DiagKit.event(name, fields)` | 用户行为事件 |
| `DiagKit.record(throwable)` | 非致命错误，生成 `error` 报告；同类型同位置 10 秒内只记一次 |
| `DiagKit.flush(timeoutMillis)` | 等待队列落盘，超时返回 `false` |
| `Timber.plant(DiagTimberTree())` | 可选，需要 App 自己依赖 Timber |

所有调用线程安全，写盘在单一后台线程。积压超过 2000 条时丢弃新的非 `error` 日志（`seq` 会出现空缺）。

`DiagConfig`：`captureCrashes`（默认 true）、`captureExitReasons`（默认 true）、`minLevel`、`inAppPackages`
（默认为 applicationId 与 Application 子类所在包）。

## 隐私

- 键名含 password、token、secret、cookie、authorization、email、phone 的字段值替换为 `[REDACTED]`。
- 消息、字段值、异常原因中的邮箱、`Bearer …`、JWT、URL 查询串同样替换。
- 脱敏是按规则匹配，不能识别姓名、地址、证件号或裸露的密钥。不要记录这些内容。
- 不采集 logcat、设备标识符、SharedPreferences 内容和 IP。报告只含机型、系统版本、App 版本、堆栈和日志。
- 限额：单日志文件 256 KiB，日志合计 2 MiB，保留 7 天；报告 20 份，单份 512 KiB。
- 数据在应用私有目录中。如果不希望进入系统备份，请在 App 的备份规则中排除 `TouchRigDiag/`。

## 与其他崩溃 SDK 共存

- 本库通过 ACRA 接管默认异常处理器，写完本地报告后仍调用原处理器，系统照常记录崩溃。
  在本库之前或之后安装的其他 SDK 会按处理器链继续收到异常。
- 不希望本库安装处理器时设 `captureCrashes = false`。原生崩溃与 ANR 仍可从系统读取，因为这只是被动读取；
  需要一并关闭时设 `captureExitReasons = false`。
- App 自己已经初始化 ACRA 时（须在 `DiagKit.start` 之前），本库不会覆盖其配置，Java 崩溃不会写入本地报告。
  反过来在之后再初始化 ACRA 会替换本库的配置。

## 工作方式与限制

- Java/Kotlin 崩溃：在崩溃进程内、进程结束前同步写出。写失败时 ACRA 保留副本，下次启动重试。
  `exception` 与 `frames` 取最内层 cause。进程被直接杀死、严重 OOM 或栈溢出时可能写不出。
- 原生崩溃与 ANR：仅 Android 11（API 30）及以上，下次启动时读取系统的退出记录。
  - 原生崩溃只有信号和系统描述，`frames` 为空（不解析 tombstone）。
  - ANR 只解析主线程堆栈；系统没有给出 trace 时 `frames` 为空、`thread` 为 `null`。
  - 只有导致进程退出的 ANR 会出现。系统只保留有限条退出记录，且部分厂商实现不完整。
  - 只匹配调用过 `start` 的进程（按最近 32 次启动的 pid）。

## R8 / 混淆

库自带保留行号的 consumer 规则。混淆后的 `frames` 是混淆名；minSdk 26 及以上时 R8 通常不写文件名，
`line` 是供还原用的偏移而不是源码行号。请为每个发布版本保存 `build/outputs/mapping/<variant>/mapping.txt`，
用 R8 的 `retrace` 还原出类名、文件和行号。类名被混淆导致没有帧匹配
`inAppPackages` 时，所有非系统命名空间的帧都记为 `inApp`。

## 构建与测试

需要 JDK 17、Android SDK 35、Gradle 8.11.1（AGP 8.7.3，Kotlin 2.0.21）。

```bash
gradle :diag-core:test :diag-core:jar :diag-android:assembleDebug :diag-android:assembleRelease
```

第三方许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
