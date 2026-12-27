"""Compile the actual CLI exports and compare all three runtimes with the saved table.

Run from any directory with Swift, Node, tsc and either kotlinc + kotlin or the
Android toolchain installed by scripts/android-setup. No emulator is needed.
"""

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(os.environ.get("SIMHARBOR_ANDROID_TOOLS", ROOT / ".tools/android")).expanduser().resolve()

SWIFT = """
while let line = readLine() {
    let t = Double(line)!
    print(SimHarborMotion.progress(t), SimHarborMotion.value(t, 241.25, -16.125))
}
"""

KOTLIN = """
fun main() {
    while (true) {
        val t = readLine()?.toDouble() ?: break
        println("${SimHarborMotion.progress(t)} ${SimHarborMotion.value(t, 241.25, -16.125)}")
    }
}
"""

NODE = r"""
const {SimHarborMotion: m} = require('./SimHarborMotion.js');
for (const t of require('fs').readFileSync(0, 'utf8').trim().split(/\s+/).map(Number)) {
    console.log(m.progress(t), m.value(t, 241.25, -16.125));
}
"""


def compile_player(folder, language):
    def build(*cmd):
        subprocess.run(cmd, cwd=folder, check=True, timeout=180)

    if language == "Swift":
        (folder / "main.swift").write_text(SWIFT)
        build("swiftc", "SimHarborMotion.swift", "main.swift", "-o", "player")
        return ["./player"]
    if language == "TypeScript":
        build("tsc", "--strict", "--target", "es2020", "--module", "commonjs", "SimHarborMotion.ts")
        return ["node", "-e", NODE]
    (folder / "Main.kt").write_text(KOTLIN)
    args = ["SimHarborMotion.kt", "Main.kt", "-d", "classes"]
    if shutil.which("kotlinc") and shutil.which("kotlin"):
        build("kotlinc", *args)
        return ["kotlin", "-classpath", "classes", "MainKt"]
    lib = TOOLS / "gradle-8.11.1/lib"
    java = TOOLS / "jdk/Contents/Home/bin/java"
    compiler = os.pathsep.join(
        str(jar)
        for package in (
            "kotlin-compiler-embeddable",
            "kotlin-stdlib",
            "kotlin-script-runtime",
            "kotlin-reflect",
            "kotlinx-coroutines-core-jvm",
            "trove4j",
            "annotations",
        )
        for jar in sorted(lib.glob(package + "-*.jar"))
    )
    stdlib = lib / "kotlin-stdlib-2.0.20.jar"
    if not stdlib.is_file():
        sys.exit("Install kotlinc and kotlin or set SIMHARBOR_ANDROID_TOOLS to your local Android toolchain.")
    jvm = str(java) if java.is_file() else "java"
    build(
        jvm,
        "-Xmx320m",
        "-XX:ActiveProcessorCount=2",
        "-cp",
        compiler,
        "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
        "-no-stdlib",
        "-no-reflect",
        "-classpath",
        stdlib,
        *args,
    )
    return [jvm, "-cp", "classes" + os.pathsep + str(stdlib), "MainKt"]


def verify(folder, platform, clock):
    trace = ROOT / "examples/MotionLab/traces" / platform / "system.json"
    opts = ["--calibrate", clock] if clock else []
    cmd = [sys.executable, ROOT / "harbor", "motion-fit", trace, "--max-gap-ms", "25", *opts, "--out", folder]
    subprocess.run(cmd, cwd=ROOT, check=True, timeout=60, stdout=subprocess.DEVNULL)
    table = json.loads((folder / "playback.json").read_bytes())
    duration, samples = table["durationMs"], table["progress"]
    # Check each knot, each midpoint and clamping outside the animation.
    steps = 2 * (len(samples) - 1)
    times = [-1, *(duration * i / steps for i in range(steps + 1)), duration + 1]
    values = [0.0]
    for a, b in zip(samples, samples[1:]):
        values.extend((a, (a + b) / 2))
    values.extend((1.0, 1.0))
    expected = [x for p in values for x in (p, 241.25 - 257.375 * p)]
    for language in ("Swift", "Kotlin", "TypeScript"):
        cmd = compile_player(folder, language)
        text = subprocess.check_output(
            cmd, cwd=folder, text=True, input="".join(f"{t}\n" for t in times), timeout=60
        )
        actual = [float(n) for n in text.split()]
        if len(actual) != len(expected) or not all(map(math.isfinite, actual)):
            raise ValueError(f"{language} produced missing or non-finite output")
        peak = max(abs(x - y) for x, y in zip(expected, actual))
        print(platform, clock or "model", language, len(actual), f"max error {peak:.3g}", flush=True)
        if peak > 1e-9:
            raise ValueError(f"{language} deviated from playback.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="motion players ") as work:
        for system in ("ios", "android", "harmony"):
            for mode in (None, "milliseconds", "pixel-ms") if system == "android" else (None, "display"):
                verify(Path(work) / f"{system}-{mode}", system, mode)
