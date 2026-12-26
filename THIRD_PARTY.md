# Third-party notices

[TouchRig 3.3.4](https://github.com/dyrouszhluo/TouchRig/tree/0370ab0f626336cd7aa410e8bef16111a7765b3f) is used under its [MIT license](examples/Beacon/TouchRig/LICENSE). The full license is reproduced below.

- `examples/Beacon/TouchRig` contains RuntimeKit, RuntimeBridge and virtual GATT Swift sources from `providers/runtime-kit` and `providers/gatt`. RuntimeKit and its Python projection include a local extension for enumerating registered action arguments.
- `simharbor/touchrig` includes the RuntimeKit contract, LLDB DAP client, process and crash probes, and redaction routines from `apploop`. A small session protocol adapter maps errors. The debugger normalizes Xcode source aliases in DWARF, maps relative Bazel sources and matching dSYMs, uses a managed process for launch and attach, and exposes local inspection separately from its scoped DAP operations.
- The standalone UI test project, loopback channel and scheme in `simharbor/Bridge` are adapted from `providers/xcui`. The runner uses its own command loop and UI representation.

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
