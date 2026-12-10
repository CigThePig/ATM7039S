# Linux source patches

The Part 2 reference image set (`l2-2fcc3f8ea0bac`, profile B and the embedded kernel of profiles R/L0) is built from **unmodified** upstream Linux v6.12 (`adc218676eef25575469234709c2d87185ca223a`); `linux/build-lock.json` lists no patch and must keep listing none.

| Patch | Used by | Purpose | Pinned in |
|---|---|---|---|
| [0001-atm7039s-boot-checkpoints.patch](0001-atm7039s-boot-checkpoints.patch) | profiles L1 and L2 only (`CONFIG_ATM7039S_BOOT_CHECKPOINTS=y`, `linux/part3/l1-kernel.config`) | boot checkpoint markers CP4-CP7 on the framebuffer and CRC-protected slots in the A7DR record; inert without the `atm7039s,boot-checkpoints` DT node | `linux/part3/lock.json` (SHA-256) |
| [0002-atm7039s-smp.patch](0002-atm7039s-smp.patch) | `linux/part3/bench/build_bench.py --with-smp` | Four-core candidate with a dedicated ATM7039S CPU enable method and the v6.12 SPS helper available in a PM-off kernel | `linux/build-lock.json` pins upstream v6.12; [SMP config](../part3/smp.config) and [DT](../part3/dts/atm7039s-rg35xx-smp.dts) |
| [0003-atm7039s-smp-startup-report.patch](0003-atm7039s-smp-startup-report.patch) | after 0002, in `build_bench.py --with-smp` and the L0-SMP suite profile | OBS-015 correction: the ROM's own WFE marker in the mailbox is no longer refused as "busy", one core's failure no longer cancels the others, an acknowledged domain held in reset is released, and every mailbox write is read back. Per-core startup stage, result and registers in the kernel log and `/sys/kernel/atm7039s_smp/report` | inputs of the bench and native manifests (SHA-256) |

The patch is applied by `tools/part3_build.py` to a separate clone of the pinned source; the Part 2 checkout stays clean. Review notes and validation: [reports/recovery-and-instrumented-linux.md](../../reports/recovery-and-instrumented-linux.md) §9.

The opt-in SMP build adds the SCU and Cortex-A9 private timer. The existing Owl timer supplies the calibration reference. ARMv7 Linux provides cache setup, secondary entry and GIC IPIs. The private timer, cross-core cache coherency and inherited ROM wait loop require on-device confirmation. The optional build emits a kernel and DT for offline development and leaves the tested CPU0 package and recovery route available. [Source comparison](../../reports/linux-compatibility.md#related-owl-ports) · [CI offline build and linked ARM checks](https://github.com/CigThePig/ATM7039S/actions/runs/48267955643/artifacts/16265967551)
