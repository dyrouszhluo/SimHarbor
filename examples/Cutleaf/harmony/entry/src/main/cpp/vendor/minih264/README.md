# minih264

Cutleaf builds the single-header software AVC encoder from
[lieff/minih264 at 5d2b005](https://github.com/lieff/minih264/tree/5d2b0058143ae225a7eb9664bba1f7324ab4a098)
when compiling the HarmonyOS app. It runs on the device if the system has no H.264 encoder.
The two upstream files are unchanged. Their [CC0 1.0 dedication](LICENSE) is included.

To verify the vendored files offline, run `shasum -a 256 minih264e.h LICENSE` in this directory.
The SHA-256 hashes are

```text
2e1741fd7eebd067d44410d089f7616f7283766fe79304d202a6ee94a4f7d365  minih264e.h
6a1ee543e5282cd9061881edf462e6fdab181f328da71fc2c9a6950a80e94d01  LICENSE
```

CMake checks the header hash before compilation. To independently reproduce the comparison,
fetch the same two files from the pinned revision into a temporary directory and compare bytes.

```sh
tmp="$(mktemp -d)"
revision=5d2b0058143ae225a7eb9664bba1f7324ab4a098
for item in minih264e.h LICENSE; do
  curl -fsSL "https://raw.githubusercontent.com/lieff/minih264/$revision/$item" -o "$tmp/$item" &&
    cmp "$item" "$tmp/$item" || exit 1
done
```

## Scope

Upstream describes this encoder as experimental. Cutleaf uses one AVC layer
and a single encoding thread for the bundled 8-second SDR clip. The wrapper
passes aligned, padded YUV420 planes for vectorized reads. It does not attempt
HDR, HEVC, multi-layer encoding, or arbitrary imported files. Software encoding
uses more CPU than a hardware encoder. The dedication covers copyright and
related rights. See section 4 of the license for its exclusions.
