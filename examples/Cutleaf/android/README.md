# Cutleaf for Android

Cutleaf uses Java 17 and the Android view toolkit. Media3 ExoPlayer plays a playlist of source ranges. Media3 Transformer renders the corresponding edits into an H.264 MP4 with AAC sound when the source has audio and mute is off. The app runs locally and requests access to individual videos through Android's document picker.

## Run the sample

Use JDK 17, Gradle 8.11.1, Android SDK 35 and Build Tools 34.0.0. The Android Gradle plugin is pinned to 8.7.3. For SimHarbor, provide an API 35 system image supported by `android doctor`. Run the following from the repository root with a fresh SimHarbor home.

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
./harbor android doctor
./harbor android up --project examples/Cutleaf/android --package dev.simharbor.cutleaf --run
./harbor android test
./harbor android verify examples/Cutleaf/android/flow.json
./harbor android pull --out "$SIMHARBOR_HOME/export.mp4"
```

The verification flow cold-launches the sample, splits at four seconds, trims the second clip by half a second, applies square cropping and Mono, increases brightness and undoes that adjustment, then sets 2× speed. It checks a 3.75-second timeline and waits for the export preview. The output path inside the app is `files/Cutleaf.mp4`. Keep the emulator running for the optional regression below. Run `./harbor android down` to discard this managed emulator when finished.

To build without an emulator, run `gradle -p examples/Cutleaf/android :app:testDebugUnitTest :app:assembleDebug`. Gradle reads the shared sample from `../Media/Coast.mp4` relative to this project. Keep that directory beside `android` if moving the project.

## Observe edits with TouchRig

For a Debug build with the optional Kotlin RuntimeKit, add `--touchrig` to the `android up` command above.
Run `./harbor android touchrig stream.snapshot` to see the current clip count, duration, filter and mute state.
[Android TouchRig](../../../docs/android-touchrig.md) describes registered actions, the local preset mock, stream cursors and cleanup.
The ordinary Java build and Release APK exclude the SDK.

## Exercise import, save and cancellation

Use only a trusted, disposable AVD with the Cutleaf debug app installed. Keep the same explicit `SIMHARBOR_HOME` as above. The script holds the Android lock for the run. The decoder uses `ffmpeg` and `ffprobe` on PATH or absolute paths in `FFMPEG` and `FFPROBE`. On Apple Silicon, `./scripts/setup-media` can install a local pair in the repository.

Immediately after the main verification, while the square preview is still open and **Save to Movies** is available, run this from the repository root.

```sh
examples/Cutleaf/tools/extra-android --from-preview
```

For a standalone run or a repeat, omit `--from-preview`. This mode archives any existing private export, cold-launches Cutleaf and reruns `android/flow.json`. It discards unsaved editor changes on this test device.

```sh
examples/Cutleaf/tools/extra-android
```

The script saves the square export to Movies, injects fresh copies of the original and the square movie, and selects only the exact filenames returned by SimHarbor. It checks undo and redo after import, appends the square clip, mutes both clips and cancels a portrait export. It compares the private MP4 with the previous file before exporting again.

A successful run prints JSON with `passed: true` and a unique evidence directory under `$SIMHARBOR_HOME/android/artifacts`. Open `summary.json` there for report paths and decode results. The final `portrait.mp4` should be an 11.75-second moving H.264 video in 9:16 with no audio track. The script checks for colour before the eight-second splice and monochrome afterward.

The final export replaces the app's private `Cutleaf.mp4`. The square backup and any previous export remain in the evidence directory. The new Movies entries remain on the test device until it is discarded. On a fresh AOSP emulator, Recent files can be empty even though MediaStore indexed a movie. On two consecutive empty reads the helper verifies that the bound app still owns the video picker, returns to the editor and opens Import once more. It records `pickerReopened`. A nonempty list, ambiguous state or another app never triggers this action. If the expected filename stays missing, the script stops without picking anything else.

## Re-edit an iOS export

With the same disposable AVD and `SIMHARBOR_HOME`, use the 3.75-second iOS square from the Cutleaf demo bundle or `ios/Cutleaf.mp4` in the paired check's evidence directory. This replaces unsaved edits and the app's private export.

```sh
examples/Cutleaf/tools/extra-android --ios-export /path/to/Cutleaf-iOS.mp4
```

The test selects the fresh filename in Documents, checks the 3.75-second timeline, applies a square crop and half speed, then verifies the 7.50-second timeline. It requires a new file and compares decoded frames and audio with the expected edit. A 113-frame output at 15 fps lasts about 7.533 seconds. The AAC track lasts about 7.5 seconds.

Some MP4 files contain extra encoded audio outside the edited presentation window. The importer reads Media3's timeline on its worker thread. It falls back to system metadata when the window is unavailable or the request exceeds three seconds. JVM tests cover this path, the editing rules and playback time at 0.75×, 1.25× and 1.75×.

The exporter joins contiguous ranges of the same source before decoding. Speed changes affect pitch. At 2× the renderer keeps alternating source frames at their original presentation times on the new timeline. The AAC adapter uses an MP4 edit list for encoder priming and flushes the final overlap. It uses a positive declared encoder delay when available. For Android's `c2.android.aac.encoder` in AAC-LC mode with missing delay metadata, it allows two 1,024-sample blocks. Other encoders with missing delay metadata keep their existing timestamps. Recheck the output if you change codecs or Media3 versions.

## Edit a video

- **Import** replaces the timeline. The plus button beside the clip name appends another video. Undo restores the previous edit.
- Tap or drag through the filmstrip to select a clip and scrub. In **Trim**, drag either lime handle or use the half-second buttons. In and Out show source times. Playback time reflects speed. Each clip must keep at least 250 ms of source video. The timeline holds up to 32 clips.
- **Crop**, **Filter**, **Adjust**, **Speed** and mute affect the whole movie. The preview uses a texture color matrix and the encoder uses a shader. Their tones can differ slightly.
- **Export** creates a private MP4. **Save to Movies** copies it to `Movies/Cutleaf`. A new successful export replaces the private file. Starting a new session opens the sample, so save completed videos before leaving.
