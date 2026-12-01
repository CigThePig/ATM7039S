#!/usr/bin/env python3
"""The reviewed measurement allowlist of the second-generation diagnostic payload (single source of truth).

    python baremetal/diag/inventory.py            # check: measurements.json equals this module's output
    python baremetal/diag/inventory.py --write    # regenerate measurements.json (reviewed changes only)

Every hardware access the payload can make is a row here. ``build.py`` generates the C tables
(``out/measurements.h``) and the CP15 read stubs (``out/cp15_stubs.S``) from these rows, so the C code has no
other way to name an address or a coprocessor register. The isolated emulation (``emulate.py``) enforces the
same rows dynamically: any load, store or coprocessor access that is not on the list fails the run.

Access classes (``docs`` and ``reports/bare-metal-diagnostic-runtime.md`` §5):

  C1 arch      documented ARMv7-A / Cortex-A9 architectural register read (CPSR, banked registers, CP15)
  C2 ram       verified ordinary RAM read (bounded, inside DRAM or on-chip SRAM, no device side effects)
  C3 mmio      reviewed non-destructive MMIO read (not FIFO/data ports, not interrupt acknowledge,
               not read-to-clear, not a transaction trigger; clock-gate prerequisite checked at run time)
  C4 active    active peripheral transaction that requires controller writes (I2C1 reads of the PMIC)
  C5 terminate explicitly approved termination write (PMIC power-down sequence; profile ``full`` only)
  C6 excluded  unsafe, destructive or insufficiently understood: listed with a reason, never accessed

Evidence keys refer to ``SOURCES`` below. "pred" values are filled from the emulated expected capture, never
from this file.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
OUT_JSON = HERE / 'measurements.json'
SCHEMA_VERSION = 1

SOURCES = {
    'arm-arm': 'ARM Architecture Reference Manual ARMv7-A/R (DDI 0406C): B4.1 CP15 registers, B1.3 banked registers',
    'a9-trm': 'Cortex-A9 TRM r4p1 (DDI 0388I): 4.2 CP15 summary, 4.3.24 CBAR, 4.3.x Power Control',
    'a9-mpcore': 'Cortex-A9 MPCore TRM r4p1 (DDI 0407I): 2 SCU, 3 interrupt controller, 4 global/private timers and '
                 'watchdog, Table 1-3 private memory region offsets from PERIPHBASE',
    'gic-v1': 'ARM GIC Architecture Specification v1.0 (IHI 0048A): 4.3/4.4 register map; only GICC_IAR has a read side '
              'effect (acknowledge)',
    'pl310-trm': 'CoreLink L2C-310 TRM r3p3 (DDI 0246H): 3.3 register summary',
    'mainline-s500-dt': 'Linux v6.12 arch/arm/boot/dts/actions/owl-s500.dtsi (SCU b0020000, global timer b0020200, TWD '
                        'b0020600, TWD-WDT b0020620, GIC b0021000/b0020100, PL310 b0022000, CMU b0160000, timer '
                        'b0168000, I2C1 b0174000, SPS b01b0100)',
    'mainline-clk-s500': 'Linux v6.12 drivers/clk/actions/owl-s500.c: CMU register offsets and DEVCLKEN gate bits',
    'vendor-clocktree': 'rg35xx-cfw/s500_kernel 81cc77b arch/arm/mach-owl/clocktree-atm7059.c: DEVCLKEN0/1 module bits',
    'vendor-regmap': 'rg35xx-cfw/s500_kernel 81cc77b arch/arm/mach-owl/include/mach/regs_map-atm7039.h '
                     '(registers/generated/registers.csv)',
    'mainline-timer-owl': 'Linux v6.12 drivers/clocksource/timer-owl.c: Tx_CTL/CMP/VAL at +0/+4/+8, T0 at +0x08, '
                          'T1 at +0x14; PD bit is write-one-to-clear',
    'loader-trace': 'evidence/firmware/boot-initialization-trace.json koriki-v1.0/sd2-reference: the original loader '
                    'reads/writes this register (emulated original instructions)',
    'uboot-I': 'baremetal/uboot-acceptance-result.json display_registers_at_I and the PR #10 checkpoint-I model: '
               'written by the original U-Boot before the handoff (emulated)',
    'vendor-uboot-mmc': 'rg35xx-cfw/u-boot_s500 0a557e3 drivers/mmc/owl_mmc.c + arch-owl/owl_mmc.h (tools/'
                        'uboot_runtime_models.py)',
    'mainline-owl-mmc': 'Linux v6.12 drivers/mmc/host/owl-mmc.c register offsets',
    'mainline-owl-dma': 'Linux v6.12 drivers/dma/owl-dma.c: per-channel register offsets (VCHAN 0x100 stride)',
    'vendor-uboot-i2c': 'rg35xx-cfw/u-boot_s500 0a557e3 drivers/i2c/owl_i2c.c i2c_transfer(): register sequence used '
                        'by the stock firmware for every PMIC access',
    'vendor-uboot-pmu': 'rg35xx-cfw/u-boot_s500 0a557e3 arch/arm/cpu/armv7/owl/pmu.c _atc2603c_reg_read/_write: '
                        'slave 0x65, 1-byte index, 2 data bytes MSB first',
    'atc2603c-h': 'Linux v6.12 include/linux/mfd/atc260x/atc2603c.h (register names and SYS_CTL bit fields)',
    'vendor-kernel-pm': 'rg35xx-cfw/s500_kernel 81cc77b arch/arm/mach-owl/pm-owl.c owl_pm_halt() and '
                        'drivers/mfd/atc260x-pm.c _atc260x_pm_powerdown()',
    'mainline-poweroff': 'Linux v6.12 drivers/power/reset/atc260x-poweroff.c atc2603c_do_poweroff()',
    'predram-doc': 'docs/predram-initialization.md PMIC-002 (loader identity checks SADDR 0xff == 0x00ca)',
    'boot-layout': 'docs/boot-memory-layout.md / docs/afi-handoff.md (AFI 0xb4060300, INI 0xb4062400, boot code '
                   '0xb4064c00, kinfo 0x0fb00000 struct kernel_reserve_info 0x388 bytes)',
    'uboot-afi-getters': 'evidence/firmware/uboot-afi-refs.json: the original U-Boot reads AFI at 0xb4060300 at run time',
    'uboot-kinfo': 'rg35xx-cfw/u-boot_s500 include/owl_dss.h struct kernel_reserve_info {gamma_info; cpu_pwm_volt_info}',
    'fdt-spec': 'Devicetree Specification v0.4 ch. 5 (FDT header, memory reservation block, structure block)',
}

# Clock-gate prerequisites (CMU_DEVCLKEN0/1 bit). A block whose gate bit reads 0 is skipped (status SKIP_GATE).
GATES = {
    'none': None,
    'cbar': 'CBAR == 0xb0020000 (Cortex-A9 private region confirmed by the CPU itself)',
    'en0.1': (0, 1, 'DMAC'), 'en0.3': (0, 3, 'DDRCH0'), 'en0.7': (0, 7, 'SD2'), 'en0.8': (0, 8, 'DE'),
    'en0.9': (0, 9, 'LCD0'), 'en0.18': (0, 18, 'GPIO'), 'en1.15': (1, 15, 'I2C1'), 'en1.19': (1, 19, 'UART3'),
    'en1.27': (1, 27, 'TIMER'),
}


def _cp15(ident, name, opc1, crn, crm, opc2, purpose, probe=False, prio=1, note=''):
    return dict(id=ident, name=name, kind='cp15', cls='C1', access=dict(op='mrc', cp=15, opc1=opc1, crn=crn, crm=crm,
                opc2=opc2), width=32, gate='none', probe=probe, priority=prio, purpose=purpose,
                semantics='read-only access to a CP15 register; no side effects (ARM ARM B4)' + note,
                side_effects='none' if not probe else 'none; may be UNDEFINED in this state, so it runs under the '
                'runtime\'s own undefined-instruction handler and records a fault instead of a value',
                evidence=['arm-arm', 'a9-trm'], section='cpu')


def cpu_rows():
    rows = []
    for i in range(13):
        rows.append(dict(id=f'entry.r{i}', name=f'R{i} at entry', kind='entry', slot=i))
    rows += [dict(id='entry.sp', name='SP_svc at entry (inherited stack, not used)', kind='entry', slot=13),
             dict(id='entry.lr', name='LR at entry', kind='entry', slot=14),
             dict(id='entry.cpsr', name='CPSR at entry (mode, A/I/F masks, T, E)', kind='entry', slot=15),
             dict(id='entry.spsr', name='SPSR of the entry mode (if the mode has one)', kind='entry', slot=16),
             dict(id='entry.pc', name='Address of the first payload instruction (link-time constant 0x8000, '
                  'confirmed by ADR at run time)', kind='entry', slot=17)]
    slot = 18
    for mode, regs in (('fiq', ['r8', 'r9', 'r10', 'r11', 'r12', 'sp', 'lr', 'spsr']), ('irq', ['sp', 'lr', 'spsr']),
                       ('abt', ['sp', 'lr', 'spsr']), ('und', ['sp', 'lr', 'spsr'])):
        for r in regs:
            rows.append(dict(id=f'banked.{mode}.{r}', name=f'{r.upper()}_{mode} (banked)', kind='entry', slot=slot))
            slot += 1
    for r in rows:
        r.update(cls='C1', width=32, gate='none', priority=1, section='cpu', evidence=['arm-arm'],
                 purpose='Physical handoff register state; compare with the PR #10 emulated handoff (r0=0, r1=0, '
                         'r2=DTB 0x03800000, SVC, A/I/F masked)' if r['id'].startswith('entry') else
                         'Banked register state left by the boot chain (stack/vector ownership for Linux entry)',
                 semantics='stored by the entry stub before any register is changed (GPRs) or read with MRS after a '
                           'CPS mode switch with all exceptions masked (banked)',
                 side_effects='mode switch to read banked registers; the original mode and masks are restored')
    rows += [
        _cp15('cp15.midr', 'MIDR', 0, 0, 0, 0, 'CPU implementer/part/revision (Cortex-A9 rNpN)'),
        _cp15('cp15.ctr', 'CTR', 0, 0, 0, 1, 'Cache type (line sizes) for cache maintenance code'),
        _cp15('cp15.tcmtr', 'TCMTR', 0, 0, 0, 2, 'TCM presence (expected none)', prio=3),
        _cp15('cp15.tlbtr', 'TLBTR', 0, 0, 0, 3, 'TLB type', prio=3),
        _cp15('cp15.mpidr', 'MPIDR', 0, 0, 0, 5, 'Boot CPU number and multiprocessor/cluster identification'),
        _cp15('cp15.revidr', 'REVIDR', 0, 0, 0, 6, 'Implementation-specific revision (errata selection)', prio=2),
        _cp15('cp15.id_pfr0', 'ID_PFR0', 0, 0, 1, 0, 'Processor feature (ARM/Thumb/ThumbEE/Jazelle)', prio=2),
        _cp15('cp15.id_pfr1', 'ID_PFR1', 0, 0, 1, 1, 'Security/virtualization extension presence', prio=1),
        _cp15('cp15.id_dfr0', 'ID_DFR0', 0, 0, 1, 2, 'Debug features', prio=3),
        _cp15('cp15.id_afr0', 'ID_AFR0', 0, 0, 1, 3, 'Auxiliary features', prio=3),
        _cp15('cp15.id_mmfr0', 'ID_MMFR0', 0, 0, 1, 4, 'Memory model features (VMSA, shareability)', prio=2),
        _cp15('cp15.id_mmfr1', 'ID_MMFR1', 0, 0, 1, 5, 'Memory model features (cache maintenance)', prio=2),
        _cp15('cp15.id_mmfr2', 'ID_MMFR2', 0, 0, 1, 6, 'Memory model features (TLB maintenance, barriers)', prio=2),
        _cp15('cp15.id_mmfr3', 'ID_MMFR3', 0, 0, 1, 7, 'Memory model features (coherent walk, maintenance bcast)',
              prio=2),
        *[_cp15(f'cp15.id_isar{n}', f'ID_ISAR{n}', 0, 0, 2, n, 'Instruction set attributes', prio=3) for n in range(6)],
        _cp15('cp15.ccsidr', 'CCSIDR (currently selected cache)', 1, 0, 0, 0,
              'Geometry of the cache selected by the inherited CSSELR (the selector is not changed)', prio=2),
        _cp15('cp15.clidr', 'CLIDR', 1, 0, 0, 1, 'Cache levels (L1 only in the core; PL310 is outer)', prio=2),
        _cp15('cp15.aidr', 'AIDR', 1, 0, 0, 7, 'Auxiliary ID', prio=3),
        _cp15('cp15.csselr', 'CSSELR', 2, 0, 0, 0, 'Inherited cache-size selection (read, not changed)', prio=3),
        _cp15('cp15.sctlr', 'SCTLR', 0, 1, 0, 0, 'MMU/cache/alignment/vector state at handoff (Linux entry contract: '
              'MMU off, D-cache off)', prio=1),
        _cp15('cp15.actlr', 'ACTLR', 0, 1, 0, 1, 'SMP bit, FW (cache/TLB broadcast), L1 prefetch, write-full-line: '
              'needed for SMP bring-up and PL310 configuration', prio=1),
        _cp15('cp15.cpacr', 'CPACR', 0, 1, 0, 2, 'Coprocessor access (VFP/NEON enabled by the boot chain?)', prio=1),
        _cp15('cp15.scr', 'SCR', 0, 1, 1, 0, 'Security state at handoff (NS bit): decides whether Linux runs secure',
              probe=True, prio=1, note='; accessible only in Secure PL1, UNDEFINED in Non-secure state'),
        _cp15('cp15.sder', 'SDER', 0, 1, 1, 1, 'Secure debug enable', probe=True, prio=3,
              note='; Secure PL1 only'),
        _cp15('cp15.nsacr', 'NSACR', 0, 1, 1, 2, 'Non-secure access to coprocessors/ACTLR.SMP (Linux SMP/VFP in NS)',
              probe=True, prio=1),
        _cp15('cp15.ttbr0', 'TTBR0', 0, 2, 0, 0, 'Inherited translation table base (U-Boot page table 0x0fff0000?)'),
        _cp15('cp15.ttbr1', 'TTBR1', 0, 2, 0, 1, 'Inherited translation table base 1', prio=2),
        _cp15('cp15.ttbcr', 'TTBCR', 0, 2, 0, 2, 'Translation table control', prio=2),
        _cp15('cp15.dacr', 'DACR', 0, 3, 0, 0, 'Domain access control', prio=2),
        _cp15('cp15.dfsr', 'DFSR', 0, 5, 0, 0, 'Last data fault status (history from the boot chain)', prio=2),
        _cp15('cp15.ifsr', 'IFSR', 0, 5, 0, 1, 'Last prefetch fault status', prio=2),
        _cp15('cp15.adfsr', 'ADFSR', 0, 5, 1, 0, 'Auxiliary data fault status', prio=3),
        _cp15('cp15.aifsr', 'AIFSR', 0, 5, 1, 1, 'Auxiliary instruction fault status', prio=3),
        _cp15('cp15.dfar', 'DFAR', 0, 6, 0, 0, 'Last data fault address', prio=2),
        _cp15('cp15.ifar', 'IFAR', 0, 6, 0, 2, 'Last prefetch fault address', prio=2),
        _cp15('cp15.par', 'PAR', 0, 7, 4, 0, 'Last address translation result', prio=3),
        _cp15('cp15.pmcr', 'PMCR', 0, 9, 12, 0, 'Performance monitor control (counter count, enabled?)', prio=3),
        _cp15('cp15.prrr', 'PRRR', 0, 10, 2, 0, 'Primary region remap', prio=3),
        _cp15('cp15.nmrr', 'NMRR', 0, 10, 2, 1, 'Normal memory remap', prio=3),
        _cp15('cp15.vbar', 'VBAR', 0, 12, 0, 0, 'Inherited exception vector base (captured before the runtime '
              'installs its own)', prio=1),
        _cp15('cp15.mvbar', 'MVBAR', 0, 12, 0, 1, 'Monitor vector base (secure firmware present?)', probe=True,
              prio=2, note='; Secure PL1 only'),
        _cp15('cp15.isr', 'ISR', 0, 12, 1, 0, 'Pending A/I/F at entry (asynchronous abort left pending?)', prio=1),
        _cp15('cp15.contextidr', 'CONTEXTIDR', 0, 13, 0, 1, 'Context ID', prio=3),
        _cp15('cp15.tpidrurw', 'TPIDRURW', 0, 13, 0, 2, 'Software thread ID (user RW)', prio=3),
        _cp15('cp15.tpidruro', 'TPIDRURO', 0, 13, 0, 3, 'Software thread ID (user RO)', prio=3),
        _cp15('cp15.tpidrprw', 'TPIDRPRW', 0, 13, 0, 4, 'Software thread ID (PL1)', prio=3),
        _cp15('cp15.cbar', 'CBAR (PERIPHBASE)', 4, 15, 0, 0, 'Cortex-A9 private peripheral base: gates every '
              'MPCore MMIO read below (must equal 0xb0020000)', prio=1),
        _cp15('cp15.a9_power', 'Cortex-A9 Power Control Register', 0, 15, 0, 0, 'Dynamic clock gating / '
              'max clock latency set by the boot chain', prio=3),
        _cp15('cp15.isr_after', 'ISR after MMIO capture', 0, 12, 1, 0, 'Detects an imprecise (asynchronous) abort '
              'left pending by any MMIO read of this run (CPSR.A stays masked)', prio=1),
    ]
    return rows


def _mmio(ident, name, address, gate, section, purpose, evidence, prio=2, semantics=None, repeat=1):
    return dict(id=ident, name=name, kind='mmio', cls='C3', address=address, width=32, gate=gate, section=section,
                priority=prio, purpose=purpose, evidence=evidence, repeat=repeat,
                semantics=semantics or 'configuration/status register; a 32-bit aligned read has no side effect',
                side_effects='none known')


def mpcore_rows():
    b = 0xb0020000
    ev = ['a9-mpcore', 'mainline-s500-dt']
    rows = [
        _mmio('scu.ctrl', 'SCU Control', b + 0x00, 'cbar', 'mpcore', 'SCU enable / speculative linefills (SMP)', ev, 1),
        _mmio('scu.config', 'SCU Configuration', b + 0x04, 'cbar', 'mpcore', 'Number of CPUs and their SMP bits', ev, 1),
        _mmio('scu.power', 'SCU CPU Power Status', b + 0x08, 'cbar', 'mpcore', 'Power mode of each CPU (secondaries '
              'off?)', ev, 1),
        _mmio('scu.filter_start', 'SCU Filtering Start', b + 0x40, 'cbar', 'mpcore', 'Address filtering', ev, 3),
        _mmio('scu.filter_end', 'SCU Filtering End', b + 0x44, 'cbar', 'mpcore', 'Address filtering', ev, 3),
        _mmio('scu.sac', 'SCU Access Control', b + 0x50, 'cbar', 'mpcore', 'CPU access to SCU registers', ev, 3),
        _mmio('scu.nsac', 'SCU Non-secure Access Control', b + 0x54, 'cbar', 'mpcore', 'NS access to SCU/timers '
              '(Linux in NS needs this)', ev, 2),
        _mmio('gicc.ctlr', 'GICC_CTLR', b + 0x100, 'cbar', 'gic', 'CPU interface enable state at handoff', ev + ['gic-v1'], 1),
        _mmio('gicc.pmr', 'GICC_PMR', b + 0x104, 'cbar', 'gic', 'Priority mask', ev + ['gic-v1'], 2),
        _mmio('gicc.bpr', 'GICC_BPR', b + 0x108, 'cbar', 'gic', 'Binary point', ev + ['gic-v1'], 3),
        _mmio('gicc.rpr', 'GICC_RPR', b + 0x114, 'cbar', 'gic', 'Running priority (an un-EOIed interrupt left '
              'active?)', ev + ['gic-v1'], 2),
        _mmio('gicc.hppir', 'GICC_HPPIR', b + 0x118, 'cbar', 'gic', 'Highest pending interrupt (read does NOT '
              'acknowledge, unlike GICC_IAR)', ev + ['gic-v1'], 2),
        _mmio('gicc.abpr', 'GICC_ABPR', b + 0x11c, 'cbar', 'gic', 'Aliased binary point', ev + ['gic-v1'], 3),
        _mmio('gicc.iidr', 'GICC_IIDR', b + 0x1fc, 'cbar', 'gic', 'CPU interface identification', ev + ['gic-v1'], 2),
        _mmio('gtimer.cnt_lo', 'Global Timer Counter [31:0]', b + 0x200, 'cbar', 'timers', 'Is the 64-bit global '
              'timer running (sampled repeatedly)?', ev, 1, repeat=3),
        _mmio('gtimer.cnt_hi', 'Global Timer Counter [63:32]', b + 0x204, 'cbar', 'timers', 'Global timer high word',
              ev, 2),
        _mmio('gtimer.ctrl', 'Global Timer Control', b + 0x208, 'cbar', 'timers', 'Enable/prescaler', ev, 1),
        _mmio('gtimer.isr', 'Global Timer Interrupt Status', b + 0x20c, 'cbar', 'timers', 'Event flag (W1C; read '
              'only)', ev, 3),
        _mmio('gtimer.cmp_lo', 'Global Timer Comparator [31:0]', b + 0x210, 'cbar', 'timers', 'Comparator', ev, 3),
        _mmio('gtimer.cmp_hi', 'Global Timer Comparator [63:32]', b + 0x214, 'cbar', 'timers', 'Comparator', ev, 3),
        _mmio('gtimer.autoinc', 'Global Timer Auto-increment', b + 0x218, 'cbar', 'timers', 'Auto-increment', ev, 3),
        _mmio('twd.load', 'Private Timer Load', b + 0x600, 'cbar', 'timers', 'Private timer state', ev, 3),
        _mmio('twd.counter', 'Private Timer Counter', b + 0x604, 'cbar', 'timers', 'Private timer running?', ev, 2),
        _mmio('twd.ctrl', 'Private Timer Control', b + 0x608, 'cbar', 'timers', 'Private timer enable', ev, 2),
        _mmio('twd.isr', 'Private Timer Interrupt Status', b + 0x60c, 'cbar', 'timers', 'Event flag (W1C; read '
              'only)', ev, 3),
        _mmio('wdt.load', 'Watchdog Load', b + 0x620, 'cbar', 'watchdog', 'Watchdog reload value', ev, 1),
        _mmio('wdt.counter', 'Watchdog Counter', b + 0x624, 'cbar', 'watchdog', 'Watchdog running?', ev, 1),
        _mmio('wdt.ctrl', 'Watchdog Control', b + 0x628, 'cbar', 'watchdog', 'Watchdog enable / watchdog mode: is '
              'a watchdog armed at handoff (restart hypothesis)?', ev, 1),
        _mmio('wdt.isr', 'Watchdog Interrupt Status', b + 0x62c, 'cbar', 'watchdog', 'Event flag (W1C; read only)',
              ev, 2),
        _mmio('wdt.rsr', 'Watchdog Reset Status', b + 0x630, 'cbar', 'watchdog', 'Was the last CPU reset caused by '
              'the watchdog? (sticky until written or power-on reset)', ev, 1),
        _mmio('gicd.ctlr', 'GICD_CTLR', b + 0x1000, 'cbar', 'gic', 'Distributor enable at handoff', ev + ['gic-v1'], 1),
        _mmio('gicd.typer', 'GICD_TYPER', b + 0x1004, 'cbar', 'gic', 'Number of interrupt lines and CPUs, security '
              'extension', ev + ['gic-v1'], 1),
        _mmio('gicd.iidr', 'GICD_IIDR', b + 0x1008, 'cbar', 'gic', 'Distributor implementer/revision',
              ev + ['gic-v1'], 2),
        _mmio('gicd.icpidr2', 'GIC peripheral ID2', b + 0x1fe8, 'cbar', 'gic', 'GIC architecture version',
              ev + ['gic-v1'], 3),
        _mmio('gicd.ppi_status', 'GICD PPI status (A9)', b + 0x1d00, 'cbar', 'gic', 'Raw PPI input levels',
              ev, 3),
    ]
    arrays = (('igroupr', 0x080, 8, 'Interrupt group (RAZ in Non-secure state)', 2),
              ('isenabler', 0x100, 8, 'Enabled interrupts left by the boot chain (must be quiesced for Linux)', 1),
              ('ispendr', 0x200, 8, 'Pending interrupts at handoff (read does not change state)', 1),
              ('isactiver', 0x300, 8, 'Active (un-EOIed) interrupts at handoff', 1),
              ('ipriorityr', 0x400, 56, 'Interrupt priorities', 3),
              ('itargetsr', 0x800, 56, 'Interrupt CPU targets', 2),
              ('icfgr', 0xc00, 14, 'Edge/level configuration', 2),
              ('spi_status', 0xd04, 7, 'Raw SPI input levels (A9 distributor)', 3))
    for name, off, n, purpose, prio in arrays:
        for i in range(n):
            rows.append(_mmio(f'gicd.{name}{i}', f'GICD_{name.upper()}{i}', b + 0x1000 + off + 4 * i, 'cbar', 'gic',
                              purpose, ev + ['gic-v1'], prio))
    l2 = 0xb0022000
    for off, name, purpose, prio in ((0x000, 'cache_id', 'PL310 part/revision (errata)', 1),
                                     (0x004, 'cache_type', 'L2 size/ways/line', 1),
                                     (0x100, 'ctrl', 'Is the L2 enabled at handoff?', 1),
                                     (0x104, 'aux_ctrl', 'Auxiliary control (Linux l2x0 aux mask/value)', 1),
                                     (0x108, 'tag_ram_ctrl', 'Tag RAM latency', 2),
                                     (0x10c, 'data_ram_ctrl', 'Data RAM latency', 2),
                                     (0x21c, 'raw_int', 'Raw interrupt status', 3),
                                     (0xc00, 'filter_start', 'Address filtering start', 3),
                                     (0xc04, 'filter_end', 'Address filtering end', 3),
                                     (0xf40, 'debug_ctrl', 'Debug control', 3),
                                     (0xf60, 'prefetch_ctrl', 'Prefetch control (Linux prefetch-data/instr)', 2),
                                     (0xf80, 'power_ctrl', 'Dynamic clock gating / standby', 2)):
        rows.append(_mmio(f'l2c.{name}', f'PL310 {name}', l2 + off, 'none', 'l2c', purpose,
                          ['pl310-trm', 'mainline-s500-dt'], prio))
    return rows


def soc_rows():
    rows = []
    cmu = 0xb0160000
    cmu_regs = ['COREPLL', 'DEVPLL', 'DDRPLL', 'NANDPLL', 'DISPLAYPLL', 'AUDIOPLL', 'TVOUTPLL', 'BUSCLK', 'SENSORCLK',
                'LCDCLK', 'DSICLK', 'CSICLK', 'DECLK', 'BISPCLK', 'BUSCLK1', None, 'VDECLK', 'VCECLK', None,
                'NANDCCLK', 'SD0CLK', 'SD1CLK', 'SD2CLK', 'UART0CLK', 'UART1CLK', 'UART2CLK', 'PWM4CLK', 'PWM5CLK',
                'PWM0CLK', 'PWM1CLK', 'PWM2CLK', 'PWM3CLK', 'USBPLL', 'ETHERNETPLL', 'CVBSPLL', 'LENSCLK',
                'GPU3DCLK', None, None, 'CORECTL', 'DEVCLKEN0', 'DEVCLKEN1', 'DEVRST0', 'DEVRST1', 'UART3CLK',
                'UART4CLK', 'UART5CLK', 'UART6CLK', 'SSCLK']
    for i, name in enumerate(cmu_regs):
        if name is None:
            continue
        prio = 1 if name in ('COREPLL', 'DEVPLL', 'DDRPLL', 'DISPLAYPLL', 'BUSCLK', 'BUSCLK1', 'LCDCLK', 'DECLK',
                             'SD2CLK', 'UART3CLK', 'DEVCLKEN0', 'DEVCLKEN1', 'DEVRST0', 'DEVRST1', 'ETHERNETPLL',
                             'CORECTL') else 2
        rows.append(_mmio(f'cmu.{name.lower()}', f'CMU_{name}', cmu + 4 * i, 'none', 'cmu',
                          'Clock tree state at handoff (independent clock initialisation, Linux clk driver)',
                          ['mainline-clk-s500', 'vendor-regmap'], prio))
    for off, name in ((0xd0, 'DIGITALDEBUG'), (0xd4, 'ANALOGDEBUG')):
        rows.append(_mmio(f'cmu.{name.lower()}', f'CMU_{name}', cmu + off, 'none', 'cmu', 'Clock-out/debug '
                          'selection (the loader writes 0xb01600d0 for the PMIC clock-out)',
                          ['mainline-clk-s500', 'loader-trace'], 2))
    sps = 0xb01b0100
    for off, name in ((0x00, 'PG_CTL'), (0x04, 'RST_CTL'), (0x08, 'LDO_CTL'), (0x0c, 'BDG_CTL'), (0x10, 'TEMP_CTL'),
                      (0x14, 'PG_CTL1'), (0x20, 'PWR_AWK_MSK'), (0x24, 'PWR_AWK_SRC'), (0x28, 'PWR_CTL')):
        rows.append(_mmio(f'sps.{name.lower()}', f'SPS_{name}', sps + off, 'none', 'sps',
                          'Power domains / power gating left on by the boot chain (Linux owl-sps)', ['vendor-regmap',
                          'mainline-s500-dt'], 1 if name in ('PG_CTL', 'PG_CTL1', 'LDO_CTL') else 2))
    tmr = 0xb0168000
    for off, name, prio, rep in ((0x00, '2HZ0_CTL', 3, 1), (0x04, '2HZ1_CTL', 3, 1), (0x08, 'T0_CTL', 1, 1),
                                 (0x0c, 'T0_CMP', 3, 1), (0x10, 'T0_VAL', 1, 3), (0x14, 'T1_CTL', 2, 1),
                                 (0x18, 'T1_CMP', 3, 1), (0x1c, 'T1_VAL', 2, 2)):
        rows.append(_mmio(f'timer.{name.lower()}', f'TIMER {name}', tmr + off, 'en1.27', 'timers',
                          'SoC timer used by the loader/U-Boot delays (24 MHz by firmware constant); repeated '
                          'samples show whether it advances', ['mainline-timer-owl', 'loader-trace'], prio,
                          semantics='Tx_CTL bit 0 (PD) is write-one-to-clear; reads have no side effect', repeat=rep))
    rows.append(_mmio('gpio.chip_rev', 'Chip revision word (0xb01b00e0)', 0xb01b00e0, 'none', 'gpio',
                      'SoC revision read by the loader for its supported-revision check (non-unique)',
                      ['loader-trace'], 1))
    gpio = 0xb01b0000
    for i, port in enumerate('ABCDE'):
        for off, what in ((0x0, 'OUTEN'), (0x4, 'INEN'), (0x8, 'DAT')):
            rows.append(_mmio(f'gpio.{port.lower()}_{what.lower()}', f'GPIO_{port}{what}', gpio + 0xc * i + off,
                              'en0.18', 'gpio', 'GPIO direction/level state inherited by Linux (pinctrl/gpio '
                              'compatibility)', ['vendor-regmap', 'loader-trace'], 2))
    for off, name, prio in ((0x40, 'MFP_CTL0', 1), (0x44, 'MFP_CTL1', 1), (0x48, 'MFP_CTL2', 1), (0x4c, 'MFP_CTL3', 1),
                            (0x60, 'PAD_PULLCTL0', 2), (0x64, 'PAD_PULLCTL1', 2), (0x68, 'PAD_PULLCTL2', 2),
                            (0x70, 'PAD_ST0', 3), (0x74, 'PAD_ST1', 3), (0x78, 'PAD_CTL', 2), (0x80, 'PAD_DRV0', 2),
                            (0x84, 'PAD_DRV1', 2), (0x88, 'PAD_DRV2', 2), (0x90, 'DEBUG_SEL?', 3),
                            (0x94, 'DEBUG_OEN0?', 3), (0xb4, 'DDR_MARGIN? (loader 0x3ff)', 2)):
        rows.append(_mmio(f'gpio.{name.split("?")[0].split(" ")[0].lower()}', name, gpio + off, 'none', 'pinmux',
                          'Pin multiplexing / pulls / drive inherited by Linux (pinctrl-s500 compatibility)',
                          ['vendor-regmap', 'loader-trace'], prio))
    # DRAM controller: every register the original loader accessed (proves existence), plus PUBL lane training results.
    upctl = [0x000, 0x004, 0x008, 0x040, 0x044, 0x048, 0x04c, 0x050, 0x07c, 0x080, 0x084] + \
        list(range(0x0c0, 0x14c, 4)) + [0x180, 0x240, 0x244, 0x24c, 0x250, 0x254, 0x260, 0x264, 0x270, 0x280, 0x284,
                                        0x288, 0x2c0, 0x2c4]
    for off in upctl:
        rows.append(_mmio(f'ddr.upctl_{off:03x}', f'uPCTL +{off:#05x}', 0xb01c0000 + off, 'en0.3', 'dram',
                          'Final DRAM controller timing/configuration (independent DRAM init)', ['loader-trace'],
                          1 if off in (0x008, 0x0c0, 0x0c4, 0x148, 0x180, 0x240, 0x244) else 2,
                          semantics='uPCTL configuration/status register written or polled by the original loader; '
                                    'reads have no side effect (MCMD/SCTL act only on writes)'))
    publ = [0x000, 0x004, 0x008, 0x00c, 0x010, 0x014, 0x018, 0x01c, 0x020, 0x024, 0x028, 0x02c, 0x030, 0x034, 0x038,
            0x03c, 0x040, 0x044, 0x048, 0x050, 0x054, 0x180, 0x184, 0x188, 0x18c]
    for lane in range(4):
        publ += [0x1c0 + 0x40 * lane + o for o in (0x0, 0x4, 0x8, 0xc, 0x10, 0x14)]
    for off in publ:
        lane = (off - 0x1c0) // 0x40 if off >= 0x1c0 else None
        what = {0x0: 'GCR', 0x4: 'GSR0', 0x8: 'GSR1', 0xc: 'DLLCR', 0x10: 'DQTR', 0x14: 'DQSTR'}
        name = f'PUBL DX{lane}{what[(off - 0x1c0) % 0x40]}' if lane is not None else f'PUBL +{off:#05x}'
        rows.append(_mmio(f'ddr.publ_{off:03x}', name, 0xb01c8000 + off, 'en0.3', 'dram',
                          'DDR PHY configuration and *final* training/ZQ results (DQS gating, DQ delays): '
                          'end state only, not the training history', ['loader-trace'],
                          1 if lane is not None or off in (0x00c, 0x184, 0x188) else 2,
                          semantics='PUBL register; reads have no side effect (PIR acts on writes only)'))
    for off in (0x00, 0x04, 0x0c, 0x10, 0x24, 0x28, 0x64, 0x68, 0x80, 0x88):
        rows.append(_mmio(f'ddr.dmm_{off:02x}', f'DMM +{off:#04x}', 0xb0290000 + off, 'en0.3', 'dram',
                          'DMM (memory matrix) address map / timing set by the loader', ['loader-trace', 'uboot-I'], 1))
    # Display engine and LCD: the registers the original U-Boot programmed before the handoff.
    for addr in (0xb02a0000, 0xb02a0004, 0xb02a000c, 0xb02a0010, 0xb02a0014, 0xb02a0018):
        rows.append(_mmio(f'lcd.r{addr & 0xfff:03x}', f'LCD +{addr & 0xfff:#05x}', addr, 'en0.9', 'display',
                          'LCD controller timing/size (simple-framebuffer and future display driver)', ['uboot-I'], 1))
    for addr in (0xb02e000c, 0xb02e0100, 0xb02e0124, 0xb02e0250, 0xb02e0400, 0xb02e0404, 0xb02e0408, 0xb02e040c,
                 0xb02e0410, *range(0xb02e0414, 0xb02e0430, 4), 0xb02e0430, 0xb02e0448, 0xb02e0454, 0xb02e0458,
                 0xb02e0464, 0xb02e1000):
        prio = 1 if addr in (0xb02e0400, 0xb02e0404, 0xb02e0430, 0xb02e0448, 0xb02e1000, 0xb02e0100) else 2
        rows.append(_mmio(f'de.r{addr & 0xffff:04x}', f'DE +{addr & 0xffff:#06x}' +
                          (' (VIDEO0 framebuffer address)' if addr == 0xb02e0430 else ''), addr, 'en0.8', 'display',
                          'Display engine layer/path configuration: scanout address, size, format, stride',
                          ['uboot-I', 'vendor-regmap'], prio))
    sd = 0xb0238000
    for off, name in ((0x00, 'SD_EN'), (0x04, 'SD_CTL'), (0x08, 'SD_STATE'), (0x0c, 'SD_CMD'), (0x10, 'SD_ARG'),
                      (0x2c, 'SD_BLK_SIZE'), (0x30, 'SD_BLK_NUM'), (0x34, 'SD_BUF_SIZE')):
        rows.append(_mmio(f'sd2.{name.lower()}', f'SD2 {name}', sd + off, 'en0.7', 'storage',
                          'SD2 controller state at handoff: is a transfer outstanding? (ARM Linux requires DMA-capable '
                          'devices quiesced)', ['vendor-uboot-mmc', 'mainline-owl-mmc'], 1))
    for ch in range(4):
        base = 0xb0260100 + 0x100 * ch
        for off, name in ((0x00, 'MODE'), (0x04, 'SRC'), (0x08, 'DST'), (0x0c, 'FRAME_LEN'), (0x10, 'FRAME_CNT'),
                          (0x18, 'REMAIN_CNT'), (0x24, 'START'), (0x40, 'INT_CTL'), (0x44, 'INT_STATUS')):
            rows.append(_mmio(f'dma.ch{ch}_{name.lower()}', f'DMA ch{ch} {name}', base + off, 'en0.1', 'storage',
                              'DMA channel state at handoff (START != 0 means a transfer is still running)',
                              ['vendor-uboot-mmc', 'mainline-owl-dma'], 1 if name in ('START', 'MODE', 'INT_STATUS')
                              else 2, semantics='channel register; START/PAUSE act only on writes'))
    for off, name in ((0x00, 'CTL'), (0x0c, 'STAT')):
        rows.append(_mmio(f'uart3.{name.lower()}', f'UART3 {name}', 0xb0126000 + off, 'en1.19', 'uart',
                          'Console UART3 configuration left by the loader/U-Boot (earlycon)', ['loader-trace',
                          'vendor-regmap'], 2))
    i2c = 0xb0174000
    for off, name in ((0x00, 'CTL'), (0x04, 'CLKDIV'), (0x08, 'STAT'), (0x18, 'CMD'), (0x1c, 'FIFOCTL'),
                      (0x20, 'FIFOSTAT'), (0x24, 'DATCNT')):
        rows.append(_mmio(f'i2c1.{name.lower()}', f'I2C1 {name}', i2c + off, 'en1.15', 'i2c',
                          'PMIC bus controller state left by U-Boot (prerequisite check for any PMIC access)',
                          ['vendor-uboot-i2c'], 1))
    return rows


def ram_rows():
    return [
        dict(id='ram.dtb', name='Device tree supplied by U-Boot (pointer from R2)', kind='blob', cls='C2', blob=1,
             address=None, length='fdt totalsize (validated, <= 0x10000)', gate='fdt-valid', section='ram', priority=1,
             purpose='The actual DTB after U-Boot fixups: /chosen bootargs, initrd, /memory, reservations',
             evidence=['fdt-spec', 'uboot-I'], semantics='ordinary DRAM read after validating pointer alignment, '
             'range, magic, version and block bounds', side_effects='none', width=8),
        dict(id='ram.kinfo', name='Vendor kinfo (struct kernel_reserve_info)', kind='blob', cls='C2', blob=2,
             address=0x0fb00000, length=0x388, gate='ram-256m', section='ram', priority=1,
             purpose='Gamma table and CPU PWM voltage table handed to the vendor kernel (DVFS evidence)',
             evidence=['boot-layout', 'uboot-kinfo'], semantics='ordinary DRAM read inside the 256 MiB bank',
             side_effects='none', width=8),
        dict(id='ram.afi', name='AFI (loader->U-Boot handoff, SRAM)', kind='blob', cls='C2', blob=3, address=0xb4060300,
             length=0x10, gate='none', section='sram', priority=1,
             purpose='Physical boot mode, boot device, UART and DDR size as left by the loader',
             evidence=['boot-layout', 'uboot-afi-getters'], semantics='on-chip SRAM read; U-Boot itself reads this '
             'structure at run time', side_effects='none', width=8),
        dict(id='ram.ini', name='Loader INI image in SRAM', kind='blob', cls='C2', blob=4, address=0xb4062400,
             length=0x400, gate='none', section='sram', priority=2,
             purpose='Surviving loader configuration (DDR records, PMIC/board bytes) at the final handoff',
             evidence=['boot-layout'], semantics='on-chip SRAM read', side_effects='none', width=8),
        dict(id='ram.bootcode', name='Boot code word and pointer table (SRAM)', kind='blob', cls='C2', blob=5,
             address=0xb4064c00, length=0x80, gate='none', section='sram', priority=2,
             purpose='Boot-device code and ROM pointer table surviving to the handoff', evidence=['boot-layout'],
             semantics='on-chip SRAM read', side_effects='none', width=8),
    ]


PMIC_REGS = [
    (0xff, 'SADDR', 'identity gate: must read 0x00ca (the loader\'s own check) before any other PMIC access', 1),
    (0xdc, 'CHIP_VER', 'PMIC silicon version', 1),
    (0x00, 'SYS_CTL0', 'Wake-source enables (ONOFF_LONG bit 13 must be set before power-down)', 1),
    (0x01, 'SYS_CTL1', 'EN_S1 and wake flags: which event powered this boot', 1),
    (0x02, 'SYS_CTL2', 'ON/OFF key: press time, long-press RESET enable (bit 9) and reset time (bits 8:7) - '
     'the restart observed on 2026-12-01', 1),
    (0x03, 'SYS_CTL3', 'S2/S3 enables and S2/S3->S1 timers', 1),
    *[(r, f'SYS_CTL{r}', 'System control / pstore fields', 2) for r in range(4, 10)],
    (0x0a, 'BAT_CTL0', 'Battery control', 2), (0x0b, 'BAT_CTL1', 'Battery control', 2),
    (0x0c, 'VBUS_CTL0', 'USB power path', 2), (0x0d, 'VBUS_CTL1', 'USB power path', 2),
    (0x0e, 'WALL_CTL0', 'Wall power path', 2), (0x0f, 'WALL_CTL1', 'Wall power path', 2),
    *[(0x11 + 3 * i + j, f'DC{i + 1}_CTL{j}', 'DC-DC regulator configuration readback (no voltage derived here)', 1)
      for i in range(3) for j in range(3)],
    (0x1a, 'DC4_CTL0', 'DC-DC4', 2), (0x1b, 'DC4_CTL1', 'DC-DC4', 2), (0x1c, 'DC5_CTL0', 'DC-DC5', 2),
    (0x1d, 'DC5_CTL1', 'DC-DC5', 2),
    *[(0x1e + i, f'LDO{i + 1}_CTL', 'LDO configuration readback', 2) for i in range(11)],
    (0x29, 'SWITCH_CTL', 'Load switch', 2), (0x35, 'UV_STATUS', 'Undervoltage status (loader ADFU decision bit 1)', 1),
    (0x39, 'CHARGER_CTL0', 'Charger enable (U-Boot clears bit 15)', 2), (0x3a, 'CHARGER_CTL1', 'Charger status', 1),
    (0x3b, 'CHARGER_CTL2', 'Charger', 2), (0x3d, 'APDS_CTL', 'Power path / adapter detection', 1),
    (0x40, 'BATVADC', 'Battery voltage ADC (battery level at test time)', 1), (0x41, 'BATIADC', 'Battery current', 2),
    (0x42, 'WALLVADC', 'Wall voltage (charger presence)', 1), (0x44, 'VBUSVADC', 'USB voltage (cable presence)', 1),
    (0x4c, 'ICTEMPADC', 'PMIC die temperature ADC (heat check)', 1), (0x51, 'BDG_CTL', 'Bandgap (U-Boot sets bit 11)', 2),
    *[(0x5d + i, f'FW_USE{i}', 'Firmware pstore words (suspend/reboot flags)', 2) for i in range(5)],
    (0x62, 'ABNORMAL_STATUS', 'Abnormal power-event status', 1),
]


def pmic_rows():
    rows = []
    for reg, name, purpose, prio in PMIC_REGS:
        rows.append(dict(id=f'pmic.{name.lower()}', name=f'ATC2603C {name} (reg {reg:#04x})', kind='pmic', cls='C4',
                         pmic_reg=reg, width=16, gate='pmic-identity' if reg != 0xff else 'i2c1-ready',
                         section='pmic', priority=prio, purpose=purpose,
                         evidence=['atc2603c-h', 'vendor-uboot-i2c', 'vendor-uboot-pmu'],
                         semantics='I2C1 read of one 16-bit PMIC register with the exact stock U-Boot framing '
                                   '(slave 0x65, index, repeated start, 2 bytes MSB first); bounded 500 ms poll',
                         side_effects='controller writes to I2C1 CTL/DATCNT/TXDAT/CMD (and FIFOSTAT/FIFOCTL on '
                                      'error); bus traffic to the PMIC; no PMIC register is written'))
    return rows


TERMINATION = [
    dict(id='term.sys_ctl0', name='ATC2603C SYS_CTL0 wake sources', kind='pmic-write', cls='C5', pmic_reg=0x00,
         mask=0xffe0, value=0xe040, gate='profile-full; pmic-identity; export-complete; ONOFF_LONG_WK_EN already set',
         purpose='Wake sources for the power-down: RESET (6), ONOFF_LONG (13), WALL (14), VBUS (15); clears HDSW (7), '
                 'ALARM (8), REMCON (9), RESTART_EN (10), SGPIOIRQ (11), ONOFF_SHORT (12). Exactly the vendor '
                 'kernel owl_pm_halt() set for a battery-powered unit (bits 4:0 preserved).',
         evidence=['vendor-kernel-pm', 'mainline-poweroff', 'atc2603c-h'], order=1, verify='read back equals'),
    dict(id='term.sys_ctl3', name='ATC2603C SYS_CTL3 EN_S2/EN_S3', kind='pmic-write', cls='C5', pmic_reg=0x03,
         mask=0xc000, value=0x0000, gate='after term.sys_ctl0 verified',
         purpose='Select S4 (deep power-down) by clearing EN_S2 (15) and EN_S3 (14); all other bits preserved. '
                 'Identical to vendor _atc260x_pm_powerdown(deep_pwrdn=1), mainline deep_sleep and vendor U-Boot '
                 'atc260x_shutoff().', evidence=['vendor-kernel-pm', 'mainline-poweroff', 'atc2603c-h'], order=2,
         verify='read back equals'),
    dict(id='term.sys_ctl1', name='ATC2603C SYS_CTL1 EN_S1 clear', kind='pmic-write', cls='C5', pmic_reg=0x01,
         mask=0x0001, value=0x0000, gate='after term.sys_ctl3 verified',
         purpose='Leave S1 (the power-down trigger). Written once; never retried. The runtime then waits up to 3 s '
                 'and reports SHUTDOWN FAILED if it is still running.',
         evidence=['vendor-kernel-pm', 'mainline-poweroff', 'atc2603c-h'], order=3, verify='none (power is removed)'),
]

EXCLUDED = [
    ('gicc.iar', 'GICC_IAR 0xb002010c', 'reading acknowledges the highest-priority pending interrupt (changes GIC '
     'state)'),
    ('scu.invalidate', 'SCU Invalidate All 0xb002000c', 'write-only operation register'),
    ('wdt.disable', 'Watchdog Disable 0xb0020634', 'write-only unlock sequence register'),
    ('sd2.dat', 'SD2 SD_DAT FIFO 0xb0238028', 'data port: a read pops the FIFO'),
    ('uart3.rxdat', 'UART3 RXDAT 0xb0126004', 'data port: a read pops the receive FIFO'),
    ('uart3.txdat', 'UART3 TXDAT 0xb0126008', 'write-only data port'),
    ('i2c1.rxdat', 'I2C1 RXDAT 0xb0174014 (outside a PMIC read)', 'data port: only read inside the reviewed '
     'transaction, after CECB, exactly DATCNT times'),
    ('chipid', 'CHIPID/eFuse block 0xb0150000', 'active key-write/read transaction and a potentially unique chip '
     'identifier'),
    ('gpio.intc', 'GPIO interrupt pending/control (INTC_GPIOx)', 'pending bits with uncertain clear-on-read '
     'semantics'),
    ('sirq', 'External interrupt controller 0xb01b0200', 'pending/acknowledge semantics not reviewed'),
    ('dma.global', 'DMA global IRQ pending registers 0xb0260000..', 'semantics only partially documented; channel '
     'START registers answer the quiescence question'),
    ('hdmi', 'HDMI/I2C2 (0xb02c0000, 0xb0178000)', 'U-Boot stops at an unmodelled I2C2 read with HDMI present; block '
     'clock state unknown'),
    ('ddr.mem-test', 'DRAM capacity probing or memory test', 'destructive or aliasing; not needed for the end-state '
     'capture'),
    ('pmic.efuse', 'ATC2603C EFUSE_DAT/CRTL (0x5a-0x5c)', 'eFuse access may require control writes and could expose '
     'a unique identifier'),
    ('pmic.rtc', 'ATC2603C RTC registers (0x52-0x59)', 'not needed; wall-clock time is not collected'),
    ('pmic.ints_pd', 'ATC2603C INTS_PD / SYS_PENDING', 'pending registers; clear semantics not reviewed'),
    ('pmic.regulator-writes', 'Any ATC2603C regulator/charger/voltage write', 'forbidden by the assignment; no '
     'value is guessed'),
    ('i2c.other-buses', 'I2C0/2/3 transactions', 'not needed and not reviewed'),
    ('cp15.writes', 'CP15 writes other than VBAR', 'MMU, caches, ACTLR, CPACR and CSSELR are left exactly as '
     'inherited; VBAR is the only CP15 write (after VBAR is captured)'),
    ('mode.monitor', 'Monitor-mode banked registers', 'entering Monitor mode is UNPREDICTABLE from Non-secure state'),
    ('fp.fpsid', 'FPSID/MVFR via VMRS', 'requires CPACR/FPEXC changes in the general case'),
    ('sd.commands', 'Any SD command or storage access', 'the default profile never touches storage; SD export is '
     'deferred (reports/bare-metal-diagnostic-runtime.md §9)'),
]


def rows():
    out = cpu_rows() + mpcore_rows() + soc_rows() + ram_rows() + pmic_rows()
    for i, r in enumerate(out):
        r['index'] = i
        r.setdefault('repeat', 1)
        r['status'] = 'implemented'
        r['safety'] = {'C1': 'architectural read', 'C2': 'verified RAM read', 'C3': 'reviewed non-destructive MMIO read',
                       'C4': 'active I2C read transaction (profile full only)'}[r['cls']]
    ids = [r['id'] for r in out]
    if len(set(ids)) != len(ids):
        raise SystemExit(f'duplicate ids: {sorted({i for i in ids if ids.count(i) > 1})}')
    return out


def document():
    ms = rows()
    return dict(
        schema_version=SCHEMA_VERSION, payload='ATM7039S diag-2',
        note='Reviewed allowlist. Generated by baremetal/diag/inventory.py; build.py and emulate.py enforce it. '
             'Predicted values live in expected-capture.json, never here.',
        classes={'C1': 'documented architectural register read', 'C2': 'verified ordinary RAM read',
                 'C3': 'reviewed non-destructive MMIO read', 'C4': 'active peripheral transaction (I2C1 PMIC read)',
                 'C5': 'explicitly approved termination write', 'C6': 'excluded'},
        profiles={'full': ['C1', 'C2', 'C3', 'C4', 'C5'], 'readonly': ['C1', 'C2', 'C3']},
        gates={k: (v if isinstance(v, str) or v is None else dict(register=f'CMU_DEVCLKEN{v[0]}', bit=v[1], module=v[2]))
               for k, v in GATES.items()},
        sources=SOURCES, measurements=ms, termination=TERMINATION,
        excluded=[dict(id=i, name=n, cls='C6', reason=r) for i, n, r in EXCLUDED],
        allowed_writes=dict(
            mmio=[dict(address=0xb0174000 + o, name=f'I2C1 {n}', profile='full', purpose=p) for o, n, p in (
                (0x00, 'CTL', 'write 0x80 (enable, no IRQ) before each transfer, as stock i2c_transfer()'),
                (0x24, 'DATCNT', 'data byte count'), (0x10, 'TXDAT', 'slave address, register index, data bytes'),
                (0x18, 'CMD', 'stock command words 0x8f35 (read) / 0x8d05 (write)'),
                (0x20, 'FIFOSTAT', 'write RNB (2) to clear a NACK, error path only'),
                (0x1c, 'FIFOCTL', 'write 0x06 to reset FIFOs, error path only'))],
            ram='the runtime\'s own regions only (see memory map) and the framebuffer [0x0fc00000, 0x0fd2c000)',
            cp15=['VBAR (after capture)']),
    )


def serial(doc):
    return json.dumps(doc, indent=1, sort_keys=True) + '\n'


def digest():
    return hashlib.sha256(serial(document()).encode()).hexdigest()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--write', action='store_true')
    a = p.parse_args(argv)
    text = serial(document())
    if a.write:
        OUT_JSON.write_text(text)
        print(f'wrote {OUT_JSON} ({len(document()["measurements"])} measurements)')
        return 0
    if not OUT_JSON.exists() or OUT_JSON.read_text() != text:
        print('measurements.json differs from inventory.py (run with --write after review)', file=sys.stderr)
        return 1
    print(f'measurements.json matches ({len(document()["measurements"])} measurements)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
