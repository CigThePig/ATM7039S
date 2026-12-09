# TF1 SD2 read-only diagnostic

This opt-in Linux profile runs one test on the original ATM7039S RG35XX. The [operator guide](../../../baremetal/recovery/L0-TF1-PHYSICAL-TEST-GUIDE.md) covers the exact Windows preparation, one boot and restoration.

The [PR #13 evidence](https://github.com/CigThePig/ATM7039S/blob/e4bf2ae7d04d7bdecad57cceb7e4b5d861974ed8/adb_research/computational/sd2-cpu-fifo.md) traces the first stock ACMD51 and CMD17 to DMAC channel 0, request 4 and source `0xb0238028`. OBS-003 records the same channel mode `0x00080804`, gate/reset released, and SPS word `0x00113301` with both DMA power-enable and acknowledge set under the related S500 field definitions. Stock passed through the same DEVPLL state (`0x1164`) and used `SD2CLK=0x10c` and SD_CTL delay byte `0xff` before discovery. The code checks the inherited DMA power, gates, resets and pad bits before MMIO on either engine. It programs only the SD2 reset and stock identification divider. No power-domain control or global clock programming is needed. [OBS-003 register values](../../../baremetal/physical/2026-12-01/diag2-register-values.txt)

The upstream S500 DMA engine uses linked descriptors and its own IRQ and power-domain providers. Their ATM7039S behavior is unresolved. This build uses the evidenced direct channel 0 path, watches its START bit clear, and separately requires a fresh SD2 transfer-end IRQ on SPI 44. The single DMA destination uses Linux's coherent allocation and a 32-bit low-DDR bus address. Both stride registers are zero and descriptor/chaining mode is off. The driver checks the programmed descriptor words before arming. The whole page is poisoned before each request, and the tail must remain unchanged. The page stays assigned to the diagnostic until reboot. Timeouts mask the SD2 interrupt and stop channel 0. If SD2 is still busy, the test holds only SD2 in reset. [Upstream Owl DMA](https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/drivers/dma/owl-dma.c#L500-L579) · [Related S500 register manual](https://gzhls.at/blob/ldb/9/a/e/c/e8dd47a7e48102d05772a88a11c09fc5d86e.pdf#page=116)

The only SD operations are initial clocks, CMD0, CMD8, CMD55/ACMD41, CMD2, CMD3, CMD9, CMD7, CMD13, CMD55/ACMD51 and CMD17. CMD2 and CMD9 read card metadata. CMD0 resets protocol state, ACMD41 negotiates voltage compatibility without switching the rail, CMD3 assigns an RCA, and CMD7 selects the card. The test requires block-addressed SDHC/SDXC, stays in 1-bit legacy signaling and does not scan partitions. It avoids all write, erase, discard, bus-width, speed and voltage-switch commands. The kernel binds a private driver to one SD2 DT node, has no MMC, block layer or direct memory device, and the initramfs contains only the console and a PID 1 that prints and waits.

The [oracle](oracle.json) is the first sector of the already catalogued Koriki early region at byte 2097664. Offline verification uses the complete pinned image and compares both adjacent LBAs, and reverses the bytes within each 32-bit word. A Windows preparation check reads the expected sector and the adjacent sectors from the same raw boot-region buffer it already reads. It stops before installation if the result differs. The FAT files installed by the tool begin in a different region of the disk.

Stock MMIO replay establishes which instructions configured the channel and clock. Its SD and DMA behavior is modeled. In particular, its DMA model is insensitive to BSEL and cannot establish PIO behavior or verify modern Linux IRQ delivery, DMA coherency or the new controller state at handoff. The physical test establishes those only for this board, this card and this single low-rate transaction path.

## Physical result and verified package

The [single-sector trial (OBS-011)](../../../baremetal/physical/2026-12-06-linux-L0-gamepad-and-tf1/README.md#obs-011-tf1-read-only-sd-card-read) passed discovery, SD2 IRQ and DMA completion, and failed the CMD17 sector digest. [L0-BENCH (OBS-012)](../../../baremetal/physical/2026-12-07-linux-L0-bench/README.md) subsequently recorded a correct read without SCR and corrupted reads after SCR.

The exact package is `p3-tf1-937fad1fdd24d` from source `6f5f2ff1fed627e7650e48d8fdfae382af0678e2`. The saved and retrieved ZIP matched SHA-256 `45527fe5ba2755bf7aa04afd9c543c8321eabbe229537068393c22558e3f38ea`. [Archive and boot-file hashes](../../../baremetal/recovery/approval-request-l0-tf1.json) · [Source CI](https://github.com/CigThePig/ATM7039S/actions/runs/47672864427)

Original Koriki instructions accepted all four packaged boot files and reached Linux `init_IRQ` under the model. The actual kernel linked into that ZIP passed the nominal path and 13 synthetic fault controls. The controls include failed discovery, SD and DMA timeouts, CRC and R1 errors, stale DMA data, a write beyond the requested DMA span, both adjacent sectors, and byte reversal. The packaged config, linked symbols, DT and three initramfs entries were checked independently of the test-device model. The downloaded ZIP passed the prepare and restore fixture. Its extracted ARM PID 1 printed the expected lines under QEMU user emulation. [Machine-readable evidence](../../../evidence/linux/part3-tf1.json)

## Reproduction

Use a clean checkout of the package's source revision and the original graphical test ZIP. The builder verifies the baseline ZIP and U-Boot image hashes, copies the tested L0 executable region, and replaces its fixed-size descriptor with the new kernel's identity, length and digest. Linux is built from the commit in `linux/build-lock.json`. The package manifest records the actual compiler, linker and device-tree compiler versions.

```sh
python tools/linux_build.py fetch
python linux/part3/tf1/build_tf1.py --baseline /path/to/atm7039s-L0-INPUT-GFX-opt-in.zip --out build/l0-tf1
python linux/part3/tf1/verify_tf1.py build/l0-tf1/kernel/vmlinux /path/to/koriki-v1.0.img
python linux/part3/tf1/verify_operator.py build/l0-tf1/ATM7039S-L0-TF1.zip \
  build/l0-tf1/approval-request-l0-tf1.json /path/to/koriki-v1.0.img
```

The operator fixture routes the same CLI arguments as the Windows launcher into `card.py`. The raw sample and the four original FAT files come from the pinned image, with disk discovery and the raw-device read substituted by the fixture. It exercises archive and boot-file verification, refusal of an altered sector, refusal to skip the raw check, installation and restoration. The Windows CI job separately exercises the real Command Prompt dispatch with an absent ZIP, which stops before reading a disk.
