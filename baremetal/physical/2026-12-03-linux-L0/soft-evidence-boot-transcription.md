# OBS-007 supplement: photographic boot-log reconstruction (soft evidence)

Date of physical run: 2026-12-03. Related primary record: [OBS-007](README.md).

**Evidence grade: supplementary / soft evidence.** Owner supplied ten additional stills (21180.jpg, 21182.jpg, 21184.jpg, 21186.jpg, 21188.jpg, 21190.jpg, 21192.jpg, 21194.jpg, 21198.jpg, 21204.jpg) from the already recorded L0 run. ChatGPT, Claude and Gemini separately attempted transcription; their outputs were compared with one another and the tested source. These are correlated readings of the same imagery, not three independent hardware observations. The stills contain motion/scrolling overlap, inherited or ghosted text, reflections and low-resolution characters. No raw serial log, full video, or byte-exact dmesg is supplied by this supplement. Raw stills are not published here, consistent with the primary record's privacy policy.

This addendum qualifies the primary record's statement that CP9 was not literally visible in the **original** five stills: the new frames appear to show both the kernel CP9 message and userspace CP9 banner. They corroborate, but do not replace or independently requalify, the already established Linux boot and userspace PASS. All shutdown, recovery, cold-start anomaly and execution-authorization dispositions remain unchanged. No additional run is claimed or authorized.

## Reconstructed pre-kernel banner (source-assisted)

The following is reconstructed from fragments in 21180.jpg, the existing artifact record and the exact tested [recovery source, lines 1687–1702](https://github.com/CigThePig/ATM7039S/blob/6de7576e3c8b5ccffa17294cb0b3e995878f93a2/baremetal/recovery/main.c#L1687-L1702). It is not a claim that every character is independently readable in the still.

```text
R3: STARTING LINUX
profile L0  Linux l2-2fcc3f8ea0bac  zImage at 00018000

Linux owns the CPU from now on; the recovery stage is gone.
Kernel text replaces this screen when the framebuffer console starts.

If this screen stays unchanged for 2 minutes the boot has stalled:
photograph it, then hold POWER about 10 s (PMIC reset). The recovery
stage starts again; release the button and let it power off.
```

Historic on-screen instructions only; not a new execution authorization.

## Reconstructed visible kernel console

All timestamps below are provisional photographic readings (not measured wall time or a complete boot trace). Even agreement among models does not validate exact digits. Line wrapping normalized, duplicates omitted. Question marks denote unresolved readings; bracketed alternatives are editorial, not literal kernel text.

```text
[0.000310] printk: legacy console [tty0] enabled
[0.000729] Calibrating delay loop... 1196.85 BogoMIPS (lpj=5984256)
[0.040244] CPU: Testing write buffer coherency: ok
[0.040347] Spectre V2: workarounds disabled by configuration
[0.040379] pid_max: default: 32768 minimum: 301
[0.040527] Mount-cache hash table entries: 1024 (order: 0, 4096 bytes, linear)
[0.040594] Mountpoint-cache hash table entries: 1024 (order: 0, 4096 bytes, linear)
[0.090462] Setting up static identity map for 0x8240 - 0x827c
[0.100526] Memory: 254576K?/262144K available (1561K? kernel code, 460K rwdata,
           172K rodata, 144K init, 177K bss, [7188K or 7168K?] reserved, 0K cma-reserved)
[0.101104 or 0.101184?] devtmpfs: initialized
[0.102361] VFP support v0.3: implementor 41 architecture 3 part 30 variant 9 rev 4
[0.102600] clocksource: jiffies: mask: 0xffffffff max_cycles: 0xffffffff,
           max_idle_ns: 19112604462750000? ns
[0.102677] futex hash table entries: 256 (order: -1, 3072 bytes, linear)
[0.103311] DMA: preallocated 256 KiB pool for atomic coherent allocations
[0.105801 or 0.105881?] clocksource: Switched to clocksource timer
[0.125507] Unpacking initramfs...
[0.126070] workingset: timestamp_bits=30 max_order=16 bucket_order=0
[0.133893] simple-framebuffer fc00000.framebuffer: preferring "memory-region" over "reg" property
[0.134055] simple-framebuffer fc00000.framebuffer: framebuffer at 0xfc00000, 0x12c000 bytes
[0.134119] simple-framebuffer fc00000.framebuffer: format=a8r8g8b8, mode=640x480x32, linelength=2560
[0.135370] Freeing initrd memory: 32K
[0.142966] Console: switching to colour frame buffer device 80x30
[0.156160] simple-framebuffer fc00000.framebuffer: fb0: simplefb registered!
[0.167025] clk: Not disabling unused clocks
[0.173443] Freeing unused kernel image (initmem) memory: 144K
[0.179505 or 0.179585?] Kernel memory protection not selected by kernel config.
[0.185672] Run /init as init process
[0.191676]   with arguments:
[0.197536]     /init
[0.203193]   with environment:
[0.208770]     HOME=/
[0.214194]     TERM=linux
[0.219491]     allenS500=1
[0.224600]     boot_dev=sd2
[0.231486] atm7039s-init: ATM7039S-USERSPACE-OK (CP9) profile L0/L1 build i3-afdaf22d24dc8
```

The approximate 0.186 s /init launch and 0.231 s CP9 suggest a ~46 ms interval on the kernel clock, not an independently measured latency, performance qualification or whole-device startup time.

## Userspace diagnostic report (reconstructed)

From frames 21184–21204, with exact identities corroborated by the existing artifact record and banner wording by [tested init.c](https://github.com/CigThePig/ATM7039S/blob/6de7576e3c8b5ccffa17294cb0b3e995878f93a2/linux/initramfs/part3/init.c#L930-L975).

```text
==== ATM7039S-USERSPACE-OK (CP9) ====
ATM7039S part 3 /init, profile L0/L1, init build i3-afdaf22d24dc8
EXPERIMENTAL - NOT approved for physical execution without owner approval of this build
kernel build identity: l2-2fcc3f8ea0bac
kernel: Linux version 6.12.0-atm7039s-exp (atm7039s@reproducible) (Ubuntu clang
  version 18.1.3 (1ubuntu1), Ubuntu LLD 18.1.3) #l2-2fcc3f8ea0bac
  Sun Nov 17 22:15:08? UTC 2024
command line: console=ttyS3 console=tty0 clk_ignore_unused rdinit=/init loglevel=8
  panic=0 androidboot.dvfslevel=0x705x allenS500=1 androidboot.bootdev=sd boot_dev=sd2
machine compatible: anbernic,rg35xx-atm7039s actions,atm7039s
cpu: processor     : 0
model name         : ARMv7 Processor rev 1 (v7l)
BogoMIPS           : 1196.85
Features           : half thumb fastmult vfp edsp neon vfpv3 tls vfpd32
CPU implementer    : 0x41
CPU architecture   : 7
CPU variant        : 0x4
CPU part           : 0xc09
CPU revision       : 1

Hardware           : Generic DT based system
Revision           : 0000
Serial             : 0000000000000000
memory: MemTotal:     255132 kB
MemFree:              253492 kB
MemAvailable:         250492 kB
Buffers:                   0 kB
Cached:
clocksource: timer
clockevent: owl_tick
framebuffer: 640x480 mmap ok
```

## Reconciliation and limits

- Kernel ID is **l2-2fcc3f8ea0bac** (lowercase L, not numeral 1); init ID is **i3-afdaf22d24dc8** (lowercase I, not numeral 1). These are source/artifact-assisted resolutions of ambiguous glyphs, not independent authentication of every character from photographs. The printed description is "part 3". The shared L0/L1 userspace banner does not mean L1 ran.
- Framebuffer physical base is **0x0fc00000**, not 0xfc000000 (one transcription added a zero). Confirmed by [tested device tree](https://github.com/CigThePig/ATM7039S/blob/6de7576e3c8b5ccffa17294cb0b3e995878f93a2/linux/dts/atm7039s-rg35xx.dts#L38-L79) and OBS-007. Size 0x12c000 = 1,228,800 bytes = 640 x 480 x 4; stride 2560. This is inherited scanout, not independent Linux display initialization.
- Early reserved-memory total and several timestamps remain unresolved; do not use these exact numbers for memory-carveout accounting or timing assertions. The device tree documents framebuffer and kinfo reservations; the aggregate kernel reserved figure cannot simply be attributed to those or to U-Boot. The later MemTotal, MemFree and MemAvailable values match the prior record (249.15, 247.55, 244.62 MiB).
- Blank Cached field is consistent with the 120-byte cap on /proc/meminfo in tested init.c; not evidence of memory failure. Build timestamp is embedded metadata, not the physical run date.
- SD2 is a boot-device path/argument, not evidence of SD partition 2 or modern Linux MMC operation. Userspace comes from initramfs. CPU identification is consistent with Cortex-A9 r4p1 and CPU0-only configuration; BogoMIPS is not a frequency measurement. Listed CPU features and coherent DMA pool allocation do not individually qualify those functions or DMA transfers.
- No panic/oops is visible in this subset; absence throughout the run is not established. The last supplementary still ends at the framebuffer report, not at the actual end of execution. Primary OBS-007 records three advancing heartbeats and CP11 failure; the observed automatic shutdown failed, containment and recovery succeeded. No shutdown fix, extra test run, or approval is implied.

## Follow-up diagnostic design ideas (not implemented or qualified)

Consider persistent paged reports, bounded complete kernel log capture in RAM, structured QR export with artifact identity and integrity checks, explicit complete memory fields, and a reviewed framebuffer transition/clearing strategy. These are future design candidates, not changes to the tested artifact. Keep machine-readable evidence and operator photographs distinct, and preserve safety/approval gates.
