#!/usr/bin/env python3
"""Prepare, check and restore the spare Koriki v1.0 card for the bare-metal tests, and package the results.

Preparation replaces only the selected boot files on the BATOCERA partition. No raw sectors or partitions are written. Windows double-click entry point: ATM7039S-BareMetal.cmd.

    python baremetal/card.py check
    python baremetal/card.py prepare [--payload diag2-full|diag2-readonly|fb-diag] [--image PATH]
    python baremetal/card.py prepare --payload suite-full --plan quick-check   # test suite with a boot plan
    python baremetal/card.py plans                     # list the committed test-suite plans
    python baremetal/card.py restore
    python baremetal/card.py collect --media FOLDER    # decode photos/videos, compare, write the evidence ZIP
    python baremetal/card.py prepare-part3 --profile R|L0|L0-DEV|L0-INPUT|L0-INPUT-GFX|L0-UI|L0-GAMEPAD|L0-TF1|L0-BENCH|L0-NATIVE|L0-PERIPH|L0-SMP|L0-SYSTEM|L0-USB|L0-MEDIA|L1|L2 [--package ZIP|DIR]   # PR #12 part 3 profiles
    python baremetal/card.py approve-recovery [--package ZIP|DIR]    # PR #12 part 4: owner approves the RQ image
    python baremetal/card.py prepare-recovery [--package ZIP|DIR]    # PR #12 part 4: install the RQ image
    python baremetal/card.py approve-l0 [--package ZIP|DIR]          # owner approves the exact L0 package

Part 4 recovery qualification (corrective image, diagnostics rcv-diag-1): approve-recovery compares the downloaded
recovery-only package (atm7039s-recovery-qualification.zip) with the INACTIVE request
baremetal/recovery/approval-request-rq.json (exact uImage SHA-256, profile R, no payload in the stage descriptor),
shows what would be approved and, only after the owner types the confirmation shown, adds that one entry to
approvals.json. It cannot approve L0, L1 or L2. prepare-recovery is prepare-part3 for that package only, so the
historical Part 3 R image (physically tested, build r3-072b7b9f1b82a) and the new image cannot be confused.

prepare-part3 (PR #12 part 3): verifies every boot file of the chosen profile against the package manifest, then
REFUSES unless baremetal/recovery/approvals.json names that profile and every file SHA-256 exactly (empty in Part 3:
nothing is approved); identifies and confirms the card, checks the Koriki baseline and raw boot region, checks free
space, backs up and replaces uImage (profile R) or uImage, ramdisk.img, kernel.dtb and uEnv.txt (L0/L1/L2) with
verification. restore puts every changed boot file back from its verified backup.

Payloads: diag2-full (default; second-generation diagnostic with the reviewed PMIC power-down), diag2-readonly
(no I2C, no power-down) and fb-diag (the historical first payload). Each is accepted only with the SHA-256 in its
committed manifest (baremetal/diag/manifest.json, baremetal/manifest.json).

Test suite (baremetal/suite): suite-full / suite-readonly with --plan (a committed plan name or a plan JSON file).
The reviewed suite image (SHA-256 in baremetal/suite/manifest.json) is copied, the validated plan is written into
its plan slot only and the uImage checksum recomputed; the card image is accepted because every byte outside the
slot is the reviewed payload. prepare also accepts a card that already holds a recognised diagnostic or suite
image (the verified original is then taken from the backup on this computer), so the next plan can be installed
without a restore in between. restore is unchanged.

prepare:
  1. finds the spare card by disk identity and the Koriki partition layout (tools/v3lab/disks.py: not a system
     disk, USB/SD bus, 3 GiB BATOCERA partition at 8 MiB, swap and SHARE partitions where Koriki puts them);
     no card or more than one candidate -> stop;
  2. shows the disk and asks the operator to type its drive letter to confirm;
  3. checks the boot files U-Boot reads (uImage, ramdisk.img, kernel.dtb, uEnv.txt) against the catalogued Koriki
     v1.0 hashes and that no boot.scr exists;
  4. reads the card's first 4 MiB read-only (on Windows one administrator prompt, because Windows only lets an
     administrator read outside partitions) and checks the raw loader, U-Boot and the SFVD marker;
  5. checks the diagnostic image against baremetal/manifest.json (SHA-256 and legacy header);
  6. copies the original uImage to the computer and verifies the copy against the catalogue;
  7. writes the diagnostic image as uImage.new, verifies it, renames it over uImage and verifies uImage;
  8. writes a short JSON log and prints its SHA-256.

restore: the same identification and confirmation, then puts the verified original uImage back (from the backup
on this computer, or from --original FILE), verifies it against the catalogue hash and, since tool version 2,
reads the first 4 MiB again (read-only) to confirm the raw loader, U-Boot and SFVD are unchanged after the run.

collect: decodes the QR frames in the operator's photos/videos (baremetal/diag/decode_capture.py), compares the
capture with the emulated expectation (compare.py) and writes ATM7039S-diag2-results-<time>.zip to Downloads (or
--zip-dir) with the logs, the verified capture, the decode and comparison reports, the observation record and the
build identity. Personal paths are replaced by placeholders; no media files are copied unless --include-media.

Logs and backups go to baremetal/card-data/ (ignored by git).
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import struct
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / 'tools'))
DATA = HERE / 'card-data'
MANIFEST = HERE / 'manifest.json'
CATALOGUE = ROOT / 'evidence/firmware/koriki-v1.0.json'

# Boot files the stock U-Boot reads on this path (uEnv.txt -> uImage, ramdisk.img, kernel.dtb; boot.scr absent).
CHECKED = ('uImage', 'ramdisk.img', 'kernel.dtb', 'uEnv.txt')
SFVD_OFFSET = 0x202A00
TOOL_VERSION = 5   # 5: test-suite payloads with plans (baremetal/suite); prepare can switch diagnostic images
DIAG_MANIFEST = HERE / 'diag' / 'manifest.json'
SUITE_DIR = HERE / 'suite'
PAYLOADS = ('diag2-full', 'diag2-readonly', 'fb-diag', 'suite-full', 'suite-readonly')
DEFAULT_PLAN = 'quick-check'
# PR #12 part 3 experiment profiles (baremetal/recovery). Each needs an exact-hash owner approval (approvals.json).
PART3_SESSION_PROFILES = ('L0-DEV', 'L0-INPUT', 'L0-INPUT-GFX', 'L0-UI', 'L0-GAMEPAD', 'L0-TF1', 'L0-BENCH',
                          'L0-NATIVE', 'L0-PERIPH', 'L0-SMP', 'L0-SYSTEM', 'L0-USB', 'L0-MEDIA')
PART3_PROFILES = ('R', 'L0', *PART3_SESSION_PROFILES, 'L1', 'L2')
PART3_APPROVALS = HERE / 'recovery' / 'approvals.json'
PART3_PACKAGE = 'atm7039s-part3-profiles-NOT-FOR-PHYSICAL-EXECUTION.zip'
PART3_FILES = dict.fromkeys(PART3_PROFILES, CHECKED)
PART3_FILES['R'] = ('uImage',)
# PR #12 part 4: the corrective recovery-only image is a separate package with its own inactive approval request.
RQ_PACKAGE = 'atm7039s-recovery-qualification.zip'
RQ_KIND = 'recovery-qualification'
RQ_REQUEST = HERE / 'recovery' / 'approval-request-rq.json'
L0_REQUEST = HERE / 'recovery' / 'approval-request-l0.json'
L0_PART7_REQUEST = HERE / 'recovery' / 'approval-request-l0-part7.json'
L0_DEV_REQUEST = HERE / 'recovery' / 'approval-request-l0-dev.json'
L0_INPUT_REQUEST = HERE / 'recovery' / 'approval-request-l0-input.json'
L0_INPUT_GFX_REQUEST = HERE / 'recovery' / 'approval-request-l0-input-gfx.json'


L0_UI_REQUEST = HERE / 'recovery' / 'approval-request-l0-ui.json'
L0_GAMEPAD_REQUEST = HERE / 'recovery' / 'approval-request-l0-gamepad.json'
L0_TF1_REQUEST = HERE / 'recovery' / 'approval-request-l0-tf1.json'
L0_BENCH_REQUEST = HERE / 'recovery' / 'approval-request-l0-bench.json'
# OpenOyster suite: all three profiles ship in one ZIP (linux/part3/native/build_native.py).
L0_NATIVE_REQUEST = HERE / 'recovery' / 'approval-request-l0-native.json'
L0_PERIPH_REQUEST = HERE / 'recovery' / 'approval-request-l0-periph.json'
L0_SMP_REQUEST = HERE / 'recovery' / 'approval-request-l0-smp.json'
# OpenOyster integrated system (linux/system/build_system.py): its own ZIP; boot files only are installed.
L0_SYSTEM_REQUEST = HERE / 'recovery' / 'approval-request-l0-system.json'
L0_USB_REQUEST = HERE / 'recovery' / 'approval-request-l0-usb.json'
L0_MEDIA_REQUEST = HERE / 'recovery' / 'approval-request-l0-media.json'
TF1_ORACLE = ROOT / 'linux/part3/tf1/oracle.json'


def development_request(profile):
    if profile == 'L0-NATIVE':
        return read_session_request(L0_NATIVE_REQUEST, profile, 'native-drivers')
    if profile == 'L0-PERIPH':
        return read_session_request(L0_PERIPH_REQUEST, profile, 'forward-ported-peripherals')
    if profile == 'L0-SMP':
        return read_session_request(L0_SMP_REQUEST, profile, 'smp-cores')
    if profile == 'L0-SYSTEM':
        return read_session_request(L0_SYSTEM_REQUEST, profile, 'integrated-system')
    if profile == 'L0-USB':
        return read_session_request(L0_USB_REQUEST, profile, 'integrated-system-usb')
    if profile == 'L0-MEDIA':
        return read_session_request(L0_MEDIA_REQUEST, profile, 'integrated-system-media')
    if profile == 'L0-BENCH':
        return read_session_request(L0_BENCH_REQUEST, profile, 'test-bench')
    if profile == 'L0-GAMEPAD':
        return read_session_request(L0_GAMEPAD_REQUEST, profile, 'controller-ui')
    if profile == 'L0-TF1':
        return read_session_request(L0_TF1_REQUEST, profile, 'tf1-read-only')
    if profile == 'L0-UI':
        return read_session_request(L0_UI_REQUEST, profile, 'interactive-ui')
    if profile == 'L0-INPUT-GFX':
        return read_session_request(L0_INPUT_GFX_REQUEST, profile, 'dpad-graphics')
    if profile == 'L0-INPUT':
        return read_session_request(L0_INPUT_REQUEST, profile, 'dpad-input')
    return read_session_request(L0_DEV_REQUEST, profile, 'development-exit')


# Top-level names the suite's host modules import each other by. Other tools here use some of the same generic names
# for different files (baremetal/recovery has its own inventory.py), so the suite is imported in isolation: a
# same-named module from elsewhere is hidden during the import, and afterwards these names and sys.path are left as
# they were. A module already loaded from the suite's own file (or diag-2's, for inventory) is reused.
SUITE_NAMES = ('image', 'plan', 'registry', 'inventory', 'result_format', 'decode')


def suite_import(*names):
    import importlib
    homes = {n: (HERE / 'diag' if n == 'inventory' else SUITE_DIR) / f'{n}.py' for n in SUITE_NAMES}

    def ours(module):
        f = getattr(module, '__file__', None)
        return f is not None and any(Path(f).resolve() == h.resolve() for h in homes.values())

    saved_path = list(sys.path)
    hidden = {n: sys.modules.pop(n) for n in SUITE_NAMES if n in sys.modules and not ours(sys.modules[n])}
    loaded_before = {n for n in SUITE_NAMES if n in sys.modules}
    sys.path[:0] = [str(SUITE_DIR), str(HERE / 'diag')]
    try:
        return tuple(importlib.import_module(n) for n in names)
    finally:
        sys.path[:] = saved_path
        for n in SUITE_NAMES:
            if n not in loaded_before:
                sys.modules.pop(n, None)
        sys.modules.update(hidden)


def suite_modules():
    return suite_import('image', 'plan')


class Stop(RuntimeError):
    """A condition that ends the run before anything is written."""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def catalogue():
    return {c['id']: c for c in json.loads(CATALOGUE.read_text(encoding='utf-8'))['components']}


def manifest():
    return json.loads(MANIFEST.read_text(encoding='utf-8'))['identity']


def payload_identity(payload):
    """dict(sha256, size, file, zip) of a reviewed payload image."""
    if payload == 'fb-diag':
        i = manifest()['image']
        return dict(sha256=i['sha256'], size=i['size'], file='fb_diag.uimg', zip='bare-metal-payload.zip')
    if payload.startswith('suite-'):
        suite_image, _ = suite_modules()
        i = suite_image.identities()[payload.split('-', 1)[1]]['image']
        return dict(sha256=i['sha256'], size=i['size'], file=i['file'], zip='bare-metal-suite.zip')
    profile = payload.split('-', 1)[1]
    i = json.loads(DIAG_MANIFEST.read_text(encoding='utf-8'))['identities'][profile]['image']
    return dict(sha256=i['sha256'], size=i['size'], file=i['file'], zip='bare-metal-diag2.zip')


def part3_approvals():
    try:
        return json.loads(PART3_APPROVALS.read_text(encoding='utf-8')).get('approvals', [])
    except (OSError, ValueError):
        return []


def known_diagnostics():
    out = {}
    for p in PAYLOADS:
        try:
            out[payload_identity(p)['sha256']] = p
        except (OSError, KeyError, ValueError):
            pass
    for a in part3_approvals():
        if a.get('uImage'):
            out[a['uImage']] = f'part3-{a.get("profile")}'
    # Identifying an image for restore never authorizes installation.
    for path, profile, candidate in ((L0_PART7_REQUEST, 'L0', 'diagnostic-only'),
                                     (L0_DEV_REQUEST, 'L0-DEV', 'development-exit'),
                                     (L0_INPUT_REQUEST, 'L0-INPUT', 'dpad-input'),
                                     (L0_INPUT_GFX_REQUEST, 'L0-INPUT-GFX', 'dpad-graphics'),
                                     (L0_GAMEPAD_REQUEST, 'L0-GAMEPAD', 'controller-ui'),
                                     (L0_TF1_REQUEST, 'L0-TF1', 'tf1-read-only'),
                                     (L0_BENCH_REQUEST, 'L0-BENCH', 'test-bench'),
                                     (L0_NATIVE_REQUEST, 'L0-NATIVE', 'native-drivers'),
                                     (L0_PERIPH_REQUEST, 'L0-PERIPH', 'forward-ported-peripherals'),
                                     (L0_SMP_REQUEST, 'L0-SMP', 'smp-cores'),
                                     (L0_SYSTEM_REQUEST, 'L0-SYSTEM', 'integrated-system'),
                                     (L0_USB_REQUEST, 'L0-USB', 'integrated-system-usb'),
                                     (L0_MEDIA_REQUEST, 'L0-MEDIA', 'integrated-system-media')):
        try:
            request = read_session_request(path, profile, candidate)
            out[request['boot_files']['uImage']['sha256']] = 'part3-L0-recovery'
        except (Stop, KeyError):
            pass
    return out


def find_ci(folder, name):
    """Case-insensitive lookup (FAT ignores case)."""
    for p in Path(folder).iterdir():
        if p.name.lower() == name.lower():
            return p
    return None


# ----------------------------------------------------------------------------------------------- the card

def identify(inventory=None):
    from v3lab import disks
    try:
        found = disks.identify(inventory if inventory is not None else disks.collect())
    except disks.DiscoveryError as e:
        raise Stop(f'The computer did not list its disks: {e}') from e
    if found['status'] == 'ambiguous':
        raise Stop('More than one disk looks like a Koriki card. Remove every card except the spare test card.')
    if found['status'] == 'found-needs-attention' and found.get('boot_mount') is None or \
            found['status'] == 'found-needs-attention' and any('BATOCERA' in x for x in found.get('problems', [])):
        raise Stop('The spare card was found, but: ' + '; '.join(found['problems']) + '. Nothing was changed.')
    if found['status'] not in ('found', 'found-needs-attention'):
        raise Stop('No spare Koriki card was found. Insert only the spare test card (in a card reader) and try '
                   'again. Nothing was changed.')
    return found


def describe(found):
    d = found['card']
    return (f"  disk:      {d['id']}  ({d.get('model') or 'unnamed reader'}, bus {d.get('bus') or '?'}, "
            f"{(d.get('size') or 0) / 1e9:.1f} GB)\n"
            f"  partition: BATOCERA boot partition at {found['boot_mount']}\n"
            f"  stage:     {found.get('stage')}")


def confirm(found, ask=input, action="use this card"):
    letter = (found['boot_mount'] or '').rstrip(':\\/')
    print('The spare test card is:\n' + describe(found))
    shown = letter if len(letter) == 1 else found['boot_mount']
    answer = ask(f"Type {shown} and press Enter to {action} (anything else cancels): ").strip().rstrip(':\\/')
    if answer.lower() != shown.lower():
        raise Stop('Cancelled: the card was not confirmed. Nothing was changed.')


def recheck_card(found, inventory=None):
    current = identify(inventory)
    keys = ('id', 'number', 'path', 'size', 'signature', 'media_id')
    if (current['boot_mount'] != found['boot_mount'] or
            any(current['card'].get(k) != found['card'].get(k) for k in keys)):
        raise Stop('The confirmed card or drive changed. Start again with only the spare card inserted.')


def check_boot_files(boot, expect_uimage):
    """Targeted checks of the few files U-Boot reads. ``expect_uimage``: 'original', 'diagnostic' or 'either'."""
    cat = catalogue()
    rows = []
    for name in CHECKED:
        p = find_ci(boot, name)
        if p is None:
            rows.append(dict(file=name, status='FAIL', detail='missing'))
            continue
        digest = sha256_file(p)
        if name == 'uImage':
            diag = known_diagnostics()
            suite = None
            if digest != cat['uImage']['sha256'] and digest not in diag and p.stat().st_size < (1 << 20):
                try:
                    suite = suite_modules()[0].inspect(p.read_bytes())
                except (OSError, KeyError, ValueError):
                    suite = None
            state = ('original' if digest == cat['uImage']['sha256'] else
                     'diagnostic' if digest in diag or suite else 'unknown')
            ok = state == expect_uimage or (expect_uimage == 'either' and state != 'unknown') or \
                (expect_uimage == 'original-or-diagnostic' and state != 'unknown')
            row = dict(file=name, status='PASS' if ok else 'FAIL', state=state, sha256=digest)
            if state == 'diagnostic':
                row['payload'] = diag.get(digest) or f"suite-{suite['profile']}"
                if suite:
                    row['plan'] = suite['plan'].get('name') or ('built-in default' if suite['plan'].get('empty')
                                                                else 'INVALID')
            rows.append(row)
        else:
            ok = digest == cat[name]['sha256']
            rows.append(dict(file=name, status='PASS' if ok else 'FAIL', sha256=digest,
                             detail='equals the catalogued Koriki v1.0 file' if ok else 'DIFFERS from the catalogue'))
    scr = find_ci(boot, 'boot.scr')
    rows.append(dict(file='boot.scr', status='FAIL' if scr else 'PASS',
                     detail='present: it would change the boot commands' if scr else 'absent, as in Koriki v1.0'))
    return rows


def raw_head(found):
    """The card's first 4 MiB, read-only."""
    import card_boot_read
    if os.name == 'nt':
        from v3lab import elevate
        print('Windows will now ask for administrator permission ONCE, only to READ the card\'s first 4 MiB\n'
              '(the boot loader area lies outside every partition; nothing is written).')
        return elevate.raw_head(found['card']['number'], expected_size=found['card']['size'])
    return card_boot_read.read_posix_card(found['card']['path'])


def check_raw(data):
    import v3_preflight
    rows = v3_preflight.check_boot_bytes(data)
    return [dict(file=r.get('id'), status=r.get('status'), detail=r.get('detail')) for r in rows]


def check_tf1_sector(data):
    oracle = json.loads(TF1_ORACLE.read_text(encoding='utf-8'))
    lba, size = oracle['lba'], oracle['size']
    start = lba * size
    selected = data[start:start + size]
    digest = hashlib.sha256(selected).hexdigest()
    neighbors = (data[start - size:start], data[start + size:start + 2 * size])
    ok = (len(selected) == size and digest == oracle['sha256'] and
          all(len(b) == size and b != selected for b in neighbors))
    return dict(file=f'TF1 LBA {lba}', status='PASS' if ok else 'FAIL',
                detail=f'SHA-256 {digest} ({len(selected)} bytes); expected {oracle["sha256"]} '
                       'and distinct adjacent sectors')


# ------------------------------------------------------------------------------------------- the artifact

def load_image(path=None, payload='fb-diag'):
    """The diagnostic image, from --image, the build directory or a downloaded CI artifact zip; verified."""
    ident = payload_identity(payload)
    fname, zname = ident['file'], ident['zip']
    build_dir = HERE / 'out'
    if payload.startswith('suite-'):
        build_dir = SUITE_DIR / 'out'
    elif payload.startswith('diag2-'):
        build_dir = HERE / 'diag' / 'out'
    candidates = [Path(path)] if path else [build_dir / fname, ROOT / fname, ROOT / zname,
                                             Path.home() / 'Downloads' / fname, Path.home() / 'Downloads' / zname]
    for c in candidates:
        if not c.is_file():
            continue
        if c.suffix.lower() == '.zip':
            try:
                with zipfile.ZipFile(c) as z:
                    names = [n for n in z.infolist() if n.filename.rsplit('/', 1)[-1] == fname]
                    if len(names) != 1 or names[0].file_size != ident['size']:
                        raise Stop(f'{c} does not contain one expected {fname} of the reviewed size.')
                    data = z.read(names[0])
            except Stop:
                raise
            except (OSError, zipfile.BadZipFile, RuntimeError) as e:
                raise Stop(f'Could not read the diagnostic package {c}: {e}') from e
        else:
            data = c.read_bytes()
        if hashlib.sha256(data).hexdigest() != ident['sha256'] or len(data) != ident['size']:
            raise Stop(f'{c} is not the reviewed {payload} image (SHA-256 differs from its committed manifest).')
        magic, _, _, size, load, entry = struct.unpack('>6I', data[:24])
        if (magic, size, load, entry) != (0x27051956, len(data) - 64, 0x8000, 0x8000):
            raise Stop('the diagnostic image header is not the expected legacy kernel header')
        return c, data
    raise Stop(f'The {payload} image was not found. Download "{zname[:-4]}" from the pull request\'s '
               'GitHub Actions run into your Downloads folder (or pass --image PATH).')


# -------------------------------------------------------------------------------------------- operations

def replace_verified(boot, data, expect_sha):
    """Write ``data`` as uImage via uImage.new, verifying before and after the rename."""
    return replace_file_verified(boot, 'uImage', data, expect_sha)


def replace_file_verified(boot, name, data, expect_sha):
    """Write ``data`` as ``name`` via ``name``.new, verifying before and after the rename."""
    target = find_ci(boot, name) or Path(boot) / name
    tmp = Path(boot) / f'{name}.new'
    with open(tmp, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if sha256_file(tmp) != expect_sha:
        tmp.unlink()
        raise Stop(f'the copy on the card did not verify; {name} was NOT replaced ({name}.new removed)')
    os.replace(tmp, target)
    final = sha256_file(target)
    if final != expect_sha:
        raise Stop(f'{name} on the card does not verify after the rename ({final}); run "restore"')
    return final


def write_log(kind, record):
    DATA.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    path = DATA / f'{kind}-{stamp}.json'
    text = json.dumps(record, indent=1, sort_keys=True, default=str) + '\n'
    path.write_bytes(text.encode('utf-8'))
    return path, sha256_file(path)


def base_record(kind, found):
    from v3lab import disks
    return dict(kind=kind, tool='baremetal/card.py', tool_version=TOOL_VERSION,
                time=datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
                computer=platform.platform(), card=disks.public_view(found).get('card'),
                baseline=dict(release='koriki-v1.0', image_sha256=json.loads(CATALOGUE.read_text())['sha256']))


def failed(rows):
    return [r for r in rows if r['status'] != 'PASS']


def compose_suite(data, payload, plan_arg):
    """Reviewed suite image + plan -> (card image, normalized plan). Stops on an invalid plan."""
    suite_image, suite_plan = suite_modules()
    profile = payload.split('-', 1)[1]
    try:
        plan_json, plan_path = suite_plan.load(plan_arg or ('quick-check-readonly' if profile == 'readonly' else DEFAULT_PLAN))
        plan_json = suite_plan.with_preparation_trial(plan_json, profile)
        image, normalized = suite_image.compose(data, plan_json, profile)
    except (suite_plan.PlanError, suite_image.ImageError) as e:
        raise Stop(f'The test plan cannot be used: {e}. Nothing was written.') from e
    print(suite_plan.describe(normalized))
    normalized['source'] = str(plan_path)
    return image, normalized


def prepare(args, ask=input, inventory=None, raw=None):
    payload = args.payload if isinstance(getattr(args, 'payload', None), str) else 'fb-diag'
    ident = payload_identity(payload)
    source, data = load_image(args.image, payload)
    print(f'Diagnostic image verified: {payload} {source} (SHA-256 {ident["sha256"][:16]}...)')
    plan_record = None
    if payload.startswith('suite-'):
        plan_arg = args.plan if isinstance(getattr(args, 'plan', None), str) else None
        data, plan_record = compose_suite(data, payload, plan_arg)
        ident = dict(ident, sha256=hashlib.sha256(data).hexdigest(), size=len(data), reviewed_sha256=ident['sha256'])
    found = identify(inventory)
    confirm(found, ask)
    boot = Path(found['boot_mount'])
    files = check_boot_files(boot, 'original-or-diagnostic')
    raw_rows = []
    if args.skip_raw_check:
        raw_rows = [dict(file='raw boot region', status='SKIPPED', detail='--skip-raw-check given by the operator')]
    else:
        try:
            raw_rows = check_raw(raw if raw is not None else raw_head(found))
        except OSError as e:
            raise Stop(f'The read-only boot-region check could not run: {e}. Nothing was written.') from e
    record = base_record('prepare', found)
    record.update(payload=payload, diagnostic_image_sha256=ident['sha256'])
    if plan_record:
        record.update(plan=plan_record, reviewed_image_sha256=ident['reviewed_sha256'])
    record.update(image_source=str(source), boot_files=files, raw_checks=raw_rows)
    problems = failed(files) + [r for r in raw_rows if r['status'] not in ('PASS', 'SKIPPED')]
    if problems:
        record['result'] = 'stopped: baseline mismatch, nothing written'
        path, digest = write_log('prepare', record)
        raise Stop('The card does not match the verified Koriki v1.0 baseline; nothing was written:\n' +
                   '\n'.join(f"  {r['file']}: {r.get('state') or r.get('detail')}" for r in problems) +
                   f'\nLog: {path}')
    cat = catalogue()
    backup_dir = DATA / 'backup'
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / 'uImage.koriki-v1.0'
    original = find_ci(boot, 'uImage')
    before = next(r for r in files if r['file'] == 'uImage')
    record['card_uimage_before'] = dict(state=before.get('state'), payload=before.get('payload'),
                                        plan=before.get('plan'))
    if before.get('state') != 'original':
        # Switching from one diagnostic/suite image to the next: the card's original is already backed up here.
        # Only the bare-metal payloads switch this way; a part 3 image (approval-gated) is restored first.
        if before.get('payload') not in PAYLOADS:
            raise Stop(f"The card holds {before.get('payload')}, which is not a bare-metal diagnostic or suite image. "
                       'Restore the card first (option 2). Nothing was written.')
        if not (backup.exists() and sha256_file(backup) == cat['uImage']['sha256']):
            raise Stop('The card holds a diagnostic image, but no verified backup of the original uImage is on this '
                       'computer. Run "restore" with --original FILE first. Nothing was written.')
    elif not (backup.exists() and sha256_file(backup) == cat['uImage']['sha256']):
        tmp = backup.with_suffix('.partial')
        tmp.write_bytes(original.read_bytes())
        if sha256_file(tmp) != cat['uImage']['sha256']:
            tmp.unlink()
            raise Stop('the backup copy of the original uImage did not verify; nothing was written to the card')
        os.replace(tmp, backup)
    record['backup'] = dict(path=str(backup), sha256=sha256_file(backup))
    recheck_card(found, inventory)
    if check_boot_files(boot, 'either') != files:
        raise Stop('The boot files changed during preparation. Nothing was written to the card.')
    final = replace_verified(boot, data, ident['sha256'])
    record.update(card_uimage_after=final, result='prepared: /uImage replaced by the diagnostic image')
    if final == before.get('sha256'):
        record['note'] = 'the card already held exactly this image'
    path, digest = write_log('prepare', record)
    print('\nDONE. The card is prepared. Only /uImage was changed; the original is backed up at\n'
          f'  {backup}\nPreparation log: {path}\nLog SHA-256: {digest}\n'
          'Now use "Safely Remove Hardware" / Eject for the card before taking it out.')
    return record


# ------------------------------------------------------------------------------- PR #12 part 3 profiles

def _step(n, total, text):
    print(f'[{n}/{total}] {text}', flush=True)


def load_part3_package(profile, path=None, kind='part3'):
    """The boot files of one profile from a Part 3 package (CI artifact zip or build/part3 directory) or, with
    kind='recovery-qualification', from the Part 4 recovery-only package; each file verified against the package's
    profiles.json. Returns (source, files dict, profile entry, manifest)."""
    if kind == RQ_KIND:
        candidates = [Path(path)] if path else [ROOT / 'build' / 'recovery-qualification',
                                                 Path.home() / 'Downloads' / RQ_PACKAGE, ROOT / RQ_PACKAGE]
    else:
        candidates = [Path(path)] if path else [ROOT / 'build' / 'part3', Path.home() / 'Downloads' / PART3_PACKAGE,
                                                 ROOT / PART3_PACKAGE]
    for c in candidates:
        if c.is_dir() and (c / 'profiles.json').is_file():
            read = lambda name, c=c: (c / name).read_bytes()  # noqa: E731
        elif c.is_file() and c.suffix.lower() == '.zip':
            z = zipfile.ZipFile(c)
            names = z.namelist()
            root = next((n[:-len('profiles.json')] for n in names if n.endswith('profiles.json')), None)
            if root is None:
                continue
            read = lambda name, z=z, root=root: z.read(root + name)  # noqa: E731
        else:
            continue
        man = json.loads(read('profiles.json'))
        if (man.get('package') == RQ_KIND) != (kind == RQ_KIND):
            if path:
                raise Stop(f'{c}: this is a {man.get("package") or "part3"} package; use the matching menu option')
            continue
        entry = next((p for p in man['profiles'] if p['id'] == profile and p.get('built')), None)
        if entry is None:
            raise Stop(f'{c}: profile {profile} is not in this package')
        files = {}
        for name in PART3_FILES[profile]:
            data = read(f'{profile}/boot/{name}')
            want = entry['boot_files'][name]
            if hashlib.sha256(data).hexdigest() != want['sha256'] or len(data) != want['size']:
                raise Stop(f'{c}: {profile}/{name} does not match the package manifest; refusing an inconsistent package')
            files[name] = data
        img = files['uImage']
        magic, _, _, size, load, entry_pt = struct.unpack('>6I', img[:24])
        if (magic, size, load, entry_pt) != (0x27051956, len(img) - 64, 0x8000, 0x8000):
            raise Stop('the profile uImage header is not the expected legacy kernel header')
        if img[64 + 0x400:64 + 0x408] != b'A7RCVDSC':
            raise Stop('the profile uImage does not start with the recovery stage (descriptor missing)')
        if kind == RQ_KIND:
            check_recovery_only(img)
        return c, files, entry, man
    if kind == RQ_KIND:
        raise Stop(f'No recovery qualification package found. Download "{RQ_PACKAGE[:-4]}" from the pull request\'s '
                   'GitHub Actions run into your Downloads folder (or pass --package PATH).')
    raise Stop(f'No Part 3 package found. Download "{PART3_PACKAGE[:-4]}" from the pull request\'s GitHub Actions '
               'run into your Downloads folder (or pass --package PATH).')


def check_recovery_only(img):
    """The stage descriptor of a recovery-only image: magic, version 1, profile code 1 (R), payload kind 0."""
    d = img[64 + 0x400:64 + 0x400 + 20]
    if d[:8] != b'A7RCVDSC' or struct.unpack('<III', d[8:20]) != (1, 1, 0):
        raise Stop('the image is not a recovery-only profile R image (descriptor profile/payload); refusing')


def recovery_request():
    try:
        req = json.loads(RQ_REQUEST.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise Stop(f'approval request {RQ_REQUEST} unreadable: {e}')
    if req.get('profile') != 'R' or req.get('files') != ['uImage'] or req.get('package') != RQ_KIND:
        raise Stop('the approval request is not a profile R recovery-only request; refusing')
    return req


def owner_confirms(ask, question):
    """Ordinary yes/no owner confirmation, asked only after the exact artifact has been verified automatically."""
    return ask(question).strip().lower() in ('y', 'yes')


def approve_recovery(args, ask=input, today=None):
    """Owner approval of the exact corrective recovery image. Writes one entry to approvals.json, nothing else."""
    total = 4
    _step(1, total, 'reading the approval request (baremetal/recovery/approval-request-rq.json) ...')
    req = recovery_request()
    _step(2, total, 'verifying the downloaded recovery qualification package ...')
    source, files, entry, man = load_part3_package('R', getattr(args, 'package', None), kind=RQ_KIND)
    digest = hashlib.sha256(files['uImage']).hexdigest()
    print(f'  package {source}\n  package build {man["build_identity"]}, recovery build '
          f'{man["recovery"]["build_identity"]}, diagnostics {man.get("diagnostic_format")}')
    print(f'  uImage {len(files["uImage"])} bytes  {digest}')
    if digest != req['uImage'] or len(files['uImage']) != req['uImage_size'] or \
            man['recovery']['build_identity'] != req['recovery_build']:
        raise Stop('The downloaded image is NOT the one named in the approval request (SHA-256, size or build differ). '
                   'Download the artifact of the matching GitHub Actions run. Nothing was changed.')
    if part3_approval('R', files):
        print('  This exact image is already approved. Nothing was changed.')
        return None
    _step(3, total, 'owner confirmation ...')
    print('\n  You are about to approve PHYSICAL EXECUTION of exactly this recovery-only image (profile R, no Linux):\n'
          f'    recovery build {req["recovery_build"]}  ({req["diagnostic_format"]})\n    uImage SHA-256 {digest}\n'
          f'  for: {req["experiment"]}, following {req["procedure"]}.\n'
          '  This does not approve any Linux profile (L0, L1, L2) or any other image.')
    if not owner_confirms(ask, '  Approve this exact recovery-only image? [y/N] '):
        raise Stop('Not approved. Nothing was changed.')
    _step(4, total, 'recording the approval in baremetal/recovery/approvals.json ...')
    doc = json.loads(PART3_APPROVALS.read_text(encoding='utf-8'))
    rec = dict(profile='R', uImage=digest, approved_by='owner', date=today or datetime.date.today().isoformat(),
               experiment=req['experiment'], procedure=req['procedure'], package=RQ_KIND,
               package_build=man['build_identity'], recovery_build=req['recovery_build'],
               recorded_with='ATM7039S-BareMetal.cmd approve-recovery')
    doc.setdefault('approvals', []).append(rec)
    tmp = PART3_APPROVALS.with_suffix('.partial')
    tmp.write_text(json.dumps(doc, indent=1) + '\n', encoding='utf-8')
    os.replace(tmp, PART3_APPROVALS)
    print(f'\nAPPROVED (on this computer only): profile R, uImage {digest}.\nNext: choose option 7 to prepare the '
          'spare card, then follow baremetal/recovery/PHYSICAL-TEST-GUIDE.md.')
    return rec


def read_session_request(path, profile, candidate):
    try:
        req = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise Stop(f'No usable {profile} experiment request: {e}') from e
    if (req.get('status'), req.get('profile'), req.get('candidate')) != ('inactive', profile, candidate):
        raise Stop(f'The exact {profile} candidate is not available for owner confirmation.')
    return req


def l0_part7_request():
    req = read_session_request(L0_PART7_REQUEST, 'L0', 'diagnostic-only')
    if req.get('diagnostic_format') != 'l0-cp11-1':
        raise Stop('The Part 7 request does not identify the expected diagnostic format.')
    return req


def verified_session_package(req, package):
    """Check the downloaded archive against the request from the trusted repository checkout."""
    profile = req['profile']
    path = Path(package) if package else None
    if not path or path.suffix.lower() != '.zip' or not path.is_file():
        raise Stop(f'{profile} requires the original downloaded artifact ZIP via --package.')
    if sha256_file(path) != req.get('artifact_zip_sha256'):
        raise Stop(f'{profile} artifact ZIP SHA-256 does not match the reviewed download.')
    try:
        source, files, entry, man = load_part3_package(profile, path)
        init = entry['init']
        boot_files = {name: dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
                      for name, data in files.items()}
        consistent = (man['build_identity'] == req['package_build'] and
                      man['repository']['revision'] == req['source_revision'] and
                      man['recovery']['build_identity'] == entry['recovery_build'] == req['recovery_build'] and
                      entry['kernel']['build_identity'] == req['kernel_build'] and
                      init['identity'] == req['userspace_build'] and
                      init.get('diagnostic_format') == req.get('diagnostic_format') and
                      boot_files == req['boot_files'] and
                      struct.unpack_from('<III', files['uImage'], 64 + 0x408) == (1, 2, 1))
    except (OSError, ValueError, KeyError, TypeError, struct.error, zipfile.BadZipFile) as e:
        raise Stop(f'{profile} reviewed artifact is unreadable or malformed: {e}') from e
    if not consistent or (profile in PART3_SESSION_PROFILES and (
            entry.get('stage_profile') != 'L0' or init.get('objects') != {})):
        raise Stop(f'{profile} package, profile or build identity does not match the exact reviewed artifact.')
    return source, files, entry, man


def approve_l0(args, ask=input, today=None):
    """Record local owner approval of the reviewed L0 artifact after explicit confirmation."""
    if args.profile not in (None, 'L0'):
        raise Stop('approve-l0 only accepts profile L0')
    _step(1, 4, 'reading the inactive L0 request ...')
    part7 = getattr(args, 'part7', False) is True
    if part7:
        req = l0_part7_request()
    else:
        try:
            req = json.loads(L0_REQUEST.read_text(encoding='utf-8'))
        except (OSError, ValueError) as e:
            raise Stop(f'No usable L0 approval request: {e}') from e
    if req.get('status') != 'inactive' or req.get('profile') != 'L0':
        raise Stop('The L0 request is not available for owner review')
    _step(2, 4, 'checking the downloaded package against the L0 request ...')
    if part7:
        _, files, _, _ = verified_session_package(req, args.package)
    else:
        _, files, _, man = load_part3_package('L0', args.package)
        if (man.get('build_identity') != req.get('package_build') or
                man.get('recovery', {}).get('build_identity') != req.get('recovery_build') or
                man.get('repository', {}).get('revision') != req.get('source_revision') or
                struct.unpack_from('<III', files['uImage'], 64 + 0x408) != (1, 2, 1)):
            raise Stop('The downloaded package is not the exact reviewed L0 artifact. Nothing was changed.')
    boot_files = {name: dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
                  for name, data in files.items()}
    if boot_files != req.get('boot_files'):
        raise Stop('The downloaded package is not the exact reviewed L0 artifact. Nothing was changed.')
    if part3_approval('L0', files):
        print('This exact L0 artifact is already approved on this computer.')
        return None
    _step(3, 4, 'owner confirmation ...')
    print(f'Profile L0, package {req["package_build"]}, recovery {req["recovery_build"]}\n'
          f'Source {req["source_revision"]}\nExperiment {req["experiment"]}\nProcedure {req["procedure"]}')
    for name, row in boot_files.items():
        print(f'  {name:12} {row["size"]:>9} bytes  {row["sha256"]}')
    if part7:
        print(f'Artifact ZIP SHA-256: {req["artifact_zip_sha256"]}')
    for limitation in req['limitations']:
        print(f'  {limitation}')
    question = 'Approve this bounded Part 7 experiment? [y/N] ' if part7 else 'Approve this exact L0 artifact? [y/N] '
    if not owner_confirms(ask, question):
        raise Stop('Not approved. Nothing was changed.')
    _step(4, 4, 'recording local L0 approval ...')
    doc = json.loads(PART3_APPROVALS.read_text(encoding='utf-8'))
    rec = dict(profile='L0', approved_by='owner', date=today or datetime.date.today().isoformat(),
               experiment=req['experiment'], procedure=req['procedure'], package_build=req['package_build'],
               recovery_build=req['recovery_build'], source_revision=req['source_revision'],
               **{name: row['sha256'] for name, row in boot_files.items()})
    doc.setdefault('approvals', []).append(rec)
    tmp = PART3_APPROVALS.with_suffix('.partial')
    tmp.write_text(json.dumps(doc, indent=1) + '\n', encoding='utf-8')
    os.replace(tmp, PART3_APPROVALS)
    print('APPROVED (on this computer only): profile L0, all four reviewed boot files.')
    return rec


def part3_approval(profile, files):
    """The approval entry naming this profile and every file hash exactly, else None."""
    for a in part3_approvals():
        if a.get('profile') != profile:
            continue
        if all(a.get(name) == hashlib.sha256(data).hexdigest() for name, data in files.items()):
            return a
    return None


def prepare_part3(args, ask=input, inventory=None, raw=None, kind='part3'):
    total = 9
    profile = 'R' if kind == RQ_KIND else args.profile
    if profile not in PART3_PROFILES:
        profile = ask(f'Profile to install ({", ".join(PART3_PROFILES)}): ').strip().upper()
        if profile not in PART3_PROFILES:
            raise Stop('No valid profile chosen. Nothing was changed.')
    _step(1, total, f'verifying the Part 3 package for profile {profile} ...')
    session = None
    if getattr(args, 'part7', False) is True:
        if profile != 'L0' or kind == RQ_KIND:
            raise Stop('--part7 requires profile L0.')
        session = l0_part7_request()
    elif profile in PART3_SESSION_PROFILES:
        session = development_request(profile)
    if session:
        if args.skip_raw_check:
            raise Stop('This session requires the read-only boot-region check.')
        source, files, entry, man = verified_session_package(session, args.package)
    else:
        source, files, entry, man = load_part3_package(profile, getattr(args, 'package', None), kind=kind)
    if kind != RQ_KIND and profile == 'R':
        print('  NOTE: this is the Part 3 profile R image. The corrective recovery qualification image is option 7.')
    print(f'  package {source}\n  build {man["build_identity"]}, recovery {man["recovery"]["build_identity"]}, '
          f'confirmation window {man["recovery"]["timeout_ms"] // 1000} s')
    print(f'  profile {profile}: {entry.get("name")}\n  purpose: {entry.get("purpose")}')
    for name, data in files.items():
        print(f'  {name:12} {len(data):>9} bytes  {hashlib.sha256(data).hexdigest()}')
    _step(2, total, 'checking the reviewed session or exact-build approval ...')
    if kind == RQ_KIND:
        # Only the image named by the CURRENT approval request can be installed with option 7: an approval entry
        # left on this computer for an earlier recovery image (e.g. r3-4fab1e8c876d1) never satisfies a newer request.
        req = recovery_request()
        digest = hashlib.sha256(files['uImage']).hexdigest()
        if digest != req['uImage'] or man['recovery']['build_identity'] != req['recovery_build']:
            raise Stop(f'This package (recovery build {man["recovery"]["build_identity"]}, uImage {digest[:16]}...) is '
                       f'NOT the image named in the current approval request (recovery build {req["recovery_build"]}, '
                       f'uImage {req["uImage"][:16]}...). Download the artifact of the matching GitHub Actions run. '
                       'Nothing was changed.')
    approval = None if session else part3_approval(profile, files)
    if not session and approval is None:
        raise Stop(f'Profile {profile} with these exact file hashes is NOT APPROVED for physical execution '
                   '(baremetal/recovery/approvals.json). Nothing was changed.')
    if approval:
        print(f'  approved: {approval.get("experiment")} by {approval.get("approved_by")} on {approval.get("date")}')
    _step(3, total, 'finding the spare card ...')
    found = identify(inventory)
    if not session:
        confirm(found, ask)
    boot = Path(found['boot_mount'])
    _step(4, total, 'checking the boot files against the Koriki v1.0 catalogue ...')
    rows = check_boot_files(boot, 'original')
    _step(5, total, 'read-only check of the raw boot region ...')
    if args.skip_raw_check:
        raw_rows = [dict(file='raw boot region', status='SKIPPED', detail='--skip-raw-check')]
    else:
        data = raw if raw is not None else raw_head(found)
        raw_rows = check_raw(data)
        if profile in ('L0-TF1', 'L0-BENCH', 'L0-NATIVE', 'L0-SMP', 'L0-SYSTEM', 'L0-USB', 'L0-MEDIA'):
            sector = check_tf1_sector(data)
            raw_rows.append(sector)
            print(f"  {sector['status']}: {sector['file']} {sector['detail']}")
    record = base_record('prepare-part3', found)
    record.update(profile=profile, package=str(source), package_kind=man.get('package', 'part3'),
                  build_identity=man['build_identity'], approval=approval,
                  files={n: hashlib.sha256(d).hexdigest() for n, d in files.items()}, boot_files=rows,
                  raw_checks=raw_rows)
    problems = failed(rows) + [r for r in raw_rows if r['status'] not in ('PASS', 'SKIPPED')]
    if problems:
        record['result'] = 'stopped: baseline mismatch, nothing written'
        path, _ = write_log('prepare', record)
        raise Stop('The card does not match the verified Koriki v1.0 baseline; nothing was written:\n' +
                   '\n'.join(f"  {r['file']}: {r.get('state') or r.get('detail')}" for r in problems) + f'\nLog: {path}')
    _step(6, total, 'checking free space on the boot partition ...')
    import shutil as _sh
    need = sum(len(d) for d in files.values()) * 2 + (1 << 20)
    free = _sh.disk_usage(boot).free
    if free < need:
        raise Stop(f'Only {free} bytes free on the boot partition; {need} needed. Nothing was changed.')
    _step(7, total, 'backing up the original boot files to this computer (verified) ...')
    cat = catalogue()
    backup_dir = DATA / 'backup'
    backup_dir.mkdir(parents=True, exist_ok=True)
    record['backups'] = {}
    for name in files:
        backup = backup_dir / f'{name}.koriki-v1.0'
        if not (backup.exists() and sha256_file(backup) == cat[name]['sha256']):
            tmp = backup.with_suffix('.partial')
            tmp.write_bytes(find_ci(boot, name).read_bytes())
            if sha256_file(tmp) != cat[name]['sha256']:
                tmp.unlink()
                raise Stop(f'the backup copy of {name} did not verify; nothing was written to the card')
            os.replace(tmp, backup)
        record['backups'][name] = str(backup)
    if session:
        print(f'\nReviewed archive and original backups verified.\n'
              f'Experiment {session["experiment"]}\nProcedure {session["procedure"]}\n'
              f'Source {session["source_revision"]}, init {session["userspace_build"]}, '
              f'kernel {session["kernel_build"]}')
        for limitation in session['limitations']:
            print(f'  {limitation}')
        confirm(found, ask, action='install this profile on the spare card and accept this test session')
        current = identify(inventory)
        if (current['boot_mount'], current['card']) != (found['boot_mount'], found['card']):
            raise Stop('The target card changed during confirmation. Nothing was written to the card.')
        record['approval'] = dict(
            profile=profile, experiment=session['experiment'], procedure=session['procedure'],
            approved_by='owner', confirmed_at=datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
            artifact_zip_sha256=session['artifact_zip_sha256'], source_revision=session['source_revision'],
            package_build=session['package_build'], recovery_build=session['recovery_build'],
            kernel_build=session['kernel_build'], userspace_build=session['userspace_build'],
            **record['files'])
        # Keep the local decision and exact intended files even if a write or the final verification fails.
        record.update(result='authorized: installation pending')
        write_log('session-confirmation', record)
    _step(8, total, 'writing and verifying the profile files on the card ...')
    after = {}
    for i, (name, data) in enumerate(files.items(), 1):
        after[name] = replace_file_verified(boot, name, data, hashlib.sha256(data).hexdigest())
        print(f'  {i}/{len(files)} {name} written and verified')
    record.update(card_files_after=after, result=f'prepared: profile {profile}')
    _step(9, total, 'writing the preparation log ...')
    path, digest = write_log('prepare', record)
    guide = 'baremetal/recovery/PHYSICAL-TEST-GUIDE.md' if kind == RQ_KIND else 'baremetal/recovery/README.md'
    print(f'\nDONE. Profile {profile} is installed on the spare card ({", ".join(files)} replaced, originals backed up '
          f'in {backup_dir}).\nPreparation log: {path}\nLog SHA-256: {digest}\nFollow '
          f'{session["procedure"] if session else guide} for '
          'the experiment. Eject the card before taking it out.')
    return record


def restore(args, ask=input, inventory=None, raw=None):
    cat = catalogue()
    want = cat['uImage']['sha256']
    source = Path(args.original) if args.original else DATA / 'backup' / 'uImage.koriki-v1.0'
    if not source.is_file() or sha256_file(source) != want:
        raise Stop(f'No verified original uImage at {source}. Pass --original FILE with the uImage copied from the '
                   'Koriki v1.0 image (SHA-256 must equal the catalogue).')
    found = identify(inventory)
    confirm(found, ask)
    boot = Path(found['boot_mount'])
    files = check_boot_files(boot, 'either')
    record = base_record('restore', found)
    record['boot_files_before'] = files
    others = [r for r in files if r['file'] != 'uImage' and r['status'] != 'PASS']
    state = next(r for r in files if r['file'] == 'uImage').get('state')
    if state == 'unknown':
        record['note'] = 'uImage was neither the original nor the diagnostic image before the restore'
    recheck_card(found, inventory)
    if state != 'original':
        final = replace_verified(boot, source.read_bytes(), want)
        record['card_uimage_after'] = final
    else:
        record['card_uimage_after'] = want
    # Part 3 profiles also replace ramdisk.img, kernel.dtb and uEnv.txt: put each back from its verified backup.
    restored_other = []
    for name in CHECKED[1:]:
        p = find_ci(boot, name)
        if p is not None and sha256_file(p) == cat[name]['sha256']:
            continue
        backup = DATA / 'backup' / f'{name}.koriki-v1.0'
        if backup.is_file() and sha256_file(backup) == cat[name]['sha256']:
            replace_file_verified(boot, name, backup.read_bytes(), cat[name]['sha256'])
            restored_other.append(name)
    record['restored_other_files'] = restored_other
    for name in CHECKED:
        leftover = find_ci(boot, name + '.new')
        if leftover:
            leftover.unlink()
            record.setdefault('removed', []).append(name + '.new')
    after = check_boot_files(boot, 'original')
    record['boot_files_after'] = after
    # Post-run raw verification (read-only): the first run did not re-check the boot region after the test.
    if getattr(args, 'skip_raw_check', False):
        record['raw_checks_after'] = [dict(file='raw boot region', status='SKIPPED', detail='--skip-raw-check')]
    else:
        try:
            record['raw_checks_after'] = check_raw(raw if raw is not None else raw_head(found))
        except Exception as e:  # noqa: BLE001 - the restore itself is complete; report the check as not done
            record['raw_checks_after'] = [dict(file='raw boot region', status='NOT DONE', detail=str(e)[:200])]
    raw_bad = [r for r in record['raw_checks_after'] if r['status'] not in ('PASS', 'SKIPPED')]
    record['result'] = 'restored' if not failed(after) and not raw_bad else 'restore incomplete'
    path, digest = write_log('restore', record)
    if raw_bad:
        print('WARNING: the read-only boot-region check after the run did not pass: ' +
              '; '.join(f"{r['file']}: {r['status']} {r.get('detail') or ''}" for r in raw_bad))
    print(('\nDONE. /uImage is the original Koriki v1.0 file again (verified).' if not failed(after) else
           '\nWARNING: the card still differs from the baseline:\n' +
           '\n'.join(f"  {r['file']}: {r.get('state') or r.get('detail')}" for r in failed(after))) +
          (f'\nNote: other boot files differed before the restore: {[r["file"] for r in others]}' if others else '') +
          f'\nRestore log: {path}\nLog SHA-256: {digest}\nEject the card before taking it out.')
    return record


def check(args, inventory=None):
    found = identify(inventory)
    print('Spare card found:\n' + describe(found))
    rows = check_boot_files(Path(found['boot_mount']), 'either')
    for r in rows:
        print(f"  {r['status']:4}  {r['file']}: {r.get('state') or r.get('detail')}")
    return rows


# ------------------------------------------------------------------------------------------------ collect

def _sanitize(text):
    """Replace this computer's project and home paths (as written in logs and JSON) with placeholders."""
    for path, tag in ((str(ROOT), '<PROJECT>'), (str(Path.home()), '<HOME>')):
        for form in {path, path.replace('\\', '/'), json.dumps(path)[1:-1]}:
            if len(form) > 3:
                text = text.replace(form, tag)
    return text


def collect(args, ask=input):
    """Decode the operator's photos/videos, compare with the expectation and write one evidence ZIP."""
    sys.path.insert(0, str(HERE / 'diag'))
    request = l0_part7_request() if getattr(args, 'part7', False) is True else None
    profile = getattr(args, 'profile', None)
    dev = profile in PART3_SESSION_PROFILES
    if dev:
        request = development_request(profile)
    media = Path(args.media) if args.media else Path.home() / 'Downloads' / 'ATM7039S-diag2-media'
    if not media.is_dir():
        raise Stop(f'Put the photos and videos of the handheld screen in {media} (create the folder), then run '
                   'option 4 again.')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    work = DATA / f'results-{stamp}'
    # Do not reuse an earlier evidence workspace, even with a timestamp collision.
    work.mkdir(parents=True, exist_ok=False)
    report = dict(kind='collect', tool='baremetal/card.py', tool_version=TOOL_VERSION,
                  time=datetime.datetime.now().astimezone().isoformat(timespec='seconds'))
    if request is not None:
        report.update(profile=request['profile'], experiment=request['experiment'], package_build=request['package_build'])
    verified = []
    if dev:
        best, dec = None, {'status': 'NOT APPLICABLE', 'reason': f'{profile} has no QR export'}
    else:
        try:
            import decode_capture
            def save_part7_frame(frame, raw):
                if decode_capture.checkpoint_name(frame['checkpoint']) == 'l0-shutdown':
                    folder = work / 'raw-qr-frames'
                    folder.mkdir(exist_ok=True)
                    digest = hashlib.sha256(raw).hexdigest()
                    path = folder / f"{frame['capture_id']:08x}-{frame['index']:04d}-{digest}.bin"
                    if not path.exists():
                        path.write_bytes(raw)

            best, dec = decode_capture.decode([media], progress=True,
                                              **({'frame_sink': save_part7_frame} if request else {}))
            verified = dec.pop('_verified', [])
            if request is not None:
                best = decode_capture.select_l0(verified, request)
            elif getattr(args, 'suite_results', False) is True:
                best = next((row for row in verified if row[0][:4] == b'A7S1'), None)
        except ImportError as e:
            raise Stop(f'The decoder needs OpenCV and zxing-cpp ({e}). Start the tool with ATM7039S-BareMetal.cmd, '
                       'which installs them into a private folder, or: pip install -r requirements-baremetal-host.txt')
    report['decode'] = dec
    kind = decode_capture.payload_kind(best[0]) if best else None
    suite_result = bool(best) and best[0][:4] == b'A7S1'
    if suite_result:
        suite_decode, = suite_import('decode')
        results = suite_decode.write_verified(verified, work / 'decoded')
        report['suite'] = [dict(sha256=p['sha256'], capture_id=p['capture_id'], build_id=p['build_id'],
                                profile=p['profile'], plan_crc=p['plan_crc'], flags=p['flags'],
                                checkpoint=entry['checkpoint'],
                                tests=[dict(entry=x['entry'], test=x['test'], verdict=x['verdict'])
                                       for x in p['sections']]) for entry, p in results]
        print(f'Test-suite results recovered and verified: {len(results)} captures.')
    elif best and best[1]['checkpoint'] == 'l0-shutdown':
        raw, entry = best
        summary = decode_capture.write_part3(raw, work / 'decoded')
        kind = 'l0-shutdown'
        report['capture'] = dict(summary, checkpoint=entry['checkpoint'], sha256=hashlib.sha256(raw).hexdigest(),
                                 exact_requested_identity=request is not None)
        print(f"L0 diagnostic record verified: {entry['frames_seen']}/{entry['frames_expected']} frames, "
              f"{entry['duplicate_symbols']} duplicates, {summary['records']} transactions.")
    elif best and kind in ('record', 'linux-export'):
        raw, entry = best
        summary = decode_capture.write_part3(raw, work / 'decoded')
        report['capture'] = dict(summary, checkpoint=entry['checkpoint'], sha256=hashlib.sha256(raw).hexdigest())
        sys.path.insert(0, str(ROOT / 'tools'))
        import part3_reconcile
        print('Reconciling the hardware state (emulation, previous physical capture, this run) ...', flush=True)
        res = part3_reconcile.reconcile(work / 'decoded')
        (work / 'reconciliation.json').write_text(json.dumps(res, indent=1, default=str) + '\n', encoding='utf-8')
        (work / 'reconciliation-summary.md').write_text(part3_reconcile.summary_md(res), encoding='utf-8')
        report['reconciliation'] = dict(unexpected_changes=len(res['unexpected_changes']), coverage=res['coverage'])
        print(f"Part 3 {kind} recovered and verified ({entry['checkpoint']}); "
              f"{len(res['unexpected_changes'])} unexpected change(s) listed for review.")
    elif best:
        raw, entry = best
        parsed = decode_capture.write_outputs(raw, work / 'decoded')
        report['capture'] = dict(sha256=parsed['sha256'], capture_id=parsed['capture_id'], build_id=parsed['build_id'],
                                 profile=parsed['profile'], flags=parsed['flags'], checkpoint=entry['checkpoint'],
                                 inventory_matches=parsed['inventory_matches'])
        expected = HERE / 'diag' / 'expected-capture.json'
        if expected.exists():
            import compare
            cmp = compare.compare(parsed, json.loads(expected.read_text(encoding='utf-8')))
            (work / 'comparison.json').write_text(json.dumps(cmp, indent=1) + '\n', encoding='utf-8')
            report['comparison_counts'] = cmp['counts']
        print(f"Capture recovered and verified: id {parsed['capture_id']}, checkpoint {entry['checkpoint']}, "
              f"{len(parsed['records'])} records.")
    elif not dev:
        print('No complete capture with the required identity could be verified. The ZIP still records what was '
              'seen (decode-report.json lists missing frames and observed identities).')
    (work / 'decode-report.json').write_text(json.dumps(dec, indent=1) + '\n', encoding='utf-8')
    obs = next((p for p in media.iterdir() if p.name.lower() in ('observation.txt', 'observation-record.txt')), None)
    template = (HERE / 'diag' / 'OBSERVATION-RECORD.txt').read_text(encoding='utf-8')
    (work / 'observation-record.txt').write_text(obs.read_text(encoding='utf-8', errors='replace') if obs else
                                                 template, encoding='utf-8')
    report['observation_record'] = 'filled by the operator' if obs else 'TEMPLATE ONLY (not filled in)'
    print('Packaging verified evidence ZIP...', flush=True)
    zdir = Path(args.zip_dir) if args.zip_dir else Path.home() / 'Downloads'
    zdir.mkdir(parents=True, exist_ok=True)
    label = ('suite' if suite_result else profile if dev else
             'L0-part7' if request is not None or kind == 'l0-shutdown' else
             'part3' if kind in ('record', 'linux-export') else 'diag2')
    zpath = zdir / f'ATM7039S-{label}-results-{stamp}.zip'
    preparations = sorted(DATA.glob('prepare-*.json'))
    restorations = sorted(DATA.glob('restore-*.json'))
    logs = preparations[-1:] + restorations[-1:]
    def read_record(path):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    if suite_result:
        logs = []
        suite_image, _ = suite_modules()
        identities = suite_image.identities()
        prepared = [(f, read_record(f)) for f in preparations]
        for capture in report['suite']:
            profile = capture['profile']
            ident = identities.get(profile, {})
            matches = [(i, f, r) for i, (f, r) in enumerate(prepared)
                       if r.get('payload') == f'suite-{profile}' and ident.get('build_id') == capture['build_id']
                       and r.get('reviewed_image_sha256') == ident.get('image', {}).get('sha256')
                       and (r.get('plan') or {}).get('crc32') == capture['plan_crc']
                       and str(r.get('result', '')).startswith('prepared:')]
            capture['matching_installation_logs'] = len(matches)
            if len(matches) == 1:
                i, path, installation = matches[0]
                logs.append(path)
                next_prepare = next((f for f, r in prepared[i + 1:]
                                     if str(r.get('result', '')).startswith('prepared:')), None)
                following = next((f for f in restorations if f.name[8:] >= path.name[8:]
                                  and (next_prepare is None or f.name[8:] < next_prepare.name[8:])
                                  and read_record(f).get('card') == installation.get('card')), None)
                if following:
                    logs.append(following)
        logs = sorted(set(logs))
    elif request is not None:
        # An unrelated later run must not be packaged as evidence for the requested session.
        preparation = None
        installation = {}
        next_prepare = None
        for path in reversed(preparations):
            entry = read_record(path)
            approval = entry.get('approval') or {}
            if (approval.get('experiment'), entry.get('build_identity'), entry.get('files')) == (
                    request['experiment'], request['package_build'],
                    {name: row['sha256'] for name, row in request['boot_files'].items()}):
                preparation, installation = path, entry
                break
            if str(entry.get('result', '')).startswith('prepared:'):
                next_prepare = path
        following = next((path for path in restorations
                          if preparation and path.name[8:] >= preparation.name[8:] and
                          (not next_prepare or path.name[8:] < next_prepare.name[8:]) and
                          read_record(path).get('card') == installation.get('card')), None)
        logs = [path for path in (preparation, following) if path is not None]
        report['installation_log_found'] = preparation is not None
        report['post_session_restore_log_found'] = following is not None
    with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_DEFLATED) as z:
        for f in logs:
            z.writestr(f'logs/{f.name}', _sanitize(f.read_text(encoding='utf-8')))
        for f in sorted(work.rglob('*')):
            if f.is_file():
                data = f.read_bytes()
                if f.suffix == '.json' or f.suffix == '.txt':
                    data = _sanitize(data.decode('utf-8', 'replace')).encode('utf-8')
                z.writestr(str(f.relative_to(work)).replace('\\', '/'), data)
        for name in ('diag/manifest.json', 'manifest.json', 'recovery/approvals.json', 'suite/manifest.json',
                     'suite/tests.json'):
            z.write(HERE / name, f'build/{name.replace("/", "-")}')
        if args.include_media:
            for f in sorted(media.iterdir()):
                if f.is_file():
                    z.write(f, f'media/{f.name}')
        report['files'] = sorted(z.namelist())
        z.writestr('collect-report.json', _sanitize(json.dumps(report, indent=1)) + '\n')
    digest = sha256_file(zpath)
    print(f'\nDONE. Evidence package: {zpath}\nSHA-256: {digest}\nSend this ZIP (and, separately, the photos/videos '
          'if asked).')
    return zpath


def list_plans(out=print, profile=None):
    _, suite_plan = suite_modules()
    names = []
    for name in suite_plan.committed():
        plan_json, _ = suite_plan.load(name)
        try:
            normalized = suite_plan.normalize(plan_json, profile or 'full')
        except suite_plan.PlanError:
            if profile:
                continue
            raise
        names.append(name)
        out(f'{len(names)}) ' + suite_plan.describe(normalized) + '\n')
    return names


def choose_plan(ask=input, out=print, profile='full'):
    names = list_plans(out, profile)
    answer = ask(f'Choose a plan 1-{len(names)}, or type the path of a plan JSON file: ').strip().strip('"')
    if answer.isdigit() and 1 <= int(answer) <= len(names):
        return names[int(answer) - 1]
    if answer:
        return answer
    raise Stop('No plan chosen. Nothing was changed.')


def menu(ask=input, out=print):
    out('ATM7039S bare-metal tests (spare Koriki card only)\n'
          '  1  Prepare the spare card with the diag-2 diagnostic (recommended)\n'
          '  2  Restore the spare card (put the original uImage back, then re-check the boot region)\n'
          '  3  Check the spare card\n'
          '  4  Decode the photos/videos and build the results ZIP (diag-2, Part 3 and test suite)\n'
          '  5  Prepare a PR #12 part 3 experiment profile (R, L0, L0-DEV, L0-INPUT, L0-INPUT-GFX, L0-UI, L0-GAMEPAD, L0-TF1, L0-BENCH, L0-NATIVE, L0-PERIPH, L0-SMP, L0-SYSTEM, L0-USB, L0-MEDIA, L1, L2; exact build required)\n'
          '  6  Approve the corrective recovery qualification image (owner only; exact SHA-256; profile R only)\n'
          '  7  Prepare the spare card with the corrective recovery qualification image (after option 6)\n'
          '  8  Prepare the spare card with the TEST SUITE (choose a plan; also switches plans without a restore)\n')
    return {'1': 'prepare', '2': 'restore', '3': 'check', '4': 'collect', '5': 'prepare-part3',
            '6': 'approve-recovery', '7': 'prepare-recovery', '8': 'suite'}.get(
        ask('Choose 1, 2, 3, 4, 5, 6, 7 or 8: ').strip())


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('command', nargs='?', choices=('prepare', 'restore', 'check', 'collect', 'prepare-part3',
                                                  'approve-recovery', 'prepare-recovery', 'approve-l0', 'suite',
                                                  'plans'))
    p.add_argument('--suite-results', action='store_true', help='collect: select suite results in mixed media')
    p.add_argument('--part7', action='store_true', help='prepare-part3, approve-l0 or collect: select the exact Part 7 L0 request')
    p.add_argument('--profile', choices=PART3_PROFILES, help='prepare-part3 profile, or bounded-session profile for collect')
    p.add_argument('--package', help='prepare-part3/approve-l0/approve-recovery/prepare-recovery: the artifact zip or build directory')
    p.add_argument('--payload', choices=PAYLOADS, default='diag2-full',
                   help='prepare: which reviewed image to install (default diag2-full)')
    p.add_argument('--plan', help=f'prepare with a suite payload: committed plan name or plan JSON file '
                                   f'(default {DEFAULT_PLAN}; see the "plans" command)')
    p.add_argument('--media', help='collect: folder with the photos/videos (default Downloads\\ATM7039S-diag2-media)')
    p.add_argument('--zip-dir', help='collect: where to write the results ZIP (default Downloads)')
    p.add_argument('--include-media', action='store_true', help='collect: also copy the media files into the ZIP')
    p.add_argument('--menu-only', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--image', help='diagnostic image (fb_diag.uimg) or the downloaded artifact zip')
    p.add_argument('--original', help='restore: a verified original uImage instead of the automatic backup')
    p.add_argument('--skip-raw-check', action='store_true',
                   help='prepare: skip the read-only raw check (recorded in the log; not recommended)')
    a = p.parse_args(argv)
    if a.menu_only:                       # the .cmd launcher asks first, then picks the right Python
        choice = menu(ask=lambda prompt: (sys.stderr.write(prompt), sys.stderr.flush(), input())[2],
                      out=lambda text: print(text, file=sys.stderr))
        print(choice or '')
        return 0
    command = a.command or menu()
    if a.part7 and command not in ('prepare-part3', 'approve-l0', 'collect'):
        p.error('--part7 is available with prepare-part3, approve-l0 or collect')
    if a.suite_results and (command != 'collect' or a.profile or a.part7):
        p.error('--suite-results is available with collect and without a bounded-session profile')
    if command == 'collect' and a.profile is not None and (a.profile not in PART3_SESSION_PROFILES or a.part7):
        p.error('select a bounded-session --profile or --part7 for collection')
    try:
        if command == 'prepare':
            prepare(a)
        elif command == 'restore':
            if restore(a)['result'] != 'restored':
                return 1
        elif command == 'check':
            check(a)
        elif command == 'collect':
            collect(a)
        elif command == 'prepare-part3':
            prepare_part3(a)
        elif command == 'approve-recovery':
            approve_recovery(a)
        elif command == 'approve-l0':
            approve_l0(a)
        elif command == 'prepare-recovery':
            prepare_part3(a, kind=RQ_KIND)
        elif command == 'plans':
            list_plans()
        elif command == 'suite':
            a.payload = a.payload if a.payload.startswith('suite-') else 'suite-full'
            if not a.plan:
                a.plan = choose_plan(profile=a.payload.split('-', 1)[1])
            prepare(a)
        else:
            print('Nothing chosen.')
            return 2
    except EOFError:
        print('\nSTOPPED: no confirmation was entered.')
        return 1
    except Stop as e:
        print('\nSTOPPED: ' + str(e))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
