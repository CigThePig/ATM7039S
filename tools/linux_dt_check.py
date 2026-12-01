#!/usr/bin/env python3
"""Compile and check the candidate ATM7039S device tree against the hardware-access policy (PR #12 part 1).

    python tools/linux_dt_check.py [--dts linux/dts/atm7039s-rg35xx.dts] [--dtb-out FILE] [--json]
    python tools/linux_dt_check.py --dtb FILE           # check an already compiled blob

Checks (each a named PASS/FAIL):
* dtc compiles the DTS; the dtc version and the only expected warning are recorded;
* structural FDT validity (tools/fdt_tool.py, independent of dtc);
* every node with ``reg`` lies in a block the policy permits, every ``compatible`` is in the policy's allowlist
  (an unknown compatible would let an unreviewed driver probe), every forbidden compatible is absent;
* ``interrupts`` resolve to the GIC and name SPI/PPI numbers inside the physical GIC (GICD_TYPER: 96 lines);
* ``clocks`` reference only fixed clocks (no clock controller exists in the first experiment);
* the simple-framebuffer node equals the physically characterized framebuffer and is covered by a no-map
  reservation; reserved-memory regions match specifications/linux-memory-layout.json;
* address translation: soc/reserved-memory/chosen use identity ``ranges`` with 1/1 cells;
* U-Boot compatibility: a ``/memory`` node (exact name), a ``/chosen`` node, and a blob small enough for the
  in-place growth window.
A PASS means the description obeys the declared policy; it says nothing about Linux booting.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import fdt_tool  # noqa: E402

DTS = ROOT / 'linux' / 'dts' / 'atm7039s-rg35xx.dts'
POLICY = ROOT / 'specifications' / 'linux-hardware-access-policy.json'
LAYOUT = ROOT / 'specifications' / 'linux-memory-layout.json'
GIC_LINES = 96                     # GICD_TYPER 0xfc62 -> ITLinesNumber 2 -> 96 interrupt IDs (OBS-003)
EXPECTED_DTC_WARNINGS = ('unit_address_vs_reg): /memory:',)


def dtc_version():
    try:
        return subprocess.run(['dtc', '--version'], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as e:
        return f'unavailable: {e}'


def compile_dts(dts, out):
    p = subprocess.run(['dtc', '-I', 'dts', '-O', 'dtb', '-o', str(out), str(dts)], capture_output=True, text=True)
    return p.returncode, p.stderr.strip().splitlines()


def hexint(v):
    return int(v, 16) if isinstance(v, str) else v


def check_blob(blob, policy, layout):
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    problems = fdt_tool.validate(blob)
    add('FDT structure valid (fdt_tool)', not problems, problems)
    if problems:
        return rows
    f = fdt_tool.parse(blob)
    root = f.nodes['/']
    add('root #address-cells/#size-cells = 1/1', fdt_tool.cells(root.get('#address-cells', b'')) == [1] and
        fdt_tool.cells(root.get('#size-cells', b'')) == [1])
    allowed = set(policy['device_tree']['allowed_compatibles'])
    forbidden = set(policy['device_tree']['forbidden_compatibles'])
    seen = {}
    for p in f.order:
        for c in fdt_tool.strings(f.nodes[p].get('compatible', b'')):
            seen.setdefault(c, []).append(p)
    bad = {c: ps for c, ps in seen.items() if c not in allowed}
    add('every compatible is in the policy allowlist', not bad, bad)
    hit = {c: ps for c, ps in seen.items() if c in forbidden}
    add('no forbidden compatible present', not hit, hit)
    blocks = [(hexint(b['start']), hexint(b['end']), b['id']) for b in policy['device_tree']['permitted_mmio']]
    ram = (0, 0x10000000)
    outside = []
    for p in f.order:
        n = f.nodes[p]
        if 'reg' not in n or p in ('/memory',) or p.startswith(('/cpus/', '/reserved-memory/', '/chosen/')):
            continue
        reg = fdt_tool.cells(n['reg'])
        for i in range(0, len(reg) - 1, 2):
            a, size = reg[i], reg[i + 1]
            if not any(s <= a and a + size <= e for s, e, _ in blocks):
                outside.append(f'{p}: [{a:#x}, {a + size:#x})')
    add('every device reg lies in a permitted MMIO block', not outside, outside)
    for p in ('/soc', '/reserved-memory', '/chosen'):
        n = f.nodes.get(p)
        if n is None:
            continue
        ok = ('ranges' in n and n['ranges'] == b'' and fdt_tool.cells(n.get('#address-cells', b'')) == [1]
              and fdt_tool.cells(n.get('#size-cells', b'')) == [1])
        add(f'{p}: identity ranges with 1/1 cells', ok)
    phandles = {fdt_tool.cells(n['phandle'])[0]: p for p, n in f.nodes.items() if 'phandle' in n}
    gic = [p for p in f.order if 'interrupt-controller' in f.nodes[p]]
    add('exactly one interrupt controller (the GIC)', len(gic) == 1 and
        fdt_tool.strings(f.nodes[gic[0]].get('compatible', b''))[:1] == ['arm,cortex-a9-gic'], gic)
    bad_irq = []
    for p in f.order:
        n = f.nodes[p]
        if 'interrupts' not in n:
            continue
        parent = n.get('interrupt-parent') or root.get('interrupt-parent')
        if parent is None or phandles.get(fdt_tool.cells(parent)[0]) not in gic:
            bad_irq.append(f'{p}: interrupt parent is not the GIC')
            continue
        cells = fdt_tool.cells(n['interrupts'])
        if len(cells) % 3:
            bad_irq.append(f'{p}: interrupts not a multiple of 3 cells')
        for i in range(0, len(cells) - 2, 3):
            kind, number, flags = cells[i:i + 3]
            hwirq = number + (32 if kind == 0 else 16)
            if kind not in (0, 1) or hwirq >= GIC_LINES or (kind == 1 and number > 15) or flags & 0xf not in (1, 4):
                bad_irq.append(f'{p}: <{kind} {number} {flags:#x}>')
    add('interrupt specifiers resolve to valid GIC lines', not bad_irq, bad_irq)
    bad_clk = []
    for p in f.order:
        n = f.nodes[p]
        if 'clocks' in n:
            for ph in fdt_tool.cells(n['clocks']):
                target = f.nodes.get(phandles.get(ph, ''), {})
                if fdt_tool.strings(target.get('compatible', b'')) != ['fixed-clock']:
                    bad_clk.append(f'{p} -> {phandles.get(ph)}')
    add('clocks reference only fixed clocks (no clock controller)', not bad_clk, bad_clk)
    for forbidden_prop in ('assigned-clocks', 'assigned-clock-rates', 'power-domains', 'resets', 'pinctrl-0',
                           'enable-method', 'cpu-supply', 'operating-points-v2'):
        users = [p for p in f.order if forbidden_prop in f.nodes[p]]
        add(f'no node uses {forbidden_prop}', not users, users)
    fbspec = policy['framebuffer']
    fbs = f.find_compatible(b'simple-framebuffer')
    add('exactly one simple-framebuffer, under /chosen', len(fbs) == 1 and fbs[0].startswith('/chosen/'), fbs)
    if fbs:
        n = f.nodes[fbs[0]]
        reg = fdt_tool.cells(n.get('reg', b''))
        want = dict(reg=[hexint(fbspec['base']), hexint(fbspec['size'])], width=fbspec['width'],
                    height=fbspec['height'], stride=fbspec['stride'], format=fbspec['format'])
        got = dict(reg=reg, width=(fdt_tool.cells(n.get('width', b'')) or [None])[0],
                   height=(fdt_tool.cells(n.get('height', b'')) or [None])[0],
                   stride=(fdt_tool.cells(n.get('stride', b'')) or [None])[0], format=fdt_tool.text(n.get('format', b'')))
        add('simple-framebuffer matches the characterized framebuffer', got == want, dict(got=got, want=want))
        add('framebuffer geometry consistent (stride * height == size, stride >= width * 4)',
            got['stride'] and got['stride'] * got['height'] == reg[1] and got['stride'] >= got['width'] * 4)
        for prop in ('clocks', 'regulators') + tuple(k for k in n if k.endswith('-supply')):
            add(f'simple-framebuffer has no {prop}', prop not in n)
        mr = n.get('memory-region')
        target = f.nodes.get(phandles.get(fdt_tool.cells(mr)[0], '') if mr else '', {})
        treg = fdt_tool.cells(target.get('reg', b''))
        add('simple-framebuffer memory-region is a no-map reservation of the same range',
            bool(target) and 'no-map' in target and treg == reg, treg)
    lay = {r['id']: r for r in layout['regions']}
    rm = {p: fdt_tool.cells(f.nodes[p].get('reg', b'')) for p in f.order if p.startswith('/reserved-memory/')}
    for rid in ('framebuffer', 'kinfo'):
        r = lay[rid]
        want = [hexint(r['start']), hexint(r['end']) - hexint(r['start'])]
        match = [p for p, reg in rm.items() if reg == want]
        add(f'reserved-memory describes layout region {rid}', bool(match), match)
        if match and r['linux_policy'] == 'reserve-no-map':
            add(f'reserved-memory {rid} is no-map', 'no-map' in f.nodes[match[0]])
    add('U-Boot: a node named exactly /memory exists', '/memory' in f.nodes and
        not any(p.startswith('/memory@') for p in f.nodes))
    mem = fdt_tool.cells(f.nodes.get('/memory', {}).get('reg', b''))
    add('/memory describes the 256 MiB bank', mem == [list(ram)[0], ram[1]], mem)
    add('U-Boot: /chosen exists (fixups set bootargs and initrd there)', '/chosen' in f.nodes)
    add('blob leaves the U-Boot growth window free (totalsize + 0x3000 <= 0x10000)',
        f.header['totalsize'] + 0x3000 <= 0x10000, f.header['totalsize'])
    cpus = [p for p in f.order if p.startswith('/cpus/cpu@')]
    add('four Cortex-A9 CPUs described (physical topology)', len(cpus) == 4 and
        all(fdt_tool.strings(f.nodes[p].get('compatible', b'')) == ['arm,cortex-a9'] for p in cpus), cpus)
    add('CPU reg values are 0..3 and the boot CPU is reg 0 (MPIDR 0x80000000)',
        sorted(fdt_tool.cells(f.nodes[p]['reg'])[0] for p in cpus) == [0, 1, 2, 3] and f.header['boot_cpuid_phys'] == 0)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--dts', type=Path, default=DTS)
    ap.add_argument('--dtb', type=Path, help='check this compiled blob instead of compiling --dts')
    ap.add_argument('--dtb-out', type=Path)
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    policy = json.loads(POLICY.read_text())
    layout = json.loads(LAYOUT.read_text())
    report = dict(dtc=dtc_version())
    rows = []
    if a.dtb:
        blob = a.dtb.read_bytes()
    else:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / 'out.dtb'
            rc, warnings = compile_dts(a.dts, out)
            unexpected = [w for w in warnings if not any(e in w for e in EXPECTED_DTC_WARNINGS)]
            rows.append(dict(check='dtc compiles the DTS', passed=rc == 0, detail=rc))
            rows.append(dict(check='dtc emits no unexpected warning', passed=not unexpected, detail=unexpected))
            report['dtc_warnings'] = warnings
            if rc != 0:
                print('\n'.join(warnings))
                return 1
            blob = out.read_bytes()
            if a.dtb_out:
                a.dtb_out.write_bytes(blob)
    report['dtb_sha256'] = hashlib.sha256(blob).hexdigest()
    report['dtb_size'] = len(blob)
    rows += check_blob(blob, policy, layout)
    report['checks'] = rows
    report['result'] = 'PASS' if all(r['passed'] for r in rows) else 'FAIL'
    if a.json:
        print(json.dumps(report, indent=1))
    else:
        print(report['dtc'])
        for r in rows:
            print(('PASS ' if r['passed'] else 'FAIL ') + r['check'] + (f'  [{r["detail"]}]' if r['detail'] not in ('', [], {}, None) else ''))
        print(f'{report["result"]}  dtb {report["dtb_size"]} bytes sha256 {report["dtb_sha256"]}')
    return 0 if report['result'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
