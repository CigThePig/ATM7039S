# OpenOyster L0-SYSTEM (PR #16 Part 1)

**Physical update (OBS-016):** executed automated suite, read-only mounting/reference/protection and benchmark checks PASS; RTC and display fixes validated. Manual checks and writes not qualified.
See [physical record](../../baremetal/physical/2026-12-12-openoyster/README.md). Historical pre-test text below is retained for provenance.

L0-SYSTEM is the first integrated OpenOyster candidate. It combines the drivers that passed in L0-NATIVE (OBS-013) with the L0-PERIPH drivers (OBS-014). It boots a small Buildroot userspace and the `oyster` launcher. **It has not run on the handheld.** The package and its approval request are inactive. `baremetal/card.py` refuses L0-SYSTEM until a later part issues an exact request.

L0-NATIVE, L0-PERIPH and L0-SMP stay separate, isolated profiles. In Part 1 their boot files matched the OBS-013–015 hashes byte for byte. Part 2 changes them on purpose: the suite (`suite.c`) gains BLOCKED results, wrapping, a fixed title bar, RTC enumeration and JSON export, so every suite `ramdisk.img` is new; L0-PERIPH gains `CONFIG_RTC_INTF_SYSFS` (OBS-014); L0-SMP gains the 0003 startup fix (OBS-015). The L0-NATIVE kernel is still byte-identical. The OBS-013–015 packages remain the physical reference (hashes in `evidence/observations.json`); the rebuilt ones need new approval requests.

[L0-USB](usb/README.md) is L0-SYSTEM plus USB device mode and the read-only `oyster-link` diagnostics link. [L0-MEDIA](media/README.md) is L0-USB plus audio playback, a page-flip framebuffer and SDL 1.2 workloads (Part 3; built on L0-USB since PR #17).

## Composition

| Layer | Content |
| --- | --- |
| Kernel | Linux v6.12 (pinned), patches 0004–0009 without SMP, `system.config` merged after base + input + native + periph. Adds block/MMC, MSDOS/EFI partitions, VFAT, ext4, squashfs, read-only loop, tracefs. Part 3 adds `COMPAT_32BIT_TIME`: musl uses the 32-bit time syscalls whenever a value fits, so without it `sleep`, `usleep()`, SDL delays and short timed waits returned ENOSYS immediately (found by the L0-MEDIA guest trial). Off: SMP, sound, USB, network, swap, regulators, power-off, onkey, `/dev/mem`, TF1 bench. |
| DT | `atm7039s-rg35xx-l0-system.dts` = L0-PERIPH + the L0-NATIVE `mmc2` node (identical, `atm7039s,read-only`), audio and USB glue deleted, PMIC without IRQ, SIRQ disabled. `build_system.py` checks the exact diff from PERIPH and reviews overlapping register windows and shared IRQs. Only two overlaps are allowed: the gamepad clock-gate read and the TWD CMU reads. |
| Userspace | Buildroot 2026.02.3 LTS (`userspace-lock.json`), musl, GCC 14, Cortex-A9 NEON/VFPv3 EABIhf Thumb-2, `BR2_REPRODUCIBLE`. BusyBox has no mkfs, fdisk, swap, devmem or I²C write applets. `build_userspace.py` checks the ABI of every ELF. |
| Initramfs | `initramfs.json` selects init, BusyBox, musl, launcher, storage tool, evtest, strace, util-linux readers, dumpe2fs, fsck.fat (check only), CPU/memory benchmarks and the existing suite. Write-capable tools are forbidden and checked. Budget: 12 MiB compressed (24 MiB INITRD window). |
| Dev filesystem | Every userspace package (htop, stress-ng, fio, pv, util-linux and e2fsprogs readers, …) as `openoyster/devfs.squashfs` on the card. It is loop-mounted read-only at `/media/devfs` and run by `oyster-dev`. The post-build script deletes format, repair, discard, partitioning, swap and RTC-write programs. |
| Launcher | `oyster` (framebuffer + evdev, gamepad only): applications (built-in and card `*.app`), files/storage, system monitor, brightness (not saved), hardware diagnostics, system information, exit and recovery. L1+R1 held for 2 s stops a graphical child. |

## Storage policy

`oyster-storage scan` mounts each partition at `/media/<name>` with `ro,nosuid,nodev,noatime`. ext4 also gets `noload`, so the journal is never replayed. Writable block devices are first set read-only with `BLKROSET`. Loop devices (the Koriki root image `boot/batocera`, `devfs.squashfs`) are created read-only. `CONFIG_BLK_DEV_WRITE_MOUNTED=n`. On the handheld the owl-mmc host also refuses writes (`atm7039s,read-only`).

`verify` hashes files against `reference.sha256`, which comes from the Koriki v1.0 records minus the files the package replaces, and against any `openoyster/*.sha256` on the card. `rotest` checks the read-only flags, `EROFS` on create and a refused rw remount. Mounted devices refuse a write open (`EBUSY`). An unmounted read-only device can still be opened for writing, because Linux allows the open. Its writes fail in `blkdev_write_iter()` with `EPERM`, and rotest shows this with a zero-length write, which carries no data. `bench` runs O_DIRECT sequential and random reads.

### Write support and persistent rootfs (investigated, not enabled)

The read-only host property and `BLKROSET` are the safety boundary. Writes would need all of the following first: SD write commands qualified on the native host (CMD24/25, busy detection, DMA-to-device on SD2), a dedicated partition on an owner-supplied spare card, and a power-loss policy. The experimental SD-root path requires both the `openoyster/switch-root` card marker and the `oyster.experimental_sd_root=1` boot argument. It stages duplicate mounts and keeps the initramfs intact if staging fails. The final BusyBox PID 1 handoff is irreversible. The owner package boots the initramfs and can mount the optional development tools read-only inside it.

## Evidence

| Class | What | Result |
| --- | --- | --- |
| Build | Kernel config/symbol/string checks, DT diff, resource review, initramfs split, budget, ABI of all 103 target ELFs (ARMv7, VFPv3, NEONv1, hard-float, musl) | PASS; initramfs 2.18 MiB compressed (4.0 MiB unpacked, 361 entries), devfs 3.9 MiB |
| Synthetic | `tests/test_system_profile.py`: policy, split, resource review with a negative control, operator refusal/install/restore | PASS |
| Emulation | `tests/system_guest.py` (QEMU virt, SDHCI SD image): the launcher on every page, partition discovery, FAT/ext4/squashfs mounts, verify with a deliberate mismatch, rotest, bench, card app, devfs stress-ng, suite launch + L1+R1 stop. Controls: an unsafe card app that tries rw/default mounts and `dd` must fail; a dirty ext4 (`needs_recovery`) must stay dirty; the image hash must be unchanged after every trial. Also covered: no card, corrupted file, experimental switch-root and fallback with a missing opt-in or missing squashfs. | PASS: card, corrupted (`VERIFY FAIL bad=1`), nocard, switchroot. 4 MiB used after boot of 249 MiB |
| Physical | none | not tested |

QEMU (8.2, TCG) sometimes leaves the idle guest asleep during the O_DIRECT read benchmark: no console output, timers and sdhci-pci completions are not delivered, and a single host-side event (a monitor or qtest query) resumes it, after which the benchmark finishes normally. This was reproduced locally in about one run in six and was the cause of a CI failure on the first Part 2 run. The harness now sends a read-only qtest query after 5 s of console silence (`Guest.wait(kick=...)`), counted as `emulator_wakeup_queries` in the result. A genuinely hung guest still fails, and every marker keeps its timeout.

QEMU does not model the owl-mmc host, CMU, DMA or the panel. The guest establishes userspace and policy behaviour, not driver behaviour on the target. Known physical issues: RTC FAIL (OBS-014) has a software cause, the missing RTC sysfs interface, fixed in `periph.config` (Part 2) and not yet re-tested; display timing PARTIAL (OBS-014) is explained offline in Part 3 (wrong DT pixel clock, see [native README](../part3/native/README.md)), not yet re-tested; SMP FAIL (OBS-015) is addressed only in the separate L0-SMP profile (0003), not yet re-tested.

## Limitations

- No owner test yet. The approval request is `not-issued`.
- `card.py` installs the boot files but does not yet copy `openoyster/` card content. Copy it manually to a spare card for now.
- `oyster-koriki` (runs the Koriki glibc BusyBox through its own loader) needs the real Koriki image and is not exercised offline.
- In switch-root mode the initramfs suite and reference manifest are not visible (devfs has neither).
- SDL2 is deferred: there is no DRM/KMS or fbdev-accelerated path. The launcher draws to `/dev/fb0` directly. SDL 1.2 (fbcon) runs in L0-MEDIA.
- Userspace headers are 6.12.91 against a 6.12.0 kernel. Only the stable ABI is used.
- Two clean userspace builds have not yet been compared. `BR2_REPRODUCIBLE` is set, and the kernel, DT and package steps are deterministic given the userspace outputs.
- The Buildroot tarball is checked by SHA-256 (from its `.sign` file). The PGP signature is not checked.

## Reproduction

```sh
python tools/linux_build.py fetch
python linux/system/build_userspace.py --out build/userspace
python linux/system/build_system.py --userspace build/userspace --out build/system \
  --oracle research/adb/computational/gamepad-v1.json \
  --predictions research/adb/computational/evidence/tf1-datapath.json
ATM7039S_SYSTEM_OUTPUT=build/system python -m unittest tests.test_system_profile
python linux/system/tests/system_guest.py --zip build/system/ATM7039S-OPENOYSTER-SYSTEM.zip \
  --oracle research/adb/computational/gamepad-v1.json \
  --kernel build/system/kernel-guest-system/arch/arm/boot/zImage --out build/system/guest
```

The guest needs `mtools`, `dosfstools`, `fdisk`, `e2fsprogs`, `device-tree-compiler` and `qemu-system-arm`.
