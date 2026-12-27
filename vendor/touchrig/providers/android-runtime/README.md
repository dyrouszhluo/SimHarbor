# AppLoop Android Runtime (`providers/android-runtime`)

Debug-only Kotlin RuntimeKit with the AppLoop v1 file mailbox, authenticated live stream and in-app inspection.

## Modules

- `:core` contains `RuntimeKit` registrations, snapshots, the loopback TCP client, redaction, the read-only SQL guard, and the `NetworkLog` recorder. Its standalone JVM tests use `check()` without JUnit.
- `:android` provides `AndroidRuntimeBridge`, Android JSON encoding, dispatch to the main thread, inspection, and the optional OkHttp interceptor. It activates in a debuggable app launched with the Intent boolean extra `apploopRuntime=true`.

## App integration

Use `debugImplementation` for the Android bridge and declare `android.permission.INTERNET` in the app's Debug manifest. Register allowlisted observations, actions, log events, and mock endpoints before starting the bridge. Use RuntimeKit APIs and the registered app state on the main thread. Call `kit.publish()` after changing registered state when the change has no RuntimeKit operation or event. RuntimeKit automatically publishes registered logs, registered network hits and misses, and successful mutations. Each publication captures a full snapshot at the call site while the stream is active.

See [RuntimeKit action traces](../../docs/runtime-traces.md) for registering evidence and carrying action context into callbacks.

Choose the bridge lifetime to match the registered state. [Android Lab](../../examples/android-lab/README.md#recreating-the-activity) keeps a model and its bridge across configuration changes, uses the application context and detaches the view callback on destruction. This avoids interrupting in-flight operations when only the view is replaced. Never retain a destroyed Activity or its views in model observers.

For Activity-scoped state, stop the bridge when the Activity detaches. Pass `retainStreamConfiguration = true` when the Activity is recreating for a configuration change, then start the replacement bridge with the same opted-in Intent. Its new connection keeps the process instance and continues the snapshot and log sequences, authenticates with a fresh nonce, and sends the replacement Activity's current state. Socket I/O, heartbeat transmission, and reconnect backoff run on background threads. Apply app-specific state retention separately if the Activity model must persist across recreation.

`apploop integrate` vendors these sources as one `debugImplementation` module. `OkHttpCapture.kt` is included, with OkHttp 4.12.0 as `compileOnly`, only when the app's build files or version catalog mention `okhttp` or `retrofit`; nothing else refers to OkHttp. Android Lab consumes the modules directly.

## Inspection

`apploop android inspect --serial S (--lease-id L | --allow-device) --package P --kind KIND` (MCP `apploop_android_inspect`) reads the running Debug app over the live stream, so a stream must already be connected. Reads do not change app state. Screen reads use the main thread; every other kind runs on a background executor and stays readable while the main thread is stuck.

The bridge answers without registrations. Two kinds need help from the app:

```kotlin
// Debug source set. OkHttp 3.12 or later:
OkHttpClient.Builder().addInterceptor(NetworkCapture.okHttpInterceptor())
// In the callback that receives a push; the last 50 are kept:
AndroidRuntimeBridge.recordPush(mapOf("title" to title, "order" to 7))
```

Both are in `dev.apploop.runtime.android`, may be used from any thread, and record nothing while no bridge is active. Other HTTP clients can report to the recorder in `:core`: `NetworkLog.begin(method, url, headers)` returns a call that takes `requestBody`, `response(status, headers, mime)` and `responseBody`, and ends with `finish()`, `fail(error)` or `cancel()`.

| Kind | Without options | Further reads |
| --- | --- | --- |
| `process` | Total PSS, VmRSS, Java and native heap, CPU over about 200 ms with the 10 busiest threads, thermal status (API 29+), power saving | The host can sample repeatedly |
| `screen` | Resumed Activity, Activities and fragments, focused view class, light or dark, font scale, orientation, display size in px | `views` adds the view tree |
| `storage` | SharedPreferences keys as `<file>/<key>`, files under the app data directory, cache size | `key` reads one preference; `path` reads one file in windows (`offset`, `limit`) |
| `database` | SQLite files under `databases/`, `files/` and `no_backup/` | `path` lists tables and row counts; `sql` runs one read-only query |
| `network` | Recorded requests: URL, status, duration, size, error | One request's headers and bodies; continue after a sequence number |
| `push` | Notification permission, this app's active notifications, payloads passed to `recordPush` | `registered` and `pending` are always `null` |

Limits:

- A response line is at most 400,000 bytes. Cut lists and content carry `truncated: true`; unknown values are `null`.
- Four inspections run at once and a fifth fails. One that takes longer than 4 s fails with `INSPECT_FAILED` and frees its slot.
- Network capture covers only the clients you add the interceptor or recorder to, not `HttpURLConnection`, `WebView` or WebSockets. It keeps 200 requests, bodies of up to 64 KiB each and 4 MiB in total. Request bodies that are one-shot, duplex, of unknown length or larger than 64 KiB are recorded by size only. A request missing from the list may still have been sent.
- Fields whose names look sensitive (`password`, `token`, `secret`, `cookie`, `authorization`, `otp` and similar) are replaced before they leave the app. Raw contents of preference and database files are withheld. Redaction goes by name only, so use test accounts. The Keystore is never read.
- Databases are opened read-only. A query is one `SELECT`, `WITH`, `VALUES`, `EXPLAIN` or read-only `PRAGMA` statement and runs for at most 1 s. Sensitive columns read as `NULL`.
- File paths are relative to the app data directory and cannot leave it through `..` or symbolic links.
- `INSPECT_UNAVAILABLE` means the app's RuntimeKit is too old for inspection: update it and rebuild.

## Snapshot

A snapshot carries `login`, `route`, `storage`, `network`, `logs`, `actions` (sorted registered names), and `actionSpecs`, which maps each action to its argument names and their sorted allowed values (`{}` for an action without arguments). Studio builds controls from it. Older SDKs omit `actionSpecs`. The host omits an action's whole spec if any of its names or values is unsafe.

## Host enrollment

The ready marker in private `files/AppLoopRuntime/ready.json` includes `version: 1`, `stream: 1`, `inspect: 1`, and the current `pid`. The host installs `adb reverse` for its lease and atomically renames a private configuration file to `files/AppLoopRuntime/stream.json`. The bridge claims and deletes that file once, then connects to the declared port at device loopback `127.0.0.1`. It authenticates each connection with HMAC-SHA256 before sending state or accepting requests. A new configuration replaces the previous in-memory configuration. A dropped connection retries with bounded backoff and sends a fresh full snapshot. An authenticated `close` ends the lease until another configuration arrives.

During streaming, snapshots use a bounded queue. If the writer falls behind, older queued snapshots are discarded and their sequence numbers expose the gap. The stream accepts the same registered `inspect`, `perform`, `mock`, and `reset` operations as the mailbox, plus the inspection requests above, which the mailbox does not take. Streaming mutation IDs are rejected on repeat, including after reconnect. The file mailbox is available to opted-in launches without a stream configuration.

## Debugger evidence for review frames

The opted-in Android bridge samples `Debug.isDebuggerConnected()`, `Debug.waitingForDebugger()`, and the process leader's native `TracerPid` in `/proc/self/status` on a background thread approximately every 250 ms. A detected debugger stays recorded for the process lifetime, including Activity recreation and stream reconnects. A failed native lookup or an interval exceeding 1.5 s leaves the debugger evidence unavailable unless a debugger is later observed. Only the sample state travels over the private stream. The native tracer PID stays in-process.

The host queries this measurement over the authenticated stream before and after capturing a review frame. It requires fresh replies from the same SDK process and a match with the owner PID of the visible app windows sampled during freeze. Older bridges without the capability in their ready marker and captures without a known window owner report unavailable. This sampling can miss attachments between samples, use before the opted-in bridge starts, and tracing confined to other threads. The detached result records the sampled evidence through the frame, and does not attest to ongoing debugger absence.

See `examples/android-lab/README.md` for full build, test, and `adb` integration commands.
