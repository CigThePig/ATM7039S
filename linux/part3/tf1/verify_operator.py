#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Exercise the owner CLI with the exact archive and a simulated Koriki spare."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import zipfile

from pyfatfs.PyFatFS import PyFatBytesIOFS

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("baremetal", "baremetal/diag", "tools")]

import card
from card_boot_read import BOOT_OFFSET, BOOT_SIZE, HEAD_SIZE
from image_inventory import Window
from verify_tf1 import sectors

# Profiles whose installation includes the read-only check of the pinned TF1 sector.
REQUESTS = {"L0-TF1": "L0_TF1_REQUEST", "L0-BENCH": "L0_BENCH_REQUEST",
            "L0-NATIVE": "L0_NATIVE_REQUEST", "L0-SMP": "L0_SMP_REQUEST"}


def verify(package, request, image, profile="L0-TF1"):
    oracle = json.loads((HERE / "oracle.json").read_text())
    # Profiles that read past LBA 4097 also need the next sector checked before installation.
    multi = (json.loads(request.read_text())["experiment"] == "L0-BENCH-tf1-consecutive-and-multiblock" or
             profile in ("L0-NATIVE", "L0-SMP"))
    sectors(image, oracle)
    with image.open("rb") as source:
        raw = source.read(HEAD_SIZE)
        with PyFatBytesIOFS(Window(source, BOOT_OFFSET, BOOT_SIZE)) as fs:
            original = {name: fs.readbytes("/" + name.upper()) for name in card.CHECKED}

    with zipfile.ZipFile(package) as archive:
        expected = {name: archive.read(f"{profile}/boot/{name}") for name in card.CHECKED}

    with TemporaryDirectory(prefix="tf1-card-") as directory:
        base = Path(directory)
        boot = base / "card"
        boot.mkdir()
        for name, data in original.items():
            (boot / name).write_bytes(data)
        fake = dict(status="found", boot_mount=str(boot), share_mount=None, stage="booted",
                    card=dict(id="simulated-spare", number=3, model="Koriki spare",
                              size=image.stat().st_size, bus="USB", partitions=[]),
                    others=[], problems=[])
        confirm = card.confirm
        cli = ["prepare-part3", "--profile", profile, "--package", str(package)]
        reading = bytearray(raw)
        answer = ""

        def boot_files():
            return {name: card.find_ci(boot, name).read_bytes() for name in card.CHECKED}

        def confirm_fixture(found, ask, action="use this card"):
            return confirm(found, lambda prompt: answer, action)

        with (patch.object(card, "DATA", base / "data"),
              patch.object(card, REQUESTS[profile], request),
              patch.object(card, "identify", lambda inventory=None: fake),
              patch.object(card, "raw_head", lambda card_info: bytes(reading)),
              patch.object(card, "confirm", confirm_fixture)):
            assert card.main([*cli, "--skip-raw-check"]) == 1
            assert boot_files() == original
            reading[oracle["lba"] * oracle["size"]] ^= 1
            assert card.main(cli) == 1
            assert boot_files() == original
            reading[:] = raw
            if multi:
                reading[(oracle["lba"] + 1) * oracle["size"]] ^= 1
                answer = str(boot)
                assert card.check_tf1_sector(reading)["status"] == "PASS"
                assert any(row["status"] == "FAIL" for row in card.check_raw(reading))
                assert card.main(cli) == 1
                assert boot_files() == original
                answer = ""
                reading[:] = raw
            assert card.main(cli) == 1  # Baseline alone does not authorize installation.
            assert boot_files() == original
            assert not list((base / "data").rglob("session-confirmation-*.json"))
            altered = base / package.name
            altered.write_bytes(package.read_bytes() + b"extra")
            assert card.main([*cli[:-1], str(altered)]) == 1
            assert boot_files() == original
            answer = str(boot)
            assert card.main(cli) == 0
            assert boot_files() == expected
            assert card.main(["restore"]) == 0
            assert boot_files() == original
            assert all(row["status"] == "PASS" for row in card.check_raw(reading))

    return dict(profile=profile, exact_package=True, original_files_verified=True, raw_checked=True, raw_skip_refused=True,
                corrupt_sector_refused=True, corrupt_next_sector_refused=multi,
                prepare_four_files=True, restore_four_files=True,
                altered_archive_refused=True, owner_cancellation_refused=True,
                scope="Owner CLI with simulated disk discovery and read-only raw-card input")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("--profile", choices=sorted(REQUESTS), default="L0-TF1")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = verify(args.package.resolve(), args.request.resolve(), args.image.resolve(), args.profile)
    report = json.dumps(result, indent=2) + "\n"
    if args.out:
        args.out.write_text(report)
    print(report)
