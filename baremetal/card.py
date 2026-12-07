#!/usr/bin/env python3
"""Prepare, check and restore the spare Koriki v1.0 card for the bare-metal tests, and package the results.

Changes exactly one file on the card: /uImage on the BATOCERA boot partition. Nothing else is written to the card
(no raw sectors, no partition table, no other file). Windows double-click entry point: ATM7039S-BareMetal.cmd.

    python baremetal/card.py check
    python baremetal/card.py prepare [--payload diag2-full|diag2-readonly|fb-diag] [--image PATH]
    python baremetal/card.py prepare --payload suite-full --plan quick-check   # test suite with a boot plan
    python baremetal/card.py plans                     # list the committed test-suite plans
    python baremetal/card.py restore
    python baremetal/card.py collect --media FOLDER    # decode photos/videos, compare, write the evidence ZIP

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
TOOL_VERSION = 3   # 3: test-suite payloads with plans; prepare can switch from one diagnostic image to the next
DIAG_MANIFEST = HERE / 'diag' / 'manifest.json'
SUITE_DIR = HERE / 'suite'
PAYLOADS = ('diag2-full', 'diag2-readonly', 'fb-diag', 'suite-full', 'suite-readonly')
DEFAULT_PLAN = 'quick-check'


def suite_modules():
    if str(SUITE_DIR) not in sys.path:
        sys.path.insert(0, str(SUITE_DIR))
    import image as suite_image
    import plan as suite_plan
    return suite_image, suite_plan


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


def known_diagnostics():
    out = {}
    for p in PAYLOADS:
        try:
            out[payload_identity(p)['sha256']] = p
        except (OSError, KeyError, ValueError):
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


def confirm(found, ask=input):
    letter = (found['boot_mount'] or '').rstrip(':\\/')
    print('The spare test card is:\n' + describe(found))
    shown = letter if len(letter) == 1 else found['boot_mount']
    answer = ask(f"Type {shown} and press Enter to use this card (anything else cancels): ").strip().rstrip(':\\/')
    if answer.lower() != shown.lower():
        raise Stop('Cancelled: the card was not confirmed. Nothing was changed.')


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


# ------------------------------------------------------------------------------------------- the artifact

def load_image(path=None, payload='fb-diag'):
    """The diagnostic image, from --image, the build directory or a downloaded CI artifact zip; verified."""
    ident = payload_identity(payload)
    fname, zname = ident['file'], ident['zip']
    build_dir = HERE / 'out' if payload == 'fb-diag' else HERE / 'diag' / 'out'
    candidates = [Path(path)] if path else [build_dir / fname, ROOT / fname, ROOT / zname,
                                             Path.home() / 'Downloads' / fname, Path.home() / 'Downloads' / zname]
    for c in candidates:
        if not c.is_file():
            continue
        if c.suffix.lower() == '.zip':
            with zipfile.ZipFile(c) as z:
                names = [n for n in z.namelist() if n.rsplit('/', 1)[-1] == fname]
                if len(names) != 1:
                    continue
                data = z.read(names[0])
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
    target = find_ci(boot, 'uImage') or Path(boot) / 'uImage'
    tmp = Path(boot) / 'uImage.new'
    with open(tmp, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if sha256_file(tmp) != expect_sha:
        tmp.unlink()
        raise Stop('the copy on the card did not verify; uImage was NOT replaced (uImage.new removed)')
    os.replace(tmp, target)
    final = sha256_file(target)
    if final != expect_sha:
        raise Stop(f'uImage on the card does not verify after the rename ({final}); run "restore"')
    return final


def write_log(kind, record):
    DATA.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    path = DATA / f'{kind}-{stamp}.json'
    text = json.dumps(record, indent=1, sort_keys=True, default=str) + '\n'
    path.write_text(text, encoding='utf-8')
    return path, hashlib.sha256(text.encode()).hexdigest()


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
        plan_json, plan_path = suite_plan.load(plan_arg or DEFAULT_PLAN)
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
        raw_rows = check_raw(raw if raw is not None else raw_head(found))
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
    final = replace_verified(boot, data, ident['sha256'])
    record.update(card_uimage_after=final, result='prepared: /uImage replaced by the diagnostic image')
    if final == before.get('sha256'):
        record['note'] = 'the card already held exactly this image'
    path, digest = write_log('prepare', record)
    print('\nDONE. The card is prepared. Only /uImage was changed; the original is backed up at\n'
          f'  {backup}\nPreparation log: {path}\nLog SHA-256: {digest}\n'
          'Now use "Safely Remove Hardware" / Eject for the card before taking it out.')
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
    if state != 'original':
        final = replace_verified(boot, source.read_bytes(), want)
        record['card_uimage_after'] = final
    else:
        record['card_uimage_after'] = want
    leftover = find_ci(boot, 'uImage.new')
    if leftover:
        leftover.unlink()
        record['removed'] = 'uImage.new'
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
    media = Path(args.media) if args.media else Path.home() / 'Downloads' / 'ATM7039S-diag2-media'
    if not media.is_dir():
        raise Stop(f'Put the photos and videos of the handheld screen in {media} (create the folder), then run '
                   'option 4 again.')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    work = DATA / f'results-{stamp}'
    # Do not reuse an earlier evidence workspace, even with a timestamp collision.
    work.mkdir(parents=True, exist_ok=False)
    report = dict(kind='collect', tool='baremetal/card.py', tool_version=TOOL_VERSION,
                  time=datetime.datetime.now().astimezone().isoformat(timespec='seconds'))
    try:
        import decode_capture
        best, dec = decode_capture.decode([media], progress=True)
    except ImportError as e:
        raise Stop(f'The decoder needs OpenCV and zxing-cpp ({e}). Start the tool with ATM7039S-BareMetal.cmd, '
                   'which installs them into a private folder, or: pip install -r requirements-baremetal-host.txt')
    report['decode'] = dec
    suite_result = bool(best) and best[0][:4] == b'A7S1'
    if suite_result:
        sys.path.insert(0, str(SUITE_DIR))
        import decode as suite_decode
        raw, entry = best
        parsed = suite_decode.write_outputs(raw, work / 'decoded')
        report['suite'] = dict(sha256=parsed['sha256'], capture_id=parsed['capture_id'], build_id=parsed['build_id'],
                               profile=parsed['profile'], flags=parsed['flags'], checkpoint=entry['checkpoint'],
                               tests=[dict(entry=x['entry'], test=x['test'], verdict=x['verdict'])
                                      for x in parsed['sections']])
        print(f"Test-suite results recovered and verified: id {parsed['capture_id']}, {entry['checkpoint']}.")
        print(suite_decode.rf.summary(parsed))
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
    else:
        print('No complete capture could be verified from the media. The ZIP still records what was seen '
              '(decode-report.json lists missing frames).')
    (work / 'decode-report.json').write_text(json.dumps(dec, indent=1) + '\n', encoding='utf-8')
    obs = next((p for p in media.iterdir() if p.name.lower() in ('observation.txt', 'observation-record.txt')), None)
    template = (HERE / 'diag' / 'OBSERVATION-RECORD.txt').read_text(encoding='utf-8')
    (work / 'observation-record.txt').write_text(obs.read_text(encoding='utf-8', errors='replace') if obs else
                                                 template, encoding='utf-8')
    report['observation_record'] = 'filled by the operator' if obs else 'TEMPLATE ONLY (not filled in)'
    print('Packaging verified evidence ZIP...', flush=True)
    zdir = Path(args.zip_dir) if args.zip_dir else Path.home() / 'Downloads'
    zdir.mkdir(parents=True, exist_ok=True)
    zpath = zdir / f'ATM7039S-{"suite" if suite_result else "diag2"}-results-{stamp}.zip'
    logs = sorted(DATA.glob('prepare-*.json'))[-1:] + sorted(DATA.glob('restore-*.json'))[-1:]
    with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_DEFLATED) as z:
        for f in logs:
            z.writestr(f'logs/{f.name}', _sanitize(f.read_text(encoding='utf-8')))
        for f in sorted(work.rglob('*')):
            if f.is_file():
                data = f.read_bytes()
                if f.suffix == '.json' or f.suffix == '.txt':
                    data = _sanitize(data.decode('utf-8', 'replace')).encode('utf-8')
                z.writestr(str(f.relative_to(work)).replace('\\', '/'), data)
        for name in ('diag/manifest.json', 'manifest.json', 'suite/manifest.json', 'suite/tests.json'):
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


def list_plans(out=print):
    _, suite_plan = suite_modules()
    names = suite_plan.committed()
    for i, name in enumerate(names, 1):
        plan_json, _ = suite_plan.load(name)
        out(f'{i}) ' + suite_plan.describe(suite_plan.normalize(plan_json)) + '\n')
    return names


def choose_plan(ask=input, out=print):
    names = list_plans(out)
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
          '  4  Decode the photos/videos and build the results ZIP\n'
          '  5  Prepare the spare card with the TEST SUITE (choose a plan; also switches plans without a restore)\n')
    return {'1': 'prepare', '2': 'restore', '3': 'check', '4': 'collect', '5': 'suite'}.get(
        ask('Choose 1, 2, 3, 4 or 5: ').strip())


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('command', nargs='?', choices=('prepare', 'restore', 'check', 'collect', 'suite', 'plans'))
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
    try:
        if command == 'prepare':
            prepare(a)
        elif command == 'restore':
            restore(a)
        elif command == 'check':
            check(a)
        elif command == 'collect':
            collect(a)
        elif command == 'plans':
            list_plans()
        elif command == 'suite':
            a.payload = a.payload if a.payload.startswith('suite-') else 'suite-full'
            if not a.plan:
                a.plan = choose_plan()
            prepare(a)
        else:
            print('Nothing chosen.')
            return 2
    except Stop as e:
        print('\nSTOPPED: ' + str(e))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
