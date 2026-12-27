#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
sources="RuntimeKit.swift RuntimeBridge.swift AnimationWatch.swift AppInspector.swift NetworkCapture.swift"
work="$(mktemp -d)"
trap 'find "$work" -depth -delete' EXIT
xcrun swiftc -swift-version 6 -D DEBUG -warnings-as-errors \
  $sources tests/main.swift -o "$work/test"
APPLOOP_RUNTIME=true "$work/test" "$work/bridge"
xcrun swiftc -swift-version 6 -D DEBUG -warnings-as-errors \
  $sources tests/watch/main.swift -o "$work/watch"
"$work/watch" "$work"
bundle="$work/StreamTest.app/Contents"
mkdir -p "$bundle/MacOS"
cat > "$bundle/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>dev.apploop.runtime-stream-test</string>
<key>CFBundleExecutable</key><string>StreamTest</string>
</dict></plist>
EOF
xcrun swiftc -swift-version 6 -D DEBUG -warnings-as-errors \
  $sources tests/stream/main.swift -o "$bundle/MacOS/StreamTest"
python3 tests/stream/test.py "$bundle/MacOS/StreamTest"
inspect="$work/InspectTest.app/Contents"
mkdir -p "$inspect/MacOS"
sed -e 's/runtime-stream-test/runtime-inspect-test/' -e 's/StreamTest/InspectTest/' "$bundle/Info.plist" > "$inspect/Info.plist"
xcrun swiftc -swift-version 6 -D DEBUG -warnings-as-errors \
  $sources tests/inspect/main.swift -o "$inspect/MacOS/InspectTest"
python3 tests/inspect/test.py "$inspect/MacOS/InspectTest"
printf 'let runtime = RuntimeKit()\n' > "$work/main.swift"
if xcrun swiftc -swift-version 5 -typecheck $sources \
    "$work/main.swift" \
    > "$work/release.log" 2>&1; then
  echo 'RuntimeKit is present without DEBUG' >&2
  exit 1
fi
grep -q "cannot find 'RuntimeKit' in scope" "$work/release.log"
echo 'RuntimeKit Release exclusion passed'
