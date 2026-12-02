# Linux source patches

The Part 2 reference image set (`l2-2fcc3f8ea0bac`, profile B and the embedded kernel of profiles R/L0) is built from **unmodified** upstream Linux v6.12 (`adc218676eef25575469234709c2d87185ca223a`); `linux/build-lock.json` lists no patch and must keep listing none.

| Patch | Used by | Purpose | Pinned in |
|---|---|---|---|
| [0001-atm7039s-boot-checkpoints.patch](0001-atm7039s-boot-checkpoints.patch) | profiles L1 and L2 only (`CONFIG_ATM7039S_BOOT_CHECKPOINTS=y`, `linux/part3/l1-kernel.config`) | boot checkpoint markers CP4-CP7 on the framebuffer and CRC-protected slots in the A7DR record; inert without the `atm7039s,boot-checkpoints` DT node | `linux/part3/lock.json` (SHA-256) |

The patch is applied by `tools/part3_build.py` to a separate clone of the pinned source; the Part 2 checkout stays clean. Review notes and validation: [reports/pr12-recovery-and-instrumented-linux.md](../../reports/pr12-recovery-and-instrumented-linux.md) §9.
