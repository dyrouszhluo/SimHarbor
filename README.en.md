# SimHarbor

**Mobile Agent Sandbox Harness · Local iOS, Android and HarmonyOS development**

[简体中文](README.md) · [v1 operations](contracts/operations.v1.json) · [Agent instructions](AGENTS.md) · [Test evidence](docs/validation.md) · [MIT license](LICENSE)

Give coding agents scoped branches of one application. Review their changes, then build a single revision on disposable devices and inspect the results offline. Docker stores source snapshots and schedules work. Native jobs use SDKs and simulators on a trusted Mac. The standalone entry point needs no cloud account, model key, agent GUI or sibling repository.

![Cutleaf on iOS, Android and HarmonyOS with the same 4:5 crop selected](docs/images/cutleaf-canvas.png)

**[Build a three-platform video editor with AI agents](examples/Cutleaf/SAMPLE.md)** (Chinese). Start with an eight-second clip, give each agent a branch and explicit file permissions, review the edits and require checks before merging. The sample breaks inside `split` on all three devices, retrieves three MP4s and compares their frames and audio. The [native sources](examples/Cutleaf) and [replayable job specs](examples/cloud) ship here. No model account is required to run the example.

Open [examples/cloud/replay/index.html](examples/cloud/replay/index.html) from a local checkout to compare three recorded edits. Play one soundtrack at a time or jump to the frame with the largest color difference. Run `python3 -m examples.cloud.recheck` to check 18 files against the saved report. With FFmpeg and ffprobe, add `--decode` to measure all frames and audio again. This check uses the recording and launches no devices.

The default `sandbox cutleaf` edit uses a 1:1 crop and Mono. Add `--crop 4:5 --look amber` to check brightness, contrast, saturation and per-channel color differences. The [five-crop walkthrough](examples/Cutleaf/SAMPLE.md#一次复测五种画幅) pins one source revision, runs the same edit in 16:9, 4:3, 1:1, 4:5 and 9:16 and builds an offline gallery. Copy the complete gallery directory to another computer with the same checkout and run `python3 -m examples.cloud.recheck --matrix DIR --decode` to remeasure all 15 exports. The built-in clip works on all three platforms. Importing other footage is available on iOS and Android.

## Standalone quick start

Clone this repository or unpack a [source archive](docs/standalone.md#生成可搬走的源码包). Run `./scripts/package-sandbox --out /tmp/SimHarbor.tar.gz` in a Git checkout to export HEAD, with its tree ID, byte count and SHA-256. SDKs, private data and container images are separate.

Use Python 3.9+ and a local Docker engine on Linux. A Mac defaults to a private Lima VM. To use an existing Docker daemon on a Mac, set `SIMHARBOR_CLOUD_ENGINE=docker` before starting. The initial setup needs internet access.

```sh
./scripts/sandbox doctor
./scripts/sandbox up --workers 3
./scripts/sandbox smoke
```

The self-test runs two clients through branching, inspection, merge and conflict checks. For native work, install the matching SDKs and simulators on the Mac. Only build trusted projects. Native build scripts run with the operator's privileges. The two HarmonyOS flags below allow a visible emulator and an unsigned debug HAP on that disposable emulator.

To [reuse native tools across source upgrades](docs/standalone.md#跨版本复用移动工具链), set `export SIMHARBOR_MOBILE_TOOLS="$HOME/.simharbor-cloud/toolchains"` before installation and in every new checkout. Without this setting, the installers keep using `.tools` in the checkout.

```sh
demo="$(mktemp -d)"
./scripts/sandbox new "$demo/PocketStart" --name PocketStart
./scripts/sandbox check -p "$demo/PocketStart" --files > "$demo/plan.json"
digest="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["digest"])' < "$demo/plan.json")"
./scripts/sandbox run -p "$demo/PocketStart" --expect "$digest" --out "$demo/review" \
  --allow-harmony-window --allow-unsigned-emulator &&
  ./scripts/sandbox cutleaf --out "$demo/edit" --allow-harmony-window --allow-unsigned-emulator &&
  ./scripts/sandbox status --recent 2
```

PocketStart packages one shared local page in three native shells. Review `plan.json` before publishing. Edit `shared/index.html`, run `./scripts/sandbox sync -p "$demo/PocketStart"` and repeat the check before the next build. Recover a completed batch with `./scripts/sandbox collect --batch-id ID --out NEW`. See the [project guide](docs/sandbox-project.md). For an existing application, supply your own project path and one JSON job per selected platform. Cutleaf uses three native editors, pauses inside the split operation and checks the actual exports with FFmpeg. Open `index.html` in each output directory. Keep the files together. Stopping the service retains the workspace volume. See [setup and recovery](docs/standalone.md), [native measurements](docs/mobile-workers.md) and [trust boundaries](SECURITY.md).

On a busy Mac add `--device-limit 1` or `--device-limit 2` to `run` or `cutleaf`. Workers can still build in parallel. A worker keeps its device slot through cleanup. Check `status --recent 1` for `device_wait` (waiting for a slot) or `boot_wait` (another phone is starting). The default allows three devices and staggers cold boots. Check the exit code before running `./scripts/sandbox down` separately. Cutleaf returns a nonzero exit code if the exports disagree.

## Reproduce a system animation

The offline review includes three calibrated passes on each of two simulators. It compares the full measured region in each frame. All 63 iOS offscreen layer frames and all 174 Android raw screen frames in the complete passes matched. Five other Android paired captures lacked coverage and remain in the report. The HarmonyOS counterexample shows a large observed offset despite the cards ending at the same position.

Run `./scripts/motion-demo --out /tmp/motion-review` with Python alone, then open `/tmp/motion-review/index.html`. Choose a new folder for each run. The offline lab refits three real system scrolls, checks independent renders, and verifies that the known defects are detected. Switch between iOS samples at a fixed frame to see the exact pixel mask. Open each platform's review for timing, control runs and standalone Swift, Kotlin and TypeScript exports. This rechecks the archive without launching a simulator.

Run `./scripts/system-motion ios --out /tmp/scroll-review` to measure a system scroll, fit ten families of timing functions, then check three independent renders on a new simulator. A second system run measures variability. A linear control should fail. Open `index.html` to inspect errors in elapsed milliseconds. With FFmpeg installed, add `--paired` to catch startup lag. It starts a native control and an independent replay side by side and checks their positions in the same video frames. Add `--max-paired-px 1` to fail on any measured center Y difference over one video pixel. Use `--screens` for separate silent recordings. The experiment also works with Android and HarmonyOS.

Without a device, try `./scripts/system-motion ios --example --out /tmp/scroll-sample` and open `index.html`. Add `--paired` to remeasure the included video with FFmpeg. Jump to the peak and compare the magnified markers at the same height. `--exact-pixels` also requires both halves of the central video square to match in every decoded RGB pixel. The Android example passes the 1 px position check and fails pixel identity. Compression alone can affect RGB values. The [sample traces and commands](docs/system-motion.md) work with all three platforms. `harbor motion-fit` produces a numeric table and reusable Swift, Kotlin and TypeScript functions. `harbor motion-verify` needs a fresh capture from the same platform. The results apply to the measured property and movement.

To check the start, 25%, 50%, 75% and sustained arrival in the same recorded frames, run the following. The bundled iOS clip passes. The Android and HarmonyOS clips stay within one pixel of the system while reaching the final detection band on different frames. Check the time stamps and the detection radius in the report.

```sh
sample="$(mktemp -d)"
./scripts/system-motion ios --example --paired --max-paired-px 1 --same-frame --out "$sample/ios"
```

For fresh tests without video capture, add `--paired-probes` to the live experiment. For your app, export two distinct nodes from one recording and run `./harbor motion-sync system.json replica.json --channel y --peak 1 --same-frame`. It compares absolute positions on the shared clock. Use `--calibrate display` or `--calibrate milliseconds` with `motion-fit` for a device-specific table. Calibration uses the full reference after validating the model. Always test that table on another recording.

To check an Android scroll before video compression, run `./scripts/system-motion android --calibrate pixel-ms --android-rgb --attempts 6 --out /tmp/new-motion`. On the API 35, 160 dpi emulator, three complete trials of a 160 dp scroll matched across all 174 captured central crops and all five timing events. Five additional paired attempts lacked coverage. [Recheck the stored lossless frames](docs/system-motion.md#android-无损验收) with Python alone. Replace `match` with `mismatch` in all three input paths for a real one-pixel displacement that changes 486 pixels in a single frame.

```sh
src=examples/MotionLab/traces/android/rgb
./harbor motion-sync "$src/match-system.json" "$src/match-replay.json" \
  --rgb-frames "$src/match-frames.json" --html /tmp/android-motion.html
```

To test iOS presentation layers, use the command above with `src=examples/MotionLab/traces/ios/layers` and a new output path. In one sample all 21 offscreen frames match. In the other, all five events agree but 16 frames differ. A live run uses `./scripts/system-motion ios --calibrate display --ios-layer-rgb --out /tmp/ios-layers`. Compare the first scroll after relaunch with a rehearsed scroll using `--ios-start cold` and `--ios-start warm`. [Check screen video separately](docs/system-motion.md#ios-图层与首次滚动) because this probe cannot observe the final compositor.

## Develop one app with several agents

Run `./scripts/cloud up --workers 2` to simulate a remote Workspace service on loopback. Run `./scripts/smoke-cloud --profile ~/.simharbor-cloud/owner.json` for a two-client concurrency test. The test covers independent edits to one Swift file, checks, three-way merges, stale writes, and conflicting changes. Use `./scripts/cloud down` to stop this deployment and retain the named volume.

Each agent gets a separate branch and a file-scoped CLI or MCP profile. The scheduler pins each job to one revision, renews worker leases, and rejects late results. The Docker inspectors read files without running project code. An operator authorizes native builds on a trusted Mac. See the [Cutleaf walkthrough and measured results](docs/cloud.md) and the [iOS](examples/cloud/ios-speed.json) and [Android](examples/cloud/android-speed.json) job definitions.

In the [three-agent run](docs/measurements/cloud-cutleaf.json), both apps showed 6.40 seconds after switching an eight-second clip to 1.25×. The operator then moved the history and artifacts between two local Docker volumes with [`cloud backup` and `cloud restore`](docs/cloud.md#7-换一套-docker-部署后继续开发). Recovery generates new credentials. No external cloud account is needed.

## A local Docker lab and durable workspaces

With Xcode, the [Android toolchain](docs/android.md) and FFmpeg available, run `./scripts/lab up`, then `./scripts/lab open`. Use `--ios-only` to skip Android. The lab owns a separate data directory at `~/.simharbor-touchrig` unless you set `SIMHARBOR_HOME`. Docker runs the loopback gateway in a private Lima guest. The Mac builds both apps and owns the devices. No model account or desktop coding app is required.

- `./scripts/lab connect` prints an MCP configuration pinned to this launch. `./scripts/lab call describe` discovers active capabilities. The [paired Android operations](contracts/paired-android.v1.json) and TouchRig calls share the same authorization and receipts as the iOS session.
- `./scripts/lab verify --inspect` replaces sample edits and exports, checks both SDK snapshots and six inspection channels per app, then validates the complete MP4 downloads. Add `--transfer` to import each movie on the opposite device. `./scripts/lab stop` closes the gateway and stops the sample devices.
- For versioned runs, stop the regular lab first. Run `./scripts/lab workspace init edit -p examples/Cutleaf`, then `./scripts/lab up --workspace edit` and `./scripts/lab verify --inspect`. The CLI saves both movies, screenshots and selected TouchRig fields against the exact revision even if the branch moves. After `./scripts/lab stop`, get a run ID with `./scripts/lab workspace runs edit`. Run `./scripts/lab workspace review edit RUN_ID --out ./review` and open `review/index.html` to compare synchronized videos with the devices and Docker offline. [Local results](docs/measurements/touchrig-docker.json)
- `./harbor workspace init studio -p examples/Cutleaf` imports a version without provisioning hardware. `./harbor workspace fork studio proposal` branches it. `./harbor workspace run proposal --platform ios --subdir ios --test --touchrig` captures evidence and releases the temporary device. Use `./harbor workspace runs proposal` to inspect the history offline.
- `./harbor workspace mcp proposal --edit plan.md --edit review.md` grants a coding agent access to two files. Use `workspace_commit` to update both in one revision and `workspace_diff` to inspect one file at a time. A stale base rejects the whole change. This connection cannot run builds or provision devices.
- `./harbor touchrig --json describe` lists the bundled upstream tools. Use `./harbor touchrig --project DIR integrate plan --kit runtime` for a read-only adoption plan. See the [TouchRig guide](docs/touchrig.md) and [workspace semantics](docs/workspaces.md).

## Edit and verify a video on both platforms

[Cutleaf](examples/Cutleaf/README.md) uses SwiftUI and AVFoundation, Java and Media3, and ArkUI and Media Kit. Split the eight-second sample, trim a clip, change the aspect ratio, filter, brightness and speed, then export an MP4. See the [three-platform results](docs/measurements/cutleaf-canvas.json). The [46-second recording](docs/images/cutleaf.mp4) and [earlier verification report](docs/cutleaf.md) cover the iOS and Android console, two debugger sessions and the Bazel cache experiment.

```sh
./harbor doctor
./harbor android doctor
./scripts/setup-media
./scripts/cutleaf
```

Install Xcode and an iOS runtime as described below. For Android, use JDK 17, Gradle 8.11.1 and an [API 35 SDK and emulator](docs/android.md). Use `--ios-only` to skip Android. The optional media check requires FFmpeg and ffprobe. On Apple Silicon the setup script can install pinned binaries under `.tools` using npm.

Open the private link and click **Acceptance**, or run `./scripts/cutleaf --check` to include native tests and get a JSON report. Each run resets the demo timeline and replaces the private export. Save work you want to keep. Stop the web console with Ctrl+C and shut down the sample devices with `./scripts/cutleaf --stop` using the same profile and platform flags.

With both apps running, open **View export**, choose **Copy to Android** or **Copy to iOS** and confirm. The console checks that the file still matches the preview. Open Import in the destination app to select the copy in Movies or Photos. The current timeline stays intact until you choose a replacement.

Run `./scripts/cutleaf --cross-check` to run native tests and both UI flows on a fresh device pair, then re-edit each platform's output on the other. It checks hashes between stages, compares the exported frames with the original, encodes the movie read back from Photos, then removes the test devices. The JSON verdict includes an `evidence` directory and a portable `preview` page with synchronized playback. Existing demo devices keep their data. Add `--profile bazel` to share the local disk cache across isolated runs.

Pass `--codex-cli` to enable an optional **Astra CLI** button. The console sends your instruction and the list of supported actions through a one-shot CLI process, then shows a preview before execution. Native build tools do the work. The project has no Codex SDK or desktop dependency.

## Start on a Mac

Install full Xcode with an iOS Simulator runtime and finish Xcode's first launch setup. You need Python 3.9+, rsync and Git. The examples target iOS 17+. The native test run used Xcode 27.3 and iOS 27.3 on Apple Silicon.

```sh
./harbor --pretty doctor
./harbor demo
./harbor serve demo
```

Open the private URL printed in your terminal. Keep the token in the link private. Click **Save to journal** or use a second terminal to control the same app.

```sh
./harbor describe demo
./harbor tree demo --compact
./harbor tap demo place.save
./harbor call demo app.status
./harbor test demo
```

Press Ctrl+C to close the server. Use `./harbor stop demo` to power down or `./harbor rm demo` to remove the device and its instance files.

## Give an agent a reproducible problem

```sh
./harbor exercise repair
./harbor connect repair --edit
```

The first command creates a private copy of Beacon and introduces a persistence defect. The host runs the scenario to confirm that saving fails across a cold launch. The second command prints a ready-to-use stdio MCP configuration bound to the instance and task.

Ask your coding agent to call `harbor_discover` and `harbor_context`, inspect the failure, edit only the permitted source files and call `harbor_verify`. A successful task has `phase=verified` and evidence from two independent runs of every scenario. Use `--device-only` for a tester without source or build access.

You can exercise the same protocol without a model. Use the untouched failed exercise from the previous commands.

```sh
./harbor loop repair --example
./harbor --pretty score repair --cohorts
./harbor export repair -o repair.patch
./harbor serve repair --edit
```

Review the diff, first failure and proof images under **Agent**. The patch targets the broken copy. To discard the copy after review, close the server and run `./harbor rm repair --discard`. The [example driver](examples/bookmark_driver.py) is deterministic. The [Ollama adapter](examples/ollama_driver.py) expects a separately configured local model.

## Develop across devices

Create a SwiftUI app and try a feature task. Choose models from `./harbor devices`. The driver below adds a separate subtraction button and checks the lower bound.

```sh
./harbor new ./Tally
./harbor matrix ./Tally/Tasks/feature.json --project ./Tally \
  --device 'iPhone 16' --device 'iPad Pro 11-inch (M5)' \
  --jobs 1 --experiment counter-fixture --no-recall -- \
  python3 -m examples.add_feature --jsonl
```

Each job starts from a common project snapshot. A failed baseline can trigger a separate driver. The report includes the final source fingerprint, trace, patch and proof paths. Compare `sameSolution` as well as `passed`. A pair of different patches needs separate validation across the target set. Omit `-- COMMAND` to run verification only.

Use `./harbor up inbox --project /path/to/Inbox.xcworkspace --scheme Inbox --mode copy --run` to work on an existing project. An owner can assign a [task file](contracts/task.v1.schema.json) using `./harbor task inbox task.json`. The local project [manifest](contracts/project.v1.schema.json) describes Xcode and Bazel profiles. An app can also opt into [TouchRig](THIRD_PARTY.md) runtime inspection, failure injection and virtual BLE.

## Debug, build and isolate

- Use the **Debug** tab to attach, set a source breakpoint and inspect a stopped thread. MCP and HTTP expose structured LLDB actions. Start native LLDB from a trusted local terminal with `./harbor lldb demo`. Detach before using a different debugger.
- Run `./scripts/setup-bazelisk` then `./harbor demo fast --profile bazel`. Each instance has a separate output base. A disk cache is shared under the same data root. SimHarbor collects matching dSYMs and maps relative Bazel debug paths back to the working copy. Run `./scripts/compare-cache` to inspect hit counts.
- Use `./scripts/isolated serve demo` for a Docker gateway inside a project-specific Lima Linux VM. Close the server and run `./scripts/isolated stop` when finished. An existing local Docker engine works with `./harbor serve demo --docker`.
- **Only build trusted projects on this Mac.** The optional container isolates the gateway or driver. Xcode, build scripts, tests, CoreSimulator and LLDB run on macOS. A private working copy protects normal edits from overwriting your project. Hostile build code requires a disposable Mac environment. Keep the API on loopback. The Android CLI, stdio MCP and paired web controls run on the host. There is no public cloud scheduler.

## Verify a change

```sh
make test
./scripts/smoke-ios
./scripts/compare-agents
```

The first command runs portable tests and checks generated files. The other commands run real, disposable simulators. The agent comparison uses two deterministic runs with matching inputs. It measures tool behavior, without claiming a change in model quality.

See the [contribution guide](CONTRIBUTING.md), [protocol guide](docs/protocol.md), [design comparison with Limrun](docs/limrun.md) and [security boundaries](SECURITY.md) for details in Chinese.
