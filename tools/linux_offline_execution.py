#!/usr/bin/env python3
"""Continue the firmware-backed boot past the Linux entry into the real compiled zImage (PR #12 part 2, section 12).

Used by ``tools/linux_uboot_acceptance.py candidate --continue-into-linux --kbuild DIR``. The *same* guarded
continuation that executed the original U-Boot up to the legacy entry 0x8000 is resumed (``guard.resume()``)
through a fixed list of boundaries that are computed **before** execution from the build's own artifacts:

  B0 linux-entry              0x8000 (first zImage instruction; U-Boot handoff checked by acceptance)
  B1 decompressor-relocated   relocated ``restart`` = dest + (restart - (restart & ~31)), with ``dest`` predicted by
                              tools/linux_memory_layout.py from compressed/vmlinux symbols (head.S arithmetic)
  B2 decompression-complete   relocated ``__enter_kernel`` (decompress_kernel returned, caches cleaned and off)
  B3 kernel-entry             0x8000 again: first instruction of the decompressed kernel (arch/arm/kernel/head.S)
  B4 kernel-virtual           ``__mmap_switched`` (first instruction at a kernel virtual address: MMU on)
  F  decompressor-error       relocated ``error`` (inflate failure loop): a failure terminal, never expected

Reaching B1 at exactly the predicted address is a check of the memory model's relocation prediction. At every
boundary the CPU state, CP15 SCTLR/TTBR0, the block count and the SHA-256 of every protected region are recorded;
at B2 the decompressed bytes at [0x8000, 0x8000 + inflated) are compared with ``arch/arm/boot/Image``. A write
observer (installed through the guard, observe-only) records every store into a protected region after B0, and
MMIO, I2C and GPIO activity after B0 is counted from the runtime's own logs.

What this is and is not:
* genuine instruction execution of the real compiled decompressor and early kernel by Unicorn's ARM core, from the
  machine state the original U-Boot produced; no instruction is skipped, replaced or forced;
* caches, TLB maintenance, branch prediction and write buffers are not modelled (Unicorn executes cache
  maintenance as no-ops), so cache-coherency faults that would appear on hardware cannot appear here;
* the CPU model is Unicorn's, not a physically identified Cortex-A9 r4p1 (MIDR read by the kernel is reported);
* the run stops at B4: continuing into start_kernel needs the guard's bounds extended to kernel virtual addresses
  and the GIC/Owl-timer accesses of the next phases resolved through the PR #10 device models, which are not
  Linux-driver models. That boundary and its reason are reported.
Reaching B4 is not a Linux boot.
"""
import hashlib
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import linux_artifacts  # noqa: E402
import linux_memory_layout as lml  # noqa: E402

ENTRY = 0x8000
KERNEL_VIRT = 0xC0000000
INITRD = 0x02000000
DTB = 0x03800000
FB = (0x0FC00000, 0x0FD2C000)
KINFO = (0x0FB00000, 0x0FC00000)
BOUNDARIES = ('linux-entry', 'decompressor-relocated', 'decompression-complete', 'kernel-entry', 'kernel-virtual')
# Optional bounded extension into start_kernel (--deep): function entries in call order, all before the first
# GIC access (init_IRQ is the stop *before* the interrupt controller is touched).
DEEP = (('start-kernel', 'start_kernel'), ('setup-arch', 'setup_arch'), ('paging-init', 'paging_init'),
        ('unflatten-device-tree', 'unflatten_device_tree'), ('mm-core-init', 'mm_core_init'),
        ('sched-init', 'sched_init'), ('init-irq', 'init_IRQ'))


def system_map(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        if len(parts) == 3:
            out.setdefault(parts[2], int(parts[0], 16))
    return out


class LinuxContinuation:
    """Plan (computed before execution) and recorder for the continuation into the real zImage."""

    def __init__(self, kbuild, initrd_payload_size, final_dtb_size_bound=0x3000, deep=False):
        kb = Path(kbuild)
        self.zimage = (kb / 'arch/arm/boot/zImage').read_bytes()
        self.image = (kb / 'arch/arm/boot/Image').read_bytes()
        z = lml.zimage_info(self.zimage)
        dm = linux_artifacts.decompressor_measurements(kb / 'arch/arm/boot/compressed/vmlinux')
        _, dsyms, _ = linux_artifacts.elf_symbols(kb / 'arch/arm/boot/compressed/vmlinux')
        ksyms = system_map(kb / 'System.map')
        r = lml.relocation_from(dm)
        self.dest = (ENTRY + z['inflated_size'] + r['reloc_code_size']) & ~255
        self.offset = self.dest - r['copy_start']
        copy_len = (dm['edata'] - r['copy_start'] + 31) & ~31
        self.inflated = z['inflated_size']
        self.addresses = {
            'linux-entry': ENTRY,
            'decompressor-relocated': dsyms['restart'] + self.offset,
            'decompression-complete': dsyms['__enter_kernel'] + self.offset,
            'kernel-entry': ENTRY,
            'kernel-virtual': ksyms['__mmap_switched'],
        }
        self.boundaries = list(BOUNDARIES)
        self.extra_readable = ()
        if deep:
            for name, sym in DEEP:
                self.addresses[name] = ksyms[sym]
                self.boundaries.append(name)
            # Kernel linear map of the modelled RAM (reads through the kernel's own page tables).
            self.extra_readable = ((KERNEL_VIRT, KERNEL_VIRT + 0x10000000),)
        self.ksyms = ksyms
        self.error_address = dsyms['error'] + self.offset
        self.stops = tuple(sorted({*self.addresses.values(), self.error_address}))
        self.executable = ((ENTRY, ENTRY + max(len(self.zimage), self.inflated)),
                           (self.dest, self.dest + copy_len),
                           (KERNEL_VIRT + ENTRY, KERNEL_VIRT + ENTRY + self.inflated))
        self.protected = dict(initrd=(INITRD, INITRD + initrd_payload_size), framebuffer=FB, kinfo=KINFO)
        self.dtb_bound = final_dtb_size_bound
        self.plan = dict(
            relocation=dict(dest=hex(self.dest), offset=hex(self.offset), copy_start=hex(r['copy_start']),
                            copy_length=hex(copy_len), reloc_code_size=hex(r['reloc_code_size']),
                            source='tools/linux_memory_layout.py relocation_from (compressed/head.S arithmetic) '
                                   'applied to the decompressor ELF symbols, before execution'),
            boundaries={k: hex(v) for k, v in self.addresses.items()}, failure_stop=hex(self.error_address),
            executable=[[hex(a), hex(b)] for a, b in self.executable],
            protected={k: [hex(a), hex(b)] for k, (a, b) in self.protected.items()})
        self.armed = False
        self.protected_writes = []
        self.records = []

    # ---------------------------------------------------------------- observers
    def observers(self):
        from unicorn import UC_HOOK_MEM_WRITE

        def on_write(uc, access, address, size, value, user):
            if self.armed and len(self.protected_writes) < 64:
                phys = address - KERNEL_VIRT if address >= KERNEL_VIRT else address   # kernel linear-map alias
                for name, (a, b) in self.regions().items():
                    if phys < b and a < phys + size:
                        self.protected_writes.append(dict(region=name, address=hex(address), physical=hex(phys),
                                                          size=size, pc=hex(uc.reg_read(_pc_reg()))))
        lo = min(min(a for a, _ in self.protected.values()), DTB)
        hi = max(b for _, b in self.protected.values())
        # Physical/identity addresses (decompressor, early head.S) and the kernel linear map (PAGE_OFFSET 0xc0000000,
        # PHYS_OFFSET 0 with AUTO_ZRELADDR at 0x8000) of the same regions.
        return ((UC_HOOK_MEM_WRITE, on_write, lo, hi - 1),
                (UC_HOOK_MEM_WRITE, on_write, KERNEL_VIRT + lo, KERNEL_VIRT + hi - 1))

    def regions(self):
        r = dict(self.protected)
        r['dtb'] = (DTB, DTB + self.final_dtb_size)
        return r

    # ---------------------------------------------------------------- recording
    def snapshot(self, rt, name, guard):
        h = rt.h
        regs = {k: h.reg(k) for k in ('pc', 'r0', 'r1', 'r2', 'r3', 'r4', 'r7', 'sp', 'lr', 'cpsr')}
        cp15 = {}
        for nm, args in (('sctlr', (15, 0, 1, 0, 0, 0, 0)), ('ttbr0', (15, 0, 2, 0, 0, 0, 0)),
                         ('dacr', (15, 0, 3, 0, 0, 0, 0)), ('midr', (15, 0, 0, 0, 0, 0, 0))):
            try:
                cp15[nm] = h.uc.cpr_read(*args)
            except Exception:  # noqa: BLE001 - reported as unavailable
                cp15[nm] = None
        hashes = {k: read_sparse(h.uc, a, b)[0] for k, (a, b) in self.regions().items()}
        rec = dict(boundary=name, expected_pc=hex(self.addresses[name]), reached_pc=hex(regs['pc']),
                   at_expected_address=regs['pc'] == self.addresses[name],
                   registers={k: hex(v) for k, v in regs.items()},
                   cp15={k: (hex(v) if v is not None else None) for k, v in cp15.items()},
                   blocks_since_uboot_release=guard.blocks, region_sha256=hashes,
                   mmio_accesses_since_entry=sum(rt.mmio_rows.values()) - self.mmio_at_entry,
                   i2c_transactions_since_entry=len(rt.i2c.transactions) - self.i2c_at_entry,
                   gpio_log_entries_since_entry=len(h.gpio.log) - self.gpio_at_entry)
        if name == 'decompression-complete':
            got = b''.join(bytes(h.uc.mem_read(a, min(0x1000, ENTRY + self.inflated - a)))
                           for a in range(ENTRY, ENTRY + self.inflated, 0x1000))
            rec['decompressed_image'] = dict(sha256=hashlib.sha256(got).hexdigest(),
                                             expected_sha256=hashlib.sha256(self.image).hexdigest(),
                                             identical_to_Image=got == self.image)
        if name == 'kernel-virtual':
            pgd = b''.join(bytes(h.uc.mem_read(a, 0x1000)) for a in range(0x4000, 0x8000, 0x1000))
            entries = struct.unpack('<4096I', pgd)
            rec['page_directory'] = dict(address='0x4000', nonzero_entries=sum(1 for e in entries if e),
                                         kernel_section_0xc00=hex(entries[0xC00]),
                                         identity_section_0x000=hex(entries[0]))
        self.records.append(rec)
        return rec

    def run(self, rt, guard, final_dtb_size, progress=print):
        """Called with the guard stopped at B0 (0x8000). Resumes through the remaining boundaries."""
        self.final_dtb_size = final_dtb_size
        self.mmio_at_entry = sum(rt.mmio_rows.values())
        self.i2c_at_entry = len(rt.i2c.transactions)
        self.gpio_at_entry = len(rt.h.gpio.log)
        self.snapshot(rt, 'linux-entry', guard)
        self.armed = True
        terminal = None
        for name in self.boundaries[1:]:
            progress(f'        resuming into Linux: next boundary {name} at {self.addresses[name]:#x} ...')
            guard.resume()
            terminal = guard.run()
            pc = rt.h.reg('pc')
            if terminal.get('outcome') != 'continuation-boundary':
                break
            if pc == self.error_address:
                terminal = dict(terminal, outcome='decompressor-error-path')
                break
            if pc != self.addresses[name]:
                terminal = dict(terminal, outcome='unexpected-boundary', expected=hex(self.addresses[name]))
                break
            self.snapshot(rt, name, guard)
        self.armed = False
        reached = [r['boundary'] for r in self.records]
        deepest = reached[-1]
        return dict(
            classification='genuine execution of the compiled zImage and early kernel instructions by the Unicorn ARM '
                           'core, continuing the emulated original-firmware boot (PR #10 models); caches and TLB '
                           'not modelled; not a hardware observation and not a Linux boot',
            plan=self.plan, boundaries=self.records, reached=reached, deepest_boundary=deepest,
            completed_all_boundaries=reached == self.boundaries,
            terminal={k: (hex(v) if isinstance(v, int) and k in ('pc', 'linked_pc') else v)
                      for k, v in (terminal or {}).items()},
            protected_region_writes_after_entry=self.protected_writes,
            kernel_log=self.kernel_log(rt) if deepest in dict(DEEP) else None,
            stop_reason=('planned stop at the last boundary: going further means the first GIC accesses (init_IRQ) '
                         'and Owl-timer accesses (time_init), which the PR #10 device models were not built to answer '
                         'for Linux drivers; kernel virtual-address stores are outside the guard write hook '
                         '([0, 2^31)), so deeper runs rely on the observer and region hashes for memory protection'
                         if reached == self.boundaries else 'execution did not reach the planned boundary'))

    def kernel_log(self, rt):
        """The kernel's printk records decoded from the ring buffer in emulated memory (tools/linux_printk.py)."""
        import linux_printk

        def read(addr, n):
            out = bytearray()
            for p in range(addr, addr + n, 0x1000):
                step = min(0x1000, addr + n - p)
                try:
                    out += rt.h.uc.mem_read(p, step)
                except Exception:  # noqa: BLE001 - never-backed page reads as zero
                    out += bytes(step)
            return bytes(out)
        try:
            recs, skipped = linux_printk.decode(read, self.ksyms, virt_to_phys=lambda v: v - KERNEL_VIRT)
        except KeyError:
            return None
        return dict(records=linux_printk.format_records(recs), skipped=skipped)


def read_sparse(uc, start, end):
    """SHA-256 of [start, end) where pages the model never backed read as zero (the runtime maps DRAM lazily);
    returns (digest, unbacked page count). Never invents contents: unbacked pages were never written."""
    h, p, unbacked = hashlib.sha256(), start, 0
    while p < end:
        step = min(0x1000 - (p & 0xFFF), end - p)
        try:
            h.update(bytes(uc.mem_read(p, step)))
        except Exception:  # noqa: BLE001 - unbacked page
            h.update(bytes(step))
            unbacked += 1
        p += step
    return h.hexdigest(), unbacked


def _pc_reg():
    from unicorn.arm_const import UC_ARM_REG_PC
    return UC_ARM_REG_PC


def checks(result, initrd_payload_size):
    """Named checks of a continuation result (used by the acceptance report)."""
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    by = {r['boundary']: r for r in result['boundaries']}
    add('every planned boundary reached in order', result['completed_all_boundaries'], result['reached'])
    b1 = by.get('decompressor-relocated')
    add('decompressor relocated itself to the address predicted by the memory model', b1 and b1['at_expected_address'],
        b1 and b1['reached_pc'])
    b2 = by.get('decompression-complete')
    add('decompressed kernel is byte-identical to arch/arm/boot/Image',
        b2 and b2['decompressed_image']['identical_to_Image'], b2 and b2['decompressed_image']['sha256'])
    b3 = by.get('kernel-entry')
    add('decompressed kernel entered at 0x8000 with r0 = 0 and r2 = DTB (0x3800000)',
        b3 and b3['registers']['r0'] == '0x0' and b3['registers']['r2'] == hex(DTB), b3 and b3['registers'])
    add('MMU and caches off at kernel entry (SCTLR.M = SCTLR.C = 0)',
        b3 and b3['cp15']['sctlr'] is not None and int(b3['cp15']['sctlr'], 16) & 0x5 == 0, b3 and b3['cp15'])
    b4 = by.get('kernel-virtual')
    add('kernel reached its first virtual-address instruction with the MMU on (SCTLR.M = 1)',
        b4 and b4['cp15']['sctlr'] is not None and int(b4['cp15']['sctlr'], 16) & 1, b4 and b4['cp15'])
    first = result['boundaries'][0] if result['boundaries'] else None
    if first:
        same = all(r['region_sha256'] == first['region_sha256'] for r in result['boundaries'])
        add('DTB, initrd, framebuffer and kinfo bytes unchanged at every boundary', same,
            {r['boundary']: {k: v[:12] for k, v in r['region_sha256'].items()} for r in result['boundaries']})
    add('no store into a protected region after the Linux entry', not result['protected_region_writes_after_entry'],
        result['protected_region_writes_after_entry'][:8])
    last = result['boundaries'][-1] if result['boundaries'] else {}
    add('no MMIO, I2C or GPIO access by Linux code up to the deepest boundary',
        last.get('mmio_accesses_since_entry') == 0 and last.get('i2c_transactions_since_entry') == 0
        and last.get('gpio_log_entries_since_entry') == 0,
        {k: last.get(k) for k in ('mmio_accesses_since_entry', 'i2c_transactions_since_entry',
                                  'gpio_log_entries_since_entry')})
    return rows
