#!/usr/bin/env python3
"""Independent temporal memory-ownership verifier for the ATM7039S boot chain (Part 4, reusable by Part 5).

This module is pure: it never touches the emulator. It takes *declared* regions (from evidence) and *observed*
accesses, and classifies every spatial relationship and every access with half-open interval arithmetic
(``intervals``) and explicit lifetimes. It is deliberately independent of the runtime observer: it recomputes
overlaps, containment and concurrency from the raw intervals and boundaries, so an observer that mislabels a
region is contradicted here rather than echoed.

Time. Boundaries are points on one ordered boot timeline (``TIMELINE``/``point``). A lifetime is
``[start, end)`` over that order; ``end=None`` means the end is *not established* (not "forever": a last observed
access never ends a lifetime by itself). Two lifetimes are concurrent unless one provably ends at or before the
other starts.

Region fields: ``id``, ``start``, ``end`` (exclusive), ``kind`` (``ram``, ``not-ram``, ``reservation``,
``occupancy``, ``allocation``, ``free``, ``unallocated``, ``stack``, ``dma``, ``metadata``), ``owner``,
``purpose``, ``parent`` (declared containing region id), ``lifetime`` ``[start_point, end_point_or_None]``,
``evidence`` (one of ``EVIDENCE``), ``confidence``, ``sources``.

Relationship classes (``classify_pair``), in precedence order: ``invalid-interval``, ``out-of-bounds``,
``disjoint`` (``boundary-contact`` when they touch), ``intentional-containment`` (declared parent chain),
``temporally-valid-reuse`` (lifetimes provably disjoint), ``potential-allocator-reachability`` (allocator free or
unallocated space overlapping another owner's live data: the allocator may hand it out), ``protected-reservation`` (one side declares the other in
``protects``), ``overlapping-reservation`` (both are reservations), ``unknown-ownership`` (either side has
``owner`` unknown or an unestablished lifetime end that overlaps), ``concurrent-overlap`` (two live occupancies of
different owners: a collision candidate that needs instruction evidence before being called a conflict).

Access classes (``classify_access``): ``owned`` (inside a live region of the same owner or of a declared child),
``conflicting`` (inside a live region of another owner that does not contain the writer's region),
``out-of-bounds`` (beyond RAM), ``crosses-boundary`` (partly inside), ``unowned`` (no live region),
``prevented`` (marked as stopped by a guard before commit) and ``attempted-committed`` (stopped, first store
committed by the emulator).

Format 2 (PR #10 closeout review) separates three properties that format 1 merged into ``owned``:

* spatial containment: the access lies inside a region;
* temporal liveness: that region is live when the access happens;
* requester authorization: the party that caused the access is established independently and is that region's
  owner, or a declared delegate of it.

An access whose writer was inferred only from containment (``authorization_basis`` = ``containment-only``, e.g. a
DMA transfer whose requesting driver call was not identified) is ``contained-requester-unresolved`` instead of
``owned``: a misdirected transfer that happens to land inside another component's live buffer would satisfy
containment and liveness too. Format 2 also checks declaration consistency: a parent's lifetime must cover its
child's (an unknown child end under a known parent end is recorded as a lifetime uncertainty, not invented), an
operation region (``dma``) is never a parent, ``protects`` and ``delegates`` must name existing regions and owners,
and an access whose ``owner`` differs from its writer region's owner is ``writer-owner-mismatch`` unless the writer
region lists that owner in ``delegates``.
"""
import hashlib
import json

import intervals as iv

FORMAT = 2       # 1: 98333d2..8386dc1 (containment was reported as ownership; no lifetime-nesting checks)
EVIDENCE = ('physical-capture', 'firmware-execution', 'static-binary', 'source-correspondence', 'analytical',
            'synthetic-sensitivity', 'synthetic-stress', 'model-dependent', 'hypothesis')
TIMELINE = ['load', 'startup-B', 'relocation-C', 'copy-D', 'fixups-E', 'continuation-F', 'bss-G', 'board-init-r-H'] + \
           [f'slot-{k}{e}' for k in range(28) for e in ('', '-end')] + ['main-loop-I', 'command-loop', 'bootm', 'linux']
ORDER = {name: i for i, name in enumerate(TIMELINE)}
KINDS = ('ram', 'not-ram', 'reservation', 'occupancy', 'allocation', 'free', 'unallocated', 'stack', 'dma', 'metadata')


class OwnershipError(ValueError):
    pass


def point(name):
    """Order key of a boundary: a name from ``TIMELINE`` or ``[name, sequence]`` (an allocator event sequence number
    inside that boundary's interval, for ordering operations within one runtime slot)."""
    if name is None:
        return None
    sub = 0
    if isinstance(name, (list, tuple)):
        name, sub = name
    if name not in ORDER:
        raise OwnershipError(f'unknown boundary {name!r}')
    return (ORDER[name], sub)


def check_region(r, capacity):
    """Normalise one region; raises on malformed input. Returns (findings, region)."""
    out = []
    try:
        iv.check_interval(r['start'], r['end'], what=r['id'])
    except iv.IntervalError as e:
        return [dict(kind='invalid-interval', region=r['id'], detail=str(e))], None
    if r.get('kind') not in KINDS:
        raise OwnershipError(f"{r['id']}: kind {r.get('kind')!r}")
    if r.get('evidence') not in EVIDENCE:
        raise OwnershipError(f"{r['id']}: evidence {r.get('evidence')!r}")
    life = r.get('lifetime') or [None, None]
    if point(life[0]) is not None and point(life[1]) is not None and point(life[1]) < point(life[0]):
        out.append(dict(kind='reversed-lifetime', region=r['id']))
    if r['kind'] not in ('not-ram',) and r['end'] > capacity and r['start'] < iv.U32:
        out.append(dict(kind='out-of-bounds', region=r['id'], interval=[r['start'], r['end']], capacity=capacity,
                        beyond=[max(r['start'], capacity), r['end']]))
    return out, r


def concurrent(a, b):
    """True unless one lifetime provably ends at or before the other begins (unknown ends are open)."""
    la, lb = a.get('lifetime') or [None, None], b.get('lifetime') or [None, None]
    sa, ea, sb, eb = point(la[0]), point(la[1]), point(lb[0]), point(lb[1])
    if ea is not None and sb is not None and ea <= sb:
        return False
    if eb is not None and sa is not None and eb <= sa:
        return False
    return True


def ancestors(region, by_id, limit=64):
    out, cur = [], region.get('parent')
    while cur is not None and len(out) < limit:
        if cur in out:
            raise OwnershipError(f'parent cycle at {cur}')
        out.append(cur)
        cur = by_id[cur].get('parent') if cur in by_id else None
    return out


def classify_pair(a, b, by_id, capacity):
    if not iv.overlaps(a['start'], a['end'], b['start'], b['end']):
        touch = a['end'] == b['start'] or b['end'] == a['start']
        return 'boundary-contact' if touch else 'disjoint'
    if 'not-ram' in (a['kind'], b['kind']):
        return 'out-of-bounds'
    if b['id'] in ancestors(a, by_id) or a['id'] in ancestors(b, by_id):
        return 'intentional-containment'
    if not concurrent(a, b):
        return 'temporally-valid-reuse'
    if b['id'] in a.get('protects', ()) or a['id'] in b.get('protects', ()):
        return 'protected-reservation'
    if a['kind'] == 'reservation' and b['kind'] == 'reservation':
        return 'overlapping-reservation'
    space = ('unallocated', 'free')
    if (a['kind'] in space) != (b['kind'] in space) and 'reservation' not in (a['kind'], b['kind']):
        other = b if a['kind'] in space else a
        return 'intentional-containment' if other.get('owner') == (a if other is b else b).get('owner') else \
            'potential-allocator-reachability'
    if 'reservation' in (a['kind'], b['kind']):
        other = b if a['kind'] == 'reservation' else a
        res = a if other is b else b
        return 'intentional-containment' if other.get('owner') == res.get('owner') else 'overlapping-reservation'
    if 'unknown' in (a.get('owner'), b.get('owner')):
        return 'unknown-ownership'
    if a.get('owner') == b.get('owner'):
        return 'same-owner-overlap'
    return 'concurrent-overlap'


def verify(regions, capacity, accesses=()):
    """Classify every overlapping pair and every access. Returns a deterministic report."""
    findings, valid = [], []
    seen = set()
    for r in regions:
        if r['id'] in seen:
            raise OwnershipError(f"duplicate region id {r['id']}")
        seen.add(r['id'])
        f, ok = check_region(r, capacity)
        findings += f
        if ok is not None:
            valid.append(ok)
    by_id = {r['id']: r for r in valid}
    uncertainties = []
    for r in valid:
        for target in r.get('protects', ()):
            if target not in by_id:
                findings.append(dict(kind='unknown-protected-region', region=r['id'], protects=target))
        delegates = r.get('delegates', ())
        if isinstance(delegates, str) or not all(isinstance(o, str) and o for o in delegates):
            findings.append(dict(kind='malformed-delegation', region=r['id'], delegates=delegates))
        if r.get('parent') is not None:
            p = by_id.get(r['parent'])
            if p is None:
                findings.append(dict(kind='missing-parent', region=r['id'], parent=r['parent']))
                continue
            if not (p['start'] <= r['start'] and r['end'] <= p['end']):
                findings.append(dict(kind='escapes-parent', region=r['id'], parent=p['id'],
                                     interval=[r['start'], r['end']], parent_interval=[p['start'], p['end']]))
            if p['kind'] in OPERATIONS:
                findings.append(dict(kind='operation-as-parent', region=r['id'], parent=p['id']))
            findings += _lifetime_nesting(r, p, uncertainties)
    rows = sorted(valid, key=lambda r: (r['start'], -r['end'], r['id']))
    relations = []
    for i, a in enumerate(rows):                     # sweep: only regions starting before a ends can overlap it
        for b in rows[i + 1:]:
            if b['start'] > a['end']:
                break
            if 'ram' in (a['kind'], b['kind']):
                continue                              # everything below capacity is in RAM; bounds are checked above
            cls = classify_pair(a, b, by_id, capacity)
            if cls == 'disjoint':
                continue
            lo, hi = max(a['start'], b['start']), min(a['end'], b['end'])
            relations.append(dict(a=a['id'], b=b['id'], relation=cls, overlap=[lo, hi] if hi > lo else None,
                                  overlap_bytes=max(0, hi - lo)))
    access_rows = [classify_access(x, valid, by_id, capacity) for x in accesses]
    counts = {}
    for r in relations:
        counts[r['relation']] = counts.get(r['relation'], 0) + 1
    acounts = {}
    for r in access_rows:
        acounts[r['class']] = acounts.get(r['class'], 0) + 1
    report = dict(format=FORMAT, capacity=capacity, regions=len(valid), findings=findings,
                  lifetime_uncertainties=uncertainties, relation_counts=dict(sorted(counts.items())), relations=relations,
                  access_counts=dict(sorted(acounts.items())), accesses=access_rows)
    report['sha256'] = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
    return report


def _lifetime_nesting(child, parent, uncertainties):
    """A child cannot begin before its parent or end after it. Unknown ends stay unknown: a known parent end over an
    unknown child end is an uncertainty (recorded), never a finding and never an invented boundary."""
    cl, pl = child.get('lifetime') or [None, None], parent.get('lifetime') or [None, None]
    cs, ce, ps, pe = point(cl[0]), point(cl[1]), point(pl[0]), point(pl[1])
    out = []
    if cs is not None and ps is not None and cs < ps:
        out.append(dict(kind='child-starts-before-parent', region=child['id'], parent=parent['id'],
                        lifetime=cl, parent_lifetime=pl))
    if cs is None and ps is not None:
        uncertainties.append(dict(kind='child-start-unknown', region=child['id'], parent=parent['id']))
    if pe is not None:
        if ce is None:
            uncertainties.append(dict(kind='child-end-unknown-under-known-parent-end', region=child['id'],
                                      parent=parent['id'], parent_end=pl[1]))
        elif ce > pe:
            out.append(dict(kind='child-outlives-parent', region=child['id'], parent=parent['id'],
                            lifetime=cl, parent_lifetime=pl))
    return out


def live_at(region, when):
    life = region.get('lifetime') or [None, None]
    s, e = point(life[0]), point(life[1])
    t = point(when)
    return (s is None or s <= t) and (e is None or t < e)


CLAIMS = ('reservation', 'unallocated', 'free')     # claims on memory that hold no data of their own
OPERATIONS = ('dma',)                                # transfers: never owners, never authorize an access
# How the access's writer/owner was established: ``writer`` (the requesting party is known independently, e.g. the
# CPU store's own code region or a guarded display store) or ``containment-only`` (inferred from the live buffer that
# happens to contain the destination; the requester is not established).
AUTHORIZATION_BASES = ('writer', 'containment-only')


def _uncovered(start, end, spans):
    out, cursor = [], start
    for lo, hi in sorted(spans):
        if hi <= cursor or lo >= end:
            continue
        if lo > cursor:
            out.append([cursor, lo])
        cursor = max(cursor, hi)
        if cursor >= end:
            break
    if cursor < end:
        out.append([cursor, end])
    return out


def classify_access(x, regions, by_id, capacity):
    """Classify one access ``x`` = dict(id, start, size, when, owner, writer_region, kind, state, evidence).

    Authorization is established for the *complete* half-open interval: it is the union of the writer region (only
    if it is live at ``when``) and every live region of the access's owner. Containers of the writer (its ancestors,
    e.g. the heap arena around an object) do not authorize anything. Classes, in precedence order:

    ``invalid-interval``, ``out-of-bounds`` / ``crosses-boundary`` (capacity; ``-prevented`` if not committed),
    ``unknown-writer`` (names a region that does not exist), ``writer-owner-mismatch`` (the declared
owner is neither the writer region's owner nor one of its ``delegates``), ``writer-not-live``, ``conflicting`` (a live data
    region of another owner overlaps; ``attempted-*`` when a guard stopped it), ``owned`` (fully authorized with an
    independently established writer; other owners' claims are listed in ``also_claimed_by``),
    ``contained-requester-unresolved`` (fully inside live regions of the inferred owner, but the basis is
    ``containment-only``: the requester is not established), ``partially-authorized`` (some bytes are outside every
    authorizing region; listed in ``unauthorized``), ``unauthorized`` (no byte authorized, inside another owner's
    claim) and ``unowned`` (no byte authorized and no live region at all)."""
    start, size = x['start'], x['size']
    end = start + size
    row = dict(id=x['id'], kind=x.get('kind', 'cpu-write'), interval=[start, end], when=x['when'])
    row['evidence'] = x.get('evidence')
    if size < 0 or start < 0 or end > iv.U32:
        row['class'] = 'invalid-interval'
        return row
    if end > capacity:
        row['class'] = 'out-of-bounds' if start >= capacity else 'crosses-boundary'
        row['beyond'] = [max(start, capacity), end]
        if x.get('state') in ('not-committed', 'prevented'):
            row['class'] += '-prevented'
        return row
    writer = x.get('writer_region')
    basis = x.get('authorization_basis', 'writer')
    if basis not in AUTHORIZATION_BASES:
        raise OwnershipError(f"{x['id']}: authorization_basis {basis!r}")
    row['authorization_basis'] = basis
    if writer is not None and writer not in by_id:
        row['class'] = 'unknown-writer'
        return row
    if writer is not None and by_id[writer].get('owner') != x.get('owner') and \
            x.get('owner') not in by_id[writer].get('delegates', ()):
        row['class'] = 'writer-owner-mismatch'
        row['writer_owner'] = by_id[writer].get('owner')
        row['declared_owner'] = x.get('owner')
        return row
    if writer is not None and not live_at(by_id[writer], x['when']):
        row['class'] = 'writer-not-live'
        row['writer_lifetime'] = by_id[writer].get('lifetime')
        return row
    live = [r for r in regions if r['kind'] not in ('ram', 'not-ram') + OPERATIONS and live_at(r, x['when']) and
            iv.overlaps(r['start'], r['end'], start, end)]
    authorizing = [r for r in live if r['id'] == writer or (r.get('owner') == x.get('owner')) or
                   x.get('owner') in r.get('delegates', ())]
    auth_ids = {r['id'] for r in authorizing}
    containers = set(ancestors(by_id[writer], by_id)) if writer is not None else set()
    conflicts, claims = [], []
    for r in live:
        if r['id'] in auth_ids or r['id'] in containers:
            continue
        if writer is not None and writer in ancestors(r, by_id) and r['kind'] in ('free', 'unallocated'):
            continue
        (claims if r['kind'] in CLAIMS else conflicts).append(r)
    uncovered = _uncovered(start, end, [(r['start'], r['end']) for r in authorizing])
    if conflicts:
        row['class'] = 'conflicting'
        row['with'] = sorted(r['id'] for r in conflicts)
        partial = [r['id'] for r in conflicts if not (r['start'] <= start and end <= r['end'])]
        if partial:
            row['crosses'] = partial
        state = x.get('state')
        if state in ('prevented', 'not-committed'):
            row['class'] = 'attempted-prevented'
        elif state == 'attempted-committed':
            row['class'] = 'attempted-committed'
    elif not uncovered:
        # Containment and liveness are established; ownership only if the requester was established independently.
        row['class'] = 'owned' if basis == 'writer' else 'contained-requester-unresolved'
        if claims:
            row['also_claimed_by'] = sorted(r['id'] for r in claims)
    elif uncovered != [[start, end]]:
        row['class'] = 'partially-authorized'
        row['unauthorized'] = uncovered
    else:
        row['class'] = 'unauthorized' if claims else 'unowned'
    if uncovered and claims:
        row['claimed_by'] = sorted(r['id'] for r in claims)
    return row
