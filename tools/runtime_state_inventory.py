"""Checkpoint state-coverage inventory for the relocation/runtime executor (checkpoint format 2).

Every attribute of the live objects a runtime checkpoint yields is classified
here. ``unclassified(obj, table)`` lists attributes missing from a table; the
tests fail on any, so new mutable state cannot silently stay outside the
identity. Classes:

historical   bound by the startup checkpoint machine record and the runtime ``machine_sha256``
extended     bound by ``extended_sha256`` (``uboot_relocation.extended_state``)
models       bound by ``models_sha256`` (peripheral models and pending operations)
observer     bound by ``observer_sha256`` (how a continued observation interprets execution)
immutable    fixed by the firmware, scenario or configuration identities
derived      recomputable from bound state and static inputs
observational  history or diagnostics; does not change later execution or answers
inactive     consulted only by hooks or stages that are removed or finished at checkpoint B
unavailable  not readable through the emulator API (see ``UNAVAILABLE``)
"""

H, X, M, O, I, D, V, N = ('historical', 'extended', 'models', 'observer', 'immutable', 'derived',
                          'observational', 'inactive')

UNAVAILABLE = [
    'Unicorn TLB contents, cache lines, branch-predictor and exclusive-monitor state',
    'CP15 registers outside uboot_relocation.CP15 (implementation-defined and cache maintenance state)',
    'Pending asynchronous exceptions inside Unicorn (none are modeled: IRQ/FIQ sources are not connected)',
    'HYP and monitor mode banked registers (the HYP path is not executed)',
]

LOADER = {
    'A': I, 'uc': H, 'case': I, 's': I, 'scenario': I, 'record': I, 'record_selection': I, 'seed': I, 'hw': I,
    'train_override': I, 'initial_mmio': I, 'loader': I, 'disk': I,
    'dram_pages': H, 'regs': H,
    'written_mmio': X, 'gpio': X, 'pmic': X, 'sctl_state': X, 'pgsr': X, 'dcu_writes': X, 'window': X,
    'flat_limit': X, 'boot_code': X, 'failure': X, 'read_log': X, 'write_requests': X, 'inherited_stores': X,
    '_stat_prev': X, 'phase': X, 'in_memtest': X, 'training': X, 'rom_failure': X, 'sfvd_missing': X,
    'insns': X,
    'runtime': O, 'inherited_hooks': O,
    'afi_stores': V, 'app_sites': V, 'boundaries': V, 'core_end_event': V, 'core_entry_event': V, 'dram_log': V,
    'events': V, 'ini_before': V, 'ini_stores': V, 'internal_codes': V, 'last_mmio_read': V, 'ordered': V,
    'prints': V, 'reads': V, 'stopped': V, 'trace': V, 'unsupported': V, 'writes': V,
    '_memtest_lr': N, 'adfu_arg': N, 'afi_before': N, 'afi_writer_entered': N, 'afi_writer_returned': N,
    'budget': N, 'budget_start': N, 'caller_return': N, 'cells': N, 'core_lr': N, 'core_return': N, 'dram': N,
    'limit': N, 'loopback_word': N, 'memtest_return': N, 'ram': N, 'rom_ranges': N, 'stage_stops': N,
    'startup': N, 'stops': N, 'stubs': N, 'training_calls': N, 'watch': N,
}
GPIO = {'regs': X, 'other': X, 'now': X, 'history': X, 'samples': X, 'log': X, '_last_dat': X, 'win': X,
        'unexpected': X, 'passthrough': X, 'window': X, 'initial': I, 'inputs': I, 'idle_level': I, 'label': I,
        'read_semantics': I, 'strict': I, 'window_gap_us': I, 'undriven': X}
LOADER_PMIC = {'regs': X, 'log': X, 'initial': I}
I2C = {'base': I, 'devices': M, 'regs': M, 'tx': M, 'rx': M, 'fifostat': M, 'transactions': M}
PMIC = {'pmic': X, 'known': M, 'hypotheses': M, 'hypothesis_reads': M, 'survey_default': M, 'accesses': M}
SPS = {'value': M, 'reset': M, 'writes': M}
DMA = {'regs': M, 'transfers': M, 'hypothesis_reads': M, 'write_memory': I}
SD_HOST = {'slot': I, 'base': I, 'card': M, 'regs': M, 'state_value': M, 'transfers': M, 'hypothesis_reads': M,
           'pending_dma': M}
SD_CARD = {'disk': I, 'size': M, 'state': M, 'app': M, 'rca': M, 'blocklen': M, 'width': M, 'commands': M,
           'reads': M}
RUNTIME = {
    'h': H, 'st': N, 'ub': I, 'p': I, 'r': I, 'release': I, 'scenario': I, 'allocator': I,
    'b_record': I, 'parent': I, 'inherited_extended': I, 'inherited_extended_sha256': I,
    'prediction': D, 'handoff': D, 'delta': D, 'dest': D, 'hang_loop': D, 'copy_len': D, 'transfer': D,
    'records_expected': D, 'extent': D, 'capacity': D, 'reference': D, 'reference_used': D, 'regions': D,
    'region_starts': D, 'region_names': D, 'boot_slot': M, 'copy_dest': D, 'rel_end_live': D,
    'i2c': M, 'pmic': M, 'sps': M, 'dma': M, 'sd': M, 'devices': M, 'pending_dma': M, 'pending_returns': M,
    'phase': O, 'armed': O, 'stop_at': O, 'active': O, 'slots': O, 'heap_ready': O, 'alloc_high': O,
    'allocations': O, 'alloc_sequence': O, 'relocation': O, 'bss': O, 'cp15_pending': O, 'injections': O,
    'console': O, 'last_stall_block': O, 'sp_low': O, 'checkpoints': O, 'terminal': O,
    'blocks': O, 'bytes': O, 'block_trace': O, 'write_trace': O, 'dma_trace': O, 'mmio_trace': O,
    'hooks': V, 'sealed': V, 'removed_hooks': V, 'transition': V, 'entry': V, 'copy': V, 'fixups': V,
    'continuation': V, 'bss_result': V, 'pointers': V, 'board_init_r': V, 'command_loop': V,
    'text_differences': V, 'cp15_trace': V, 'cp15_seen': V, 'cp15_sites': D, 'cp15_sites_set': D,
    'instructions': V, 'recent': V, 'region_stats': V, 'mmio_rows': V, 'mmio_first': V, 'hypothesis_uses': V,
    'stale': V, 'fdt_reads': V, 'heap_post': V, 'heap_foreign': V, 'heap_foreign_sites': V, 'heap_dma': V,
    'unmapped_calls': V, 'slot_sp_low': V, 'sp_initial': V, 'alloc_entries': V, 'cur_pc': V,
    'copy_source_at_c': V, 'bss_interval': D, 'reloc_writes': V, 'slot_records': D,
}
TABLES = dict(loader=LOADER, gpio=GPIO, loader_pmic=LOADER_PMIC, i2c=I2C, pmic=PMIC, sps=SPS, dma=DMA,
              sd_host=SD_HOST, sd_card=SD_CARD, runtime=RUNTIME)


def unclassified(obj, table):
    return sorted(set(vars(obj)) - set(table))


def summary():
    """Counts per class for evidence and documentation."""
    out = {}
    for name, table in TABLES.items():
        counts = {}
        for kind in table.values():
            counts[kind] = counts.get(kind, 0) + 1
        out[name] = dict(sorted(counts.items()))
    return dict(tables=out, unavailable=UNAVAILABLE)
