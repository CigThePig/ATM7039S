#!/usr/bin/env python3
"""Recover test-suite results from photos/videos of the handheld screen.

    python baremetal/suite/decode.py MEDIA... --out DIR

Uses diag-2's decoder unchanged (zxing-cpp/OpenCV, frame protocol v1, CRC per frame, manifest SHA-256): the final
export is preferred, otherwise the latest verified per-test checkpoint. Writes results.bin (the verified bytes),
results.json (every record, raw values kept, plus clearly separated interpretations), summary.txt, one .bin per
blob and decode-report.json. Needs requirements-baremetal-host.txt (ATM7039S-BareMetal.cmd installs it)."""
import argparse
import hashlib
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
        for b in s['blobs']:
            if b['length']:
                (out / f"{s['entry'] or 0:02d}-{s['test']}-{b['name'].replace('.', '-')}.bin").write_bytes(b['data'])
    (out / 'results.json').write_text(json.dumps(rf.to_json(parsed), indent=1) + '\n')
    (out / 'summary.txt').write_text(rf.summary(parsed) + '\n')
    return parsed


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
    best, report = decode_capture.decode(a.inputs, a.video_step, progress=True)
    report.pop('_verified', None)            # raw verified captures (bytes), for in-process callers only
    if best and rf.is_suite(best[0]):
        raw, entry = best
        parsed = write_outputs(raw, a.out)
        report.update(result='VERIFIED', results_sha256=hashlib.sha256(raw).hexdigest(), checkpoint=entry['checkpoint'],
                      capture_id=parsed['capture_id'], build_id=parsed['build_id'])
        print(rf.summary(parsed))
    else:
        report['result'] = 'NOT RECOVERED' if not best else 'NOT A TEST-SUITE RESULT (use diag/decode_capture.py)'
    (a.out / 'decode-report.json').write_text(json.dumps(report, indent=1) + '\n')
    print(report['result'] + (f" ({report.get('checkpoint')})" if best else ''))
    return 0 if report['result'] == 'VERIFIED' else 1


if __name__ == '__main__':
    sys.exit(main())
