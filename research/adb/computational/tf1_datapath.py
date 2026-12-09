#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Retrospective and predictive checks for the PR #12 TF1 CMD17 diagnostic.

Three independent parts:

1. Register differential: the candidate's SD2/DMA0 programming (from
   tf1-test.c at the tested build, cross-checked against the values the PR #12
   fixture asserts) against original Koriki U-Boot writes from the replay
   witness and the OBS-003 physical snapshot. Register identities are compared
   across source lineages (upstream Owl DMA, vendor U-Boot, vendor kernel).
2. Mechanism hypotheses: each plausible data-path fault transforms the bytes the
   card sent. The tested driver's own checks (poison, SCR structure, DMA
   completion, digest) are applied exactly as tf1-test.c does, giving a
   predicted observation vector to compare with the December 6 photograph.
3. Digest catalogue: every hypothesis is also a concrete byte string. When the
   photographed `TF1 SHA256` lines are transcribed, ``--digest`` searches the
   catalogue (and a sector scan) for an explanation to examine.

    python tf1_datapath.py [--image koriki-v1.0.img] [--digest HEX] [--scr HEX] [--out FILE]
    python tf1_datapath.py --firmware FW --write-trace PRIVATE.bin --out FILE
"""
import argparse
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import struct

import predictive

HERE = Path(__file__).resolve().parent
LBA, SIZE, PAGE = 4097, 512, 4096
POISON_SCR, POISON_SECTOR = 0xa5, 0x5a
EXPECTED = "0b74b6090bb166c54c903ee43bb162059f69ac7c0e657b212803c86834a39ee6"
IMAGE_SHA256 = "d5bd300740884d80faee2fd3ae70d91f86e6a316610c56efc0e1f7545539d6ae"
TESTED = "6f5f2ff1fed627e7650e48d8fdfae382af0678e2"
SD, DMA = 0xb0238000, 0xb0260100
REPLAY_REGISTERS = {
    SD + 0x08: "SD_STATE", DMA + 0x40: "DMA0 INT_CTL", DMA + 0x28: "DMA0 offset 0x28",
    DMA + 0x1c: "DMA0 source stride", DMA + 0x20: "DMA0 destination stride",
}
STORE = struct.Struct("<IIBQ")  # runtime PC, address, byte width, unsigned value
TRACE_CONTROLS = {SD + 0x0c: "SD_CMD", SD + 0x04: "SD_CTL", DMA + 0x24: "DMA0 START"}

# Register identity by source lineage. Offsets are per DMA channel.
DMA_IDENTITY = {
    0x00: ("MODE", "MODE", "MODE"),
    0x04: ("SOURCE", "SOURCE", "SRC"),
    0x08: ("DESTINATION", "DESTINATION", "DST"),
    0x0c: ("FRAME_LEN", "FRAME_LEN", "FRAMELEN"),
    0x10: ("FRAME_CNT", "FRAME_CNT", "FRAMECNT"),
    0x1c: ("SOURCE_STRIDE", "SOURCE_STRIDE", "SRC_STRIDE"),
    0x20: ("DESTINATION_STRIDE", "DESTINATION_STRIDE", "DST_STRIDE"),
    0x24: ("START", "START", "START"),
    0x28: ("PAUSE", "ACP_ATTRIBUTE", "ACP_ATTR"),
    0x40: ("INT_CTL", "INT_CTL", "INT_CTL"),
}
LINEAGES = (
    "upstream owl-dma.c adc218676eef (S500 uses S900 layout)",
    "vendor u-boot_s500 0a557e3 arch-owl/owl_dma.h",
    "vendor s500_kernel 7822529 drivers/dma/owl_hdmac_regs.h",
)

# Candidate CMD17 programming, in order, from tf1-test.c at TESTED (line numbers there).
CANDIDATE_CMD17 = [
    (SD + 0x08, 0x20, "STATE W1C TEI (tf1_command)"),
    (SD + 0x10, LBA, "ARG"),
    (SD + 0x0c, 17, "CMD"),
    (SD + 0x00, 0x4c0, "EN: pull-up, enable, BSEL, 1-bit"),
    (SD + 0x30, 1, "BLK_NUM"),
    (SD + 0x2c, SIZE, "BLK_SIZE"),
    (SD + 0x34, SIZE, "BUF_SIZE"),
    (DMA + 0x40, 0, "INT_CTL"),
    (DMA + 0x28, 0, "written as PAUSE"),
    (DMA + 0x1c, 0, "SRC_STRIDE"),
    (DMA + 0x20, 0, "DST_STRIDE"),
    (DMA + 0x00, 0x00080804, "MODE"),
    (DMA + 0x04, SD + 0x28, "SRC = SD2_DAT"),
    (DMA + 0x08, None, "DST = coherent buffer"),
    (DMA + 0x0c, 1, "FRAME_LEN"),
    (DMA + 0x10, SIZE, "FRAME_CNT"),
    (DMA + 0x24, 1, "START"),
    (SD + 0x08, 0x40, "STATE TEIE (interrupt completion)"),
    (SD + 0x04, 0xe4ff00c4, "CTL: TOUTEN, TOUTCNT 0x64, delays 0xff, TS, LBE, TM4"),
]
# Request-dependent values (LBA argument, buffer address) are not configuration differences.
DATA_FIELDS = {SD + 0x10, SD + 0x0c, DMA + 0x08}
# Registers whose written value the PR #12 synthetic fixture (verify_tf1.py at 2526bb3) asserts.
FIXTURE_ASSERTS = {SD + 0x00, SD + 0x10, SD + 0x2c, SD + 0x30, SD + 0x34, DMA + 0x00, DMA + 0x04,
                   DMA + 0x08, DMA + 0x0c, DMA + 0x10, DMA + 0x1c, DMA + 0x20, DMA + 0x24}
# Fields of SD_CTL the fixture reads: TS (bit 7) and the transfer mode (bits 3:0).
FIXTURE_CTL_FIELDS = 0x8f

# Transcribed from the owner's December 6 TF1 photograph (physical). The upload received on
# December 7 has SHA-256 c3f81793...c8b4. PR #12 records f601644b...6bc4543 for the original.
DEC6 = {
    "ocr": "c0ff8000", "rca": "0001", "scr": "0285808300000000",
    "digest": "ea1b18b9ee878c66303adbd15ed4d42ba525b4a23d56dca7f5a68621da06fbdd",
    "final_ctl": "e4ff004f", "final_state": "00041c88", "final_dma_start": "00000000",
    "photo_sha256": {"received_upload": "c3f8179332a61f1b27a2b3664b496c82b9bb096be1f1ed69ad70eb4d2bf3c8b4",
                     "pr12_record": "f601644bae30faea3c9dd44cb1849ef8a8fa615ae6808a85c257e3ae4fbc6543"},
}
MEMRDY = 1 << 12

# Representative SD 2.0/3.0 SCR values (SCR_STRUCTURE 0, 1-bit and 4-bit widths).
PLAUSIBLE_SCR = ["0235800000000000", "0235800300000000", "02b5800000000000", "0235804300000000",
                 "0225800000000000"]


def register_differential():
    replay = json.loads((HERE / "evidence" / "sd2-fifo-replay.json").read_text())
    original = {}
    for key in ("first_data", "first_cmd17", "first_cmd18"):
        for write in replay["witness"][key]["controller_and_dma_setup"]:
            original.setdefault(int(write["address"], 16), set()).add(int(write["value"], 16))
        start = replay["witness"][key]["transfer_start"]
        original.setdefault(int(start["address"], 16), set()).add(int(start["value"], 16))
    cmd17 = {int(w["address"], 16): int(w["value"], 16)
             for w in replay["witness"]["first_cmd17"]["controller_and_dma_setup"]}
    cmd17[SD + 0x04] = int(replay["witness"]["first_cmd17"]["transfer_start"]["value"], 16)
    rows = []
    for address, value, note in CANDIDATE_CMD17:
        offset = address - DMA if address >= DMA else None
        identity = DMA_IDENTITY.get(offset) if offset is not None else None
        row = {"register": hex(address), "candidate": None if value is None else hex(value),
               "note": note, "original_writes": sorted(hex(v) for v in original.get(address, ())),
               "original_cmd17": hex(cmd17[address]) if address in cmd17 else None,
               "fixture_asserts": address in FIXTURE_ASSERTS or (address == SD + 4 and "fields 0x8f")}
        if identity and len(set(identity)) > 1 and identity[0] != identity[1]:
            row["identity_conflict"] = dict(zip(LINEAGES, identity))
        if address not in original:
            row["finding"] = ("written by candidate; absent from the original firmware's recorded setup at its "
                              "first data, CMD17 and CMD18 transfer starts")
        elif value is not None and address not in DATA_FIELDS and value not in original[address]:
            row["finding"] = "value absent from the original firmware's recorded setup at those transfer starts"
        rows.append(row)
    configurations = {
        "original": [{"opcode": replay["witness"][k]["opcode"],
                      "width": "4-bit" if _w(replay, k, SD) & 1 else "1-bit",
                      "bytes": _w(replay, k, DMA + 0x0c) * _w(replay, k, DMA + 0x10)}
                     for k in ("first_data", "first_cmd17", "first_cmd18")],
        "candidate": [{"opcode": 51, "width": "1-bit", "bytes": 8},
                      {"opcode": 17, "width": "1-bit", "bytes": 512}],
    }
    tested = {(c["width"], c["bytes"]) for c in configurations["original"]}
    configurations["candidate_only"] = [c for c in configurations["candidate"]
                                        if (c["width"], c["bytes"]) not in tested]
    return {"original_scope": ("selected SD2/DMA setup values snapshotted at the original firmware's first data, "
                               "CMD17 and CMD18 transfer starts (evidence/sd2-fifo-replay.json). SD_STATE, DMA "
                               "INT_CTL, both strides and DMA offset 0x28 are outside that snapshot, and "
                               "intermediate values are not kept, so absence here is not evidence that the "
                               "original firmware never writes a register; that needs a complete write capture"),
            "registers": rows, "transfer_configurations": configurations,
            "obs003_channel0": {"mode": "0x80804", "frame_len": "0x1", "frame_cnt": "0x200",
                                "int_ctl": "0x0", "not_captured": ["0x1c", "0x20", "0x28"]}}


def _w(replay, key, address):
    for write in replay["witness"][key]["controller_and_dma_setup"]:
        if int(write["address"], 16) == address:
            return int(write["value"], 16)
    raise KeyError(hex(address))


def driver_checks(scr_page, sector_page, dma_completes=True):
    """Apply tf1-test.c checks in order; return the observation the console would show."""
    obs = {"cmd51_dma_complete": dma_completes, "scr_structure": None,
           "cmd17_dma_complete": None, "poison_checks": None, "digest_match": None}
    if not dma_completes:
        return obs
    changed = any(b != POISON_SCR for b in scr_page[:8])
    tail = all(b == POISON_SCR for b in scr_page[8:])
    if not (changed and tail):
        obs["scr_structure"] = "not reached (poison check)"
        return obs
    obs["scr_structure"] = (scr_page[0] >> 4) == 0 and bool(scr_page[1] & 1)
    if not obs["scr_structure"]:
        return obs
    obs["cmd17_dma_complete"] = True
    changed = any(b != POISON_SECTOR for b in sector_page[:SIZE])
    tail = all(b == POISON_SECTOR for b in sector_page[SIZE:])
    obs["poison_checks"] = changed and tail
    if obs["poison_checks"]:
        obs["digest_match"] = hashlib.sha256(bytes(sector_page[:SIZE])).hexdigest() == EXPECTED
    return obs


def oracle_adversarial():
    """Degenerate buffers that pass every check before the digest (and so test nothing)."""
    cases = {
        "only byte 0 written (SCR 0x00, sector 0x00)": (page(POISON_SCR, b"\0"), page(POISON_SECTOR, b"\0")),
        "only byte 0 written (SCR 0x02, sector 0xff)": (page(POISON_SCR, b"\2"), page(POISON_SECTOR, b"\xff")),
        "all zero payloads": (page(POISON_SCR, bytes(8)), page(POISON_SECTOR, bytes(SIZE))),
    }
    result = {}
    for name, (scr, sector) in cases.items():
        obs = driver_checks(scr, sector)
        result[name] = {"passes_all_pre_digest_checks": obs["scr_structure"] is True and
                        obs["poison_checks"] is True, "observation": obs}
    return result


def page(poison, payload):
    data = bytearray([poison]) * PAGE
    data[:len(payload)] = payload
    return data


def bswap32(data):
    return b"".join(data[i:i + 4][::-1] for i in range(0, len(data), 4))


def hypotheses(sector, neighbours, byte_window):
    """(id, stage, basis, transform(scr, sector) -> (scr_page, sector_page, dma_ok), prior)."""
    ident = lambda s, x: (page(POISON_SCR, s), page(POISON_SECTOR, x), True)
    rows = [
        ("correct-transfer", "pre-test", "design intent", ident, "refuted by digest"),
        ("adjacent-lba-previous", "pre-test", "PR #12 fixture control",
         lambda s, x: ident(s, neighbours[-1]), ""),
        ("adjacent-lba-next", "pre-test", "PR #12 fixture control",
         lambda s, x: ident(s, neighbours[1]), ""),
        ("byte-addressed-4097", "pre-test", "SDSC addressing",
         lambda s, x: ident(s, byte_window), "refuted by CCS=1 check before CMD17"),
        ("bswap-each-word", "pre-test", "PR #12 fixture control; FIFO lane order",
         lambda s, x: ident(bswap32(s), bswap32(x)), "refuted: SCR structure fails for plausible SCRs"),
        ("swap-halfwords", "pre-test", "16-bit lane order",
         lambda s, x: ident(b"".join(s[i + 2:i + 4] + s[i:i + 2] for i in range(0, 8, 4)),
                            b"".join(x[i + 2:i + 4] + x[i:i + 2] for i in range(0, SIZE, 4))), ""),
        ("dst-constant-address", "pre-test", "stride/addressing mode misread (DAM=2)",
         lambda s, x: (page(POISON_SCR, s[-1:]), page(POISON_SECTOR, x[-1:]), True),
         "refuted by reasoning: U-Boot uses the same MODE/stride for 1- and 256-block reads"),
        ("byte-frames-pop-words", "pre-test", "1-byte frames from a 32-bit FIFO",
         lambda s, x: (page(POISON_SCR, s[::4]), page(POISON_SECTOR, x[::4]), False),
         "refuted: DMA would starve; both completions were observed"),
        ("fifo-word-not-advancing", "pre-test", "FIFO advancement",
         lambda s, x: ident(b"".join(s[i:i + 4] * 2 for i in range(0, 4, 4)),
                            b"".join(x[i:i + 4] * 2 for i in range(0, SIZE // 2, 4))), ""),
        ("partial-transfer-8", "pre-test", "early completion",
         lambda s, x: ident(s, x[:8]), ""),
        ("partial-transfer-256", "pre-test", "early completion / bank size",
         lambda s, x: ident(s, x[:256]), ""),
        ("leading-residue-8-from-scr", "pre-test", "FIFO residue across transfers without reset",
         lambda s, x: ident(s, s + x[:SIZE - 8]), ""),
        ("leading-residue-4-zero", "pre-test", "one stale FIFO word",
         lambda s, x: ident(s, bytes(4) + x[:SIZE - 4]), ""),
        ("first-word-lost", "pre-test", "FIFO priming",
         lambda s, x: ident(s, x[4:]), ""),
        ("first-8-lost", "pre-test", "FIFO priming",
         lambda s, x: ident(s, x[8:]), ""),
        ("stale-lines-every-other-32", "pre-test", "DMA write not visible to CPU (ACP/coherency)",
         lambda s, x: ident(s, b"".join(x[i:i + 32] if (i // 32) % 2 == 0 else bytes([POISON_SECTOR]) * 32
                                         for i in range(0, SIZE, 32))),
         "weak: OBS-003 PL310 ctrl=0, SCU ctrl=0; buffer is non-cacheable"),
        ("bit-width-garble", "pre-test", "controller/card bus width mismatch",
         lambda s, x: ident(bytes(b ^ 0xff for b in s), bytes(b ^ 0xff for b in x)),
         "refuted if RC16ER is valid: no CRC error was reported"),
    ]
    return rows


def evaluate(sector, neighbours, byte_window, scrs):
    observation = {"cmd51_dma_complete": True, "scr_structure": True, "cmd17_dma_complete": True,
                   "poison_checks": True, "digest_match": False}
    case = predictive.Case("tf1-cmd17-payload")
    catalogue = {}
    rows = []
    for hid, stage, basis, transform, prior in hypotheses(sector, neighbours, byte_window):
        per_scr, digests = {}, {}
        for scr in scrs:
            scr_page, sector_page, dma_ok = transform(bytes.fromhex(scr), sector)
            per_scr[scr] = driver_checks(scr_page, sector_page, dma_ok)
            digest = hashlib.sha256(bytes(sector_page[:SIZE])).hexdigest()
            digests[scr] = digest
            catalogue.setdefault(digest, set()).add(hid)
        consistent = [scr for scr, o in per_scr.items() if o == observation]
        rows.append({"hypothesis": hid, "stage": stage, "basis": basis, "prior_note": prior,
                     "consistent_with_scr": consistent,
                     "predicted": per_scr[scrs[0]], "digest_by_scr": digests})
        case.add(predictive.Hypothesis(hid, basis, stage, [basis]),
                 candidate=per_scr[scrs[0]]["digest_match"] is True,
                 original=None, fixture=False,
                 observable=observation if consistent else per_scr[scrs[0]],
                 digest=sorted(set(digests.values())))
    summary = case.summary(observation)
    # Hypotheses consistent on the console checks but excluded by independent prior reasoning.
    reasoned = {r["hypothesis"]: r["prior_note"] for r in rows
                if r["consistent_with_scr"] and r["prior_note"].startswith("refuted")}
    open_set = [r["hypothesis"] for r in rows if r["consistent_with_scr"] and r["hypothesis"] not in reasoned]
    summary["refuted_by_independent_reasoning"] = reasoned
    summary["open"] = open_set
    summary["discriminators"] = case.discriminators(
        {"transcribe photographed TF1 SHA256 and SCR lines": ("existing-evidence", "digest"),
         "rerun the same package": ("new-physical-trial", "observable")}, open_set)
    return rows, summary, {k: sorted(v) for k, v in catalogue.items()}


def sweep(sector, region, scr, digest):
    """Parameterised families: every shift, truncation and rotation with several fills,
    lane and bit transforms, and every byte window around the target. Written after the
    pre-test point hypotheses proved too narrow; a hit is evidence to explain, not proof."""
    swap16 = lambda d: b"".join(d[i:i + 2][::-1] for i in range(0, len(d), 2))
    halves = lambda d: b"".join(d[i + 2:i + 4] + d[i:i + 2] for i in range(0, len(d), 4))
    brev = lambda d: bytes(int(f"{x:08b}"[::-1], 2) for x in d)
    bases = {"id": sector, "bswap32": bswap32(sector), "bswap16": swap16(sector),
             "halfword-swap": halves(sector), "bit-reverse": brev(sector)}
    fills = {"poison": bytes([POISON_SECTOR]) * SIZE, "zero": bytes(SIZE), "ones": b"\xff" * SIZE,
             "scr-then-zero": scr + bytes(SIZE - len(scr)), "scr-repeated": (scr * SIZE)[:SIZE]}
    hits, tried = [], 0

    def check(name, data):
        nonlocal tried
        tried += 1
        if hashlib.sha256(data).hexdigest() == digest:
            hits.append(name)

    for base, data in bases.items():
        check(base, data)
        for k in range(1, SIZE):
            check(f"{base} rotate {k}", data[k:] + data[:k])
            for fill, f in fills.items():
                check(f"{base} prefix {k} {fill}", f[:k] + data[:SIZE - k])
                check(f"{base} drop {k} then {fill}", data[k:] + f[:k])
                check(f"{base} first {k} then {fill}", data[:k] + f[:SIZE - k])
    for offset in range(len(region) - SIZE + 1):
        check(f"window LBA{LBA - 7} byte {offset}", region[offset:offset + SIZE])
    return {"tried": tried, "hits": hits}


def dec6_result(sector, region):
    scr = bytes.fromhex(DEC6["scr"])
    found = sweep(sector, region, scr, DEC6["digest"])
    explained = scr + bytes(120) + sector[:384]
    state = int(DEC6["final_state"], 16)
    return {
        "transcription": DEC6,
        "scr_in_release_image": False,  # searched the whole verified image; see retrospective
        "sweep": found,
        "explanation": {
            "bytes": "SCR (8) + 120 zero bytes + LBA 4097 bytes 0..383",
            "reproduces_digest": hashlib.sha256(explained).hexdigest() == DEC6["digest"],
            "reading": "a 128-byte unit left by the 8-byte ACMD51 transfer is delivered first; the last 128 "
                       "bytes of the sector stay in the controller",
            "corroboration": {"final_state_memrdy": bool(state & MEMRDY),
                              "obs003_state_memrdy_after_uboot": bool(0x00040ca8 & MEMRDY)},
            "stage": "post-observation (parameter found by search; family 'leading residue from SCR' was pre-test)",
        },
        # Pre-registered before any further trial: digest each hypothesis predicts.
        "predictions_for_next_trial": {
            "CMD17 with no preceding short data transfer": EXPECTED,
            "unchanged ACMD51 then CMD17 (repeat of Dec 6)": DEC6["digest"],
            "second CMD17 immediately after the Dec 6 sequence (leftover 128 bytes first)":
                hashlib.sha256(sector[384:] + sector[:384]).hexdigest(),
        },
    }


def summarize_write_trace(trace, mmio, checkpoint):
    """Read the finished all-address capture, then select writes overlapping the five registers."""
    digest = hashlib.sha256()
    matches = {hex(addr): {"name": name, "writes": []} for addr, name in REPLAY_REGISTERS.items()}
    controls = dict.fromkeys(TRACE_CONTROLS.values(), 0)
    count = mmio_count = 0
    with trace.open("rb") as stream:
        for chunk in iter(lambda: stream.read(STORE.size * 65536), b""):
            digest.update(chunk)
            for pc, address, width, value in STORE.iter_unpack(chunk):
                count += 1
                if mmio[0] <= address < mmio[1]:
                    mmio_count += 1
                    if address in TRACE_CONTROLS:
                        controls[TRACE_CONTROLS[address]] += 1
                    for register in REPLAY_REGISTERS:
                        if address < register + 4 and register < address + width:
                            matches[hex(register)]["writes"].append({
                                "event": count, "pc": hex(pc), "address": hex(address),
                                "width": width, "value": hex(value),
                            })
    return {"image_sha256": IMAGE_SHA256, "release": "koriki-v1.0", "scenario": "sd2-reference",
            "scope": "All Unicorn guest memory-write hook events from first U-Boot instruction to checkpoint I; "
                     "excludes preceding loader stages, host writes including modeled DMA, and execution after I",
            "stop": {"checkpoint": checkpoint["checkpoint"], "sha256": checkpoint["sha256"]},
            "trace_format": "packed little-endian <IIBQ: runtime PC, address, width in bytes, value",
            "trace_sha256": digest.hexdigest(), "write_events": count, "mmio_write_events": mmio_count,
            "mmio_aperture": {"start": hex(mmio[0]), "end_exclusive": hex(mmio[1])},
            "control_write_events": controls,
            "registers": matches}


def uboot_transfer_sequence(firmware, limit=8, write_trace=None):
    """SD2 commands, SD_EN and DEVRST0 writes from the original U-Boot replay (executed
    original instructions; card and DMA completions are modeled). Stops after `limit`
    data transfers."""
    import sys
    from unittest.mock import patch
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import uboot_memory as memory
    import uboot_relocation as reloc
    import uboot_startup as startup
    from uboot_runtime_models import SD_ARG, SD_BLK_NUM, SD_BLK_SIZE, SD_CMD, SD_CTL, SD_CTL_TS, SD_EN

    log, last, base, devrst = [], {}, 0xb0238000, 0xb01600a8
    original = reloc.Runtime._mmio_log

    def observe(runtime, op, addr, size, value, rule):
        original(runtime, op, addr, size, value, rule)
        if op != "write":
            return
        if addr == devrst:
            log.append(f"DEVRST0={value:#x}")
        elif addr == base + SD_EN:
            log.append(f"SD_EN={value:#x}")
        elif addr == base + SD_CTL and value & SD_CTL_TS:
            mode = value & 0xF
            entry = f"CMD{last.get(base + SD_CMD)} tm{mode}"
            if mode in (4, 5):
                entry += (f" data {last.get(base + SD_BLK_NUM)}x{last.get(base + SD_BLK_SIZE)}"
                          f" arg={last.get(base + SD_ARG, 0):#x} ctl={value:#x}")
            log.append(entry)
        last[addr] = value

    from activity import activity
    from unicorn import UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_PC

    class TracedStartup(startup.Startup):
        def run(self, **kwargs):
            # This hook belongs to the capture, so the startup and runtime observer transitions leave it in place.
            def store(uc, access, address, width, value, user):
                trace.write(STORE.pack(uc.reg_read(UC_ARM_REG_PC), address, width, value & 0xffffffffffffffff))

            self.h.uc.hook_add(UC_HOOK_MEM_WRITE, store)
            return super().run(**kwargs)

    record = memory.committed_record("koriki-v1.0", "sd2-reference", memory.I)
    capture = patch.object(reloc.Release, "startup_type", TracedStartup) if write_trace else nullcontext()
    with (write_trace.open("xb") if write_trace else nullcontext()) as trace, capture, \
            activity("Replaying original Koriki U-Boot to checkpoint I (about 2 minutes)",
                  detail=lambda: f"{trace.tell() // STORE.size:,} writes captured" if trace else
                  f"{len(log)} SD2/reset writes observed"), \
            patch.object(reloc.Runtime, "_mmio_log", observe):
        with reloc.replay(Path(firmware), "koriki-v1.0", "sd2-reference", memory.I, record["sha256"]) as (_, reached):
            pass
    data = [i for i, e in enumerate(log) if " data " in e]
    shown = log[:data[limit - 1] + 1] if len(data) >= limit else log
    scr = next(i for i, e in enumerate(log) if e.startswith("CMD51 "))
    first_read = next(i for i, e in enumerate(log) if e.startswith(("CMD17 ", "CMD18 ")))
    between = [e for e in log[scr + 1:first_read] if e.startswith("CMD")]
    result = {"kind": "executed original U-Boot writes; SD2 card and DMA completions modeled",
              "sequence": shown, "commands_between_scr_and_first_block_read": between,
              "tf1_candidate_between_scr_and_cmd17": []}
    if write_trace:
        summary = summarize_write_trace(write_trace, startup.boot.MMIO, reached)
        if not all(summary["control_write_events"].values()):
            raise ValueError("write capture missed expected SD2 command/control or DMA0 start writes")
        result["write_capture"] = summary
    return result


def load_sectors(image):
    with image.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != IMAGE_SHA256:
            raise ValueError("image digest differs from the PR #12 oracle")
        stream.seek((LBA - 1) * SIZE)
        prev, sector, nxt = (stream.read(SIZE) for _ in range(3))
        stream.seek(LBA)
        byte_window = stream.read(SIZE)
        stream.seek((LBA - 7) * SIZE)
        region = stream.read(16 * SIZE)
    if hashlib.sha256(sector).hexdigest() != EXPECTED:
        raise ValueError("LBA 4097 differs from the oracle")
    return sector, {-1: prev, 1: nxt}, byte_window, region


def scan(image, digest, limit=65536):
    """Search sectors 0..limit-1 and simple transforms of each for a digest."""
    hits = []
    with image.open("rb") as stream:
        for lba in range(limit):
            data = stream.read(SIZE)
            for name, candidate in (("raw", data), ("bswap32", bswap32(data))):
                if hashlib.sha256(candidate).hexdigest() == digest:
                    hits.append({"lba": lba, "transform": name})
    return hits


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--image", type=Path, help="verified Koriki v1.0 image for byte-level hypotheses")
    parser.add_argument("--digest", help="photographed TF1 SHA256 (64 hex digits)")
    parser.add_argument("--scr", help="photographed SCR bytes (16 hex digits)")
    parser.add_argument("--firmware", type=Path, help="firmware directory for the U-Boot transfer sequence")
    parser.add_argument("--write-trace", type=Path,
                        help="new local binary file for all guest stores during --firmware replay")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.write_trace and not args.firmware:
        parser.error("--write-trace requires --firmware")
    report = {"kind": "source-derived candidate trace / original-firmware replay writes / "
                      "synthetic byte transforms; dec6_photograph holds physical values transcribed from the "
                      "owner's photograph",
              "tested_build": TESTED, "register_differential": register_differential()}
    if args.image:
        scrs = [args.scr.lower()] if args.scr else PLAUSIBLE_SCR
        sector, neighbours, byte_window, region = load_sectors(args.image)
        rows, summary, catalogue = evaluate(sector, neighbours, byte_window, scrs)
        report["dec6_photograph"] = dec6_result(sector, region)
        report.update({"hypotheses": rows, "summary": summary, "scr_values": scrs,
                       "oracle_adversarial": oracle_adversarial()})
        if args.digest:
            digest = args.digest.lower()
            scr = bytes.fromhex(args.scr) if args.scr else bytes(8)
            report["lookup"] = {"digest": digest, "catalogue": catalogue.get(digest, []),
                                "sector_scan": scan(args.image, digest),
                                "sweep": sweep(sector, region, scr, digest)}
    if args.firmware:
        report["uboot_transfer_sequence"] = uboot_transfer_sequence(args.firmware, write_trace=args.write_trace)
    print(predictive.write_json(args.out, report))


if __name__ == "__main__":
    main()
