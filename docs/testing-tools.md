# 在受管设备上运行 Appium 3 和 Maestro

`scripts/mobile-test` 是本机命令。它复用已启动且已安装应用的 iOS Simulator 或专用 Android AVD，不注册设备，不安装第三方工具，也不开放 MCP、Docker 或网页入口。适合把现有测试工程接到 SimHarbor。云端对应流程可参考 Limrun 的 [Appium](https://docs.limrun.com/testing/appium) 和 [Maestro](https://docs.limrun.com/testing/maestro) 指南。

只运行已审核的项目。pytest、Node、Maestro 的 JavaScript、嵌套流程、插件和项目配置都能以当前用户权限运行。工具限制自身选择的设备，不能隔离主动调用其他程序、网络或测试服务的项目代码。请勿使用生产账号或含私人数据的实例。

## 先检查工具和设备

```sh
./scripts/mobile-test doctor
./scripts/mobile-test config --ios cutleaf-xcode
./scripts/mobile-test config --android
```

使用与启动实例相同的 `SIMHARBOR_HOME`。两条 config 命令分别针对两端，按需运行。跨终端固定同一实例时，将 config 输出的 `data.instance` 传给测试命令的 `--instance`。如果此前通过同名实例重建了设备，旧 ID 会被拒绝。

- `doctor` 查询 PATH 上的工具版本和 Appium 已安装驱动，无需设备。至少有一种 CLI 可用时退出码为 0。都不可用时为 3。具体看 `data.appium`、`data.maestro` 的 `ready` 和 `reason`。这一步不证明项目依赖、驱动或设备能够成功运行。
- `config` 即使没有外部 CLI 也可以使用。标准输出为 JSON。读取 `data.appId`、`data.instance`、`data.capabilities` 和 `data.maestro`。后两个字段分别是 W3C 能力对象和 Maestro 全局选择参数数组。外部项目自行运行时需要承担设备锁、生命周期和测试结果校验。
- iOS 校验实例 ID、受管标签、UDID、已启动状态、安装容器、Bundle ID、可执行文件 SHA-256 和调试器状态。需要先完成一次 `./harbor run NAME`。实际测试会释放当前实例的 TouchRig UI 连接，结束后如需继续在 SimHarbor 调试，可重新启动应用。
- Android 校验 AVD 标识、专有目录、进程、私有 adb 服务、模拟器名称与绑定包的启动 Activity。已注册设备可用 `./harbor android boot` 和 `./harbor android run`。首次接入见 [Android 说明](android.md)。

## Appium

使用 [Appium 3](https://appium.io/docs/en/3.0/guides/caps/) 和对应的 [XCUITest](https://appium.github.io/appium-xcuitest-driver/latest/reference/capabilities/) 或 [UiAutomator2](https://github.com/appium/appium-uiautomator2-driver/blob/master/docs/reference/capabilities.md) 驱动。请通过现有项目的工具链准备依赖。脚本会检查 `appium driver list --installed --json`，并使用 [Appium server](https://appium.io/docs/en/3.0/reference/cli/server/) 为本次测试临时启动一个回环服务。没有开启 relaxed security。结束或超时时回收本次启动的进程。

```sh
./scripts/mobile-test appium --ios cutleaf-xcode --test ./tests/test_editor.py
./scripts/mobile-test appium --android --test ./tests/editor.test.mjs --timeout 600
```

显式传入单个本地文件。Python 使用当前解释器的 pytest。Node 使用支持 JUnit 报告的 `node --test`，可传 .js、.mjs 或 .cjs。测试工作目录是入口文件所在目录。将现有测试的连接代码改为读取两个进程环境变量。

```python
import json
import os
from appium import webdriver
from appium.options.android import UiAutomator2Options
from appium.options.ios import XCUITestOptions


def test_source():
    caps = json.loads(os.environ["SIMHARBOR_CAPABILITIES"])
    options = XCUITestOptions() if caps["platformName"] == "iOS" else UiAutomator2Options()
    options.load_capabilities(caps)
    driver = webdriver.Remote(os.environ["SIMHARBOR_APPIUM_URL"], options=options)
    try:
        assert driver.page_source
    finally:
        driver.quit()
```

- 保留 URL 的完整路径，不要替换成 localhost:4723。测试应通过提供的地址建立 W3C 会话。入口校验一个候选能力集合，补齐已固定的能力，拒绝额外能力、重复字段、私自改用其他设备或安装新应用。仅转发本次创建会话的请求。不支持旧式 JSON Wire Protocol、WebSocket 及自定义请求头透传。请求体最多 8 MiB，响应体最多 32 MiB。
- Android 使用绑定的 serial 和 `appium:adbPort`，启用 `appium:suppressKillServer`。iOS 使用登记的 UDID 和 Bundle ID。禁止关闭其他模拟器。XCUITest 的 `isHeadless=true` 会影响其他 Simulator 窗口，因此不设置该选项。外部驱动运行时可能会显示 Simulator 界面。两端使用 `noReset`，测试自身仍然可能改变数据。

### 用三个步骤验证 Cutleaf 分段

1. 使用独立的 Appium 3 和兼容的 UiAutomator2 驱动。可根据[官方安装流程](https://appium.io/docs/en/3.0/quickstart/uiauto2-driver/)指定已验证的版本。以下示例仅安装在新的本地临时目录中，需要 npm、Node、JDK 和 Android SDK，测试脚本本身无需 npm 客户端包。

```sh
tools="$(mktemp -d)"
export APPIUM_HOME="$tools/appium" npm_config_cache="$tools/npm"
export PATH="$tools/node/node_modules/.bin:$PATH"
npm install --prefix "$tools/node" appium@3.9.1
appium driver install uiautomator2@8.6.0
./scripts/mobile-test doctor
```

2. 将以下内容保存为 `split.test.mjs`。它通过 W3C HTTP 建立会话，确认第二段不存在，点击分段，再检查第二段出现。报告出现 `DRIVER_LOAD_FAILED` 时，查看同目录的 `appium.log` 和驱动依赖。Appium 能列出驱动并启动 HTTP 服务，即使驱动模块加载失败。

```js
import { test } from "node:test";
import assert from "node:assert/strict";

const endpoint = process.env.SIMHARBOR_APPIUM_URL;
const caps = JSON.parse(process.env.SIMHARBOR_CAPABILITIES);

async function call(method, path, data) {
  const response = await fetch(endpoint + path, {
    method, headers: {"Content-Type": "application/json"},
    body: data && JSON.stringify(data)
  });
  const {value} = await response.json();
  assert.ok(response.ok, value?.message || "WebDriver command failed");
  return value;
}

test("split the sample clip", async () => {
  assert.equal(caps["appium:appPackage"], "dev.simharbor.cutleaf");
  const {sessionId} = await call("POST", "/session", {
    capabilities: {alwaysMatch: caps, firstMatch: [{}]}
  });
  const session = "/session/" + sessionId;
  const find = async name => {
    const element = await call("POST", session + "/element", {
      using: "id", value: caps["appium:appPackage"] + ":id/" + name
    });
    return element["element-6066-11e4-a52e-4f735466cecf"];
  };
  try {
    const clips = await call("POST", session + "/elements", {
      using: "id", value: caps["appium:appPackage"] + ":id/clip_1"
    });
    assert.equal(clips.length, 0);
    await call("POST", session + "/timeouts", {implicit: 10000});
    const split = await find("tool_split");
    await call("POST", session + "/element/" + split + "/click", {});
    assert.ok(await find("clip_1"));
  } finally {
    await call("DELETE", session);
  }
});
```

3. 只在专用测试实例上执行。先启动已安装 Cutleaf 的 Android 设备，确认当前项目只有示例片段且播放头位于片段中间。下面的命令会编辑当前项目。

```sh
AVD_ID="$(./scripts/mobile-test config --android | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["instance"])')"
./scripts/mobile-test appium --android --instance "$AVD_ID" --test ./split.test.mjs
```

测试结束后会退出当前会话，应用编辑状态可能保留。UiAutomator2 会在这台模拟器上安装它自己的测试服务和辅助 APK，在 `down` 删除专用实例之前可能继续保留。

## Maestro

```sh
./scripts/mobile-test maestro --ios cutleaf-xcode --flow ./flows/smoke.yaml
./scripts/mobile-test maestro --android --flow ./flows/smoke.yaml
```

只接受显式指定的单个 UTF-8 YAML 文件，最多 1 MiB。首个有效行使用固定的包名或下例变量。入口会通过 `-e` 注入绑定包名。请审核所有后续命令、跳转、脚本和引用文件。仅检查入口的 appId，未对任意 YAML 进行安全解析。

```yaml
appId: ${APP_ID}
---
- launchApp
- assertVisible: "Export"
```

iOS 使用 [Maestro 的设备选择参数](https://docs.maestro.dev/maestro-flows/flow-control-and-logic/specify-and-start-devices)显式指定 UDID。Android 的私有 adb 服务端口与模拟器 adbd 端口不同。当前 [Maestro CLI 源码](https://github.com/mobile-dev-inc/Maestro/blob/main/maestro-cli/src/main/java/maestro/cli/App.kt)和[设备选择实现](https://github.com/mobile-dev-inc/Maestro/blob/main/maestro-client/src/main/java/maestro/device/DeviceService.kt)提供隐藏的 `--host` 和 `--port` 直连选项。脚本使用 127.0.0.1 与已核验的 AVD 控制台端口加一，固定 Android 平台，同时为子进程中的 adb 设置受管私有端口。该路径依赖 Maestro 版本和 adbd 认证，属于实验性接入。如果 CLI 不支持或认证失败，不会自动重试默认服务器。可改用 Appium 的 UiAutomator2 驱动。

## 结果与限制

- 每次测试独占对应的 SimHarbor 设备锁，默认测试进程时限 300 秒，可设 1 到 3600 秒。启动前后复核设备与应用绑定。不要并发运行其他工具控制同一设备。
- [JUnit 报告](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts)与本地日志位于 `$SIMHARBOR_HOME/runs/` 下独立目录。注意日志、页面源和截图可能含有私密信息。
- 仅当进程正常退出、报告包含至少一项已执行测试且无失败、设备绑定保持一致时，才返回 `phase=verified`。Appium 还必须在本次连接中建立过会话。这个结果只代表该外部测试入口，不能代替冻结任务验收。
- 退出码 1 表示测试或运行器失败，2 表示参数错误，3 表示工具、设备、会话或报告不可用，4 表示本地 I/O 或底层命令失败。失败时检查 JSON 错误和 evidence 目录，先复查应用状态再决定是否重试。
- Android 实测使用独立的 AOSP 35 模拟器、Cutleaf 调试 APK、Appium 3.9.1、UiAutomator2 8.6.0 和 Node 26.14.0。上面的分段用例通过，JUnit 报告 1 项成功、0 项跳过。实测驱动从本地 npm 安装目录注册，使用额外的 adb 包装器核对选中的设备和私有端口。
- 单元测试用隔离的模拟服务和 CLI 验证参数、会话约束及报告处理。尚未在实际模拟器上验证 XCUITest 或 Maestro。请勿将适配器测试结果视作这些框架的端到端验证。
