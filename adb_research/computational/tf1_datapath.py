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
"""
import argparse
import hashlib
import json
from pathlib import Path

import predictive

HERE = Path(__file__).resolve().parent
LBA, SIZE, PAGE = 4097, 512, 4096
POISON_SCR, POISON_SECTOR = 0xa5, 0x5a
EXPECTED = "0b74b6090bb166c54c903ee43bb162059f69ac7c0e657b212803c86834a39ee6"
IMAGE_SHA256 = "d5bd300740884d80faee2fd3ae70d91f86e6a316610c56efc0e1f7545539d6ae"
TESTED = "6f5f2ff1fed627e7650e48d8fdfae382af0678e2"
SD, DMA = 0xb0238000, 0xb0260100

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
            row["finding"] = "written by candidate, never by original firmware through checkpoint I"
        elif value is not None and address not in DATA_FIELDS and value not in original[address]:
            row["finding"] = "value never written by original firmware"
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
    return {"registers": rows, "transfer_configurations": configurations,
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


def load_sectors(image):
    with image.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != IMAGE_SHA256:
            raise ValueError("image digest differs from the PR #12 oracle")
        stream.seek((LBA - 1) * SIZE)
        prev, sector, nxt = (stream.read(SIZE) for _ in range(3))
        stream.seek(LBA)
        byte_window = stream.read(SIZE)
    if hashlib.sha256(sector).hexdigest() != EXPECTED:
        raise ValueError("LBA 4097 differs from the oracle")
    return sector, {-1: prev, 1: nxt}, byte_window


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
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = {"kind": "source-derived candidate trace / original-firmware replay writes / "
                      "synthetic byte transforms (no physical payload available)",
              "tested_build": TESTED, "register_differential": register_differential()}
    if args.image:
        scrs = [args.scr.lower()] if args.scr else PLAUSIBLE_SCR
        rows, summary, catalogue = evaluate(*load_sectors(args.image), scrs)
        report.update({"hypotheses": rows, "summary": summary, "scr_values": scrs,
                       "oracle_adversarial": oracle_adversarial()})
        if args.digest:
            digest = args.digest.lower()
            report["lookup"] = {"digest": digest, "catalogue": catalogue.get(digest, []),
                                "sector_scan": scan(args.image, digest)}
    print(predictive.write_json(args.out, report))


if __name__ == "__main__":
    main()
