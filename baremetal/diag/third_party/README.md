# Vendored third-party sources (unmodified)

| Path | Upstream | Revision | License | SHA-256 |
|---|---|---|---|---|
| `qrcodegen/qrcodegen.c`, `qrcodegen/qrcodegen.h` | https://github.com/nayuki/QR-Code-generator (`c/`) | tag `v1.8.0`, commit `720f62bddb7226106071d4728c292cb1df519ceb` | MIT (header of each file) | `300eff07…1403`, `e82df4bf…b589` |
| `font8x8/font8x8_basic.h` | https://github.com/dhepper/font8x8 | commit `8e279d2d864e79128e96188a6b9526cfa3fbfef9` | Public domain (file header) | `49d8df36…ffd5` |

The files are byte-identical to upstream; `baremetal/diag/build.py` verifies the full SHA-256 values before every
build. The QR encoder needs `memset`, `memmove`, `abs` and `assert`, which the freestanding runtime supplies
(`include/`, `lib.c`). The encoder only builds symbols in RAM buffers owned by the runtime; it performs no I/O.
