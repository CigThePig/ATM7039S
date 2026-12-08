#!/usr/bin/env python3
"""Recover test-suite results from photos/videos of the handheld screen.

    python baremetal/suite/decode.py MEDIA... --out DIR

Uses diag-2's decoder unchanged (zxing-cpp/OpenCV, frame protocol v1, CRC per frame, manifest SHA-256): the final
export is preferred, otherwise the latest verified per-test checkpoint. Writes results.bin (the verified bytes),
results.json (every record, raw values kept, plus clearly separated interpretations), summary.txt, one .bin per
blob and decode-report.json. Needs requirements-baremetal-host.txt (ATM7039S-BareMetal.cmd installs it)."""
import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'diag'))
import result_format as rf  # noqa: E402


def write_outputs(raw, out):
    parsed = rf.parse(raw)
    out.mkdir(parents=True, exist_ok=True)
    (out / 'results.bin').write_bytes(raw)
    for s in parsed['sections']:
        for index, b in enumerate(s['blobs'], 1):
            if b['length']:
                (out / f"{s['entry'] or 0:02d}-{index:02d}-key-{b['key']:04x}.bin").write_bytes(b['data'])
    (out / 'results.json').write_text(json.dumps(rf.to_json(parsed), indent=1) + '\n')
    (out / 'summary.txt').write_text(rf.summary(parsed) + '\n')
    return parsed


def write_verified(verified, out):
    """Retain each boot and use its final or most complete checkpoint as its result."""
    by_boot = {}
    for raw, entry in verified:
        if not rf.is_suite(raw):
            continue
        parsed = rf.parse(raw)
        key = (parsed['capture_id'], parsed['build_id'], parsed['profile'], parsed['plan_crc'])
        candidate = (raw, entry, parsed)
        score = ('complete' in parsed['flags'], len(parsed['sections']), parsed['elapsed_ms'])
        if key not in by_boot or score > by_boot[key][0]:
            by_boot[key] = score, candidate
    results = [result for _, result in sorted(by_boot.values(), key=lambda item: item[1][2]['sha256'])]
    for raw, entry, parsed in results:
        folder = out if len(results) == 1 else out / (parsed['capture_id'] + '-' + parsed['sha256'][:12])
        write_outputs(raw, folder)
        print(rf.summary(parsed))
    return [(entry, parsed) for _, entry, parsed in results]


def main(argv=None):
    import decode_capture
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('inputs', nargs='+')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--video-step', type=int, default=3)
    a = p.parse_args(argv)
    try:
        decode_capture.require_empty_output(a.out)
    except ValueError as e:
        p.error(str(e))
    try:
        _, report = decode_capture.decode(a.inputs, a.video_step, progress=True)
    except ValueError as e:
        p.error(str(e))
    results = write_verified(report.pop('_verified', []), a.out)
    report['result'] = 'VERIFIED' if results else 'NOT RECOVERED'
    report['suite_captures'] = [
        dict(results_sha256=parsed['sha256'], checkpoint=entry['checkpoint'],
             capture_id=parsed['capture_id'], build_id=parsed['build_id'])
        for entry, parsed in results
    ]
    (a.out / 'decode-report.json').write_text(json.dumps(report, indent=1) + '\n')
    print(f"{report['result']} ({len(results)} suite captures)")
    return 0 if results else 1


if __name__ == '__main__':
    sys.exit(main())
