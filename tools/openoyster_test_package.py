#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Assemble the part 3 OpenOyster physical testing package (PR #17 corrective session) from finished builds.

    python tools/openoyster_test_package.py --suite build/native --system build/system \\
        --usb build/system-usb --media build/system-media --out build/test-package

The output directory holds one download:

  ATM7039S-OPENOYSTER-SUITE.zip    L0-NATIVE, L0-PERIPH, L0-SMP (build_native.py)
  ATM7039S-OPENOYSTER-SYSTEM.zip   L0-SYSTEM (build_system.py)
  ATM7039S-OPENOYSTER-USB.zip      L0-USB (build_usb.py)
  ATM7039S-OPENOYSTER-MEDIA.zip    L0-MEDIA (build_media.py; L0-USB plus audio, page flip and SDL games)
  ATM7039S-OPENOYSTER-WINDOWS.zip  the operator tools of this exact revision (git archive) with installable
                                   requests only for the non-blocked profiles
  PACKAGE.json                     revision, identities and SHA-256 of everything above

Every request is checked with card.py's own verified_session_package() against its ZIP, and all
builds must come from the same clean revision, so the tools and packages cannot be mixed up.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "baremetal"))
import card  # noqa: E402

WINDOWS = "ATM7039S-OPENOYSTER-WINDOWS.zip"
# (build option, package ZIP, profiles in it)
BUILDS = (("suite", "ATM7039S-OPENOYSTER-SUITE.zip", ("L0-NATIVE", "L0-PERIPH", "L0-SMP")),
          ("system", "ATM7039S-OPENOYSTER-SYSTEM.zip", ("L0-SYSTEM",)),
          ("usb", "ATM7039S-OPENOYSTER-USB.zip", ("L0-USB",)),
          ("media", "ATM7039S-OPENOYSTER-MEDIA.zip", ("L0-MEDIA",)))
# Owner sessions in priority order. PR #17: L0-MEDIA is re-issued as a corrective execution candidate
# (0013 console order fix for OBS-019, checked by media_emulation.py on the target kernel), then the
# corrected L0-SMP (TWD clock, timer/IPI test), then L0-SYSTEM as a targeted regression. L0-USB stays
# packaged (L0-MEDIA contains it) for an optional isolated retest.
SESSIONS = ("L0-MEDIA", "L0-SMP", "L0-SYSTEM")
# Profiles built and verified offline but not issued to the owner: {profile: reason}.
BLOCKED = {}
GUIDE = "baremetal/recovery/OPENOYSTER-PART3-PHYSICAL-TEST-GUIDE.md"


class PackageError(Exception):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def assemble(args):
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    requests, zips, rows = {}, {}, {}
    for option, name, profiles in BUILDS:
        folder = getattr(args, option)
        data = (folder / name).read_bytes()
        zips[name] = data
        for profile in profiles:
            request = json.loads((folder / f"approval-request-{profile.lower()}.json").read_text())
            if request.get("status") != "inactive" or request.get("profile") != profile:
                raise PackageError(f"{profile}: the build did not write an inactive request")
            if request["artifact_zip_sha256"] != sha256(data):
                raise PackageError(f"{profile}: request names another ZIP than {name}")
            requests[profile] = request
    revisions = {r["source_revision"] for r in requests.values()}
    if len(revisions) != 1:
        raise PackageError(f"builds come from different revisions: {sorted(revisions)}")
    revision = revisions.pop()
    head = subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip()
    if revision != head:
        raise PackageError(f"input builds are from {revision}, checkout is {head}")
    blocked_zips = {name for _, name, profiles in BUILDS if any(p in BLOCKED for p in profiles)}
    for name in blocked_zips:
        if (out / name).exists():
            raise PackageError(f"stale blocked ZIP {name} in output directory; use a fresh output directory")
    for name, data in zips.items():
        if name not in blocked_zips:
            (out / name).write_bytes(data)
    # card.py's own exact-artifact check, for every profile against the copied ZIP.
    for option, name, profiles in BUILDS:
        for profile in profiles:
            _, files, entry, man = card.verified_session_package(requests[profile], getattr(args, option) / name)
            if man["repository"].get("dirty") or man["repository"].get("revision") != revision:
                raise PackageError(f"{profile}: manifest is dirty or names a different source revision")
            rows[profile] = dict(package=name, package_build=requests[profile]["package_build"],
                                 kernel_build=requests[profile]["kernel_build"],
                                 userspace_build=requests[profile]["userspace_build"],
                                 boot_files={n: r["sha256"] for n, r in requests[profile]["boot_files"].items()})
    tracked = subprocess.check_output(["git", "-C", ROOT, "archive", "--format=zip", revision])
    request_files = {f"baremetal/recovery/approval-request-{p.lower()}.json":
                     (json.dumps(r, indent=2) + "\n").encode() for p, r in requests.items() if p not in BLOCKED}
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(tracked)) as source, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        names = source.namelist()
        if "ATM7039S-BareMetal.cmd" not in names or GUIDE not in names:
            raise PackageError("the revision lacks the Windows launcher or the owner guide")
        for member in source.infolist():
            if not member.is_dir() and member.filename not in request_files:
                target.writestr(member, source.read(member))
        for path, data in sorted(request_files.items()):
            target.writestr(zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0)), data)
    (out / WINDOWS).write_bytes(buffer.getvalue())
    with zipfile.ZipFile(out / WINDOWS) as check:
        if check.testzip() is not None or any(check.read(p) != d for p, d in request_files.items()):
            raise PackageError("Windows tools ZIP failed its read-back check")
        for profile in BLOCKED:
            path = f"baremetal/recovery/approval-request-{profile.lower()}.json"
            if json.loads(check.read(path)).get("status") != "not-issued":
                raise PackageError(f"{profile}: blocked profile has an executable request")
    manifest = dict(schema_version=1, id="openoyster-part3-test-package", source_revision=revision,
                    sessions=list(SESSIONS), guide=GUIDE,
                    files={n: dict(size=(out / n).stat().st_size, sha256=sha256((out / n).read_bytes()))
                           for n in [*(n for n in zips if n not in blocked_zips), WINDOWS]},
                    profiles={p: row for p, row in rows.items() if p not in BLOCKED},
                    blocked_profiles={p: dict(reason=reason, package_build=rows[p]["package_build"],
                                              kernel_build=rows[p]["kernel_build"]) for p, reason in BLOCKED.items()})
    (out / "PACKAGE.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(f"OpenOyster test package for {revision}")
    for name, row in manifest["files"].items():
        print(f"  {name:34} {row['size']:>10}  {row['sha256']}")
    for profile in SESSIONS:
        print(f"  {profile:10} {rows[profile]['package_build']}  kernel {rows[profile]['kernel_build']}")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for option, _, _ in BUILDS:
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        assemble(args)
    except (OSError, KeyError, ValueError, PackageError, card.Stop, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Test package failed: {error}\n")


if __name__ == "__main__":
    main()
