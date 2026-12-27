"""Offline summary of a validated, completed batch of native app jobs."""

import shutil
from html import escape
from pathlib import Path

from .errors import require

PLATFORMS = {"ios": "iOS", "android": "Android", "harmony": "HarmonyOS"}
BUILDERS = {"xcode": "Xcode", "bazel": "Bazel", "gradle": "Gradle", "hvigor": "Hvigor"}
DEBUGGERS = {"lldb-dap": "LLDB", "jdi-jdwp": "JDI / JDWP", "ark-cdp": "Ark / CDP"}


def _card(kind, spec, receipt):
    job, report = receipt["job"], receipt["report"]
    require(
        job["kind"] == kind
        and job.get("phase", "completed") == report["phase"] == "completed"
        and report["launched"] is True
        and report["released"] is True,
        "completed native run",
    )
    name = PLATFORMS[kind]
    builder = (
        BUILDERS.get(report.get("builder"), "未记录") if isinstance(report.get("builder"), str) else "未记录"
    )
    elapsed = report.get("elapsedMs")
    duration = f"{elapsed / 1000:.1f} 秒" if type(elapsed) is int and 0 <= elapsed < 10**10 else "未记录"
    flow = report.get("flow") if spec.get("steps") else None
    checks = f"{flow['steps']} 步 · {flow['assertions']} 项断言" if flow else "未请求"
    tests = "未请求"
    if spec.get("test"):
        counts = report["tests"]
        if kind == "ios":
            passed, skipped = counts["passedTests"], counts["skippedTests"]
        else:
            skipped = counts["skipped"]
            passed = counts["tests"] - skipped
        tests = f"{passed} 项通过" + (f" · {skipped} 项跳过" if skipped else "")

    # Only fixed artifact names can become links. Keep selectors, build paths,
    # debugger frames and app-provided storage values out of the HTML.
    links = [("receipt.json", "任务回执")]
    debug = "未请求"
    if spec.get("debug"):
        probe = report["debug"]
        debug = f"{DEBUGGERS[probe['backend']]} · {probe['frames']} 帧 · 已恢复并分离"
        links.append(("debug.json", "调试记录"))
    if spec.get("touchrig"):
        links.append(("touchrig.json", "TouchRig"))
    downloads = "".join(
        f'<a href="{kind}/{file}" download="{kind}-{file}">{label} ↓</a>' for file, label in links
    )
    return f"""<article>
  <div class="stage">
    <h2>{name}<span>已完成</span></h2>
    <a class="shot" href="{kind}/screen.png" target="_blank" rel="noopener">
      <img src="{kind}/screen.png" alt="查看 {name} 应用截图原图">
    </a>
    <p><span>{builder}</span><span>任务耗时 {duration}</span></p>
  </div>
  <div class="facts">
    <dl>
      <dt>运行状态</dt><dd>应用已启动 · 设备已释放</dd>
      <dt>界面操作</dt><dd>{escape(checks)}</dd>
      <dt>原生测试</dt><dd>{escape(tests)}</dd>
      <dt>调试器</dt><dd>{escape(debug)}</dd>
    </dl>
    <p>任务 <code>{escape(job["jobId"])}</code></p>
    <nav aria-label="{name} 证据下载">{downloads}</nav>
  </div>
</article>"""


def write_review(
    directory: Path, workspace: str, revision: str, batch_id: str, specs: dict, receipts: dict
) -> None:
    require(bool(specs) and set(specs) == set(receipts) <= PLATFORMS.keys(), "one receipt per native platform")
    cards = "\n".join(_card(k, specs[k], receipts[k]) for k in PLATFORMS if k in specs)
    current = all(r["job"]["current"] is True for r in receipts.values())
    status = "<small>取回时为当前版本</small>" if current else '<small class="old">历史版本</small>'
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self'; style-src 'self'; base-uri 'none'; form-action 'none'">
  <title>SimHarbor · 原生运行报告</title>
  <link rel="stylesheet" href="native-review.css">
</head>
<body class="count-{len(specs)}">
  <header>
    <h1>SimHarbor <span>原生运行报告</span></h1>
    <div><code>{escape(workspace)}</code>{status}</div>
  </header>
  <p class="intro">已完成 {len(specs)} 个平台的任务。各平台独立执行所选检查，未验证跨平台一致性。</p>
  <main>{cards}</main>
  <footer>
    <span>源码版本 <code>{escape(revision)}</code></span>
    <span>运行批次 <code>{escape(batch_id)}</code></span>
  </footer>
</body>
</html>
"""
    shutil.copyfile(Path(__file__).with_name("web") / "native-review.css", directory / "native-review.css")
    (directory / "index.html").write_text(page, encoding="utf-8")
