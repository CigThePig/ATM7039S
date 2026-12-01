#!/usr/bin/env python3
"""Reproduce the static startup architecture of the pinned RG35XX U-Boot images."""
import argparse
from collections import Counter, defaultdict
import hashlib
from itertools import combinations
import json
from pathlib import Path
import re
import struct

from capstone import CS_GRP_CALL, CS_GRP_JUMP
from capstone.arm import ARM_CC_AL, ARM_OP_IMM, ARM_OP_MEM, ARM_OP_REG, ARM_REG_PC, ARM_REG_R9

import boot_chain as boot
from firmware_catalogue import regular
from predram_analysis import manifest
from unified_uboot import fdt_layout

ROOT = Path(__file__).resolve().parents[1]
BASELINE = '9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3'
RELEASES = ('stock-221203', 'stock-221223', 'stock-230309', 'stock-20231014', 'koriki-v1.0')
EVIDENCE = ROOT / 'evidence/firmware/uboot-static-analysis.json'
SOURCE_PINS = ROOT / 'specifications/uboot-static-source-references.json'
U32 = 1 << 32
HEADER_SIZE = 64
RELATIVE = 23
CLASSIFIED = 'statically derived behavior'


def verified_image(path, pin):
    regular(path)
    with path.open('rb') as stream:
        if stream.seek(0, 2) != pin['expanded_size']:
            raise ValueError(f'{path.name}: expanded image size differs from manifest')
        stream.seek(0)
        if hashlib.file_digest(stream, 'sha256').hexdigest() != pin['expanded_sha256']:
            raise ValueError(f'{path.name}: expanded image SHA-256 differs from manifest')
        stream.seek(boot.UBOOT_DISK)
        header = stream.read(HEADER_SIZE)
        if len(header) != HEADER_SIZE:
            raise ValueError('truncated U-Boot image header')
        size = struct.unpack_from('>I', header, 12)[0]
        if not 0 < size <= 8 * 1024 * 1024 or boot.UBOOT_DISK + HEADER_SIZE + size > pin['expanded_size']:
            raise ValueError('unsupported or truncated U-Boot image extent')
        payload = stream.read(size)
    return image_identity(header, payload), payload


def image_identity(header, payload):
    if len(header) != HEADER_SIZE or len(payload) != struct.unpack_from('>I', header, 12)[0]:
        raise ValueError('truncated or inconsistent U-Boot container size')
    info = boot.uimage_info(header + payload)
    if not (info['magic_ok'] and info['header_crc_ok'] and info['data_crc_ok']):
        raise ValueError('legacy U-Boot magic or CRC mismatch')
    if tuple(info[key] for key in ('os', 'arch', 'type', 'compression')) != (17, 2, 5, 0):
        raise ValueError('unsupported U-Boot legacy image format')
    load, entry = (int(info[key], 16) for key in ('load', 'entry'))
    if entry != load + HEADER_SIZE or entry % 32 or entry + len(payload) > U32:
        raise ValueError('unsupported U-Boot header/load/entry coordinates')
    header_crc, timestamp = struct.unpack_from('>II', header, 4)
    return dict(info, format='legacy uImage', disk_offset=boot.UBOOT_DISK,
                container_end=boot.UBOOT_DISK + HEADER_SIZE + len(payload),
                payload_disk_offset=boot.UBOOT_DISK + HEADER_SIZE,
                container_sha256=boot.sha(header + payload), payload_sha256=boot.sha(payload),
                header_crc32=header_crc, data_crc32=struct.unpack_from('>I', header, 24)[0],
                timestamp=timestamp, header_byte_order='big', instruction_set='A32', instruction_byte_order='little')


def span(ub, start, end):
    if not ub.base <= start <= end <= ub.base + len(ub.data):
        raise ValueError(f'payload span {start:#x}..{end:#x} is outside mapped bytes')
    return ub.data[start - ub.base:end - ub.base]


def decode(ub, address, count=1):
    if address % 4:
        raise ValueError(f'unaligned A32 address {address:#x}')
    result = boot.disasm(ub, address, count)
    if len(result) != count or any(i.size != 4 or not i.id for i in result):
        raise ValueError(f'invalid A32 instruction window at {address:#x}')
    return result


def literal(ub, ins):
    if not ins.mnemonic.startswith('ldr') or len(ins.operands) != 2:
        return None
    op = ins.operands[1]
    if op.type != ARM_OP_MEM or op.mem.base != ARM_REG_PC or op.mem.index:
        return None
    address = ins.address + 8 + op.mem.disp
    return dict(address=address, value=struct.unpack('<I', span(ub, address, address + 4))[0])


def edge(ub, ins):
    op = ins.operands[0] if ins.operands else None
    target = None
    if ins.group(CS_GRP_CALL) or ins.group(CS_GRP_JUMP):
        kind = 'call' if ins.group(CS_GRP_CALL) else 'branch'
        if op and op.type == ARM_OP_IMM:
            target = op.imm & (U32 - 1)
        elif ins.mnemonic == 'bx' and ins.op_str == 'lr':
            kind = 'return'
    elif ins.mnemonic.startswith('ldr') and op and op.type == ARM_OP_REG and op.reg == ARM_REG_PC:
        ptr = literal(ub, ins)
        kind = 'pc-load'
        target = ptr['value'] if ptr else None
    elif ins.mnemonic.startswith('mov') and op and op.type == ARM_OP_REG and op.reg == ARM_REG_PC:
        kind = 'return' if ins.op_str == 'pc, lr' else 'pc-write'
    elif ins.mnemonic.startswith(('pop', 'ldm')) and re.search(r'\bpc\b', ins.op_str):
        kind = 'return'
    else:
        return None
    return dict(site=ins.address, kind=kind, target=target, conditional=ins.cc != ARM_CC_AL)


def at(ub, address, mnemonic, operands=None):
    ins, = decode(ub, address)
    if ins.mnemonic != mnemonic or (operands is not None and ins.op_str != operands):
        raise ValueError(f'{address:#x}: expected {mnemonic} {operands or ""}; got {ins.mnemonic} {ins.op_str}')
    return ins


def target(ub, address, mnemonic='bl'):
    return edge(ub, at(ub, address, mnemonic))['target']


def pc_word(ub, address, mnemonic='ldr'):
    record = literal(ub, at(ub, address, mnemonic))
    if record is None:
        raise ValueError(f'{address:#x}: expected PC-relative literal')
    return record['value']


def array(ub, start, code_end, max_entries=96, *, allow_nonpointer=False):
    entries = []
    for address in range(start, start + 4 * (max_entries + 1), 4):
        value = struct.unpack('<I', span(ub, address, address + 4))[0]
        if value == 0 and entries:
            return dict(start=start, end=address + 4, terminator=address, entries=entries)
        if not ub.base <= value < code_end or value % 4:
            if entries and allow_nonpointer:
                return dict(start=start, end=address, terminator=None, entries=entries,
                            adjacent_word=value)
            raise ValueError(f'{address:#x}: initializer is not an aligned A32 target')
        entries.append(dict(slot=address, target=value))
    raise ValueError('initializer list has no bounded zero terminator')


def relocations(ub, start, end, copy_end):
    if start % 4 or not ub.base < copy_end <= start < end or (end - start) % 8:
        raise ValueError('invalid ELF32 Rel boundaries')
    types = Counter()
    sites = []
    for location, info in struct.iter_unpack('<II', span(ub, start, end)):
        kind = info & 0xff
        types[kind] += 1
        if ((location % 4 or not ub.base <= location <= copy_end - 4) or
                (kind == RELATIVE and info >> 8)):
            raise ValueError(f'malformed relocation at {start + 8 * len(sites):#x}')
        sites.append((location, info))
    duplicates = len(sites) - len({location for location, _ in sites})
    if duplicates:
        raise ValueError('duplicate relocation destinations')
    return dict(start=start, end=end, entry_bytes=8, count=len(sites), types=dict(sorted(types.items())),
                supported_types=[RELATIVE], skipped_types=sorted(set(types) - {RELATIVE}),
                first_target=min(location for location, _ in sites),
                last_target=max(location for location, _ in sites),
                samples=[dict(slot=start + index * 8, location=sites[index][0], info=sites[index][1],
                              initial_word=ub.word(sites[index][0])) for index in (0, len(sites) - 1)],
                table_sha256=boot.sha(span(ub, start, end)))


def relocation_word(destination, source, location, value, info):
    """Reference calculation for one observed REL write, with ARM word wrapping."""
    if any(not 0 <= n < U32 for n in (destination, source, location, value, info)):
        raise ValueError('relocation operands must be A32 unsigned words')
    if destination % 4 or source % 4 or location % 4:
        raise ValueError('unaligned A32 relocation address')
    if destination == source or info & 0xff != RELATIVE:
        return None
    if info >> 8:
        raise ValueError('relative relocation includes a symbol index')
    delta = destination - source
    return ((location + delta) % U32, (value + delta) % U32)


def down(value, alignment):
    if not 0 <= value < U32 or not 0 < alignment < U32 or alignment & (alignment - 1):
        raise ValueError('address outside A32 space or invalid power-of-two alignment')
    return value & -alignment


def subtract(value, size):
    if not 0 <= size <= value < U32:
        raise ValueError('reservation underflow or invalid A32 operand')
    return value - size


def reserve_reference(ram_top, image_size, fdt_size, *, existing_bd=None):
    """Checked synthetic calculation for the observed pre-relocation reservations.

    ram_top is the already selected usable top. This helper models the software
    cursor through the board-specific exception-stack reservation.
    """
    tlb = down(subtract(down(ram_top, 0x1000), 0x4000), 0x10000)
    code = down(subtract(tlb, image_size), 0x1000)
    heap = subtract(code, 0x2040000)
    if existing_bd is not None and (not 0 <= existing_bd < U32 or existing_bd % 4):
        raise ValueError('existing board-data pointer is not word-aligned A32 RAM')
    bd = subtract(heap, 0x50) if not existing_bd else existing_bd
    gd = subtract(heap if existing_bd else bd, 0xa8)
    fdt = None
    size = 0
    if fdt_size is not None:
        if fdt_size < 40:
            raise ValueError('invalid FDT totalsize')
        size = down(fdt_size + 0x101f, 32)
        fdt = subtract(gd, size)
    sp = down(subtract(gd if fdt is None else fdt, 16), 16)
    return dict(tlb=tlb, code=code, heap=heap, bd=bd, gd=gd, fdt=fdt, fdt_size=size,
                irq_sp=sp, sp=subtract(down(subtract(sp, 0x1400), 8), 16))


def instruction_rows(ub, instructions):
    rows = []
    for ins in instructions:
        row = [ins.address, ins.mnemonic, ins.op_str]
        ptr = literal(ub, ins)
        if ptr:
            row.append(ptr)
        rows.append(row)
    return rows


def cfg(ub, start, limit=96, *, stops=()):
    """Reachable instructions within one local routine. Calls record edges and continue."""
    seen = {}
    pending = [start]
    edges = {}
    while pending:
        address = pending.pop()
        if address in seen or address in stops and address != start:
            continue
        if not start <= address < start + limit * 4 or address + 3 not in ub:
            continue
        ins, = decode(ub, address)
        seen[address] = ins
        transfer = edge(ub, ins)
        if transfer:
            direct = transfer['target']
            if transfer['kind'] == 'branch' and direct is not None and start <= direct < start + limit * 4:
                pending.append(direct)
            edges[address] = transfer
            if transfer['kind'] != 'call' and not transfer['conditional']:
                continue
        pending.append(address + 4)
    return [seen[i] for i in sorted(seen)], [edges[i] for i in sorted(edges)]


def field_accesses(instructions):
    """Track r9 and immediate aliases locally, including a load of bd from gd+0."""
    aliases = {ARM_REG_R9: 'gd'}
    observations = []
    previous = None
    for ins in instructions:
        if previous is not None and ins.address != previous + 4:
            aliases = {ARM_REG_R9: 'gd'}
        previous = ins.address
        matched = None
        for op in ins.operands:
            if op.type != ARM_OP_MEM or op.mem.index or op.mem.base not in aliases or ins.writeback:
                continue
            if not ins.mnemonic.startswith(('ldr', 'str')):
                continue
            # The mnemonic contains a possible condition suffix after the size.
            name = ins.mnemonic[:3]
            suffix = ins.mnemonic[3:]
            width = 2 if suffix.startswith(('h', 'sh')) else 1 if suffix.startswith(('b', 'sb')) else (
                8 if suffix.startswith(('d', 'dab')) else 4)
            matched = (aliases[op.mem.base], op.mem.disp, width, 'read' if name == 'ldr' else 'write', ins.address)
            observations.append(matched)
        bind = None
        if ins.mnemonic == 'mov' and len(ins.operands) == 2 and ins.operands[1].type == ARM_OP_REG:
            bind = aliases.get(ins.operands[1].reg)
        if matched and matched[:4] == ('gd', 0, 4, 'read') and ins.mnemonic == 'ldr':
            bind = 'bd'
        _, writes = ins.regs_access()
        for register in writes:
            if register != ARM_REG_R9:
                aliases.pop(register, None)
        if ins.group(CS_GRP_CALL):
            aliases = {reg: kind for reg, kind in aliases.items() if ins.reg_name(reg) not in ('r0', 'r1', 'r2', 'r3', 'ip')}
        if bind and ins.operands[0].type == ARM_OP_REG and ins.operands[0].reg != ARM_REG_R9:
            aliases[ins.operands[0].reg] = bind
    return observations


EARLY_LABELS = (
    'monitor-length', 'control-fdt', 'early-noop-2', 'early-noop-3', 'early-noop-4',
    'control-fdt-check', 'early-noop-6', 'timer-init', 'default-environment', 'baudrate',
    'serial-dispatch', 'console-available', 'display-init', 'cpu-info', 'early-noop-14',
    'early-noop-15', 'reset-status', 'afi-dram-size', 'usable-ram-top', 'round-top',
    'reserve-tlb', 'reserve-hook', 'reserve-monitor', 'reserve-heap', 'reserve-board-data',
    'machine-id-hook', 'reserve-global-data', 'reserve-control-fdt', 'reserve-arch-hook',
    'reserve-stacks', 'publish-dram-bank', 'display-dram-bank', 'early-noop-32',
    'copy-control-fdt', 'prepare-relocation',
)
RUNTIME_LABELS = (
    'runtime-noop-0', 'relocation-flags', 'runtime-cache', 'monitor-length-after-relocation',
    'runtime-noop-4', 'init-runtime-heap', 'runtime-noop-6', 'serial-devices', 'board-init',
    'stdio-init', 'runtime-noop-10', 'power-init', 'mmc-init', 'nand-init', 'environment-init',
    'runtime-hook-15', 'boot-flag', 'runtime-hook-17', 'splash-init', 'stdio-devices',
    'jump-table', 'runtime-hook-21', 'console-init', 'interrupt-init', 'runtime-hook-24',
    'runtime-hook-25', 'net-init', 'command-loop',
)
FIELDS = {
    ('gd', 0): 'board data pointer',
    ('gd', 4): 'flags (including relocated bit 0)',
    ('gd', 8): 'baud rate',
    ('gd', 0x20): 'console available',
    ('gd', 0x24): 'environment address',
    ('gd', 0x28): 'environment validity',
    ('gd', 0x2c): 'usable RAM top',
    ('gd', 0x30): 'relocation cursor / destination',
    ('gd', 0x34): 'RAM size in bytes',
    ('gd', 0x38): 'monitor length including BSS',
    ('gd', 0x3c): 'pre-exception-stack cursor / irq_sp candidate',
    ('gd', 0x40): 'stack reservation cursor / final startup SP',
    ('gd', 0x44): 'relocation offset',
    ('gd', 0x48): 'new global data pointer',
    ('gd', 0x4c): 'control FDT pointer',
    ('gd', 0x50): 'new control FDT pointer',
    ('gd', 0x54): 'padded control FDT length',
    ('gd', 0x58): 'exported jump table pointer',
    ('gd', 0xa0): 'TLB base',
    ('gd', 0xa4): 'TLB length',
    ('bd', 0x40): 'Linux legacy machine number candidate',
    ('bd', 0x44): 'Linux legacy boot parameters candidate',
    ('bd', 0x48): 'first DRAM bank start',
    ('bd', 0x4c): 'first DRAM bank length',
}

# These checks bind formula and layout interpretations to each executable.
# Deltas are from the routines selected by their observed init-table order.
RESERVATION_CHECKS = {
    'monitor-length': ((0x10, 'str', 'r2, [sb, #0x38]'),),
    'afi-dram-size': ((0x08, 'cmp', 'r0, #0x800000'), (0x0c, 'movlo', 'r2, #0x1f000000'),
                      (0x10, 'strhs', 'r0, [sb, #0x34]'), (0x14, 'strlo', 'r2, [sb, #0x34]')),
    'usable-ram-top': ((4, 'mov', 'r4, #0'), (8, 'str', 'r4, [sb, #0x2c]'),
                       (0x18, 'add', 'r0, r0, r6'), (0x38, 'str', 'r2, [sb, #0x30]')),
    'round-top': ((8, 'bic', 'r3, r3, #0xff0'), (0xc, 'bic', 'r3, r3, #0xf')),
    'reserve-tlb': ((0, 'mov', 'r2, #0x4000'), (8, 'str', 'r2, [sb, #0xa4]'),
                    (0x14, 'rsb', 'r2, r2, r1'), (0x20, 'lsr', 'r2, r2, #0x10'),
                    (0x24, 'lsl', 'r2, r2, #0x10'), (0x30, 'str', 'r2, [sb, #0xa0]')),
    'reserve-monitor': ((0xc, 'rsb', 'r2, r2, r1'), (0x18, 'bic', 'r2, r2, #0xff0'),
                        (0x1c, 'bic', 'r2, r2, #0xf'), (0x28, 'str', 'r2, [sb, #0x40]')),
    'reserve-heap': ((8, 'sub', 'r2, r2, #0x2040000'),),
    'reserve-board-data': ((8, 'cmp', 'r1, #0'), (0x14, 'sub', 'r2, r2, #0x50'),
                           (0x20, 'str', 'r2, [sb]'), (0x24, 'mov', 'r2, #0x50')),
    'reserve-global-data': ((8, 'sub', 'r2, r2, #0xa8'), (0x14, 'str', 'r2, [sb, #0x48]')),
    'reserve-control-fdt': ((0xc, 'ldr', 'r2, [sb, #0x4c]'), (0x10, 'ldr', 'r2, [r2, #4]'),
                            (0x14, 'rev', 'r2, r2'), (0x18, 'add', 'r2, r2, #0x1000'),
                            (0x1c, 'add', 'r2, r2, #0x1f'), (0x20, 'bic', 'r2, r2, #0x1f'),
                            (0x24, 'str', 'r2, [sb, #0x54]'), (0x40, 'str', 'r2, [sb, #0x50]')),
    'reserve-stacks': ((4, 'sub', 'r2, r2, #0x10'), (0x10, 'bic', 'r2, r2, #0xf')),
    'reserve-exception-stacks': ((8, 'str', 'r2, [sb, #0x3c]'), (0x10, 'sub', 'r2, r2, #0x1400'),
                                 (0x1c, 'bic', 'r2, r2, #7'), (0x28, 'sub', 'r2, r2, #0x10')),
    'publish-dram-bank-writer': ((0x10, 'str', 'r2, [r3, #0x48]'), (0x18, 'str', 'r0, [r4, #0x4c]')),
    'copy-control-fdt': ((0x10, 'ldr', 'r0, [sb, #0x50]'), (0x14, 'ldr', 'r1, [sb, #0x4c]'),
                         (0x18, 'ldr', 'r2, [sb, #0x54]'), (0x24, 'str', 'r2, [sb, #0x4c]')),
    'prepare-relocation': ((0xc, 'mov', 'r2, #0xa8'), (0x10, 'add', 'r3, r3, #0xfb000000'),
                           (0x14, 'sub', 'r3, r3, #0x40'), (0x18, 'str', 'r3, [sb, #0x44]'),
                           (0x1c, 'ldr', 'r0, [sb, #0x48]')),
    'init-runtime-heap': ((4, 'mov', 'r1, #0x2040000'), (0xc, 'sub', 'r0, r0, #0x2040000')),
}
FORMULAS = {
    'monitor-length': 'gd.mon_len = bss_end - linked_base',
    'afi-dram-size': 'gd.ram_size = afi_size if afi_size >= 0x800000 else 0x1f000000',
    'usable-ram-top': 'gd.ram_top = 0 + gd.ram_size; gd.relocaddr = gd.ram_top',
    'round-top': 'gd.relocaddr = align_down(gd.relocaddr, 0x1000)',
    'reserve-tlb': 'gd.tlb_size = 0x4000; gd.tlb_base = gd.relocaddr = align_down(gd.relocaddr - 0x4000, 0x10000)',
    'reserve-monitor': 'gd.sp = gd.relocaddr = align_down(gd.relocaddr - gd.mon_len, 0x1000)',
    'reserve-heap': 'gd.sp -= 0x2040000',
    'reserve-board-data': 'if gd.bd == 0: gd.bd = gd.sp -= 0x50; zero(gd.bd, 0x50)',
    'reserve-global-data': 'gd.new_gd = gd.sp -= 0xa8',
    'reserve-control-fdt': 'if gd.fdt != 0: gd.fdt_size = align_up(be32(gd.fdt + 4) + 0x1000, 32); gd.new_fdt = gd.sp -= gd.fdt_size',
    'reserve-stacks': 'gd.sp = align_down(gd.sp - 16, 16); branch to reserve-exception-stacks',
    'reserve-exception-stacks': 'gd.irq_sp = gd.sp; gd.sp = align_down(gd.sp - 0x1400, 8) - 16',
    'publish-dram-bank-writer': 'gd.bd[0x48] = 0; gd.bd[0x4c] = gd.ram_size',
    'copy-control-fdt': 'if gd.new_fdt != 0: copy(gd.new_fdt, gd.fdt, gd.fdt_size); gd.fdt = gd.new_fdt',
    'prepare-relocation': 'gd.reloc_off = gd.relocaddr - 0x05000040; copy(gd.new_gd, gd, 0xa8)',
    'init-runtime-heap': 'begin = gd.relocaddr - 0x2040000; end = gd.relocaddr; break = begin; zero(begin, 0x2040000)',
}


def address_profile(ub):
    reset = target(ub, ub.base, 'b')
    reset_stub = target(ub, reset, 'b')
    cpu = target(ub, reset_stub, 'b')
    cpu_low = target(ub, cpu + 0x30)
    early_trampoline = target(ub, cpu + 0x34)
    early_stack = target(ub, early_trampoline, 'b')
    crt = target(ub, cpu + 0x38)
    first_board = target(ub, crt + 0x30)
    relocate = target(ub, crt + 0x54, 'b')
    late_board = pc_word(ub, crt + 0x8c)
    first_table = pc_word(ub, first_board + 0x10)
    late_table = pc_word(ub, late_board + 8)
    dispatcher = target(ub, first_board + 0x14)
    if target(ub, late_board + 0xc) != dispatcher:
        raise ValueError('early and late init dispatchers differ')
    at(ub, crt + 0x0c, 'sub', 'sp, sp, #0xa8')
    at(ub, crt + 0x14, 'mov', 'sb, sp')
    at(ub, crt + 0x34, 'ldr', 'sp, [sb, #0x40]')
    at(ub, crt + 0x3c, 'ldr', 'sb, [sb]')
    at(ub, crt + 0x40, 'sub', 'sb, sb, #0xa8')
    at(ub, crt + 0x48, 'ldr', 'r0, [sb, #0x44]')
    at(ub, crt + 0x50, 'ldr', 'r0, [sb, #0x30]')
    at(ub, crt + 0x70, 'strlo', 'r2, [r0]')
    at(ub, relocate + 0x14, 'stm', 'r0!, {sl, fp}')
    at(ub, relocate + 0x2c, 'and', 'r1, r1, #0xff')
    at(ub, relocate + 0x30, 'cmp', 'r1, #0x17')
    at(ub, relocate + 0x44, 'str', 'r1, [r0]')
    if pc_word(ub, relocate) != ub.base:
        raise ValueError('linked image base differs from mapped payload start')
    stack = pc_word(ub, crt)
    if pc_word(ub, early_stack) != stack:
        raise ValueError('early stack literals disagree')
    return dict(reset=reset, reset_stub=reset_stub, cpu=cpu, cpu_low=cpu_low,
                early_trampoline=early_trampoline, early_stack=early_stack,
                crt=crt, first_board=first_board, late_board=late_board, relocate=relocate,
                first_table=first_table, late_table=late_table, dispatcher=dispatcher,
                stack=stack, copy_end=pc_word(ub, relocate + 0xc),
                rel_start=pc_word(ub, relocate + 0x20), rel_end=pc_word(ub, relocate + 0x24),
                bss_start=pc_word(ub, crt + 0x60), bss_end=pc_word(ub, crt + 0x64))


def annotate_table(table, labels):
    if len(table['entries']) != len(labels):
        raise ValueError(f'initialization sequence length changed at {table["start"]:#x}')
    for row, label in zip(table['entries'], labels):
        row['analysis_label'] = label
    return {row['analysis_label']: row['target'] for row in table['entries']}


def region(ub, name, start, end, basis, *, file_backed=True, alignment=4):
    if file_backed:
        data = span(ub, start, end)
        coordinates = dict(payload_offset=start - ub.base,
                           disk_offset=boot.UBOOT_DISK + HEADER_SIZE + start - ub.base,
                           sha256=boot.sha(data))
    else:
        coordinates = dict(payload_offset=None, disk_offset=None, sha256=None)
    return dict(name=name, start=start, end=end, length=end - start, alignment=alignment,
                evidence=basis, **coordinates)


def unique_string_function(ub, text):
    matches = boot.functions_using(ub, text)
    if len(matches) != 1:
        raise ValueError(f'expected one function referencing {text!r}, got {len(matches)}')
    return matches[0]


def linux_paths(ub):
    owl = unique_string_function(ub, 'owl_boot_fdt_setup %s\n')
    caller, = boot.direct_callers(ub, owl)
    setup = boot.function_start(ub, caller)
    placement = unique_string_function(ub, 'fdt_high')
    at(ub, setup + 0x0c, 'add', 'r5, r0, #0xc4')
    if target(ub, setup + 0x54) != placement:
        raise ValueError('FDT placement is no longer called from the expected image setup')
    after = target(ub, setup + 0x84)
    if target(ub, placement + 0x70) != target(ub, after + 0xa0):
        raise ValueError('FDT placement and fixup use different LMB reserve functions')
    at(ub, placement + 0x44, 'add', 'r5, r7, #0x3000')
    at(ub, placement + 0x60, 'cmn', 'r3, #1')
    at(ub, after + 0x84, 'addne', 'r2, r5, #0x80')
    at(ub, after + 0x8c, 'strne', 'r3, [r4, #4]')
    shrink = target(ub, after + 0x64)
    at(ub, shrink + 0x70, 'ubfx', 'r3, r6, #0, #0xc')
    at(ub, shrink + 0x78, 'add', 'r4, r3, #0x1040')
    at(ub, shrink + 0x7c, 'add', 'r4, r4, #0xf')
    at(ub, shrink + 0x98, 'bic', 'r4, r4, #0xff0')
    at(ub, shrink + 0x9c, 'bic', 'r4, r4, #0xf')
    jump = boot.boot_jump(ub)
    return dict(image_setup_linux=setup, vendor_fixup=owl, vendor_fixup_call=caller,
                reserve_input_fdt=target(ub, setup + 0x1c),
                ramdisk_placement=target(ub, setup + 0x3c),
                fdt_placement=placement, fdt_place_call=setup + 0x54,
                in_place_size=placement + 0x44, in_place_reserve_call=placement + 0x70,
                fdt_fixups=after, fdt_fixups_call=setup + 0x84,
                lmb_free_call=after + 0x5c, shrink=shrink, shrink_call=after + 0x64,
                fdt_self_reserve_call=shrink + 0xb8, initrd_overhead=after + 0x84,
                shrink_size='align_up(off_dt_strings + size_dt_strings + 5*16 + (base & 0xfff), 0x1000) - (base & 0xfff)',
                arch_lmb_interval='[sp - 0x1000, bd.bank0.start + bd.bank0.size)',
                initrd_lmb_length='shrink_size + 0x80 if images.initrd_start and images.initrd_end else shrink_size',
                lmb_reserve=target(ub, after + 0xa0), final_lmb_reserve_call=after + 0xa0,
                fdt_initrd_call=after + 0xb0, linux_jump=int(jump['function'], 16) - 4,
                linux_cleanup=int(jump['cleanup_before_linux'], 16), linux_call=jump['call'])


def lmb_paths(ub, reserve):
    candidates = []
    for site in boot.direct_callers(ub, reserve):
        window = boot.disasm(ub, site - 32, 9)
        if [i.op_str for i in window[:4]] == ['ip, [sb]', 'r3, [sb]', 'r1, sp', 'r1, r1, #0x1000']:
            candidates.append(site - 32)
    arch, = candidates
    caller, = boot.direct_callers(ub, arch)
    at(ub, caller - 4, 'add', 'r0, r5, #0xc4')
    return dict(arch_lmb_reserve=arch, arch_lmb_reserve_call=caller, bootm_lmb_init=target(ub, caller - 0x24),
                bootm_lmb_add=target(ub, caller - 8), board_lmb_reserve=target(ub, caller + 8))


def assemble_regions(ub, profile, first, late, fdt):
    end = ub.base + len(ub.data)
    fdt_start = ub.base + int(fdt['payload_offset'], 16)
    fdt_end = fdt_start + fdt['size']
    header = dict(name='legacy-header', start=ub.base - HEADER_SIZE, end=ub.base, length=HEADER_SIZE,
                  payload_offset=None, disk_offset=boot.UBOOT_DISK, alignment=32,
                  evidence='Big-endian header. Initial loader coordinates only.')
    regions = [
        header,
        region(ub, 'exception-vector-instructions', ub.base, ub.base + 32, 'Eight A32 vector slots', alignment=32),
        region(ub, 'vector-target-words', ub.base + 32, ub.base + 60, 'Seven PC-relative vector loads'),
        region(ub, 'mixed-copy-span-before-init-arrays', ub.base + 60, first['start'],
               'Contains code, literals, strings and data. Exact global section splits are unknown.'),
        region(ub, 'early-init-table', first['start'], first['end'], 'Dispatcher argument and zero terminator'),
        region(ub, 'inter-table-bytes', first['end'], late['start'], 'Unclassified bounded interval'),
        region(ub, 'late-init-table', late['start'], late['end'], 'Dispatcher argument and contiguous function slots'),
        region(ub, 'mixed-copy-span-after-init-arrays', late['end'], profile['copy_end'],
               'Includes data and linker lists. Exact global section splits are unknown.'),
        region(ub, 'copy-to-rel-gap', profile['copy_end'], profile['rel_start'], 'Independent relocation literals'),
        region(ub, 'elf-rel32-table', profile['rel_start'], profile['rel_end'], 'Relocation loop start and end literals'),
        region(ub, 'rel-to-fdt-gap', profile['rel_end'], fdt_start, 'Unclassified bounded interval'),
        region(ub, 'control-fdt', fdt_start, fdt_end, 'Validated FDT header, structure and startup default'),
        region(ub, 'payload-tail', fdt_end, end, 'Container-declared size after FDT', alignment=1),
        region(ub, 'runtime-bss-overlay', profile['bss_start'], profile['bss_end'],
               'Relocated clear-loop bounds. Linked coordinates describe the overlay, without file backing.',
               file_backed=False),
    ]
    return [row for row in regions if row['length']]


def static_body(ub, address, stops):
    instructions, edges = cfg(ub, address, stops=stops)
    return instructions, edges, instruction_rows(ub, instructions)


def analyze(payload, image):
    ub = boot.Blob(payload, int(image['entry'], 16), 'U-Boot payload')
    p = address_profile(ub)
    first = array(ub, p['first_table'], p['first_table'])
    late = array(ub, p['late_table'], p['first_table'], allow_nonpointer=True)
    labels = annotate_table(first, EARLY_LABELS) | annotate_table(late, RUNTIME_LABELS)
    crt, relocate = p['crt'], p['relocate']
    linux = linux_paths(ub)
    linux.update(lmb_paths(ub, linux['lmb_reserve']))
    fdt = boot.embedded_fdt(ub)
    fdt_start = ub.base + int(fdt['payload_offset'], 16)
    fdt_layout(span(ub, fdt_start, fdt_start + fdt['size']))
    if pc_word(ub, labels['control-fdt']) != fdt_start:
        raise ValueError('startup FDT pointer differs from the embedded FDT')
    if not (pc_word(ub, labels['monitor-length']) == p['bss_end'] and
            pc_word(ub, labels['monitor-length'] + 8) == ub.base):
        raise ValueError('monitor size does not use the expected linker boundaries')
    labels.update(
        reset_entry=ub.base, reset=p['reset'], reset_stub=p['reset_stub'], cpu_setup=p['cpu'], cpu_low=p['cpu_low'],
        early_stack=p['early_stack'], early_trampoline=p['early_trampoline'],
        early_timer=target(ub, target(ub, p['early_stack'] + 0x18), 'b'),
        startup=crt, board_init_f=p['first_board'], board_init_r=p['late_board'], dispatch=p['dispatcher'],
        relocate=relocate, relocation_continuation=crt + 0x58, vector_update=target(ub, crt + 0x58),
        cpu_runtime_setup=target(ub, crt + 0x5c), afi_get_size=target(ub, labels['afi-dram-size'] + 4),
        runtime_heap_setup=target(ub, labels['init-runtime-heap'] + 0x10),
        command_loop_body=target(ub, labels['command-loop'] + 4),
    )
    labels['reserve-exception-stacks'] = target(ub, labels['reserve-stacks'] + 0x18, 'b')
    labels['publish-dram-bank-writer'] = target(ub, labels['publish-dram-bank'] + 4)
    labels['get-effective-ram'] = target(ub, labels['usable-ram-top'] + 0x14)
    labels['board-usable-ram-top'] = target(ub, labels['usable-ram-top'] + 0x28)
    labels['arch-lmb-reserve'] = linux['arch_lmb_reserve']
    labels['board-lmb-reserve'] = linux['board_lmb_reserve']
    labels['linux-jump'] = linux['linux_jump']
    labels['linux-cleanup'] = linux['linux_cleanup']
    labels['bootm-lmb-init'] = linux['bootm_lmb_init']
    labels['bootm-lmb-add'] = linux['bootm_lmb_add']
    labels['mmc-registry'] = target(ub, labels['mmc-init'] + 0x10)
    labels['jump-table-builder'] = target(ub, labels['runtime-hook-21'] + 4)
    for name, checks in RESERVATION_CHECKS.items():
        for delta, mnemonic, operands in checks:
            at(ub, labels[name] + delta, mnemonic, operands)
    at(ub, labels['get-effective-ram'], 'ldr', 'r0, [sb, #0x34]')
    at(ub, labels['get-effective-ram'] + 4, 'bx', 'lr')
    at(ub, labels['board-usable-ram-top'] + 4, 'ldr', 'r0, [sb, #0x2c]')
    at(ub, labels['board-usable-ram-top'] + 8, 'bx', 'lr')
    for name in ('reserve-hook', 'machine-id-hook', 'reserve-arch-hook'):
        at(ub, labels[name], 'mov', 'r0, #0')
        at(ub, labels[name] + 4, 'bx', 'lr')

    reloc = relocations(ub, p['rel_start'], p['rel_end'], p['copy_end'])
    relocation_sites = {loc for loc, info in struct.iter_unpack('<II', span(ub, p['rel_start'], p['rel_end']))
                        if info == RELATIVE}
    post_literals = [literal(ub, at(ub, crt + offset, 'ldr')) for offset in (0x60, 0x64, 0x8c)]
    if not all(row['address'] in relocation_sites for row in post_literals):
        raise ValueError('post-relocation address literal lacks R_ARM_RELATIVE record')
    all_slots = [entry['slot'] for entry in late['entries']]
    if any(slot not in relocation_sites for slot in all_slots):
        raise ValueError('runtime initialization slot is not adjusted by relocation')
    copy_size = p['copy_end'] - ub.base
    reloc.update(source=ub.base, copy_end=p['copy_end'], copy_length=copy_size, copy_stride=8,
                 actual_copied_bytes=(copy_size + 7) & ~7, extra_copied_bytes=(-copy_size) % 8,
                 wrap='unsigned 32-bit', post_relocation_literals=post_literals,
                 delta='destination - linked_base', return_link=crt + 0x58,
                 runtime_destination=None, runtime_stack=None, runtime_global_data=None)
    if len(late['entries']) != len(RUNTIME_LABELS):
        raise ValueError('runtime table boundary changed')
    at(ub, labels['command-loop'] + 8, 'b', f'#{labels["command-loop"] + 4:#x}')
    late['boundary_basis'] = 'terminal function loops; adjacent word is not a pointer when present'
    first['dispatch_callsite'] = p['first_board'] + 0x14
    late['dispatch_callsite'] = p['late_board'] + 0xc

    landmarks, access_by_key, anchors = {}, defaultdict(list), {}
    address_names = {}
    roots = set(labels.values())
    for name, addr in labels.items():
        address_names.setdefault(addr, name)
    for name, address in labels.items():
        stops = roots
        if name == 'reset':
            stops -= {p['reset_stub'], p['cpu']}
        instructions, edges, rows = static_body(ub, address, stops)
        for space, offset, width, access, pc in field_accesses(instructions):
            access_by_key[space, offset].append(dict(function=name, address=pc, width=width, access=access))
        words = b''.join(ins.bytes for ins in instructions)
        normalized = []
        edges_by_site = {item['site']: item for item in edges}
        local_addresses = {ins.address for ins in instructions}
        for row in rows:
            pc, mnemonic, operands, *literal_data = row
            transfer = edges_by_site.get(pc)
            if transfer and transfer['target'] is not None:
                dest = transfer['target']
                if dest in address_names:
                    operands = address_names[dest]
                elif dest in local_addresses:
                    operands = 'local:' + str(dest - address)
            normalized.append([mnemonic, operands, *[item['value'] for item in literal_data]])
        landmarks[name] = dict(address=address, payload_offset=address - ub.base, instruction_count=len(rows),
                               instruction_sha256=boot.sha(words), fingerprint=boot.sha(serial(normalized)),
                               edges=edges)
        if name in FORMULAS or name in ('reset', 'cpu_low', 'early_stack', 'startup', 'relocate',
                                       'relocation_continuation', 'vector_update', 'dispatch', 'runtime_heap_setup'):
            # Retain selected semantic anchors, with full instruction windows
            # reconstructible from the location and fingerprint in each landmark.
            selected = {address + delta for delta, *_ in RESERVATION_CHECKS.get(name, ())}
            critical = name in ('reset', 'cpu_low', 'early_stack', 'startup', 'relocate',
                                'relocation_continuation', 'vector_update')
            anchors[name] = [row for row in rows if critical or row[0] in selected or len(row) == 4]
    for name in ('arch_lmb_reserve', 'fdt_placement', 'fdt_fixups', 'shrink'):
        address = linux[name]
        offsets = {'arch_lmb_reserve': (0xc, 0x10, 0x14, 0x18, 0x1c, 0x20),
                   'fdt_placement': (0x44, 0x60, 0x70, 0x88, 0xb8, 0xec),
                   'fdt_fixups': (0x5c, 0x64, 0x84, 0x8c, 0xa0, 0xb0),
                   'shrink': (0x6c, 0x70, 0x74, 0x78, 0x7c, 0x98, 0x9c, 0xa0, 0xa8, 0xb8)}[name]
        anchors[name] = instruction_rows(ub, [decode(ub, address + delta)[0] for delta in offsets])

    fields = {}
    for struct_name, offset in sorted(access_by_key.keys() | FIELDS.keys()):
        accesses = access_by_key[struct_name, offset]
        fields.setdefault(struct_name, {})[hex(offset)] = dict(
            name=FIELDS.get((struct_name, offset)), accesses=accesses,
            classification=CLASSIFIED if accesses and (struct_name, offset) in FIELDS else 'unknown',
            limitation='Access scan covers selected routines and simple, local register aliases.')

    fdt.update(address=fdt_start, source_copy_end=fdt_start + ((fdt['size'] + 0x101f) & ~31))
    sector_loaded_end = ub.base - HEADER_SIZE + ((len(payload) + HEADER_SIZE + 511) & ~511)
    fdt['beyond_sector_rounded_load'] = max(0, fdt['source_copy_end'] - sector_loaded_end)
    versions = [s.decode('ascii') for s in re.findall(rb'U-Boot 2015\.04[ -~]+\x00', payload)]
    versions = [s.rstrip('\0') for s in versions]
    return dict(
        linked_base=ub.base, sector_rounded_load_end=sector_loaded_end, banner=versions,
        bounds=p, regions=assemble_regions(ub, p, first, late, fdt),
        vectors=[instruction_rows(ub, [ins])[0] + [edge(ub, ins)]
                 for ins in decode(ub, ub.base, 8)],
        relocations=reloc, control_fdt=fdt, init_f=first, init_r=late,
        dispatch=landmarks['dispatch'], function_landmarks=landmarks,
        instruction_anchors=anchors, fields=fields,
        reservations={name: dict(function=labels[name], formula=formula, classification=CLASSIFIED)
                      for name, formula in FORMULAS.items()},
        linux=linux, variant_strap=boot.variant_strap(ub),
        historical_harness=dict(
            dependency_source='tools/unified_boot_chain.py, tools/unified_uboot.py, tools/boot_chain.py',
            afi_getters='exact AFI from loader at 0xb4060300; bounded r9/SP',
            mmc='embedded control FDT plus loader pinmux; card-init outcomes and storage are modeled',
            environment='bounded CRC/MMC inputs and command interpreter supply boot files',
            image_setup='bounded bootm_headers_t, gd, bd, optional LMB reservations, stubbed console/environment',
            linux='bounded jump and cleanup consume the same helper state; branch intercepted before first instruction'),
        unknowns=['Exact broad text/rodata/data/linker-list splits',
                  'Full GD/BD field meanings and complete indirect callees',
                  'Peripheral path outcomes, actual heap users and maximum stack depth',
                  'Initially loaded sector tail and bytes beyond it during padded control-FDT copy',
                  'Actual relocation destination and runtime reservation map',
                  'Interaction between final boot payload placements and live runtime intervals'],
    )


def serial(document):
    return (json.dumps(document, indent=1, sort_keys=True, ensure_ascii=True) + '\n').encode()


def changes(left, right, limit=32):
    if len(left) != len(right):
        return dict(equal_length=False, common_prefix=next((n for n, (a, b) in enumerate(zip(left, right)) if a != b),
                                                           min(len(left), len(right))))
    ranges = []
    for offset, (a, b) in enumerate(zip(left, right)):
        if a != b:
            if ranges and ranges[-1][1] == offset:
                ranges[-1][1] += 1
            else:
                ranges.append([offset, offset + 1])
    return dict(equal_length=True, changed_bytes=sum(end - start for start, end in ranges),
                range_count=len(ranges), first_ranges=ranges[:limit])


def comparison(a, b, left, right, payloads):
    af, bf = left['function_landmarks'], right['function_landmarks']
    landmarks = {}
    for name in sorted(af.keys() & bf.keys()):
        x, y = af[name], bf[name]
        if x['instruction_sha256'] == y['instruction_sha256']:
            match = ('same-decoded-instruction-bytes' if x['fingerprint'] == y['fingerprint']
                     else 'same-bytes-with-different-context')
        elif x['fingerprint'] == y['fingerprint']:
            match = 'same-qualified-fingerprint'
        else:
            match = 'different-or-unresolved'
        landmarks[name] = [match, x['address'], y['address']]
    return dict(left=a, right=b, payload_bytes=changes(payloads[a], payloads[b]), landmarks=landmarks,
                control_fdt_equal=left['control_fdt']['sha256'] == right['control_fdt']['sha256'],
                relocation_table_equal=left['relocations']['table_sha256'] == right['relocations']['table_sha256'],
                reservation_formulas_equal=all(left['reservations'][name]['formula'] == right['reservations'][name]['formula']
                                               for name in FORMULAS),
                limitation='Fingerprint normalizes direct targets with known roles and local branches; '
                           'keeps instruction conditions, constants and literal values. Byte equality excludes literal values.')


def build(images):
    pins = {item['expanded_filename']: item for item in manifest() if 'expanded_filename' in item}
    releases, executables, payloads = {}, {}, {}
    if set(images) != set(RELEASES):
        raise ValueError('all five manifest release names must be supplied exactly once')
    for release in RELEASES:
        pin = pins[release + '.img']
        try:
            info, payload = verified_image(images[release], pin)
        except (ValueError, OSError) as error:
            raise ValueError(f'{release}: {error}') from error
        digest = info['payload_sha256']
        releases[release] = dict(info, expanded_image_sha256=pin['expanded_sha256'],
                                 expanded_image_size=pin['expanded_size'], acquisition_archive=pin['filename'],
                                 acquisition_source=pin['source'], acquisition_sha256=pin['sha256'])
        if digest not in executables:
            executables[digest] = analyze(payload, info)
            payloads[digest] = payload
        elif (info['entry'], info['load']) != (hex(executables[digest]['linked_base']),
                                              hex(executables[digest]['linked_base'] - HEADER_SIZE)):
            raise ValueError('identical executable bytes are mapped at different coordinates')
    return dict(schema_version=1, baseline=BASELINE, releases=releases,
                executables=executables, sources=json.loads(SOURCE_PINS.read_text(encoding='utf-8')),
                comparisons=[comparison(a, b, executables[a], executables[b], payloads)
                             for a, b in combinations(sorted(executables), 2)],
                methods=['verified binary observation', CLASSIFIED, 'source-supported inference',
                         'synthetic reference calculation', 'historical physical observation', 'unknown'],
                fdt_discrepancy=dict(release='koriki-v1.0', scenario='sd2-reference', fdt_address=0x03800000,
                                     fdt_self_reservation=0x7000, final_fdt_size=0x7080,
                                     cause='self reservation uses the shrink result; later initrd padding increases the header and LMB interval',
                                     source='reports/unified-boot-chain-reconstruction.md#15-fdt-and-memory',
                                     physical_overlap='unknown'))


def verify_sources(directory):
    references = json.loads(SOURCE_PINS.read_text(encoding='utf-8'))
    for row in references:
        data = (directory / row['folder'] / row['path']).read_bytes()
        if boot.sha(data) != row['sha256']:
            raise ValueError(f"pinned source mismatch: {row['folder']}/{row['path']}")
    return len(references)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest='command', required=True)
    for name in ('evidence', 'check'):
        command = sub.add_parser(name, help='regenerate evidence from the five expanded pinned images')
        command.add_argument('firmware_dir', type=Path)
        command.add_argument('--output', type=Path, default=EVIDENCE)
    sources = sub.add_parser('sources', help='verify the public source snapshots against the pinned references')
    sources.add_argument('source_dir', type=Path)
    args = cli.parse_args()
    try:
        if args.command == 'sources':
            print(f'Verified {verify_sources(args.source_dir)} pinned source files')
            return
        document = serial(build({release: args.firmware_dir / (release + '.img') for release in RELEASES}))
        if args.command == 'check':
            if document != args.output.read_bytes():
                raise ValueError('committed static U-Boot evidence differs from regeneration')
            print('Static U-Boot evidence matches')
        else:
            args.output.write_bytes(document)
            print('Wrote static U-Boot evidence')
    except (KeyError, OSError, ValueError, struct.error) as error:
        cli.exit(1, f'uboot_analysis: {error}\n')


if __name__ == '__main__':
    main()
