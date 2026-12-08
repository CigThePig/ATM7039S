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

# Frame-header checkpoint field (protocol v1). 0/1 are diag-2; 2/3 are the PR #12 part 3 versioned extension: the
# same frames carrying an A7DR record (recovery stage, before Linux) or an A7DX export (L2 /init).
CHECKPOINTS = {0: 'A', 1: 'final', 2: 'pre-linux-record', 3: 'linux-export', 4: 'l0-shutdown'}
PREFERENCE = {4: -1, 1: 0, 3: 1, 2: 2, 0: 3}


# Test suite (baremetal/suite): 0x100 + n = checkpoint after test n, 0xffff = final.
SUITE_FINAL = 0xffff
SUITE_AFTER_TEST = 0x100


def checkpoint_name(value):
    if value in CHECKPOINTS:
        return CHECKPOINTS[value]
    if value == SUITE_FINAL:
        return 'final'
    if SUITE_AFTER_TEST < value <= SUITE_AFTER_TEST + 32:
        return f'after-test-{value - SUITE_AFTER_TEST}'
    return f'unknown-{value}'


def preference(value):
    """Sort key, lower first: PREFERENCE for diag-2 and part 3; a suite's final export, then its latest checkpoint."""
    if value in PREFERENCE:
        return PREFERENCE[value], 0
    if value == SUITE_FINAL:
        return 0, 0
    if SUITE_AFTER_TEST < value <= SUITE_AFTER_TEST + 32:
        return 4, -value
    return 9, 0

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
    groups = ', '.join(f'{key[0]:08x} {checkpoint_name(key[1])} {len(have)}/{key[2]}'
                       for key, have in sorted(unique.items()))
    return (f'{state.get("file", "media")}: {bar} | {scanned:,} images scanned | '
            f'{elapsed:.0f}s elapsed | QR: {groups or "searching"}')


def decode(paths, video_step=3, progress=False, frame_sink=None):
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
            if frame_sink is not None:
                frame_sink(fr, raw)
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
    verified = []
    for key in sorted(groups, key=lambda k: (*preference(k[1]), -len(groups[k]))):
        frames = groups[key]
        have = sorted({f['index'] for f in frames})
        entry = dict(capture_id=f'{key[0]:08x}', checkpoint=checkpoint_name(key[1]), checkpoint_value=key[1],
                     frames_expected=key[2],
                     frames_seen=len(have), missing=[i for i in range(key[2]) if i not in have],
                     symbols=len(frames), duplicate_symbols=len(frames) - len(have))
        try:
            raw, rep = cf.assemble(frames)
            if raw[:4] == b'A7S1':
                # Import through the suite's isolated loader, also used by the card operator.
                sys.path.insert(0, str(HERE.parent))
                try:
                    from card import suite_import
                    suite_format, = suite_import('result_format')
                    suite_format.verify_transport(raw, key[0], key[1], rep['manifest'])
                except ValueError as e:
                    raise cf.FormatError(str(e)) from e
                finally:
                    sys.path.pop(0)
            entry.update(result='verified', **rep)
            entry['build_id'] = rep['manifest']['build_id']
            verified.append((raw, entry))
            if best is None:
                best = (raw, entry)
        except cf.FormatError as e:
            entry.update(result=f'incomplete or invalid: {e}')
        attempts.append(entry)
    builds = sorted({a['build_id'] for a in attempts if a.get('build_id')})
    return best, dict(symbols_decoded=symbols, symbols_rejected=rejected, diag_frames=len(seen), attempts=attempts,
                      verified_captures=len(verified), build_ids_seen=builds, _verified=verified)


def select_l0(verified, request):
    """Select only a complete Part 7 capture with the requested experiment and identities."""
    sys.path.insert(0, str(HERE.parent.parent / 'tools'))
    import diag_record

    for raw, entry in verified:
        if entry['checkpoint'] != 'l0-shutdown' or entry['build_id'] != request['userspace_build']:
            continue
        try:
            parsed = diag_record.parse_export(raw)
        except diag_record.FormatError:
            continue
        observations = parsed.get('observations', {})
        if (parsed.get('l0_termination') and not parsed['l0_termination']['simulated'] and
                parsed['init_build'] == request['userspace_build'] and
                observations.get('kernel.build') == request['kernel_build'] and
                observations.get('experiment') == request['experiment'] and
                observations.get('format') == request['diagnostic_format']):
            return raw, entry
    return None


def require_empty_output(out):
    """Do not mix sessions or delete operator files."""
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError(f'Output must be a new or empty directory: {out}. Choose a different --out.')
    out.mkdir(parents=True, exist_ok=True)


def payload_kind(raw):
    return {b'A7CP': 'diag2-capture', b'A7DR': 'record', b'A7DX': 'linux-export',
            b'A7S1': 'suite-results'}.get(raw[:4], 'unknown')


def write_suite(raw, out):
    """A7S1 test-suite results, written by the suite's own decoder (baremetal/suite/decode.py)."""
    sys.path.insert(0, str(HERE.parent))
    try:
        from card import suite_import
        suite_decode, = suite_import('decode')
    finally:
        sys.path.pop(0)
    parsed = suite_decode.write_outputs(raw, out)
    return dict(results_sha256=parsed['sha256'], build_id=parsed['build_id'], profile=parsed['profile'],
                sections=len(parsed['sections']), flags=parsed['flags'])


def write_part3(raw, out):
    """A7DR / A7DX payloads (tools/diag_record.py parses them; nothing here interprets register values)."""
    sys.path.insert(0, str(HERE.parent.parent / 'tools'))
    import diag_record
    out.mkdir(parents=True, exist_ok=True)
    if raw[:4] == b'A7DR':
        (out / 'record.bin').write_bytes(raw)
        parsed = diag_record.parse_record(raw[:-32])
        (out / 'record.json').write_text(json.dumps(parsed, indent=1, default=str) + '\n')
        return dict(kind='record', build_id=parsed['recovery_build'], profile=parsed['profile'],
                    flags=parsed['flags'], inventory_matches=parsed['inventory_matches'],
                    capture_id=None, records=sum(len(s.get('records', [])) for s in parsed['sections'].values()))
    parsed = diag_record.parse_export(raw)
    sections = parsed.pop('_raw_sections')
    (out / 'export.bin').write_bytes(raw)
    if 'RECD' in sections:
        (out / 'record.bin').write_bytes(sections['RECD'])
    if 'FDT_' in sections:
        (out / 'linux-fdt.dtb').write_bytes(sections['FDT_'])
    (out / 'export.json').write_text(json.dumps(parsed, indent=1, default=str) + '\n')
    rec = parsed.get('record') or {}
    if 'l0_termination' in parsed:
        term = parsed['l0_termination']
        obs = parsed['observations']
        lines = ['# L0 shutdown evidence', '', f'Experiment {obs["experiment"]}', '',
                 f'Userspace {parsed["init_build"]} · kernel {obs.get("kernel.build", "unavailable")}',
                 '', f'Backend {obs["backend"]}', '', obs.get('reason', 'Failure reason unavailable'), '',
                 '| Register | Outcome | Before | Expected | Observed | Transfer rows |',
                 '| --- | --- | --- | --- | --- | --- |']
        for op in term['operations']:
            values = ['unavailable' if op[k] is None else f'{op[k]:04X}' for k in ('before', 'expected', 'observed')]
            first = op['first_sequence']
            rows = f'{first}–{first + op["transfer_count"] - 1}' if first is not None else '—'
            lines.append(f'| SYS_CTL{op["register"]} | {op["classification"]} | ' + ' | '.join(values) + f' | {rows} |')
        issued = term['en_s1_command_issued']
        issued_text = 'unavailable (trace dropped rows)' if issued is None else str(issued)
        lines += ['', f'EN_S1 command issued {issued_text}.',
                  f'Transfer rows {len(term["transfers"])}. Dropped {term["dropped"]}.',
                  f'Early kernel log {term["boot_log"]}.']
        for t in term['transfers']:
            if t['anomalies'] or t['result'] != 'completed':
                reasons = ', '.join([t['result'], *t['anomalies']])
                command = f'CMD 0x{t["command"]:04X}' if t['command'] is not None else 'CMD unavailable'
                fifo = f'FIFOSTAT 0x{t["fifo_last"]:08X}' if t['fifo_last'] is not None else 'FIFOSTAT unavailable'
                lines.append(f'- Transfer {t["sequence"]} ({t["phase"]}) · {command}, {fifo} · {reasons}.')
        (out / 'shutdown-summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        if 'KLOG' in sections:
            (out / 'early-kernel-log.txt').write_bytes(sections['KLOG'])
        return dict(kind='l0-shutdown', build_id=parsed['init_build'], profile='L0',
                    experiment=obs['experiment'], records=len(term['transfers']), dropped=term['dropped'])
    return dict(kind='linux-export', build_id=parsed['init_build'], profile=rec.get('profile'),
                flags=rec.get('flags'), inventory_matches=rec.get('inventory_matches'), capture_id=None,
                records=len(parsed.get('linux_measurements', [])))


def write_outputs(raw, out):
    if payload_kind(raw) in ('record', 'linux-export'):
        require_empty_output(out)
        return write_part3(raw, out)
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
    verified = report.pop('_verified')
    require_empty_output(a.out)
    if best:
        raw, entry = best
        kind = payload_kind(raw)
        if kind == 'diag2-capture':
            parsed = write_outputs(raw, a.out)
            report.update(result='VERIFIED', payload='diag2-capture', capture_sha256=hashlib.sha256(raw).hexdigest(),
                          capture_id=parsed['capture_id'], build_id=parsed['build_id'], profile=parsed['profile'],
                          records=len(parsed['records']), blobs=len(parsed['blobs']), flags=parsed['flags'],
                          inventory_matches=parsed['inventory_matches'], checkpoint=entry['checkpoint'])
        elif kind == 'suite-results':
            summary = write_suite(raw, a.out)
            report.update(result='VERIFIED', payload=kind, capture_sha256=hashlib.sha256(raw).hexdigest(),
                          capture_id=entry['capture_id'], checkpoint=entry['checkpoint'], **summary)
        else:
            summary = write_part3(raw, a.out)
            report.update(result='VERIFIED', payload=kind, capture_sha256=hashlib.sha256(raw).hexdigest(),
                          capture_id=entry['capture_id'], checkpoint=entry['checkpoint'], **{
                              k: v for k, v in summary.items() if k not in ('kind', 'capture_id')})
        # Further verified captures of a different kind (e.g. the pre-Linux record next to the Linux export) are
        # kept in their own subdirectories so nothing the operator filmed is discarded.
        for other_raw, other in verified:
            if other is entry or payload_kind(other_raw) == 'diag2-capture':
                continue
            sub = a.out / f'{other["checkpoint"]}-{other["capture_id"]}'
            try:
                (write_suite if payload_kind(other_raw) == 'suite-results' else write_part3)(other_raw, sub)
                other['output'] = sub.name
            except Exception as e:  # noqa: BLE001 - reported, never fatal for the main result
                other['output_error'] = str(e)
    else:
        report['result'] = 'NOT RECOVERED'
    (a.out / 'decode-report.json').write_text(json.dumps(report, indent=1, default=str) + '\n')
    print(json.dumps(report, indent=1, default=str))
    if best and best[1]['checkpoint'] == 'A':
        print('NOTE: only checkpoint A verified; the final export is missing frames (see attempts).')
    missing = [f'{x["checkpoint"]} {x["capture_id"]}: missing {x["missing"]}' for x in report['attempts'] if x['missing']]
    for m in missing:
        print(f'MISSING FRAMES {m} - retain the original recording and report incomplete coverage')
    print(f'DECODING FINISHED: {report["result"]}; {report["verified_captures"]} verified capture(s); '
          f'outputs in {a.out}', flush=True)
    return 0 if best else 1


if __name__ == '__main__':
    sys.exit(main())
