#!/usr/bin/env python3
"""Decode the Linux 6.12 printk ring buffer from a memory image of a 32-bit ARM kernel (PR #12 part 2).

Used by tools/linux_offline_execution.py (firmware-backed run) and tools/linux_generic_emulation.py (QEMU RAM dump)
to recover the kernel log without any console driver. Layout (kernel/printk/printk_ringbuffer.h, 32-bit):

* ``_printk_rb_static_descs``: 2^(LOG_BUF_SHIFT-5) ``struct prb_desc`` of 12 bytes
  (state_var, text_blk_lpos.begin, text_blk_lpos.next);
* ``_printk_rb_static_infos``: the same number of ``struct printk_info`` of 88 bytes
  (u64 seq, u64 ts_nsec, u16 text_len, u8 facility, u8 flags:5/level:3, u32 caller_id, char[16], char[48]);
* ``__log_buf``: 2^LOG_BUF_SHIFT bytes of data blocks, each ``unsigned long id`` followed by the text. A block that
  would wrap is stored from the start of the buffer.

A record is returned only when its descriptor state is committed or finalized and its info sequence number matches
the descriptor index; anything else (never written, reused, torn) is skipped and counted, never guessed.
"""
import struct

DESC_SIZE, INFO_SIZE = 12, 88
STATE_SHIFT = 30            # 32-bit: DESC_SV_BITS = 32, state in the top 2 bits
STATE_COMMITTED, STATE_FINALIZED = 1, 2


def decode(read, symbols, log_buf_shift=17, virt_to_phys=lambda v: v):
    """``read(physical_address, length) -> bytes``; ``symbols`` from System.map. Returns (records, skipped)."""
    count = 1 << (log_buf_shift - 5)
    size = 1 << log_buf_shift
    descs = read(virt_to_phys(symbols['_printk_rb_static_descs']), count * DESC_SIZE)
    infos = read(virt_to_phys(symbols['_printk_rb_static_infos']), count * INFO_SIZE)
    data = read(virt_to_phys(symbols['__log_buf']), size)
    out, skipped = [], 0
    for i in range(count):
        state_var, begin, nxt = struct.unpack_from('<3I', descs, i * DESC_SIZE)
        seq, ts, text_len, _fac, fl = struct.unpack_from('<QQHBB', infos, i * INFO_SIZE)
        state = state_var >> STATE_SHIFT
        if state not in (STATE_COMMITTED, STATE_FINALIZED) or (seq & (count - 1)) != i or text_len == 0:
            if state_var or seq:
                skipped += 1
            continue
        off = begin % size
        if off + 4 + text_len > size:          # wrapped data block: stored at the buffer start
            off = 0
        text = data[off + 4: off + 4 + text_len]
        out.append(dict(seq=seq, ts_ns=ts, level=fl >> 5, text=text.decode('utf-8', 'replace')))
    out.sort(key=lambda r: r['seq'])
    return out, skipped


def format_records(records):
    return [f'[{r["ts_ns"] // 1_000_000_000:5d}.{r["ts_ns"] // 1000 % 1_000_000:06d}] {r["text"]}' for r in records]
