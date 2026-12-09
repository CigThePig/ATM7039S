# L0 hardware safety and readiness

Historical report from [PR #12](https://github.com/CigThePig/ATM7039S/pull/12). See the [current Linux baseline](../linux/README.md).

## Access review

| Area | Change | Verification |
| --- | --- | --- |
| CMU gate, I2C CTL and CLKDIV | Same prerequisite reads and ordering, values also recorded | Gate must be verified open before reading I2C registers |
| I2C STAT, FIFOSTAT, CMD | Four observer reads per completed or NACKed transaction except the final SYS_CTL1 write. Timeouts have the pre-command reads and original polls | Within the existing I2C window. Source drivers read these status registers in their respective transfer paths. No new consuming RXDAT access |
| I2C writes | CTL, DATCNT, TXDAT, CMD and existing FIFO error cleanup are unchanged | Same pinned diag-2 object and Linux writer allowlist. No new reset, mode, clock or pinmux operation |
| PMIC writes | Same SYS_CTL0, SYS_CTL3 and SYS_CTL1 masks and sequence | Read-back on the first two, no retry, no EN_S1 when SYS_CTL3 verification fails |
| Display | Failure-only payload via the existing framebuffer device and console mode ioctl. Clearing confined to mapped 640×480, stride 2560 | Frame buffer used only after terminal failure. No native display initialization |
| Storage | None added | Logs and diagnostic data in RAM, optical output only |

The source audit supports observing CMD/STAT/FIFOSTAT. It does not give the controller a physical completion guarantee. A wrong completion could still return stale bytes. The candidate makes this observable when controller evidence conflicts and leaves the existing fail-closed register comparison in control. Additional sampling can perturb timing. The capsule does not retry or proceed when an existing prerequisite fails. If the CPU receives a fatal external abort, it may stop before diagnostics can be drawn.

The L0 stage and composite are checked against the OBS-007 reference. Unchanged recovery code needs no new **standalone RQ2 qualification** if the exact composite uImage matches and the Part 7 no-input control passes. The no-input control remains a checkpoint because the ramdisk changes and because OBS-007 observed intermittent startup. The previous ten-second POWER reset establishes recovery from the particular captured Linux failure. New hangs, unusual electrical behavior or uncertain power state remain reasons to end the experiment.

## Historical Part 6 readiness gate

Under the Part 6 framework, engineering GO required both independently reproducible boot files and a verified downloadable artifact, with successful firmware-backed and generic controls. At that point the procedure was NO-GO. The proposed GO was for the exact Part 7 diagnostic-only package and remains subject to fresh local owner approval after review. Repeated SYS_CTL3 failures, loss of recovery, anomalous handoff, or a single uncertain power event end the experiment. L1 and L2 remain outside the physical procedure.

Part 8 supersedes this historical gate with the [current Part 7 disposition](l0-shutdown-diagnostic-verification.md). The original hardware review and stop conditions still apply to the exact Part 7 trial. The separate Part 7 pinned CI build was subsequently verified against all four original boot files.
