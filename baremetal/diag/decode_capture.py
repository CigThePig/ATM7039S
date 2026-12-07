#!/usr/bin/env python3
"""Recover a diag-2 capture from photographs and/or videos of the handheld screen.

    python baremetal/diag/decode_capture.py INPUT [INPUT ...] --out DIR

INPUT may be image files (PNG/JPG/HEIC is not supported: export as JPG), video files (MP4/MOV/AVI, any
OpenCV-readable format) or directories containing them. Every image and every Nth video frame is scanned for QR
symbols (zxing-cpp; OpenCV's detector as a second opinion). Payloads that are not diag frames or whose CRC fails
are counted and ignored; duplicates are merged; the final checkpoint is preferred over checkpoint A.

Outputs in DIR: capture.bin (verified raw capture), capture.json (decoded records and blobs without the raw blob
bytes), dtb.bin and other blobs, frames.json (what was seen), decode-report.json. Exit 0 only when a complete
capture verified (frame CRCs, manifest SHA-256 and capture trailer SHA-256). A partial result names the
missing frames so the operator knows to re-film.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import capture_format as cf  # noqa: E402

IMAGE_EXT = {'.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp'}
VIDEO_EXT = {'.mp4', '.mov', '.avi', '.mkv', '.m4v', '.3gp', '.webm'}


def decode_image(img):
    """All QR payload byte strings found in one BGR/grey image."""
    found = []
    try:
        import zxingcpp
        for r in zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.QRCode):
            if r.valid:
                found.append(bytes(r.bytes))
    except ImportError:
        pass
    if not found:
        import cv2
        try:
            ok, texts, _, _ = cv2.QRCodeDetector().detectAndDecodeMulti(img)
        except cv2.error:
            ok, texts = False, ()
        if ok:
            # OpenCV returns text; binary frames survive only if they happen to be Latin-1 clean
            found += [t.encode('latin-1', 'replace') for t in texts if t]
    return found


def iter_inputs(paths, video_step, state=None):
    import cv2
    for p in paths:
        p = Path(p)
        files = sorted(x for x in p.rglob('*') if x.is_file()) if p.is_dir() else [p]
        for f in files:
            ext = f.suffix.lower()
            if ext in IMAGE_EXT:
                img = cv2.imread(str(f))
                if img is not None:
                    if state is not None:
                        state.update(file=f.name, current=1, total=1)
                    yield f'{f.name}', img
            elif ext in VIDEO_EXT:
                cap = cv2.VideoCapture(str(f))
                n = 0
                total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
                total = int(total) if 0 < total < float('inf') else 0
                try:
                    while True:
                        ok, frame = cap.read()
                        if not ok:
                            break
                        if n % video_step == 0:
                            if state is not None:
                                state.update(file=f.name, current=n + 1, total=total)
                            yield f'{f.name}#{n}', frame
                        n += 1
                finally:
                    cap.release()


def progress_line(state, scanned, unique, elapsed):
    """A bounded per-file progress bar; unknown frame totals get an activity counter."""
    current, total = state.get('current', 0), state.get('total', 0)
    if total > 0:
        fraction = min(1.0, current / total)
        filled = int(fraction * 20)
        bar = '[' + '#' * filled + '-' * (20 - filled) + f'] {fraction:6.1%}'
    else:
        bar = f'[scanning] frame {current:,}'
    groups = ', '.join(f'{key[0]:08x} {"final" if key[1] else "A"} {len(have)}/{key[2]}'
                       for key, have in sorted(unique.items()))
    return (f'{state.get("file", "media")}: {bar} | {scanned:,} images scanned | '
            f'{elapsed:.0f}s elapsed | QR: {groups or "searching"}')


def checkpoint_label(value):
    """diag-2: 0 = checkpoint A, 1 = final. Test suite (baremetal/suite): 0xffff = final, 0x100 + n = after test n."""
    if value in (1, 0xffff):
        return 'final'
    if value == 0:
        return 'A'
    if value > 0x100:
        return f'after-test-{value - 0x100}'
    return f'checkpoint-{value}'


def decode(paths, video_step=3, progress=False):
    if video_step < 1:
        raise ValueError('video_step must be positive')
    seen, rejected, symbols = [], 0, 0
    start = time.monotonic()
    last = start
    scanned, unique, state = 0, {}, {}
    previous_file = None
    if progress:
        print('Scanning photos/videos for QR frames...', file=sys.stderr, flush=True)
    for name, img in iter_inputs(paths, video_step, state):
        scanned += 1
        for raw in decode_image(img):
            symbols += 1
            try:
                fr = cf.parse_frame(raw)
            except cf.FormatError:
                rejected += 1
                continue
            fr['source'] = name
            seen.append(fr)
            if progress:
                key = (fr['capture_id'], fr['checkpoint'], fr['count'])
                unique.setdefault(key, set()).add(fr['index'])
        if progress:
            now = time.monotonic()
            if state.get('file') != previous_file or now - last >= 2:
                print(progress_line(state, scanned, unique, now - start), file=sys.stderr, flush=True)
                last, previous_file = now, state.get('file')
    if progress:
        print(f'Scan complete: {scanned:,} images in {time.monotonic() - start:.0f}s. '
              'Reassembling and verifying captures...', file=sys.stderr, flush=True)
    groups = {}
    for f in seen:
        groups.setdefault((f['capture_id'], f['checkpoint'], f['count']), []).append(f)
    attempts = []
    best = None
    for key in sorted(groups, key=lambda k: (-k[1], -len(groups[k]))):
        frames = groups[key]
        have = sorted({f['index'] for f in frames})
        entry = dict(capture_id=f'{key[0]:08x}', checkpoint=checkpoint_label(key[1]), checkpoint_value=key[1],
                     frames_expected=key[2],
                     frames_seen=len(have), missing=[i for i in range(key[2]) if i not in have],
                     symbols=len(frames))
        try:
            raw, rep = cf.assemble(frames)
            entry.update(result='verified', **rep)
            if best is None:
                best = (raw, entry)
        except cf.FormatError as e:
            entry.update(result=f'incomplete or invalid: {e}')
        attempts.append(entry)
    return best, dict(symbols_decoded=symbols, symbols_rejected=rejected, diag_frames=len(seen), attempts=attempts)


def require_empty_output(out):
    """Do not mix sessions or delete operator files."""
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError(f'Output must be a new or empty directory: {out}. Choose a different --out.')
    out.mkdir(parents=True, exist_ok=True)


def write_outputs(raw, out):
    parsed = cf.parse_capture(raw)
    require_empty_output(out)
    (out / 'capture.bin').write_bytes(raw)
    for b in parsed['blobs']:
        if b['length']:
            (out / f'{b["id"].replace(".", "-")}.bin').write_bytes(b['data'])
    doc = dict(parsed, blobs=[{k: v for k, v in b.items() if k != 'data'} for b in parsed['blobs']])
    dtb = next((b for b in parsed['blobs'] if b['id'] == 'ram.dtb' and b['length']), None)
    if dtb:
        try:
            doc['dtb_decoded'] = cf.parse_fdt(dtb['data'])
        except (cf.FormatError, ValueError, IndexError) as e:
            doc['dtb_decoded'] = dict(error=str(e))
    (out / 'capture.json').write_text(json.dumps(doc, indent=1) + '\n')
    return parsed


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('inputs', nargs='+')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--video-step', type=int, default=3, help='scan every Nth video frame (default 3)')
    a = p.parse_args(argv)
    try:
        require_empty_output(a.out)
    except ValueError as e:
        p.error(str(e))
    best, report = decode(a.inputs, a.video_step, progress=True)
    require_empty_output(a.out)
    if best:
        raw, entry = best
        parsed = write_outputs(raw, a.out)
        report.update(result='VERIFIED', capture_sha256=hashlib.sha256(raw).hexdigest(),
                      capture_id=parsed['capture_id'], build_id=parsed['build_id'], profile=parsed['profile'],
                      records=len(parsed['records']), blobs=len(parsed['blobs']), flags=parsed['flags'],
                      inventory_matches=parsed['inventory_matches'], checkpoint=entry['checkpoint'])
    else:
        report['result'] = 'NOT RECOVERED'
    (a.out / 'decode-report.json').write_text(json.dumps(report, indent=1) + '\n')
    print(json.dumps(report, indent=1))
    if best and best[1]['checkpoint'] != 'final':
        print('NOTE: only checkpoint A verified; the final export is missing frames (see attempts).')
    return 0 if best else 1


if __name__ == '__main__':
    sys.exit(main())
