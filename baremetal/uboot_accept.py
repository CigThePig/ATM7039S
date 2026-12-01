#!/usr/bin/env python3
"""Does the original U-Boot accept the diagnostic image and jump to it? A representative emulated check.

Firmware-backed and local only (needs the pinned Koriki v1.0 image, tools/acquire_firmware.py):

    python baremetal/uboot_accept.py --firmware-dir DIR [--image baremetal/out/fb_diag.uimg] [--output result.json]

Method (Koriki v1.0, SD2, modeled 256 MiB, the PR #10 representative scenario):

1. A *fresh* verified replay of checkpoint I (``uboot_relocation.replay``: cold boot through the original loader,
   app.bin and U-Boot to the first ``main_loop`` entry; the record must equal the committed identity and
   ``verify_live_state`` must pass). No reused checkpoint state.
2. The runtime is released through the standard ``ContinuationGuard`` (all six capabilities), stopping before the
   first instruction at the payload entry 0x8000.
3. After the release, and declared in the result, the card model reads through an overlay: FAT partition 1's
   ``/uImage`` directory entry size and the first data clusters of its existing chain hold the diagnostic image.
   Everything else on the card (uEnv.txt, ramdisk.img, kernel.dtb, the raw loader and U-Boot) is the verified
   image, byte for byte. This mirrors replacing one file on the spare card; the physical cluster placement chosen
   by Windows may differ, which does not change the FAT semantics U-Boot uses.
4. The original instructions then run the stock command loop: uEnv.txt, fatload of the three files, ``bootm``
   with its legacy header and CRC checks, FDT fixups, ``cleanup_before_linux`` and the jump.

Recorded: the console, the terminal, the CPU state at the boundary, the 64-byte header and payload bytes in
memory at 0x7fc0 against the image file, the MMIO words written during the continuation, and every CPU store
into the framebuffer during the continuation. This establishes acceptance by the original U-Boot *under the
declared emulation models*; it is not a physical observation and it does not execute the payload.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(HERE))

SECTOR = 512
PART1_LBA = 16384                     # 8 MiB (evidence/firmware/koriki-v1.0.json)
ENTRY = 0x8000
UIMAGE_ADDRESS = 0x7FC0
FB = (0x0FC00000, 0x0FD2C000)
UART_TX = (0xB0126008, 0xB012A008)  # tools/uboot_startup.UART_TX (kept local: no Unicorn import; tested)


class FatFile:
    """Locate a root-directory file of a FAT32 volume: its directory-entry location and cluster chain."""

    def __init__(self, sectors, part_lba, name83):
        bs = sectors(part_lba, 1)
        bps, spc, reserved, nfats = struct.unpack_from('<HBHB', bs, 11)
        fatsz, root = struct.unpack_from('<I', bs, 36)[0], struct.unpack_from('<I', bs, 44)[0]
        if bps != SECTOR or struct.unpack_from('<H', bs, 22)[0] != 0 or not fatsz:
            raise ValueError('partition 1 is not FAT32 with 512-byte sectors')
        self.sectors, self.spc = sectors, spc
        self.fat_lba = part_lba + reserved
        self.data_lba = part_lba + reserved + nfats * fatsz
        self.entry = None
        for cluster in self.chain(root):
            lba = self.cluster_lba(cluster)
            block = sectors(lba, spc)
            for off in range(0, len(block), 32):
                e = block[off:off + 32]
                if e[0] == 0:
                    break
                if e[0] == 0xE5 or e[11] == 0x0F:
                    continue
                if e[:11] == name83:
                    first = struct.unpack_from('<H', e, 20)[0] << 16 | struct.unpack_from('<H', e, 26)[0]
                    self.entry = dict(lba=lba + off // SECTOR, offset=off % SECTOR, first=first,
                                      size=struct.unpack_from('<I', e, 28)[0])
            if self.entry:
                break
        if self.entry is None:
            raise ValueError(f'{name83!r} not found in the root directory')
        self.clusters = self.chain(self.entry['first'])

    def cluster_lba(self, cluster):
        return self.data_lba + (cluster - 2) * self.spc

    def chain(self, cluster):
        out = []
        while 2 <= cluster < 0x0FFFFFF8:
            out.append(cluster)
            fat = self.sectors(self.fat_lba + cluster * 4 // SECTOR, 1)
            cluster = struct.unpack_from('<I', fat, cluster * 4 % SECTOR)[0] & 0x0FFFFFFF
            if len(out) > 1 << 20:
                raise ValueError('FAT chain loop')
        return out


class Overlay:
    """The verified card image with one file's directory size and leading data sectors replaced."""

    def __init__(self, disk, patches):
        self.disk, self.patches, self.size = disk, patches, disk.size
        self.identity = dict(base='replay-verified koriki-v1.0 image',
                             overlay_sectors=len(patches),
                             overlay_sha256=hashlib.sha256(b''.join(struct.pack('<Q', k) + v for k, v in
                                                                   sorted(patches.items()))).hexdigest())
        self.patched_reads = 0

    def sectors(self, lba, count):
        data = bytearray(self.disk.sectors(lba, count))
        for i in range(count):
            p = self.patches.get(lba + i)
            if p is not None:
                data[i * SECTOR:(i + 1) * SECTOR] = p
                self.patched_reads += 1
        return bytes(data)


def overlay_for(disk, image):
    f = FatFile(disk.sectors, PART1_LBA, b'UIMAGE     ')
    cluster_bytes = f.spc * SECTOR
    need = -(-len(image) // cluster_bytes)
    if need > len(f.clusters):
        raise ValueError('image larger than the existing uImage cluster chain')
    patches = {}
    entry_sector = bytearray(disk.sectors(f.entry['lba'], 1))
    struct.pack_into('<I', entry_sector, f.entry['offset'] + 28, len(image))
    patches[f.entry['lba']] = bytes(entry_sector)
    for i in range(-(-len(image) // SECTOR)):
        cluster, within = f.clusters[i * SECTOR // cluster_bytes], (i * SECTOR) % cluster_bytes
        lba = f.cluster_lba(cluster) + within // SECTOR
        chunk = image[i * SECTOR:(i + 1) * SECTOR]
        original = disk.sectors(lba, 1)
        patches[lba] = chunk + original[len(chunk):]       # the rest of the sector keeps the old (unread) bytes
    return Overlay(disk, patches), dict(original_size=f.entry['size'], first_cluster=f.entry['first'],
                                        chain_clusters=len(f.clusters), cluster_bytes=cluster_bytes,
                                        replaced_size=len(image), patched_sectors=sorted(patches))


def continuation_mmio_writes(before, after):
    """Count the runtime's modeled access events, including repeats and device-dispatched writes."""
    rows = []
    for (pc, op, address, size, rule), count in after.items():
        delta = count - before.get((pc, op, address, size, rule), 0)
        if delta < 0:
            raise ValueError('MMIO counter decreased during continuation')
        if op != 'write' or not delta:
            continue
        # These are the narrowly scoped console and read-only SD/DMA paths. The latter's
        # model refuses card writes, unsupported commands and non-FIFO-to-RAM transfers.
        if address in UART_TX and rule == 'register file':
            purpose = 'console TX'
        elif rule == 'OwlSdHost model' and 0xb0238000 <= address < 0xb0238038:
            purpose = 'SD2 read-only backing model'
        elif rule == 'OwlDma model':
            purpose = 'modeled MMC FIFO-to-RAM DMA'
        else:
            purpose = 'requires review'
        rows.append(dict(linked_pc=pc, address=address, width=size, rule=rule, count=delta, purpose=purpose))
    return sorted(rows, key=lambda r: (r['address'], r['width'], str(r['linked_pc']), r['rule']))


def accept(directory, image, budget=80_000_000):
    import continuation_policy as cpolicy
    import uboot_memory as mem
    from unicorn import UC_HOOK_MEM_WRITE
    reloc = mem.reloc
    release, scenario = 'koriki-v1.0', 'sd2-reference'
    rec = mem.committed_record(release, scenario, mem.I)
    fb_stores = []

    def on_fb_write(uc, access, address, size, value, _):
        fb_stores.append([address, size])
    with reloc.replay(directory, release, scenario, mem.I, rec['sha256']) as (rt, record):
        mmio_before = rt.mmio_rows.copy()
        # Display-related register words as the model holds them at I (written by U-Boot's splash path; values only,
        # semantics not established here). Read from the model's register map, not from hardware.
        display = {f'{a:#010x}': f'{v:#010x}' for a, v in sorted(rt.h.regs.items())
                   if 0xB0290000 <= a < 0xB02B0000 or 0xB02E0000 <= a < 0xB02F0000}
        fb_words = sorted(f'{a:#010x}' for a, v in rt.h.regs.items() if v == FB[0])
        console_start = len(rt.console)
        policy = cpolicy.ContinuationPolicy(stop_at=(ENTRY,), budget=budget,
                                            observers=((UC_HOOK_MEM_WRITE, on_fb_write, FB[0], FB[1] - 1),),
                                            name='pr11-baremetal-uboot-acceptance')
        guard = rt.release_for_continuation(policy)
        card = rt.sd[rt.boot_slot].card
        overlay, layout = overlay_for(card.disk, image)
        card.disk = overlay                                   # declared substitution (see the module docstring)
        terminal = guard.run()
        h = rt.h
        cpsr, sctlr = h.reg('cpsr'), reloc.cpu_state(h, banked=False)['cp15']['sctlr'] or 0
        in_memory = bytes(h.uc.mem_read(UIMAGE_ADDRESS, len(image)))
        reached = terminal['outcome'] == 'continuation-boundary' and h.reg('pc') == ENTRY
        console = rt.console[console_start:].decode('latin-1')
        mmio_events = continuation_mmio_writes(mmio_before, rt.mmio_rows)
        summary = rt.end_continuation()
        return dict(
            classification='emulated original-firmware acceptance check (not a hardware observation)',
            release=release, scenario=scenario, start_checkpoint=dict(name=mem.I, sha256=rec['sha256'],
                                                                      fresh_replay=True, live_state_verified=True),
            substitution=dict(card_file='/uImage', image_sha256=hashlib.sha256(image).hexdigest(),
                              image_size=len(image), overlay_identity=overlay.identity,
                              patched_sector_reads=overlay.patched_reads, layout=layout),
            terminal=dict(terminal), reached_payload_entry=reached,
            cpu=dict(pc=h.reg('pc'), r0=h.reg('r0'), r1=h.reg('r1'), r2=h.reg('r2'), cpsr=cpsr, mode=cpsr & 0x1F,
                     thumb=bool(cpsr & 0x20), irq_masked=bool(cpsr & 0x80), fiq_masked=bool(cpsr & 0x40),
                     abort_masked=bool(cpsr & 0x100), sctlr=sctlr, mmu=bool(sctlr & 1), dcache=bool(sctlr & 4),
                     icache=bool(sctlr & 0x1000)),
            image_in_memory_matches=in_memory == image,
            display_registers_at_I=display, registers_holding_framebuffer_base=fb_words,
            mmio_written_during_continuation=sorted({r['address'] for r in mmio_events}),
            mmio_write_events=mmio_events,
            unexpected_mmio_writes=[r for r in mmio_events if r['purpose'] == 'requires review'],
            framebuffer_stores_during_continuation=len(fb_stores),
            guard=dict(violations=summary.get('violation_count'), state=summary.get('state')),
            console=console[-3000:])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--firmware-dir', type=Path, required=True)
    p.add_argument('--image', type=Path, default=HERE / 'out' / 'fb_diag.uimg')
    p.add_argument('--output', type=Path)
    a = p.parse_args(argv)
    result = accept(a.firmware_dir, a.image.read_bytes())
    text = json.dumps(result, indent=1, sort_keys=True, default=str)
    if a.output:
        a.output.write_text(text + '\n')
    print(text)
    ok = (result['reached_payload_entry'] and result['image_in_memory_matches'] and
          'Verifying Checksum ... OK' in result['console'] and result['guard']['violations'] == 0
          and not result['unexpected_mmio_writes'])
    print('ACCEPTED (emulated)' if ok else 'NOT ACCEPTED')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
