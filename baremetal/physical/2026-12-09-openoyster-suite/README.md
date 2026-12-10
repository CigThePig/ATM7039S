# OpenOyster suite physical trial (2026-12-09)

Three separate owner-operated boots on the original RG35XX, all reaching the diagnostic interface. Tested source `9477bc67c02d42acf763c1dfc3274d494b6bcf48`, suite `p3-suite-f24d1815121fc`, recovery `r3-96e78a2cbcf8a`, suite ZIP SHA-256 `c4fcf281d82b0a87ab70705d601a931622f3adb00e4c30d568e613ed2a6efa24`. [Exact CI](https://github.com/CigThePig/ATM7039S/actions/runs/48396775770) · [tested artifact](https://github.com/CigThePig/ATM7039S/actions/runs/48396775770/artifacts/16333395184) · [procedure](../../recovery/L0-SUITE-PHYSICAL-TEST-GUIDE.md). This is a closeout record, not approval of any future experiment. No hardware code changed after the test.

| Profile | Kernel | Userspace | Local confirmation / restore (EST) |
| --- | --- | --- | --- |
| L0-NATIVE | `kn-9127bd50d3fc0` | `os-9092d137037c2` | 18:57:16 / 19:04:32 |
| L0-PERIPH | `kn-871a3c46d75b2` | `os-8494584cf1537` | 19:05:56 / 19:15:36 |
| L0-SMP | `kn-6bf908375a9fb` | `os-0bb4310d12c6e` | 19:16:10 / 19:23:41 |

## OBS-013 L0-NATIVE

**PASS**: 10 PASS, 0 FAIL, 0 PARTIAL, 0 INCONCLUSIVE. Native CMU inherited rates, 16 DMA memcpy transfers, card discovery/SCR, read-only enforcement, both sectors, 1.7 MiB multiblock catalogue matches, three repeated 1 MiB catalogue matches, PMIC revision over native I2C, drivers and kernel log passed. Multiblock details show early-region.bin at offset 2097664, length 1048064, chunk 65536; u-boot.uimage at offset 3145728, length 726396, chunk 262144. The displayed SHA-256 prefixes match the catalogue. Repeated early-region reads used chunks 4096, 32768 and 262144, with 3/3 matches. Both detail pages show runs 2. This qualifies the sampled read-only post-SCR Linux block-device path on this unit, overcoming the earlier observed data mismatch in OBS-011/012 without proving the exact earlier failure mechanism. No write, filesystem, throughput or extended reliability claim.

## OBS-014 L0-PERIPH

**PARTIAL**: Automatic results: 8 PASS, 1 FAIL (no RTC device), 1 PARTIAL (LCDC timing differs), 0 INCONCLUSIVE. Manual screen check PASS: owner saw eight bars in order, one flip and restore, zero latch timeouts/underflows. CMU, DMA, PWM register-level brightness, temperature, soft watchdog, ADC, drivers and kernel log passed. The display details show 16534 us measured versus 17720 us expected (~60.48 versus 56.43 Hz), and the manual test shows 16545 us, one flip, one restoration, no latch timeout, no underflow. The manual test was performed despite the partial mode result (guide had conditioned it on PASS); the screen reports owner saw all eight bars in order. Reconcile inherited LCDC register/timing assumptions before changing them. The RTC test looks specifically for rtc0/name; driver binding PASS and ADC PASS do not prove the RTC hardware works. Check class enumeration/registration and diagnostics first. No separate owner brightness observation was supplied; PASS means PWM follows brightness at the driver level.

## OBS-015 L0-SMP

**FAIL for four-core startup; CPU0 boot PASS**. Booted to UI with CPU0 only (possible 4, online mask/list 0). 1 PASS (drivers), 5 FAIL (CPU online, per-CPU execution, coherency, timers/IPIs, parallel compute), 1 PARTIAL (kernel errors), 0 INCONCLUSIVE. CPU0 worker ran, CPU1–3 missing; 100000/400000 atomic adds, 1/16000 ring handoffs, 0 payload errors. The failures downstream of CPU availability are not independent demonstrations of defects. Since the UI was reached rather than the armed launch timeout panic, inspect earlier startup prerequisites and capture kernel error detail first (hypothesis, not established). Do not change coherency/timer code solely on this evidence.

## Recovery and evidence limits

For each session, confirmation and prepare records match the same package, source, kernel/init and four installed hashes, and restore's outgoing hashes match the installation. All three restores report restored, with the four original Koriki boot files matching their catalogue, boot.scr absent, and early-region, U-Boot and SFVD raw checks PASS. NATIVE and SMP also passed the pre-install LBA 4097 check. The owner reports all tests ran and Koriki boots successfully afterward; no independent shutdown video or separate Koriki shutdown confirmation supplied. These checks cover sampled boot regions, not every sector. TF2, charger state and board revision were not independently recorded. Functional outcomes above are separate from recovery and restoration; no general safety or reliability guarantee. No runtime kernel log or raw SD payload was supplied.

| Profile | uImage SHA-256 | ramdisk.img SHA-256 | kernel.dtb SHA-256 |
| --- | --- | --- | --- |
| L0-NATIVE | `84d4340e0cdbba8616d88830e12307640c1819fcb022f5e578019ba76424924d` | `1cfd8e4bb34e8d5b18d8099196a02f5668c6c639a58e30cb11cead9b3a69b2f2` | `46ba7e200200c35f8f17865f282b7a5b7704658f0344090766ff03f8fafc955f` |
| L0-PERIPH | `5a8569305a7d8d79e2a458c77610ab1682cd3c8e7b833a5117d7a0e1eea46b49` | `0ae600ad79ba9456207401569f1bdda0d3d1cad733398c531522b432c835c504` | `aab2b764a306f5c4470f7cac64f392480f7e737bf4adf4ed9f1a1d15db5473ee` |
| L0-SMP | `b95e1850261d774b7cdf4e85a6e59145d3a1e9b7e93579d3838658a05ec8c2ab` | `a87a0b46ace3c55f5496669da96a2c4269e24efd6d485fc35eb0ced0c90d286c` | `614c592f5bde1e560c1ad1456f3c1dd0a2a4350994fbdca711cec2022c537fb0` |

Shared uEnv.txt SHA-256: `a6ccc69c41275fe0ca9d5daa3ea730460caee67904d79c1b9784a8d5e34665c1`.

Host logs:
- L0-NATIVE: `session-confirmation-20261209-185716-413755.json`, `prepare-20261209-185716-714029.json`, `restore-20261209-190432-057580.json`.
- L0-PERIPH: `session-confirmation-20261209-190556-351743.json`, `prepare-20261209-190556-689049.json`, `restore-20261209-191536-220797.json`.
- L0-SMP: `session-confirmation-20261209-191610-016433.json`, `prepare-20261209-191610-338727.json`, `restore-20261209-192341-346638.json`.

Original supplied attachments remain private (archive includes stock firmware backup bytes and host metadata). SHA-256 of `card-data(6).zip`: `4910bd4213f729592c49d6adfde9d5930cc942b7b988cc94bafdbdf6d830c5aa`.

| Photograph | SHA-256 |
| --- | --- |
| `21392.jpg` | `6f822942ed645f0adc8ce79499b4f2d99c7368c681161af422dac5538dc75cef` |
| `21395.jpg` | `31958642c46fb1d9497e7c06527f81be045ca7d11671b62fc17122e3109cba11` |
| `21396.jpg` | `0d3f7ca0a348f74a6241f7af82c77102df407fcfa61c664f28bb8ceb8938efd2` |
| `21397.jpg` | `f9d7e98456c2d9ed48ad293f23237288f61ed1a0b99eb031dd4a3da9c97936cb` |
| `21399.jpg` | `a51ea3290bbf1d1c459b1faee9ff41a7b4538bb7997c4b819f8f5b1de46f9227` |
| `21406.jpg` | `fe32f3877e811476af8a3186b5dc443c77b236767e834b888557d5492508f09b` |
| `21407.jpg` | `0dd95e3a3db7e40a2ec220966368d2bd6dff29848f4c45bc8071275185` |
| `21408.jpg` | `91ae1f6ada9da08a6723ab006ecf434d49ed0d0125c8ab53cd3520472fe50192` |
| `21409.jpg` | `9a5cff6bc256c6b75a68de2b76894dab8b6d8efee1d1e60d27ff356f2e4623a0` |
| `21410.jpg` | `95fa1d68a8bf0b96ecf8bff684f955108ac8e64441a3e83bf50ad9084201c959` |

## Next development

Preserve the verified CPU0 read-only baseline; qualify read-only filesystem mounting, then separately reviewed writes; integrate working drivers in a bounded profile when appropriate. Isolate SMP and RTC investigation; reconcile display timing with inherited mode; improve diagnostics and gate downstream SMP tests on online CPUs. USB debugging and audio remain separate, disabled experiments. No unchanged repeat is needed for this closeout.
