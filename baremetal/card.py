#!/usr/bin/env python3
"""Prepare, check and restore the spare Koriki v1.0 card for the bare-metal framebuffer test.

Changes exactly one file on the card: /uImage on the BATOCERA boot partition. Nothing else is written to the card
(no raw sectors, no partition table, no other file). Windows double-click entry point: ATM7039S-BareMetal.cmd.

    python baremetal/card.py check
    python baremetal/card.py prepare [--image PATH]
    python baremetal/card.py restore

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
on this computer, or from --original FILE) and verifies it against the catalogue hash.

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
TOOL_VERSION = 1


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
    cat, ident = catalogue(), manifest()
    rows = []
    for name in CHECKED:
        p = find_ci(boot, name)
        if p is None:
            rows.append(dict(file=name, status='FAIL', detail='missing'))
            continue
        digest = sha256_file(p)
        if name == 'uImage':
            state = ('original' if digest == cat['uImage']['sha256'] else
                     'diagnostic' if digest == ident['image']['sha256'] else 'unknown')
            ok = state == expect_uimage or (expect_uimage == 'either' and state != 'unknown')
            rows.append(dict(file=name, status='PASS' if ok else 'FAIL', state=state, sha256=digest))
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

def load_image(path=None):
    """The diagnostic image, from --image, baremetal/out/ or a downloaded CI artifact zip; verified."""
    ident = manifest()['image']
    candidates = [Path(path)] if path else [HERE / 'out' / 'fb_diag.uimg', ROOT / 'fb_diag.uimg',
                                             ROOT / 'bare-metal-payload.zip', Path.home() / 'Downloads' / 'fb_diag.uimg',
                                             Path.home() / 'Downloads' / 'bare-metal-payload.zip']
    for c in candidates:
        if not c.is_file():
            continue
        if c.suffix.lower() == '.zip':
            with zipfile.ZipFile(c) as z:
                names = [n for n in z.namelist() if n.rsplit('/', 1)[-1] == 'fb_diag.uimg']
                if len(names) != 1:
                    continue
                data = z.read(names[0])
        else:
            data = c.read_bytes()
        if hashlib.sha256(data).hexdigest() != ident['sha256'] or len(data) != ident['size']:
            raise Stop(f'{c} is not the reviewed diagnostic image (SHA-256 differs from baremetal/manifest.json).')
        magic, _, _, size, load, entry = struct.unpack('>6I', data[:24])
        if (magic, size, load, entry) != (0x27051956, len(data) - 64, 0x8000, 0x8000):
            raise Stop('the diagnostic image header is not the expected legacy kernel header')
        return c, data
    raise Stop('The diagnostic image was not found. Download "bare-metal-payload" from the pull request\'s '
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
                diagnostic_image_sha256=manifest()['image']['sha256'],
                baseline=dict(release='koriki-v1.0', image_sha256=json.loads(CATALOGUE.read_text())['sha256']))


def failed(rows):
    return [r for r in rows if r['status'] != 'PASS']


def prepare(args, ask=input, inventory=None, raw=None):
    source, data = load_image(args.image)
    print(f'Diagnostic image verified: {source} (SHA-256 {manifest()["image"]["sha256"][:16]}...)')
    found = identify(inventory)
    confirm(found, ask)
    boot = Path(found['boot_mount'])
    files = check_boot_files(boot, 'original')
    raw_rows = []
    if args.skip_raw_check:
        raw_rows = [dict(file='raw boot region', status='SKIPPED', detail='--skip-raw-check given by the operator')]
    else:
        raw_rows = check_raw(raw if raw is not None else raw_head(found))
    record = base_record('prepare', found)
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
    if not (backup.exists() and sha256_file(backup) == cat['uImage']['sha256']):
        tmp = backup.with_suffix('.partial')
        tmp.write_bytes(original.read_bytes())
        if sha256_file(tmp) != cat['uImage']['sha256']:
            tmp.unlink()
            raise Stop('the backup copy of the original uImage did not verify; nothing was written to the card')
        os.replace(tmp, backup)
    record['backup'] = dict(path=str(backup), sha256=sha256_file(backup))
    final = replace_verified(boot, data, manifest()['image']['sha256'])
    record.update(card_uimage_after=final, result='prepared: /uImage replaced by the diagnostic image')
    path, digest = write_log('prepare', record)
    print('\nDONE. The card is prepared. Only /uImage was changed; the original is backed up at\n'
          f'  {backup}\nPreparation log: {path}\nLog SHA-256: {digest}\n'
          'Now use "Safely Remove Hardware" / Eject for the card before taking it out.')
    return record


def restore(args, ask=input, inventory=None):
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
    record['result'] = 'restored' if not failed(after) else 'restore incomplete'
    path, digest = write_log('restore', record)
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


def menu(ask=input):
    print('ATM7039S bare-metal display test\n  1  Prepare the spare card (put the test program on it)\n'
          '  2  Restore the spare card (put the original uImage back)\n  3  Check the spare card\n')
    return {'1': 'prepare', '2': 'restore', '3': 'check'}.get(ask('Choose 1, 2 or 3: ').strip())


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('command', nargs='?', choices=('prepare', 'restore', 'check'))
    p.add_argument('--image', help='diagnostic image (fb_diag.uimg) or the downloaded artifact zip')
    p.add_argument('--original', help='restore: a verified original uImage instead of the automatic backup')
    p.add_argument('--skip-raw-check', action='store_true',
                   help='prepare: skip the read-only raw check (recorded in the log; not recommended)')
    a = p.parse_args(argv)
    command = a.command or menu()
    try:
        if command == 'prepare':
            prepare(a)
        elif command == 'restore':
            restore(a)
        elif command == 'check':
            check(a)
        else:
            print('Nothing chosen.')
            return 2
    except Stop as e:
        print('\nSTOPPED: ' + str(e))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
