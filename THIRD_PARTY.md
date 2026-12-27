# Third-party notices

[TouchRig](https://github.com/dyrouszhluo/TouchRig) is used under its [MIT license](vendor/touchrig/LICENSE). The full license is reproduced below.

- [The embedded snapshot](vendor/TOUCHRIG.json) comes from local commit `32f909baa0d5f7a29accf77b2e7781156853d315`, after 3.5.0. It includes the unmodified CLI, providers, mobile SDKs, Studio, integration templates and selected supporting files. The commit may not be available in the upstream public repository. `./scripts/check-touchrig` verifies the content and executable bits offline. See [update instructions](docs/touchrig.md#维护内置版本).
- The iOS examples use the new RuntimeKit, RuntimeBridge, AppInspector, NetworkCapture and AnimationWatch. The local AppInspector arms a deadline before querying notification services. Both examples adapt AnimationWatch.swift to sample a normalized region, retain refresh timestamps and emit v2 checkpoints and deltas in the background. RuntimeKit shares the current watch ID and time origin with in-process Debug observers so the optional Cutleaf layer capture can verify the same ticks. The SimHarbor reader in `simharbor/ios_watch.py` translates these snapshots for the pinned TouchRig analysis code. The Android example compiles the upstream Kotlin runtime only in an opted-in Debug source set. SimHarbor owns enrollment, device lifecycle, authorization, and receipt handling.
- `simharbor/animation.py`, `simharbor/watch_session.py` and `simharbor/motion_compare.py` reuse the pinned TouchRig motion analysis, checks and watch storage interfaces. The Android and HarmonyOS adapters under `providers/` are local SimHarbor integrations.
- Earlier [TouchRig 3.3.4](https://github.com/dyrouszhluo/TouchRig/tree/0370ab0f626336cd7aa410e8bef16111a7765b3f) adaptations remain in the local debugger, GATT and UI test providers.
- `simharbor/touchrig` includes the RuntimeKit contract, LLDB DAP client, process and crash probes, and redaction routines from `apploop`. A small session protocol adapter maps errors. The debugger normalizes Xcode source aliases in DWARF, maps relative Bazel sources and matching dSYMs, uses a managed process for launch and attach, and exposes local inspection separately from its scoped DAP operations.
- The standalone UI test project, loopback channel and scheme in `simharbor/Bridge` are adapted from `providers/xcui`. The runner uses its own command loop and UI representation.

Cutleaf's original animation, audio synthesis code and sample movie are released with this repository under MIT. The generator uses `@napi-rs/canvas` and FFmpeg as optional external tools. The iOS app uses AVFoundation and Core Image. The Android app uses [AndroidX Media3](https://developer.android.com/media/media3/transformer). See the [Android dependency notices](examples/Cutleaf/android/NOTICE.md) and [Apache License 2.0](examples/Cutleaf/android/Apache-2.0.txt).

Cutleaf for HarmonyOS uses ArkUI and Media Kit. For local devices without a system H.264 encoder, the sample includes [minih264 at 5d2b005](examples/Cutleaf/harmony/entry/src/main/cpp/vendor/minih264/README.md) with its [CC0 1.0 dedication](examples/Cutleaf/harmony/entry/src/main/cpp/vendor/minih264/LICENSE). The vendored single header is unchanged. [prepare-avc.mjs](examples/Cutleaf/harmony/entry/src/main/cpp/prepare-avc.mjs) verifies its hash, then generates a private build header with fixes for null pointer offsets, vector alignment and signed bit operations. DevEco Studio, the HarmonyOS toolchain, the SDK and the phone images are obtained separately.

FFmpeg and ffprobe are optional host executables, obtained separately. The source distribution contains no FFmpeg binary, Apple or Android SDK, simulator runtime, Gradle cache or model CLI. The optional `codex exec` command uses the operator's own CLI installation.

Limrun is a product reference. SimHarbor does not redistribute its software, branding, or service credentials. Apple SDKs and runtimes remain on the Mac.

---

MIT License

Copyright (c) 2026 AppLoop contributors

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO
EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
USE OR OTHER DEALINGS IN THE SOFTWARE.
