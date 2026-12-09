# First Linux boot readiness review

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

> Historical pre-OBS-007 review. See [the physical result](../baremetal/physical/2026-12-03-linux-L0/README.md) and [current Part 7 disposition](l0-shutdown-diagnostic-verification.md) for subsequent evidence and the active diagnostic handoff.

**GO for the owner-approved L0 experiment, starting with the no-input control.** The [exact request](../baremetal/recovery/approval-request-l0.json) is inactive and requires owner confirmation. L0 has no physical Linux observations. OBS-006 completed the defined PB-1 qualification from INERT HALT. The first L0 run is the no-input control on the exact composite. The next run, if the control passes, permits a fresh POWER press and release to hand off to Linux. See the [operator guide](../baremetal/recovery/L0-PHYSICAL-TEST-GUIDE.md).

## Correction

The previous Linux termination sequence read SYS_CTL2 before checking the PMIC identity. Its wait could exit on a failed read, a failed bus check or exhaustion and still proceed to the shutdown writes. The corrected sequence checks the inherited I2C1 gate, controller enable and divider, then reads SADDR and requires `0x00ca`. Only then does it sample SYS_CTL2. A successful read with bit 15 clear is the release prerequisite. Bits 2, 13 and 14 are pending flags. A failed read, loss of bus prerequisites or a held key at the deadline leaves the three PMIC configuration registers untouched by termination.

The release wait samples at 100 ms intervals with a 10-second monotonic limit and at most 100 samples even if the userspace clock does not progress. The pinned transport retains both its per-transfer timeout and poll cap. The time limits assume Linux continues to schedule the process and MMIO completes. The corrected code checks the bus again before each shutdown operation. The existing EN_S1 and ONOFF_LONG wake prerequisites, masks, read-backs and ordered SYS_CTL0 → SYS_CTL3 → SYS_CTL1 sequence remain in place. SYS_CTL1 clears EN_S1 once and has no read-back because it requests power removal. If the device remains on, PID 1 reports a failure and sleeps without sending another PMIC command.

An allowed I2C controller write previously returned silently if the physical page could not be mapped. Its next status read used the same page and would also fault, so a false successful PMIC transfer through that path was not demonstrated. A failed mapping now latches `probe_fault.kind` immediately and further controller writes in that transaction are suppressed. Successful volatile accesses are ordered by ARM barriers. Each transport transaction resets the latch on entry. The live bus prerequisites are checked with Linux's own reads because the pinned transport caches its bus result. A read transaction still uses controller writes to initiate I2C, which is distinct from writing a PMIC configuration register. A successful mmap cannot ensure a hung peripheral returns or that a later data abort will be reported to userspace as an ordinary error.

Profile 0 admits the original board and SoC from complete NUL-delimited DT compatible tokens. Its MMIO allowlist is limited to I2C1 and the single CMU gate register. L0 and L1 share the corrected binary. L2 shares the termination source and retains its diagnostic inventory. L1, L2 and the direct Part 2 image are outside the L0 test.

## Artifact and recovery provenance

Verified package `p3-66fd95f3f73d0`, recovery `r3-96e78a2cbcf8a` / `rcv-diag-2`, Linux `6.12.0-atm7039s-exp` / `l2-2fcc3f8ea0bac`, userspace `i3-afdaf22d24dc8`. The executable correction is [6de7576e3c8b5ccffa17294cb0b3e995878f93a2](https://github.com/CigThePig/ATM7039S/commit/6de7576e3c8b5ccffa17294cb0b3e995878f93a2). The local build used Ubuntu clang 18.1.3 (1ubuntu1), LLD 18.1.3 and DTC 1.7.0. The [previous Part 3 CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/46876667903/artifacts/15603896078) is the byte comparison baseline. The [corrected build workflow](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534) passed all eight jobs. The [L0 CI artifact](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534/artifacts/15643293796) was downloaded and checked independently against the local build and the previous CI baseline.

| Boot file | Bytes | Previous SHA-256 | Corrected SHA-256 | Changed? | Explanation |
| --- | ---: | --- | --- | --- | --- | --- |
| `uImage` | 1,126,216 | `4ab50f6e50b59c27a9bd533746833f6ec6356f3852ab092128f82bf18521f785` | `4ab50f6e50b59c27a9bd533746833f6ec6356f3852ab092128f82bf18521f785` | No | Same L0 descriptor, recovery and zImage |
| `ramdisk.img` | 30,623 | `1d772e5c87c7872f03963a07de74068dcd00a5a7e967236defe50ea7ffd74fa1` | `32d105b7ba67e411d5a38fe19984acba8bac4a0f491606060de8e07a678c9a78` | Yes | Corrected /init and resulting archive and image checksums |
| `kernel.dtb` | 1,717 | `790d968c1ce3d844cf581e4f0a7c4dc34c8d6aafa4a0252f5f65e64655ae2e0b` | `790d968c1ce3d844cf581e4f0a7c4dc34c8d6aafa4a0252f5f65e64655ae2e0b` | No | Same CPU0-only L0 tree |
| `uEnv.txt` | 206 | `a6ccc69c41275fe0ca9d5daa3ea730460caee67904d79c1b9784a8d5e34665c1` | `a6ccc69c41275fe0ca9d5daa3ea730460caee67904d79c1b9784a8d5e34665c1` | No | Same load addresses and boot arguments |

The measured legacy header and payload CRCs were `eab62b80` / `ff647010` for uImage and `3e12129a` / `7c4112a2` for the ramdisk. The L0 descriptor and zImage CRCs checked independently. The embedded zImage is byte-identical to the Part 2 zImage, SHA-256 `f38157ee29f97d217123515d06b9f440898d618fc2239474df15a2c1c7ed8f98`. The extracted embedded Linux configuration matches the Part 2 compiled configuration. The Part 2 artifact's vmlinux, inflated Image and decompressor ELF also passed the existing reference comparison.

The physically tested [RQ2 package](https://github.com/CigThePig/ATM7039S/actions/runs/46876667903/artifacts/15600314660) has recovery-only uImage SHA-256 `867f2fcba4961e647690cd8f7e0b634e99b4b09325c4ec7649659d5b8b1df27e`. Its patched body matches the rebuilt Part 3 R body byte for byte. Their legacy image name and corresponding header CRC differ. The unpatched R stage is also byte-identical. Both profiles use the same unchanged recovery sources. The R and L0 builds emitted identical object files for the PMIC, timer, console, library, FDT, entry and CP15 stub code. The profile-specific main object differs. Profile compilation selects the inert halt for R or the validated Linux handoff for L0. The L0 binary and complete L0 composite match the previous reviewed L0 exactly. This preserves the basis for OBS-006. The L0 no-input control checks the physical path through that exact composite.

## Compiled hardware and memory review

- The extracted configuration and compiled DTB enable CPU0, GIC, Owl timer and simplefb. SMP is disabled. The Part 2 DT validator's four-CPU assertions apply to the reference topology. The L0 audit replaced those two assertions with the stricter single Cortex-A9 node at MPIDR index 0. The remaining DT policy checks passed, including the MMIO regions, fixed clock and framebuffer reservation.
- The existing GIC driver initializes the CPU interface and distributor. The Owl timer driver uses T0 as clocksource and T1 for events, with the existing SPI 11 and nominal 24 MHz reference. Timer gate and oscillator settings are inherited. The DT has no programmable clock, reset, regulator, pinctrl or power-domain controller. RAM begins with inherited DRAM configuration. The display engine continues its inherited scanout of the reserved framebuffer. Linux writes pixels through simplefb and leaves panel and display power sequencing to the inherited setup.
- The kernel has no enabled block, SD/MMC, MTD or storage controller path and loads no modules. USB and networking are disabled. The initramfs contains only `/init`, `/dev/console`, `/dev/null` and directories for `/dev`, `/proc`, `/sys`, `/run` and `/tmp`. The static ARM executable uses framebuffer and console access, volatile filesystems, procfs/sysfs reads, kernel log messages and the reviewed I2C/PMIC path. L2 export and record operations are absent. RAM-backed filesystems, framebuffer pixels and kernel logs are volatile. The Windows tool replaces four boot files using verified backups and temporary replacement names. Its raw-region checks are read-only.
- The compiled configuration and DT expose no CPU/DDR voltage, PLL, clock-frequency, charger, regulator, battery/thermal, display-power or hardware power-domain control path for L0. The explicit PMIC shutdown sequence is the electrical exception. Prior observations recorded four idle DMA start registers and active inherited display scanout. Comprehensive DMA quiescence remains unestablished.

The measured composite placement validator passed using the downloaded CI files. Ranges below are half-open.

| Region | Start | End |
| --- | --- | --- |
| Recovery executable | `0x00008000` | `0x000172e0` |
| Embedded zImage | `0x00018000` | `0x0011af08` |
| In-place decompressor BSS and stack | `0x0011af08` | `0x0011bf20` |
| Relocated decompressor, stack and allocator | `0x00265c00` | `0x00379a78` |
| Inflated kernel | `0x00008000` | `0x00265360` |
| Kernel BSS | `0x00265360` | `0x00291968` |
| Recovery RAM | `0x00800000` | `0x00c00000` |
| Initramfs gzip payload | `0x02000000` | `0x0200775f` |
| DTB and U-Boot growth window | `0x03800000` | `0x038036b5` |
| Inherited boot records | `0x0fb00000` | `0x0fc00000` |
| Framebuffer | `0x0fc00000` | `0x0fd2c000` |

The decompressor restarts at `0x00265c1c`. Relocation precedes inflation, and the relocated region is dead before the kernel clears overlapping BSS. After handoff the recovery executable and work RAM are no longer live. Recovery can only run again after a reset and a successful fresh U-Boot load.

## Verification results

| Verification | Result |
| --- | --- |
| [GitHub Actions](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534) | 8/8 jobs passed on the artifact source. The Part 3 job reproduced 44 files byte for byte, passed the isolated profile tests and passed four generic ARM cases. |
| [Downloaded Part 3 artifact](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534/artifacts/15643293796) | All four L0 files matched the pinned local build and the audited package identity. Independent legacy and descriptor CRC, embedded kernel/configuration, DTB policy, initramfs and measured placement checks passed. L1 and L2 were rebuilt with the shared correction. Across R, L0, L1 and L2, only the bundled ramdisk files changed. The R qualification package installs only uImage. Both offline controls matched their previous files. |
| [Downloaded Part 2](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534/artifacts/15640327617) and [RQ2](https://github.com/CigThePig/ATM7039S/actions/runs/46942735534/artifacts/15640489541) artifacts | Part 2 matched the committed reference. The RQ2 uImage matched the physically tested file byte for byte. The local build reused the earlier verified Part 2 compilation. |
| Linux and operator tests | 22 passed locally, including 23 failure-injection and boundary cases against the compiled host shutdown path, exact approval checks and simulated four-file restoration. |
| Firmware-backed execution | 9/9 branches passed using a fresh verified Koriki replay. L0 reached `init_IRQ`, stopping before actual GIC access. L2 reached the expected unmodelled MMIO boundary in S0. |
| Generic ARM emulation | 4/4 local cases passed with the simulated PMIC. The local runner used QMP over stdio because UNIX sockets were unavailable. |
| Research validation | Quick passed (771 tests reported, 60 skipped). Affected passed (618 tests reported, 95 skipped) with recovery emulation isolated in the targeted suite, as CI does. The initial combined run hit a shared Python inventory import collision during recovery setup. The separate local recovery run was interrupted during the legacy confirmation suite. The CI run completed the isolated recovery suite. |
| Deferred | Full historical campaign outside the affected plan. Physical L0, physical power-off from Linux and recovery after Linux remain to be observed. |

## Residual risks for the first experiment

The table assesses risks for the reviewed files with battery power and the spare card. The physical hardware still determines the outcome.

| Failure | Principal consequence and irreversible risk | Prevention, recovery and remaining limit | Blocks attempt? |
| --- | --- | --- | --- |
| Before framebuffer console | Silent early software stall. No specific irreversible mechanism identified. | Exact reference kernel, measured relocation, inherited scanout. Film R3 or black screen, wait two minutes unchanged, then use one bounded hardware reset. R3 only establishes that recovery reached the jump. | No |
| Incorrect GIC setup | Interrupt loss or storm and a possible hang. Direct irreversible damage is not expected from the reviewed GIC access. | One reviewed GIC node and CPU0. Use the bounded reset on a stall. The firmware model stops before first GIC access. | No |
| Incorrect Owl timer or interrupt delivery | A stall, wrong timekeeping or skipped deadlines. Extended powered operation is possible until recovery. | Dedicated timer block with inherited gate and nominal oscillator. Film timer counts and heartbeat timing. Hardware reset uses the PMIC rather than Linux timekeeping. The board-specific timer remains physically untested in Linux. | No |
| Kernel hangs before userspace | On-board automatic Linux shutdown is unavailable. Principal impact is a software stall. | Minimal kernel and no persistent storage path. Record the final frame, then attempt the bounded hardware reset. The reset has been demonstrated from INERT HALT. | No |
| Linux-side PMIC transfer fails | Device can remain on. Earlier successful preparation writes may have changed shutdown bits, without a final EN_S1 clear. No additional electrical changes are intended. | Identity, verified release, live prerequisites, read-back and one attempt. Film the failure and follow recovery. An ARM data abort, stuck bus or PMIC hardware fault can prevent an orderly failure message. | No |
| OBS-005 shutdown failure recurs | Recovery or Linux may stop before EN_S1 and stay on. Unresolved PMIC state or bus behavior remains consequential. | Preserve failure screen. Make one bounded reset attempt, then stop if the system does not recover. Seven later RQ2 shutdowns and a post-Koriki control establish repeatability under those conditions. The cause of `SYS_CTL3 42A0>42A0` is open. | No, provided the exact composite's no-input control passes |
| Different state after Linux and reset | The hardware reset may fail to restore a bootable state or end powered operation. This uncertainty has physical consequences. | Bounded driver scope, unchanged recovery and a single reset attempt. Stop if the expected recovery screen and default shutdown do not return. The demonstrated INERT HALT reset does not cover arbitrary Linux-created states. | No |
| Failure before recovery runs | Recovery cannot intervene. Likely boot-media or early firmware failure, with no independent power-off in L0. | Verified spare card, original loader and raw checks, no-input control before Linux. End the session on any unexpected boot, restart or physical abnormality. Wait for confirmed power-off before card handling. | Blocks progression from the control to Linux if observed |

The previous observations support the recovery route and POWER-key interpretation. They do not establish the absolute timer rate, prove power removal from a dark screen alone or resolve the intermittent shutdown cause. The OBS-006 record still lacks the supplementary installation log. Existing observations and the earlier verified restoration record support the defined qualification.
