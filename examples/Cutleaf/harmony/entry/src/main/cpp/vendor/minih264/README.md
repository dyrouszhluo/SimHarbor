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

To independently reproduce the comparison,
fetch the same two files from the pinned revision into a temporary directory and compare bytes.

```sh
tmp="$(mktemp -d)"
revision=5d2b0058143ae225a7eb9664bba1f7324ab4a098
for item in minih264e.h LICENSE; do
  curl -fsSL "https://raw.githubusercontent.com/lieff/minih264/$revision/$item" -o "$tmp/$item" &&
    cmp "$item" "$tmp/$item" || exit 1
done
```

## Local implementation fixes

CMake and `Tests/run` both run [prepare-avc.mjs](../../prepare-avc.mjs) with
Node.js 18 or later. The HarmonyOS CLI includes Node.js. For host tests,
put `node` on PATH or set `NODE` to its executable. The script checks the
upstream SHA-256 above, generates an implementation header in the private
build directory, and checks its SHA-256 against the expected value
`7234cc3d71f4bc0ee79ecdab99ff547fd7e804cdf705361fd2d5ac9a11db6517`.
It needs no packages, network access or source directory writes.
The C++ wrapper uses the unchanged public declarations.

The generated header makes three narrow changes.

- Chroma prediction keeps missing neighbours null during pointer arithmetic
  in the NEON, SSE2 and scalar implementations.
- NEON uses a scalar-aligned vector load for quantization thresholds.
- NEON pixel packing and residual mask shifts use unsigned arithmetic.

To verify an update, review the generated diff against the pinned header
before changing either hash. From the Harmony project directory, run
`Tests/run -O3 -fsanitize=address,undefined -fno-sanitize-recover=all`.
The software encoder test covers flat, gradient and textured frames in
all four crop modes, with both an IDR and a subsequent P frame.

## Scope

Upstream describes this encoder as experimental. Cutleaf uses one AVC layer
and a single encoding thread for the bundled 8-second SDR clip. The wrapper
passes aligned, padded YUV420 planes for vectorized reads. It does not attempt
HDR, HEVC, multi-layer encoding, or arbitrary imported files. Software encoding
uses more CPU than a hardware encoder. The dedication covers copyright and
related rights. See section 4 of the license for its exclusions.
