# Research performance baseline (Part 3B)

These measurements of the Part 3 implementation, revision `ab56c35cfb674d0078217f5d6ee259991ffb258e`, were taken before any optimization. They use [`tools/benchmark_research.py`](../tools/benchmark_research.py), which runs each workload in its own forked child.

All figures are host-specific and are single measurements (n = 1) unless stated. Expect a few percent of run-to-run noise. The figures are nondeterministic and appear only here, never in evidence.

## Host

| Property | Value |
|---|---|
| CPU | 4 usable x86_64 CPUs, no cgroup CPU quota |
| Memory | 15.7 GiB |
| Kernel | Linux 6.18 |
| Python | 3.13.18 |
| Unicorn | 2.1.4 |
| Capstone | 5.0.6 |
| Images | The five pinned expanded images, in page cache after first use |

## Acquisition

Downloading and expanding the five images took 345 s with five parallel streams. The RAR5 20231014 image needed one retry after a connection reset. Acquisition is a one-time cost per environment. Images are reused across invocations by path, and every opening process re-verifies them.

## Representative workloads (ordinary runs, no profiler)

| Workload | Wall s | CPU s | Peak RSS MiB | Notes |
|---|---|---|---|---|
| Firmware identity verification (Koriki, 4.3 GB SHA-256) | 2.99 | 2.98 | 37 | The 1 GiB stock images take 0.70 s |
| Boot chain + U-Boot startup to checkpoint B (Koriki) | 3.72 | 3.71 | 75 | 2.79 verification + 0.86 emulation |
| Relocation-only: Koriki SD2 to checkpoint E | 5.24 | 5.24 | 102 | C at 3.9 s, D +1.1 s (monitor copy), E +0.2 s (fixups) |
| Negative control `relocation-copy-bound` (Koriki) | 5.13 | 5.12 | 105 | Stops in the copy loop |
| December full runtime reference (stock-221203 SD2, 11.70 M blocks) | **228.9** | 228.2 | 315 | Heap initialization slot: **193.9 s** |
| March-family full runtime reference (Koriki SD2, 15.99 M blocks) | **261.3** | 260.3 | 327 | Heap initialization slot: **192.9 s** |
| Firmware-free test discovery (729 tests) | 131 | — | — | See the test breakdown below |

Per-phase timeline of the December reference. Each value is the time to the end of the phase:

| Phase | Seconds |
|---|---|
| C (policy transition) | 1.8 |
| D (copy) | 2.9 |
| E (fixups) | 3.1 |
| G (BSS) | 4.5 |
| H | 4.5 |
| Slot 2 (`runtime-cache`, MMU enable) | 9.0 |
| **Slot 5 (`init-runtime-heap`)** | **202.9** |
| Slot 8 (board-init) | 206.3 |
| Slot 14 (environment) | 211.7 |
| Slot 19 (stdio-devices, display) | 225.3 |
| I | 228.3 |

## Profile (cProfile, Koriki reference; 459 s under the profiler)

| Rank | Cost | Profiled seconds | Calls |
|---|---|---|---|
| 1 | **`Uc.mem_map`**: on-demand mapping of single 4 KiB DRAM pages | **140.2** (own time, in C; not inflated by the profiler) | 9,013 |
| 2 | Register reads through `ddr_emulate.reg` (`getattr` and `str.upper` on every call) plus the Unicorn Python wrapper | 141 cumulative | 34.8 M |
| 3 | Runtime block hook `_block` | 36.3 own | 16.0 M |
| 4 | Runtime write hook `_write` (region split, coverage, trace) | 29.4 own | 13.9 M |
| 5 | CP15 site hook `_cp15`: 2 × 16 `cpr_read` calls and a new Capstone instance per call | 28.2 cumulative | 178 k |
| 6 | Trace hashing (`hashlib.update` + `struct.pack`) | 13.4 | 30 M + 30 M |
| 7 | Checkpoint identity hashing (7 checkpoints) | 0.15 per run (unprofiled) | 7 |
| 8 | Evidence summary and serialization | ~0.5 per run (unprofiled) | 1 |

**Why `mem_map` dominates.** A Unicorn microbenchmark shows that the cost of mapping one more page grows superlinearly with the number of existing regions: 0.03 ms with none, 0.46 ms with 1,000, 15.4 ms with 5,000. The runtime starts at checkpoint C with 482 mapped pages. The original `mem_malloc_init` clear then touches 8,256 new pages, each mapped as its own region, so the heap clear pays the superlinear cost. It is Unicorn bookkeeping, not firmware execution.

## Ranked bottlenecks

1. **Unicorn region bookkeeping for on-demand DRAM pages.** Roughly 120–190 s per full runtime experiment, more than half its wall time. It affects every scenario that reaches slot 5, which is 28 of 51.
2. **Per-event Python hook dispatch.** About 16 M block and 14 M store callbacks per Koriki reference. This is inherent to observing original execution and was reduced but not removed.
3. **Register access overhead.** About 2 calls per block through a string-keyed accessor.
4. **CP15 site observation.** Up to 178 k calls, each doing 32 Python-level CP15 reads and building a Capstone object.
5. **Image verification per process.** 0.7–3 s.
6. **Startup replay to B.** 0.85 s.
7. **Checkpoint hashing and evidence serialization.** Under 1 s together.

**Test infrastructure (firmware-free discovery, 131 s):**

| Module | Time | Cause |
|---|---|---|
| `test_runtime_capture` | 55 s | |
| `test_experiment_cache` | 45 s inside discovery, 3 s alone | 204 `gc.collect()` calls on a large inherited test heap |
| `test_lab` | 17 s | |

Every other module took under 5 s.

**Firmware-backed relocation tests.**

- Four tests separately replayed the Koriki relocation-entry checkpoint (about 4–5 s each).
- One replayed checkpoint I. At the baseline that took about 260 s; with the measured speedups it takes 55–90 s.

## Historical reference

The corrective review's fresh 51-scenario `check` took about 74 minutes with three workers on a different host. It is not directly comparable with this host; the equivalent workload on this host is measured in the [optimization report](research-workflow-optimization.md).
