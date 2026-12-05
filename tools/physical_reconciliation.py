#!/usr/bin/env python3
"""Builders for evidence/hardware/*.json (PR #12 part 1). Called by ``tools/physical_evidence.py generate``.

Computed fields (values, masks, bit lists, sample order, region digests, the offline DTB/boot-code reconstruction)
come from the committed capture and expectation files. Interpretations (writers, field names, classification,
priority) are curated in INTERPRETATIONS below; each names its evidence. The firmware-backed attribution that
supports some of them was produced with tools/linux_uboot_acceptance.py and is summarised in
evidence/hardware/firmware-attribution.json (no firmware bytes).
"""
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import fdt_tool  # noqa: E402
import physical_evidence as pe  # noqa: E402

OUT = ROOT / 'evidence' / 'hardware'
SOURCE_CAPTURE = 'baremetal/physical/2026-12-01/raw/capture.bin'

CLASSIFICATIONS = ('confirmed-model-defect', 'confirmed-hardware-generated-state', 'incomplete-reset-state-assumption',
                   'timing-dependent-difference', 'diagnostic-induced-difference', 'source-supported-interpretation',
                   'unresolved-hardware-semantics')
PRIORITIES = ('blocks-initial-linux-boot', 'early-boot-safety', 'diagnostic-reliability', 'later-linux-drivers',
              'independent-bootloader', 'currently-nonessential')

# Section-level relevance (refined per discrepancy below).
LINUX_RELEVANCE = {
    'cpu': 'entry contract (evidence/linux/arm-entry-compliance.json)', 'mpcore': 'SMP disabled; SCU untouched',
    'gic': 'GIC re-initialised by Linux', 'timers': 'Owl T0/T1 owned by Linux; others untouched',
    'watchdog': 'not used', 'cmu': 'untouched (no clock controller); matters to a later clk driver',
    'sps': 'untouched; matters to a later power-domain driver', 'gpio': 'untouched; matters to a later pinctrl driver',
    'pinmux': 'untouched; matters to a later pinctrl driver', 'dram': 'must stay untouched',
    'display': 'scanout must persist for simplefb; registers untouched', 'storage': 'DMA quiescence at entry; no driver',
    'uart': 'no driver (pads unverified)', 'i2c': 'no driver; precondition for a reviewed userspace PMIC power-down',
    'l2c': 'PL310 untouched (inherited disabled)', 'pmic': 'untouched; termination design input',
    'ram': 'DTB/kinfo inputs', 'sram': 'not RAM for Linux; not mapped'}
BOOTLOADER_RELEVANCE = {
    'dram': 'final controller/PHY state: target end state, not a training sequence', 'cmu': 'clock/reset end state',
    'gpio': 'pad state and board strap', 'pinmux': 'pin multiplexing end state', 'pmic': 'PMIC configuration end state',
    'sram': 'loader/Boot-ROM SRAM contract', 'display': 'display init end state for a splash screen',
    'cpu': 'handoff CP15 state to reproduce', 'storage': 'SD2 controller end state'}

INTERPRETATIONS = {
    'cmu.sd2clk': dict(
        fields='bits 4:0 PRESD2 divider (n+1), bit 8 SD2_CLK_2X /128, bit 9 parent select (vendor clocktree-atm7059.c divbit_PRESD2_CLK, selbit_PRESD2_CLK; upstream owl-s500.c sd2_clk factor table)',
        writers='U-Boot MMC set-clock at linked 0x5024e30 (read) / 0x5024e40 (write, SD2 path when sl == 2): value = (divider - 1) | parent bits (firmware-backed attribution, 2 writes before checkpoint I)',
        explanation='Both values select the same parent (bit 9 clear) with divider 6 (model) versus 12 (physical): the physical SD2 card clock was half the modelled one at the last set-clock call. The divider is computed from the requested card clock, so the difference most likely follows the card: the physical spare card and the modelled backing card need not negotiate the same speed. Not established which input differed.',
        classification='unresolved-hardware-semantics', confidence='low (mechanism known, cause of the different request not established)',
        linux_priority='currently-nonessential', linux_note='No MMC driver in the first experiment; a later owl-mmc port programs its own rate.',
        bootloader_note='An independent bootloader must choose its own SD clock; this end state is card-dependent, not a constant.',
        model_correction='none (no causal evidence for a specific change)', research='deferred: compare with the card registers when MMC work starts'),
    'cmu.devclken0': dict(
        fields='bit 2 NOR, bit 4 NANDC, bit 28 SHARESRAM module clock enables (vendor clocktree-atm7059.c enablebit_MODULE_*; upstream owl-s500.c nand_clk gate bit 4)',
        writers='No U-Boot runtime write sets these bits (attribution: reads only after relocation); the model starts from an all-zero seed plus loader/U-Boot writes',
        explanation='Physically the NOR, NAND and shared-SRAM clocks are on. They are not set by any executed loader or U-Boot instruction in the model, so they come from the reset value or the Boot ROM (which probes boot media and is not emulated). Consistent with the NAND-pad pull state (gpio.pad_pullctl2) and NAND DQS pins.',
        classification='incomplete-reset-state-assumption', confidence='medium (writer absent in executed firmware; reset vs Boot ROM not separable)',
        linux_priority='later-linux-drivers', linux_note='First kernel has no clock controller. A later clk driver with unused-clock gating would switch off SHARESRAM/NAND/NOR; SHARESRAM must be checked before allowing that.',
        bootloader_note='Boot-ROM/reset clock state an independent loader inherits; not to be copied blindly.',
        model_correction='deferred: replace the zero seed only with a measured reset value (needs a ROM-entry observation)', research='deferred'),
    'cmu.devclken1': dict(
        fields='bit 10 SPI0 module clock enable (vendor clocktree-atm7059.c enablebit_MODULE_SPI0; upstream spi0_clk gate)',
        writers='No executed loader/U-Boot write sets it (attribution)',
        explanation='SPI0 clock enabled physically but by no modelled instruction: reset value or Boot ROM (SPI NOR boot-media probe is a plausible ROM action).',
        classification='incomplete-reset-state-assumption', confidence='medium',
        linux_priority='currently-nonessential', linux_note='No SPI driver.', bootloader_note='inherited Boot-ROM state',
        model_correction='deferred (as devclken0)', research='deferred'),
    'cmu.devrst0': dict(
        fields='module reset deasserts, 1 = running (vendor clocktree-atm7059.c resetbit_MODULE_*; upstream owl-s500 reset map). Physical: every defined module out of reset except bit 22 GPU3D; bits 31:28 read as 1',
        writers='Loader/U-Boot set only DMAC, DDR, SD0, DE, LCD, SD2, DSI bits in the model (0x795); attribution shows runtime reads only',
        explanation='The model treats every bit no instruction wrote as 0 (held in reset). Physically almost all modules are already released, so the reset value (or the Boot ROM) leaves them running; only the GPU stays in reset.',
        classification='incomplete-reset-state-assumption', confidence='high for the model mechanism; reset vs ROM origin unresolved',
        linux_priority='later-linux-drivers', linux_note='No reset controller in the first kernel. Many blocks are out of reset at entry, so DMA quiescence cannot be inferred from reset state; a later reset driver must not assume the 0x795 picture.',
        bootloader_note='Reset release state at handoff.', model_correction='deferred (needs a reset-value observation)', research='deferred'),
    'cmu.devrst1': dict(
        fields='bit 20 ETHERNET reset (vendor resetbit_MODULE_ETHERNET). Physical: everything released except Ethernet',
        writers='Model value 0x8006 = UART3, HDMI, TVOUT bits from loader/U-Boot writes',
        explanation='Same mechanism as devrst0: unwritten bits are 0 in the model, 1 on the hardware; Ethernet (absent on this board) remains in reset.',
        classification='incomplete-reset-state-assumption', confidence='high (mechanism)', linux_priority='currently-nonessential',
        linux_note='No reset controller.', bootloader_note='Reset release state at handoff.',
        model_correction='deferred', research='deferred'),
    'gpio.c_outen': dict(
        fields='bit 6 = GPIOC6 output enable (vendor regs_map-atm7039.h; gpio 70)',
        writers='U-Boot board-variant probe at linked 0x5025e5c: get_value(70) via gpio ops +8 (0x5021b10); strap low -> prints "-----a7039" and calls gpio ops +4 (0x5021ae0) with (70, 0), i.e. direction-output, whose bank-C RMW is at 0x5021874..0x5021888; strap high -> sets GD flag 0x100000 and prints "-----s500" (later bootarg allenS500=1)',
        explanation='The PR #10 runtime models the GPIOC6 strap low, so U-Boot takes the a7039 branch and drives C6 as an output. The physical unit took the s500 branch (allenS500=1 in its DTB, also in OBS-001), so C6 stayed an input. Fully explained by the executed instructions and the modelled input level.',
        classification='confirmed-model-defect', confidence='high (instruction path traced; consistent with the DTB token and OBS-001)',
        linux_priority='later-linux-drivers', linux_note='GPIO untouched in the first kernel. A later pinctrl/GPIO driver must leave GPIOC6 as an input (board strap).',
        bootloader_note='GPIOC6 is a board-variant strap read once by U-Boot; this unit reads high.',
        model_correction='proposed, not applied: a strap-high scenario input. Changing the reference model alters all 51 committed relocation/runtime identities and requires a full campaign; deferred to a versioned evidence change',
        research='done for Part 1'),
    'gpio.c_inen': dict(
        fields='bit 6 = GPIOC6 input enable',
        writers='direction-input RMW at linked 0x5021728..0x502173c (sets INEN bit, clears OUTEN bit) before the strap read; the strap-low branch then clears INEN again (0x5021874..0x502187c)',
        explanation='Same cause as gpio.c_outen: with the strap high, U-Boot never reverts C6 to an output, so INEN bit 6 remains set physically.',
        classification='confirmed-model-defect', confidence='high', linux_priority='later-linux-drivers',
        linux_note='as gpio.c_outen', bootloader_note='as gpio.c_outen', model_correction='as gpio.c_outen', research='done for Part 1'),
    'gpio.mfp_ctl1': dict(
        fields='bits 28:26 KS_IN3/KS_OUT0/KS_OUT1 mux 0 -> 1 (JTAG / UART5 / JTAG) and bits 25:23 KS_OUT2 mux 0 -> 4 (UART5) per vendor pinctrl_data-atm7059.c mfp1_28_26_* and mfp1_25_23',
        writers='Read at linked 0x5000b28 under the declared reset hypothesis MFP_CTL1; no executed write changes bits 28:23',
        explanation='The keypad-scan pins are multiplexed to JTAG/UART5 physically. No modelled instruction sets that, and the model\'s reset hypothesis has these fields zero: a reset-value (or Boot-ROM) difference.',
        classification='incomplete-reset-state-assumption', confidence='medium (field names from the vendor table; S500 equivalence not assumed)',
        linux_priority='later-linux-drivers', linux_note='Pinctrl untouched in the first kernel. Relevant to a later input (keypad) driver and potentially to JTAG access.',
        bootloader_note='Possible JTAG/UART5 exposure on keypad pins at handoff: worth a separate review.',
        model_correction='deferred: the reset hypothesis may be revised only with a ROM-entry or reset-value observation', research='deferred'),
    'gpio.mfp_ctl3': dict(
        fields='bit 30 CLKO_25M pad function (0 reserved, 1 CLKO_25M output) per vendor pinctrl_data-atm7059.c mfp3_30',
        writers='no executed write sets bit 30 (reads at 0x500086c, 0x500221c, 0x5021d80, 0x5024bd4)',
        explanation='The 25 MHz clock-output function is selected physically; consistent with gpio.pad_pullctl1 bit 0 (CLKO_25M pull). Reset value or Boot ROM.',
        classification='incomplete-reset-state-assumption', confidence='medium', linux_priority='currently-nonessential',
        linux_note='Untouched.', bootloader_note='inherited pad function', model_correction='deferred', research='deferred'),
    'gpio.pad_pullctl1': dict(
        fields='bit 0 CLKO_25M pull-up (upstream pinctrl-s500.c PAD_PULLCTL_CONF(CLKO_25M, 1, 0, 1))',
        writers='U-Boot RMW at 0x5024b20..0x5024b2c and 0x5024be0..0x5024be8 preserves bit 0',
        explanation='Read-modify-writes preserve bit 0, so it reflects the value before U-Boot: reset/Boot-ROM state, matching gpio.mfp_ctl3.',
        classification='incomplete-reset-state-assumption', confidence='medium', linux_priority='currently-nonessential',
        linux_note='Untouched.', bootloader_note='inherited pad pull', model_correction='deferred', research='deferred'),
    'gpio.pad_pullctl2': dict(
        fields='bits 4:3 DNAND_DQS pull = 2, bits 6:5 DNAND_DQSN pull = 2 (upstream pinctrl-s500.c widths); bits 10:9 I2C1 pulls equal in both',
        writers='U-Boot RMW at 0x5021e80..0x5021e98 (I2C pulls) and 0x5024bec..0x5024bf8 preserve bits 6:3',
        explanation='NAND DQS/DQSN pulls configured before U-Boot; with the NAND clock enabled (cmu.devclken0 bit 4) this matches a Boot-ROM NAND probe, though the ROM is not executed here.',
        classification='incomplete-reset-state-assumption', confidence='medium', linux_priority='currently-nonessential',
        linux_note='Untouched.', bootloader_note='Boot-ROM pad state', model_correction='deferred', research='deferred'),
    'gpio.debug_oen0': dict(
        fields='bit 29 of DEBUG_OEN0 (0xb01b0094; debug-port output enable, name from the vendor register map with uncertainty)',
        writers='Early U-Boot at linked 0x50008c4 stores 0x20000000 and immediately reads it back at 0x50008c8 (value unused); the same routine sets CMU_DIGITALDEBUG = 0x8000002d (physical value equal)',
        explanation='The store is executed (the matching CMU_DIGITALDEBUG value is present physically), yet the register reads 0. Either bit 29 is not readable (write-only / reads as status) or a later unmodelled writer cleared it. Not established.',
        classification='unresolved-hardware-semantics', confidence='low', linux_priority='currently-nonessential',
        linux_note='Debug-port mux only; untouched.', bootloader_note='Readback semantics of the debug mux registers are unknown.',
        model_correction='none', research='deferred'),
    'ddr.upctl_040': dict(
        fields='uPCTL MCMD bit 31 start_cmd (DesignWare uPCTL; RK3288 layout used for naming)',
        writers='Loader writes 0x80100001 at 0xb406899c and then polls until bit 31 clears (stock-ddr-timing hardware_reads: "MCMD start bit cleared (command done)")',
        explanation='Bit 31 is self-clearing; the executed loader itself waits for that. The U-Boot-era register file kept the written word, so the expectation shows the trigger bit.',
        classification='confirmed-hardware-generated-state', confidence='high (the firmware polls for exactly this transition)',
        linux_priority='currently-nonessential', linux_note='DDR untouched.', bootloader_note='Normal end state after a completed memory command.',
        model_correction='proposed for the expectation export: report written trigger bits as cleared after completion (no reference-evidence change)', research='done'),
    'ddr.upctl_044': dict(
        fields='uPCTL POWCTL bit 0 power_up_start',
        writers='Loader writes 1 at 0xb40681bc and waits on POWSTAT',
        explanation='Power-up start is a trigger that the controller clears when the sequence starts/completes (DesignWare uPCTL behaviour); the model register file keeps the written 1.',
        classification='confirmed-hardware-generated-state', confidence='medium (public DesignWare semantics; not separately traced)',
        linux_priority='currently-nonessential', linux_note='DDR untouched.', bootloader_note='trigger register; end state 0 is expected',
        model_correction='as ddr.upctl_040', research='done'),
    'ddr.publ_004': dict(
        fields='PUBL PIR: bit 0 INIT, bit 7 QSTRN (data training) trigger bits',
        writers='Loader writes 0x7f at 0xb4068700 and 0x81 at 0xb406879c, then polls PGSR',
        explanation='PIR trigger bits self-clear when the requested initialisation completes; the end state 0 is the completed state.',
        classification='confirmed-hardware-generated-state', confidence='medium', linux_priority='currently-nonessential',
        linux_note='DDR untouched.', bootloader_note='trigger register', model_correction='as ddr.upctl_040', research='done'),
    'ddr.publ_024': dict(
        fields='PUBL ACIOCR (AC I/O configuration); differing bits 13, 24, 25 (field names not established for this PHY revision)',
        writers='Loader writes 0x0bc03812 from bootloader.ini at 0xb4068320 (stock-ddr-timing final_pass)',
        explanation='Physical value lacks three bits of the INI-supplied word. Either a later unmodelled write (e.g. power-down control after training) or bits that read differently. Not established.',
        classification='unresolved-hardware-semantics', confidence='low', linux_priority='independent-bootloader',
        linux_note='DDR untouched.', bootloader_note='Needed before any independent DRAM initialisation; do not copy the end state as a configuration.',
        model_correction='none', research='deferred to independent-bootloader DRAM work'),
    'ddr.publ_240': dict(
        fields='PUBL DX2GCR (byte lane 2 general configuration), bit 0 DXEN',
        writers='Loader RMW "prev & ~0x1" at 0xb406862c from an unknown reset seed (model seed 0)',
        explanation='Physical 0x00090e80 equals the lanes-0/1 value 0x00090e81 with DXEN cleared: the reset value is 0x00090e81-like and the loader disables lanes 2/3 for the x16 bus. The model\'s zero seed lost the other bits.',
        classification='incomplete-reset-state-assumption', confidence='high', linux_priority='independent-bootloader',
        linux_note='DDR untouched.', bootloader_note='Gives a probable PUBL DXnGCR reset value; x16 configuration disables lanes 2/3.',
        model_correction='deferred: a measured reset seed would come from a ROM-entry observation', research='deferred'),
    'ddr.publ_280': dict(
        fields='PUBL DX3GCR, bit 0 DXEN', writers='as ddr.publ_240',
        explanation='as ddr.publ_240 (lane 3)', classification='incomplete-reset-state-assumption', confidence='high',
        linux_priority='independent-bootloader', linux_note='DDR untouched.', bootloader_note='as ddr.publ_240',
        model_correction='as ddr.publ_240', research='deferred'),
    'ddr.dmm_00': dict(
        fields='DMM +0x00; differing bit 11 (semantics unknown)',
        writers='Loader RMW from an unknown reset seed: |0x40000000 (0xb4068bb4), |0x08000000 (0xb4068c28), &~4 then |4 (0xb40673b0/0xb40673bc)',
        explanation='Every loader access is a read-modify-write, so bit 11 is the pre-loader value or a status bit; the model seed 0 cannot show it.',
        classification='incomplete-reset-state-assumption', confidence='medium (could also be hardware status)',
        linux_priority='independent-bootloader', linux_note='DDR untouched.', bootloader_note='DMM reset value / status bit',
        model_correction='deferred', research='deferred'),
    'ddr.dmm_24': dict(
        fields='DMM +0x24; bit 1 (semantics unknown)', writers='Loader writes 2 at 0xb4068bc0',
        explanation='Written 2, reads 0: a self-clearing command/handshake bit is plausible but not documented.',
        classification='unresolved-hardware-semantics', confidence='low', linux_priority='independent-bootloader',
        linux_note='DDR untouched.', bootloader_note='readback semantics unknown', model_correction='none', research='deferred'),
    'ddr.dmm_88': dict(
        fields='DMM +0x88; bit 0 (semantics unknown)', writers='Loader writes 1 at 0xb4068b80',
        explanation='Written 1, reads 0: as ddr.dmm_24.', classification='unresolved-hardware-semantics', confidence='low',
        linux_priority='independent-bootloader', linux_note='DDR untouched.', bootloader_note='readback semantics unknown',
        model_correction='none', research='deferred'),
    'de.r0100': dict(
        fields='DE PATH0_CTL: bit 28 path enable, bit 29 FCR (frame configuration request) per vendor de_atm7059.h DE_PATH_ENABLE_BIT/DE_PATH_FCR_BIT',
        writers='U-Boot writes PATH0_CTL at 0x501c894, 0x501c900 and ORs 0x30000000 at 0x501c90c',
        explanation='FCR latches the new configuration at the next frame and is cleared by the hardware: the vendor driver sets it (de_path_set_go) and polls it (de_path_fcr_get). Physical 0 = configuration applied; the path stays enabled (bit 28 set).',
        classification='confirmed-hardware-generated-state', confidence='high (vendor driver polls the bit)',
        linux_priority='diagnostic-reliability', linux_note='Confirms the inherited scanout configuration was committed and the path is enabled: simplefb relies on it. Linux must not write PATH0_CTL.',
        bootloader_note='Normal end state after a display commit.',
        model_correction='proposed for the expectation export: treat FCR as self-clearing (no reference-evidence change)', research='done'),
    'de.r0400': dict(
        fields='DE VIDEO0_CFG: bits 2:0 format (1 = ARGB/XRGB 32-bit), bits 7:4 contrast, 11:8 saturation, 19:12 lightness, 27:26 critical ctl, bit 29/27 config (vendor de_atm7059.h)',
        writers='U-Boot RMW at 0x501c6d4..0x501c730: clears 27:26 and 2:0, sets 0x28000000 and format 1; bits 19:4 preserved',
        explanation='Physical contrast 7, saturation 7, lightness 0x80 (neutral colour-space values) came from the register\'s prior (reset) content, which the model\'s VIDEO0_CFG reset hypothesis set to 0. Format field equal (1).',
        classification='incomplete-reset-state-assumption', confidence='high (RMW structure traced; values are the neutral CSC defaults)',
        linux_priority='diagnostic-reliability', linux_note='Format 1 = 32-bit ARGB/XRGB confirms the simple-framebuffer format; CSC is neutral, matching the correct colours of OBS-002.',
        bootloader_note='VIDEO0_CFG reset value for an independent splash implementation.',
        model_correction='deferred: revise the VIDEO0_CFG reset hypothesis only through a versioned evidence change', research='done'),
    'de.r1000': dict(
        fields='DE OUTPUT_CTL: bits 2:0 path-1 device, bits 6:4 path-2 device (vendor de_atm7059.h)',
        writers='U-Boot RMW at 0x501c3c4..0x501c3e0 changes only bits 2:0 (device 3) on this path (r5 == 0)',
        explanation='Bit 4 (path-2 device = 1) is preserved from the prior content: reset value, not a U-Boot write.',
        classification='incomplete-reset-state-assumption', confidence='high', linux_priority='currently-nonessential',
        linux_note='Untouched; path 1 drives the LCD in both.', bootloader_note='OUTPUT_CTL reset value',
        model_correction='deferred', research='done'),
    'i2c1.cmd': dict(
        fields='I2C CMD: bit 15 SECL/EXEC (self-clearing), 11 MSS, 10 SE, 9 NS, 8 DE, 7:5 SAS, 4 RBE, 3:1 AS, 0 SBE (upstream i2c-owl.c). 0x8f35 = combined register read with repeated start; 0x8c03 = address-only probe',
        writers='U-Boot PMIC driver: register reads write 0x8f35 at 0x5021f80/0x5022018; PMU probe 0x50220c0 writes 0x8c03 (called from the PMU-detection routine 0x50009b4)',
        explanation='Physical 0x0f35 and DATCNT 2 are a completed 2-byte stock register read (EXEC cleared by hardware). The model\'s I2C device (OwlI2C) also ends with a 2-byte read before checkpoint I (transaction 35, register 0x2e, CMD 0x8f35, DATCNT 2); the expectation instead took 0x8c03/0 from the runtime\'s generic register file, which the I2C device model does not update. The diag-2 runtime itself had made no I2C access when it sampled these registers (records 587-593 precede its first PMIC transfer).',
        classification='confirmed-model-defect', confidence='high (I2C device-model state at checkpoint I read directly: evidence/hardware/firmware-attribution.json)',
        linux_priority='diagnostic-reliability', linux_note='I2C1 idle after a completed read: the precondition the PR #11 power-down relied on also holds at Linux entry, as long as Linux has no I2C driver.',
        bootloader_note='Last PMIC transaction of the original boot chain is a read.',
        model_correction='proposed for the expectation export (baremetal/diag/handoff.py): take device-model registers (I2C, GPIO) from their models, not from the generic register file. Not applied in Part 1: it regenerates committed PR #11 expectations', research='done'),
    'i2c1.datcnt': dict(
        fields='I2C DATCNT: data byte count of the last transfer', writers='U-Boot writes 2 for each register read (0x5021f2c/0x5021fd0); the PMU probe writes 0 (0x50220b4)',
        explanation='As i2c1.cmd: physical 2 = last transfer was a 2-byte read, which the I2C device model also shows; the expectation used the stale generic register-file word.',
        classification='confirmed-model-defect', confidence='high (as i2c1.cmd)', linux_priority='diagnostic-reliability',
        linux_note='as i2c1.cmd', bootloader_note='as i2c1.cmd', model_correction='as i2c1.cmd', research='done'),
}


def bits(v):
    return [i for i in range(32) if v >> i & 1]


def decode(mid, v):
    """Field decodes for registers the Linux design depends on (interpretation, never replacing the raw value)."""
    d = {}
    if mid == 'cp15.sctlr':
        d = dict(M=v & 1, A=v >> 1 & 1, C=v >> 2 & 1, Z=v >> 11 & 1, I=v >> 12 & 1, V=v >> 13 & 1, TE=v >> 30 & 1)
    elif mid == 'entry.cpsr':
        d = dict(mode=f'{v & 0x1f:#x}', T=v >> 5 & 1, F=v >> 6 & 1, I=v >> 7 & 1, A=v >> 8 & 1, E=v >> 9 & 1)
    elif mid == 'cp15.midr':
        d = dict(implementer=f'{v >> 24:#x}', variant=v >> 20 & 0xf, part=f'{v >> 4 & 0xfff:#x}', revision=v & 0xf)
    elif mid == 'cp15.mpidr':
        d = dict(mp_format=v >> 31 & 1, uniprocessor=v >> 30 & 1, cpu_id=v & 3)
    elif mid == 'scu.config':
        d = dict(cpus=(v & 3) + 1, smp_cpus_mask=f'{v >> 4 & 0xf:#x}')
    elif mid == 'scu.ctrl':
        d = dict(scu_enable=v & 1)
    elif mid == 'gicd.typer':
        d = dict(lines=32 * ((v & 0x1f) + 1), cpus=(v >> 5 & 7) + 1, security_extensions=v >> 10 & 1)
    elif mid == 'l2c.ctrl':
        d = dict(l2_enable=v & 1)
    elif mid == 'l2c.aux_ctrl':
        d = dict(associativity_16way=v >> 16 & 1, way_size_code=v >> 17 & 7, round_robin=v >> 25 & 1)
    elif mid in ('l2c.tag_ram_ctrl', 'l2c.data_ram_ctrl'):
        d = dict(setup=(v & 7) + 1, read=(v >> 4 & 7) + 1, write=(v >> 8 & 7) + 1)
    elif mid in ('timer.t0_ctl', 'timer.t1_ctl'):
        d = dict(pending=v & 1, irq_enable=v >> 1 & 1, enable=v >> 2 & 1)
    elif mid == 'gtimer.ctrl':
        d = dict(timer_enable=v & 1)
    elif mid == 'de.r0400':
        d = dict(format=v & 7, contrast=v >> 4 & 0xf, saturation=v >> 8 & 0xf, lightness=v >> 12 & 0xff)
    elif mid == 'de.r0100':
        d = dict(path_enable=v >> 28 & 1, fcr=v >> 29 & 1)
    elif mid == 'pmic.sys_ctl2':
        d = dict(long_press_reset_enable=v >> 9 & 1, reset_time_code=v >> 7 & 3)
    return d


def confidence_of(m, cls):
    if m['kind'] == 'entry':
        return 'high (stored by the entry stub before any change)'
    if m['kind'] == 'blob':
        return 'high (CRC-32 and SHA-256 verified bytes)'
    if cls in ('expected-dynamic',):
        return 'medium (live value at its sample time; not static)'
    return 'high for the raw value; interpretation per field notes'


def snapshot(rows, ctx):
    p, inv, exp_t = ctx['parsed'], ctx['inventory'], ctx['expected']
    first, repeats = pe.initial_and_repeats(p)
    exp = {r['id']: r for r in exp_t['records'] if r['sample'] == 0}
    cls = {r['id']: r['cls'] for r in ctx['corrected']['rows']}
    entries = []
    for m in inv['measurements']:
        r = first[m['id']]
        e = exp.get(m['id'])
        width = m['width']
        ent = dict(id=f'OBS-003/{m["id"]}', measurement=m['id'], index=m['index'], subsystem=m['section'], name=m['name'],
                   kind=m['kind'], measurement_class=m['cls'],
                   address=f'{m["address"]:#010x}' if m.get('address') is not None else None,
                   cp15=m.get('access'), pmic_register=f'{m["pmic_reg"]:#04x}' if 'pmic_reg' in m else None,
                   width=width, raw=f'{r["raw"]:#010x}', status=r['status'],
                   sample=dict(order=r['order'], t0_ticks=r['t0'], stage=pe.stage_of(m),
                               repeats=[dict(sample=x['sample'], order=x['order'], raw=f'{x["raw"]:#010x}', t0_ticks=x['t0'])
                                        for x in repeats if x['id'] == m['id']]),
                   decoded=decode(m['id'], r['raw']),
                   expected=None if e is None else dict(value=e['value'], provenance=e['provenance']),
                   comparison=cls[m['id']], confidence=confidence_of(m, cls[m['id']]),
                   linux_relevance=LINUX_RELEVANCE.get(m['section'], ''),
                   bootloader_relevance=BOOTLOADER_RELEVANCE.get(m['section'], 'low'),
                   source=dict(capture=SOURCE_CAPTURE, record_order=r['order']))
        if m['kind'] == 'blob':
            b = next(x for x in p['blobs'] if x['id'] == m['id'])
            ent.update(raw=None, blob=dict(address=f'{b["address"]:#010x}', length=b['length'], sha256=b['sha256']))
            ent['note'] = 'record value is the blob length; bytes in the published raw/*.bin file'
        entries.append({k: v for k, v in ent.items() if v is not None})
    return dict(
        schema_version=1, id='atm7039s-physical-handoff-snapshot',
        classification='PHYSICAL observation (OBS-003) with model expectations attached for comparison only',
        scope='One original RG35XX handheld, board revision unrecorded, firmware Koriki v1.0 SD2, 2026-12-01. Not a complete or universal description of ATM7039S hardware.',
        provenance=dict(observation=pe.PINNED['observation'], capture=SOURCE_CAPTURE, capture_sha256=p['sha256'],
                        capture_id=p['capture_id'], build_id=p['build_id'], tested_revision=pe.PINNED['tested_revision'],
                        image_sha256=pe.PINNED['image_sha256'], inventory_tag=p['inventory_tag'],
                        expectation='baremetal/diag/expected-capture-tested.json (firmware-backed emulation, not physical)',
                        rebuild='tested revision rebuilt with clang 18.1.3 in PR #12 part 1: image SHA-256 and build id reproduced'),
        timing=dict(
            note='Only entry.* (GPRs, SP, LR, CPSR, SPSR, PC) are values at the exact payload entry. Banked registers were read in the entry stub right after. CP15 registers were read by C code before the payload changed any CP15 state (VBAR is changed only after). MMIO/PMIC values were sampled later, in stage order, by a runtime that had already drawn on the framebuffer and exported checkpoint A; they are not simultaneous with the entry.',
            stages=['payload-entry', 'entry-stub-banked', 'post-entry-c-runtime', 'post-entry-before-stage-a', 'stage-a',
                    'stage-b-after-checkpoint-a-export', 'pmic-capture-after-stage-b', 'after-pmic-capture'],
            timer='T0 ticks of the inherited Actions timer; absolute frequency NOT measured (24 MHz is nominal)',
            t0_start=p['t0_start'], t0_finish=p['t0_finish']),
        limitations=['single handheld; board revision unrecorded', 'timer frequency not physically measured',
                     'not all DMA masters observed at the exact handoff', 'final DRAM training registers do not give the training sequence',
                     'automatic power-off operator-confirmed, not instrumented', 'corrected diag-2 build d2-71e9623a67935 not physically tested',
                     'modern Linux not physically demonstrated', 'independent DRAM initialisation not physically demonstrated'],
        validation=[dict(check=r['check'], passed=r['passed']) for r in rows],
        counts=dict(entries=len(entries), repeat_samples=len(repeats), records=len(p['records'])),
        entries=entries)


def discrepancy_analysis(ctx):
    p, inv, exp_t = ctx['parsed'], ctx['inventory'], ctx['expected']
    first, _ = pe.initial_and_repeats(p)
    exp = {r['id']: r for r in exp_t['records'] if r['sample'] == 0}
    ms = {m['id']: m for m in inv['measurements']}
    out = []
    for mid in pe.PR11_UNEXPECTED:
        pv, ev = first[mid]['raw'], int(exp[mid]['value'], 16)
        x = pv ^ ev
        it = INTERPRETATIONS[mid]
        assert it['classification'] in CLASSIFICATIONS and it['linux_priority'] in PRIORITIES, mid
        out.append(dict(
            id=mid, register=ms[mid]['name'], address=f'{ms[mid]["address"]:#010x}', subsystem=ms[mid]['section'],
            physical=f'{pv:#010x}', expected=f'{ev:#010x}', expected_provenance=exp[mid]['provenance'],
            differing_mask=f'{x:#010x}', differing_bits=bits(x), set_only_physically=bits(pv & ~ev),
            set_only_in_model=bits(ev & ~pv), sample=dict(order=first[mid]['order'], stage=pe.stage_of(ms[mid]),
                                                          t0_ticks=first[mid]['t0']),
            **it))
    counts, prio = {}, {}
    for d in out:
        counts[d['classification']] = counts.get(d['classification'], 0) + 1
        prio[d['linux_priority']] = prio.get(d['linux_priority'], 0) + 1
    return dict(
        schema_version=1, id='atm7039s-physical-discrepancy-analysis',
        classification='Reconciliation of the 26 PR #11 unexpected differences (physical OBS-003 versus the firmware-backed expectation for build d2-7433e5718b802)',
        method='Values and masks computed from the capture and expectation; writers from executed-firmware attribution (tools/linux_uboot_acceptance.py baseline, evidence/hardware/firmware-attribution.json), loader evidence (evidence/firmware/stock-ddr-timing.json) and static disassembly of the Koriki v1.0 U-Boot; field names from the pinned vendor kernel and upstream Linux v6.12. A matching or explained value is not proof of the hardware mechanism unless stated.',
        categories=dict(classification=list(CLASSIFICATIONS), linux_priority=list(PRIORITIES)),
        summary=dict(classification=counts, linux_priority=prio,
                     blocks_initial_linux_boot=[d['id'] for d in out if d['linux_priority'] == 'blocks-initial-linux-boot'],
                     unresolved=[d['id'] for d in out if d['classification'] == 'unresolved-hardware-semantics']),
        model_change_policy='No reference model was changed in Part 1. Proposed corrections are listed per entry; the strap input and reset seeds change committed evidence identities and need a versioned regeneration (AGENTS.md, evidence integrity).',
        discrepancies=out)


def rebuild_dtb_without_token(phys, token=b' allenS500=1'):
    """Physical DTB minus the strap token, with lengths fixed and never-written padding zeroed (the emulator's
    view). Returns (bytes, details)."""
    f = fdt_tool.parse(phys)
    args = f.nodes['/chosen']['bootargs']
    q = bytearray(phys)
    i = q.find(args)
    j = q.find(token, i)
    if i < 0 or j < 0 or j >= i + len(args):
        raise ValueError('token not inside /chosen/bootargs')
    old_pad, new_pad = (len(args) + 3) & ~3, (len(args) - len(token) + 3) & ~3
    delta = old_pad - new_pad
    if delta != len(token):
        raise ValueError('token removal changes the property padding; reconstruction not defined')
    q = q[:j] + q[j + len(token):]
    struct.pack_into('>I', q, i - 8, len(args) - len(token))
    h = dict(f.header)
    h['off_dt_strings'] -= delta
    h['size_dt_struct'] -= delta
    struct.pack_into('>10I', q, 0, *[h[k] for k in fdt_tool.HEADER])
    end = h['off_dt_strings'] + h['size_dt_strings']
    padding = bytes(phys[f.layout['data_end']:])
    out = bytes(q[:end]) + bytes(h['totalsize'] - end)
    return out, dict(token=token.decode().strip(), bootargs_offset=i, removed_bytes=delta, data_end_physical=f.layout['data_end'],
                     padding_bytes_physical=len(padding), padding_nonzero_physical=sum(1 for b in padding if b))


def region_comparison(ctx):
    p, exp_t = ctx['parsed'], ctx['expected']
    eb = {b['id']: b for b in exp_t['blobs']}
    pb = {b['id']: b for b in p['blobs']}
    regions = []
    dtb = pb['ram.dtb']['data']
    rebuilt, det = rebuild_dtb_without_token(dtb)
    fphys = fdt_tool.parse(dtb)
    frebuilt = fdt_tool.parse(rebuilt)
    sem = fdt_tool.semantic_diff(frebuilt, fphys)
    chosen = fphys.nodes['/chosen']
    regions.append(dict(
        id='ram.dtb', address=f'{pb["ram.dtb"]["address"]:#010x}', length=len(dtb), physical_sha256=pb['ram.dtb']['sha256'],
        expected_sha256=eb['ram.dtb']['sha256'], hash_match=False,
        offline_reconstruction=dict(method='remove " allenS500=1" from /chosen/bootargs, fix the property length, off_dt_strings and size_dt_struct, zero the bytes after the data end (the emulator zero-fills never-written pages)',
                                    rebuilt_sha256=hashlib.sha256(rebuilt).hexdigest(),
                                    equals_expected=hashlib.sha256(rebuilt).hexdigest() == eb['ram.dtb']['sha256'], **det),
        conclusion='Byte-exact explanation: the physical final DTB equals the emulated one except for the 12-byte strap token (with the three length fields it shifts) and 485 bytes of never-written padding, which hold power-on DRAM content physically and zero in the emulator. No other node, property, reservation or header field differs.',
        semantic_differences=sem, binary_layout=dict(physical=fphys.layout, header=fphys.header),
        structure=dict(nodes=len(fphys.nodes), properties=sum(len(v) for v in fphys.nodes.values()),
                       compatible=fdt_tool.strings(fphys.nodes['/'].get('compatible', b'')),
                       model=fdt_tool.text(fphys.nodes['/'].get('model', b'')),
                       memory=fdt_tool.cells(fphys.nodes['/memory']['reg']),
                       reservations=[[hex(a), hex(n)] for a, n in fphys.reservations],
                       chosen=dict(bootargs=fdt_tool.text(chosen['bootargs']),
                                   initrd=[hex(fdt_tool.cells(chosen['linux,initrd-start'])[0]),
                                           hex(fdt_tool.cells(chosen['linux,initrd-end'])[0])]),
                       cpus=[x for x in fphys.order if x.startswith('/cpus/cpu@')],
                       gic=fdt_tool.cells(fphys.nodes['/interrupt-controller@b0021000']['reg']),
                       pl310=dict(reg=fdt_tool.cells(fphys.nodes['/cache-controller@b0022000']['reg']),
                                  tag_latency=fdt_tool.cells(fphys.nodes['/cache-controller@b0022000']['arm,tag-latency']),
                                  data_latency=fdt_tool.cells(fphys.nodes['/cache-controller@b0022000']['arm,data-latency'])),
                       timer_node='absent (the vendor kernel programs the Actions timer from machine code)',
                       reserved='/reserved has vendor heap-size properties only; no /reserved-memory node',
                       framebuffer=dict((k, fdt_tool.view(k, v)) for k, v in fphys.nodes['/framebuffer'].items())),
        reservation_note='The DTB /memreserve/ covers 0x7000 of the 0x7080-byte blob (U-Boot rounds down; PR #10 finding). Linux reserves the whole blob itself (early_init_fdt_reserve_self), so this is harmless for Linux; the candidate DTB shows the same pattern (0x1000 for 0x1080).',
        allenS500=dict(
            origin='U-Boot board-variant probe (linked 0x5025e5c, caller 0x50078a4 "begin to check power!") reads GPIO 70 (GPIOC6) through the GPIO ops; high -> GD flag bit 20 (0x100000) and "-----s500"; owl_boot_fdt_setup (bootargs helper using the string at 0x500456c) then appends "allenS500=1"',
            condition='GPIOC6 input level high when sampled once at boot; low -> "-----a7039", no token, and C6 driven as an output low',
            physical='present (OBS-003 DTB; also OBS-001 /proc/cmdline)', model='absent: PR #10 runtime models the strap low (PR #9 bounded model and physical: high)',
            vendor_kernel='no consumer found in the pinned s500_kernel source (token absent); the product kernel source is not public (reports/build-reproduction.md)',
            upstream_linux='unknown parameter without a dot: passed to init as the environment variable allenS500=1; no effect on the kernel',
            interpretation='A board-variant strap marker chosen by the device maker. It does not establish S500 hardware equivalence and does not change any reconstructed board-selection decision other than this token and GPIOC6 direction.'),
        uboot_fixups='Fields U-Boot rewrites in any supplied DT: /memory reg, /chosen bootargs (owl_boot_fdt_setup), linux,initrd-start/-end, /memreserve/ for the DTB and initrd; everything else is preserved (confirmed for the candidate DTB by tools/linux_uboot_acceptance.py candidate).'))
    bc = pb['ram.bootcode']['data']
    written = [(0, 4), (0x60, 0x78)]
    model_view = bytearray(len(bc))
    for s, e in written:
        model_view[s:e] = bc[s:e]
    words = [f'{struct.unpack_from("<I", bc, o)[0]:#010x}' for o in range(0x60, 0x78, 4)]
    regions.append(dict(
        id='ram.bootcode', address=f'{pb["ram.bootcode"]["address"]:#010x}', length=len(bc), physical_sha256=pb['ram.bootcode']['sha256'],
        expected_sha256=eb['ram.bootcode']['sha256'], hash_match=False,
        layout=[dict(range='+0x00..+0x04', what='boot-code word written by loader block 0, read by bootloader.bin get_boot_code', physical=f'{struct.unpack_from("<I", bc, 0)[0]:#010x}'),
                dict(range='+0x60..+0x78', what='pointer table written by publish_globals 0xb406622c (loader globals at 0xb4070800..)', physical=words),
                dict(range='+0x04..+0x60, +0x78..+0x80', what='never written by any modelled loader/U-Boot instruction (SRAM power-on content)')],
        offline_reconstruction=dict(method='keep the 28 written bytes, zero the rest (emulator view of never-written SRAM)',
                                    rebuilt_sha256=hashlib.sha256(bytes(model_view)).hexdigest(),
                                    equals_expected=hashlib.sha256(bytes(model_view)).hexdigest() == eb['ram.bootcode']['sha256']),
        conclusion='All written bytes are identical. The boot-code word is 2 physically: the first physical corroboration that loader block 0 took the boot-code-2 (SD2) path reconstructed in PR #9 (reports/sd2-boot-path-reconciliation.md). The 100 differing bytes are never-written SRAM.',
        diagnostic_influence='none: read before stage A; diag-2 never writes SRAM (allowed_writes.ram is its own regions and the framebuffer)',
        linux_relevance='none: SRAM (0xb4060000) is not RAM for Linux, not described in the DT and not mapped; nothing to preserve',
        bootloader_relevance='high: boot-code word handshake between block 0 and bootloader.bin; pointer table of loader globals'))
    for rid, owner, linux, notes in (
            ('ram.kinfo', 'U-Boot display code (struct kernel_reserve_info, vendor kernel input)',
             'Not read by any modern driver. Reserved (mapped) in the first experiment for diagnostic access only; reclaim candidate.',
             'framebuffer/boot-logo parameters for the vendor kernel'),
            ('ram.afi', 'loader (AFI record after DRAM init), read by U-Boot afi getters',
             'Not RAM; not used by Linux.', 'boot medium 0x22 (SD2), UART and DRAM size parameters'),
            ('ram.ini', 'loader (bootloader.ini copy in SRAM)', 'Not RAM; not used by Linux.',
             'DRAM/board configuration for the loader')):
        b = pb[rid]
        regions.append(dict(id=rid, address=f'{b["address"]:#010x}', length=b['length'], physical_sha256=b['sha256'],
                            expected_sha256=eb[rid]['sha256'], hash_match=b['sha256'] == eb[rid]['sha256'],
                            owner=owner, linux_relevance=linux, content=notes,
                            bootloader_relevance='reference input for an independent loader (format reconstructed in PR #9/#10)'))
    return dict(
        schema_version=1, id='atm7039s-physical-memory-region-comparison',
        classification='PHYSICAL region bytes (OBS-003) compared with the firmware-backed emulation; reconstructions are offline and use only committed bytes',
        publication='The region files are owner-approved research captures that include vendor-derived structures; no license is asserted. This file contains digests and decoded properties only.',
        regions=regions,
        summary=dict(hash_matches=[r['id'] for r in regions if r['hash_match']],
                     explained_exactly=[r['id'] for r in regions if r.get('offline_reconstruction', {}).get('equals_expected')],
                     linux_must_preserve=['framebuffer [0x0fc00000, 0x0fd2c000) (not a captured region; DE scanout)'],
                     linux_reserves_for_diagnostics=['kinfo [0x0fb00000, 0x0fc00000)']))


def build_all(rows, ctx):
    if not all(r['passed'] for r in rows):
        raise SystemExit('validation failed: refusing to generate reconciliation evidence')
    return {OUT / 'physical-handoff-snapshot.json': snapshot(rows, ctx),
            OUT / 'physical-discrepancy-analysis.json': discrepancy_analysis(ctx),
            OUT / 'physical-memory-region-comparison.json': region_comparison(ctx)}
