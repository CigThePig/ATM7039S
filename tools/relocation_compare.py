#!/usr/bin/env python3
"""Semantic comparison of two U-Boot relocation evidence documents (format 1 vs format 2 or any pair).

Usage: relocation_compare.py OLD.json NEW.json [--json OUT]

Fields are compared by meaning, not encoding. Each difference is classified:

evidence-format     field added, renamed or re-encoded by a declared format change
checkpoint-identity checkpoint/trace digests whose input set or encoding changed by declaration
corrected-classification  a reference or allocator classification corrected by this review
corrected-instrumentation an observation corrected by this review (e.g. nested allocator calls)
execution-behavior  original-instruction outcome, PC, block count, block trace or (with an unchanged trace encoding)
                    CPU-store or DMA write trace differs
unexpected          anything else

The block trace encoding (address, size per executed block) is unchanged between formats 1 and 2, so equal
block-trace digests at every checkpoint show the same original instructions executed in the same order.
"""
import argparse
import json
from pathlib import Path

EXECUTION = [
    ('terminal.outcome', lambda r: r['terminal']['outcome']),
    ('terminal.pc', lambda r: r['terminal'].get('pc')),
    ('terminal.address', lambda r: r['terminal'].get('address')),
    ('blocks', lambda r: r.get('blocks')),
    ('executed_bytes', lambda r: r.get('executed_bytes')),
    ('block_trace_sha256', lambda r: r.get('block_trace_sha256')),
    ('checkpoints.reached', lambda r: sorted(r.get('checkpoints', {}))),
    ('checkpoints.block_traces', lambda r: {k: v['block_trace_sha256'] for k, v in r.get('checkpoints', {}).items()}),
    ('checkpoints.blocks', lambda r: {k: v['blocks'] for k, v in r.get('checkpoints', {}).items()}),
    ('checkpoints.machine_summary', lambda r: {k: v['machine_summary'] for k, v in r.get('checkpoints', {}).items()}),
    ('checkpoints.cpu', lambda r: {k: v['cpu'] for k, v in r.get('checkpoints', {}).items()}),
    ('checkpoints.gd_bd', lambda r: {k: [v['gd'], v['bd']] for k, v in r.get('checkpoints', {}).items()}),
    ('copy', lambda r: {k: r['copy'][k] for k in ('iterations', 'actual_source', 'destination', 'transferred_bytes',
                                                   'extra_bytes', 'copied_sha256', 'source_preserved',
                                                   'copy_matches_reference', 'extra_word_hex')} if 'copy' in r else None),
    ('fixups', lambda r: {k: r['fixups'][k] for k in ('records', 'consumed', 'writes', 'mismatch_count',
                                                       'relocated_sha256', 'write_set_sha256', 'skipped',
                                                       'return_target', 'relocation_table_sha256')}
     if 'fixups' in r else None),
    ('fixups.expected', lambda r: {k: r['fixups'][k] for k in ('expected_writes', 'expected_write_set_sha256',
                                                                'expected_relocated_sha256')} if 'fixups' in r else None),
    ('partial_relocation', lambda r: r.get('partial_relocation')),
    ('bss', lambda r: {k: r['bss_result'][k] for k in ('interval', 'stores', 'expected_stores', 'coverage', 'zero',
                                                       'vbar', 'vector_targets', 'gd_preserved', 'bd_preserved',
                                                       'fdt_preserved', 'extra_copied_word_cleared')}
     if 'bss_result' in r else None),
    ('pointers', lambda r: r.get('pointers')),
    ('text_differences', lambda r: r.get('text_differences')),
    ('runtime_schedule', lambda r: [[row['index'], row['label'], row['returned'], row['runtime_target'],
                                     row['writes'], row['mmio'], row['console'], row['storage_reads'],
                                     row['stack_low'], row['gd_changes'], row['bd_changes']]
                                    for row in r.get('runtime_schedule', [])]),
    ('unfinished_slot', lambda r: (r.get('unfinished_slot') or {}).get('index')),
    ('console', lambda r: r.get('console')),
    ('memory', lambda r: [[m['region'], m['interval'], m['writes'], m['write_coverage_bytes'], m['nonzero_writes'],
                           m.get('dma_coverage')] for m in r.get('memory', [])]),
    ('stack', lambda r: r.get('stack')),
    ('stale_original_image', lambda r: r.get('stale_original_image')),
    ('fdt', lambda r: r.get('fdt')),
    ('storage', lambda r: r.get('storage')),
    ('cp15_transitions', lambda r: r.get('cp15_transitions')),
    ('peripherals.accesses', lambda r: (r.get('peripherals') or {}).get('accesses')),
    ('peripherals.hypotheses', lambda r: (r.get('peripherals') or {}).get('hypotheses')),
    ('peripherals.pmic', lambda r: (r.get('peripherals') or {}).get('pmic')),
    ('handoff', lambda r: r.get('handoff')),
    ('injections', lambda r: r.get('injections')),
    ('allocation_results', lambda r: allocation_results(r)),
]
DECLARED = {   # field -> classification when it differs
    'checkpoints.identities': 'checkpoint-identity', 'mmio_trace_sha256': 'checkpoint-identity',
    'write_trace': 'checkpoint-identity', 'inherited_extended_sha256': 'checkpoint-identity',
    'reference': 'corrected-classification', 'allocator.calls': 'corrected-instrumentation',
    'heap_ownership': 'corrected-instrumentation', 'peripherals.accesses': 'execution-behavior',
}


def allocation_results(run):
    """Outer allocation requests (kind, size, result, caller, slot), excluding calls nested inside calloc."""
    alloc = run.get('allocator')
    if not alloc:
        return None
    if 'columns' in alloc:
        cols = alloc['columns']
        rows = [dict(zip(cols, row)) for row in alloc['rows']]
        return [[r['kind'], r['size'], r['result'], r['caller'], r['slot']] for r in rows if not r['depth']][:24]
    # Format 1 recorded the first 24 entries including calloc's nested malloc (caller inside calloc).
    calloc = alloc['entries']['calloc'][0]
    return [[r['kind'], r['size'], r['result'], r['caller'], r['slot']] for r in alloc['first']
            if not (r['kind'] == 'malloc' and calloc <= r['caller'] < calloc + 0x40)][:24]


def compare_runs(old, new):
    out = []
    for name, get in EXECUTION:
        try:
            a, b = get(old), get(new)
        except (KeyError, TypeError) as error:
            out.append(dict(field=name, kind='evidence-format', detail=f'not comparable: {error!r}'))
            continue
        if name == 'allocation_results' and a is not None and b is not None:
            a, b = a[:len(b)], b[:len(a)]
        if a != b:
            out.append(dict(field=name, kind=DECLARED.get(name, 'execution-behavior')))
    # CPU-store and DMA write traces (run level and per checkpoint). With the same trace encoding a difference is a
    # change of what the original instructions wrote; across a declared trace-format change it is an encoding change.
    write_kind = 'execution-behavior' if old.get('trace_format') == new.get('trace_format') else 'checkpoint-identity'
    for key in ('cpu_write_trace_sha256', 'dma_write_trace_sha256'):
        if old.get(key) != new.get(key):
            out.append(dict(field=key, kind=write_kind))
        oc, nc = old.get('checkpoints', {}), new.get('checkpoints', {})
        changed = sorted(k for k in set(oc) & set(nc) if oc[k].get(key) != nc[k].get(key))
        if changed:
            out.append(dict(field=f'checkpoints.{key}', kind=write_kind, detail=changed))
    oc, nc = old.get('checkpoints', {}), new.get('checkpoints', {})
    if any(oc[k]['sha256'] != nc[k]['sha256'] for k in set(oc) & set(nc)):
        out.append(dict(field='checkpoints.identities', kind='checkpoint-identity'))
    if old.get('mmio_trace_sha256') != new.get('mmio_trace_sha256'):
        out.append(dict(field='mmio_trace_sha256', kind='checkpoint-identity'))
    if old.get('reference') != new.get('reference'):
        out.append(dict(field='reference', kind='corrected-classification'))
    if (old.get('allocator') or {}).get('calls') != (new.get('allocator') or {}).get('calls'):
        out.append(dict(field='allocator.calls', kind='corrected-instrumentation',
                        detail=f"{(old.get('allocator') or {}).get('calls')} -> {(new.get('allocator') or {}).get('calls')}"))
    return out


def compare(old_doc, new_doc):
    rows, totals = {}, {}
    for release, data in old_doc['releases'].items():
        for name, old in data['scenarios'].items():
            new = new_doc['releases'].get(release, {}).get('scenarios', {}).get(name)
            key = f'{release}/{name}'
            if new is None:
                rows[key] = [dict(field='scenario', kind='unexpected', detail='missing from the new evidence')]
            else:
                rows[key] = compare_runs(old, new)
            for d in rows[key]:
                totals[d['kind']] = totals.get(d['kind'], 0) + 1
    added = [f'{r}/{n}' for r, d in new_doc['releases'].items() for n in d['scenarios']
             if n not in old_doc['releases'].get(r, {}).get('scenarios', {})]
    return dict(old_format=old_doc.get('format_version'), new_format=new_doc.get('format_version'),
                scenarios=len(rows), added_scenarios=added, totals=dict(sorted(totals.items())),
                execution_identical=[k for k, v in rows.items() if not any(d['kind'] == 'execution-behavior' for d in v)],
                differences=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('old', type=Path)
    parser.add_argument('new', type=Path)
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    result = compare(json.loads(args.old.read_bytes()), json.loads(args.new.read_bytes()))
    if args.json:
        args.json.write_text(json.dumps(result, indent=1, sort_keys=True) + '\n')
    print(f"{result['scenarios']} historical scenarios compared; {len(result['execution_identical'])} with identical "
          f"execution evidence; totals {result['totals']}; added {len(result['added_scenarios'])}")
    for key, diffs in result['differences'].items():
        bad = [d for d in diffs if d['kind'] in ('execution-behavior', 'unexpected')]
        if bad:
            print(key, [d['field'] for d in bad])


if __name__ == '__main__':
    main()
