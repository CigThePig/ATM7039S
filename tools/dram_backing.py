"""Host-backed coalescing of on-demand DRAM pages, with a canonical mapping identity.

Why: the loader maps modeled DRAM one 4 KiB page at a time, on demand, from
Unicorn's unmapped-access callback, so the set of mapped pages is exactly the
set the firmware (or DMA) has touched. Unicorn 2.1.4 keeps every mapping as a
separate memory region and rebuilds its flat view on each ``mem_map``; the cost
of one map grows superlinearly with the region count (measured: 0.03 ms with
no regions, 0.46 ms with 1,000, 15 ms with 5,000). The original heap
initialization touches 8,256 new pages, and those maps were the largest single
cost of a runtime reference experiment (``reports/research-performance-baseline.md``).

What changes: nothing about *which* pages are mapped or *when*. Pages are still
mapped individually by the loader at the moment of first access. Between
``emu_start`` segments (never inside a memory callback), ``coalesce()``
replaces runs of contiguous mapped DRAM pages by one region backed by host
memory (``mem_map_ptr`` into an anonymous mmap) holding the same bytes. The
guest-visible address space, permissions and contents are identical; only
Unicorn's internal region list is shorter, so later maps stay cheap.

Identity: ``canonical_regions(uc)`` returns the region list Unicorn would
report without coalescing (the absorbed original rows plus every other
region), so ``uboot_relocation.mapping_state`` and every checkpoint identity
are unchanged. Tests compare canonical rows with an uncoalesced machine, and
the evidence comparison checks every checkpoint of every scenario.

Limits: the backing is host memory, not machine state. It is reachable only
through Unicorn (the Uc object keeps a reference so the memory outlives every
mapping that points into it). Coalescing requires the CPU to be outside
emulation; callers stop at a basic-block boundary first (``emu_stop`` in a
block hook prevents that block from executing, pinned by a test).
"""
import ctypes
import mmap

from unicorn import UC_PROT_ALL

THRESHOLD = 64            # newly mapped single pages that trigger the next coalesce
PAGE = 0x1000


class Backing:
    def __init__(self, uc, limit):
        if limit <= 0 or limit % PAGE:
            raise ValueError('backing limit must be a positive multiple of the page size')
        self.uc, self.limit = uc, limit
        # Private anonymous memory, zero-filled lazily. MAP_PRIVATE is required: with the default MAP_SHARED a
        # forked branch (checkpoint_branch) would write through to its parent's machine.
        flags = getattr(mmap, 'MAP_PRIVATE', None)
        self.mm = mmap.mmap(-1, limit) if flags is None else mmap.mmap(-1, limit, flags=flags)
        self.ptr = ctypes.addressof(ctypes.c_char.from_buffer(self.mm))
        uc._atm_dram_backing = self                    # backing (and its host memory) lives as long as the Uc
        self.ours = {}                                 # begin -> end (inclusive) of host-backed regions
        self.absorbed = []                             # original (begin, end, perms) rows now inside ours
        self.fresh = 0
        self.coalesces = 0
        self.maintenance = False

    @property
    def pending(self):
        return self.fresh >= THRESHOLD

    def note_mapped(self, pages):
        self.fresh += pages

    def coalesce(self):
        """Merge each run of contiguous, fully permitted DRAM regions into one host-backed region."""
        regions = sorted(self.uc.mem_regions())
        runs, run = [], []
        for begin, end, perms in regions:
            ok = end < self.limit and perms == UC_PROT_ALL
            if ok and run and begin == run[-1][1] + 1:
                run.append((begin, end, perms))
                continue
            if len(run) > 1:
                runs.append(run)
            run = [(begin, end, perms)] if ok else []
        if len(run) > 1:
            runs.append(run)
        for run in runs:
            for begin, end, perms in run:
                if self.ours.get(begin) == end:
                    del self.ours[begin]               # already host-backed; its original rows are recorded
                else:
                    self.mm[begin:end + 1] = bytes(self.uc.mem_read(begin, end - begin + 1))
                    self.absorbed.append((begin, end, perms))
                self.uc.mem_unmap(begin, end - begin + 1)
            lo, hi = run[0][0], run[-1][1] + 1
            self.uc.mem_map_ptr(lo, hi - lo, UC_PROT_ALL, self.ptr + lo)
            self.ours[lo] = hi - 1
        self.fresh = 0
        self.coalesces += 1

    def canonical_regions(self):
        out = [r for r in self.uc.mem_regions() if self.ours.get(r[0]) != r[1]]
        return sorted(out + self.absorbed)


def attach(loader):
    """Create (once) the backing for a loader's Uc. Returns it."""
    backing = get(loader.uc)
    if backing is None:
        backing = Backing(loader.uc, loader.flat_limit)
    return backing


def get(uc):
    """The backing attached to ``uc`` (stored on the Uc object, so it cannot be separated from it)."""
    return getattr(uc, '_atm_dram_backing', None)


def canonical_regions(uc):
    backing = get(uc)
    return sorted(uc.mem_regions()) if backing is None else backing.canonical_regions()
