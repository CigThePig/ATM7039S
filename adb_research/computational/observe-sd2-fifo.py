#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Observe original Koriki SD2 DMA setup and probe the limits of its model."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import sys
from unittest.mock import patch

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity import activity  # noqa: E402
import uboot_memory as memory
import uboot_relocation as reloc
from uboot_runtime_models import (
    BackedSdCard, DMA_BASE, DMA_DST, DMA_FRAME_CNT, DMA_FRAME_LEN, DMA_MODE, DMA_SRC,
    DMA_START, OwlDma, OwlSdHost, READ_DMA_MODES, SD_ARG, SD_BLK_NUM, SD_BLK_SIZE, SD_BUF_SIZE, SD_CMD,
    SD_CTL, SD_CTL_TS, SD_DAT, SD_EN, Unmodeled,
)

SD2 = 0xb0238000
DMA_REGS = {DMA_MODE, DMA_SRC, DMA_DST, DMA_FRAME_LEN, DMA_FRAME_CNT, DMA_START}
BSEL = 1 << 6


def sector_reference(disk):
    """Select the FAT32 volume boot sector from the verified release MBR."""
    mbr = disk.sectors(0, 1)
    assert mbr[-2:] == b'\x55\xaa'
    _, _, partition_type, _, lba, sectors = struct.unpack_from('<B3sB3sII', mbr, 446)
    assert partition_type == 0x0c and lba > 0 and sectors >= 2
    block, following = (disk.sectors(lba + i, 1) for i in (0, 1))
    assert len(block) == len(following) == 512
    assert struct.unpack_from('<H', block, 11)[0] == 512 and block[-2:] == b'\x55\xaa'

    def compare(data):
        difference = next((dict(offset=i, expected=a, actual=b)
                           for i, (a, b) in enumerate(zip(block, data)) if a != b), None)
        return dict(sha256=hashlib.sha256(data).hexdigest(), first_difference=difference)

    swapped = b''.join(block[i:i + 4][::-1] for i in range(0, len(block), 4))
    neighbors = {'next_lba': compare(following), 'bytes_reversed_in_each_word': compare(swapped)}
    assert all(row['first_difference'] is not None for row in neighbors.values())
    return dict(lba=lba, size=len(block), sha256=hashlib.sha256(block).hexdigest(), negative_controls=neighbors)


def observe_replay(firmware):
    counts = Counter()
    previous = {}
    witness = {}
    log_mmio = reloc.Runtime._mmio_log

    def observe(runtime, op, address, size, value, rule):
        log_mmio(runtime, op, address, size, value, rule)
        if not (SD2 <= address < SD2 + 0x38 or address - DMA_BASE in DMA_REGS):
            return
        counts[(op, address)] += 1
        if op != 'write':
            return
        event = dict(pc=f'{runtime.linked(runtime.h.reg("pc")):#010x}', address=f'{address:#010x}',
                     width=size, value=f'{value:#010x}')
        if address == SD2 + SD_CTL and value & SD_CTL_TS and value & 0xf == 4:
            cmd = int(previous[SD2 + SD_CMD]['value'], 16)
            name = {17: 'first_cmd17', 18: 'first_cmd18'}.get(cmd)
            if not witness:
                name = 'first_data'
            if name and name not in witness:
                setup = [SD2 + offset for offset in (SD_EN, SD_BLK_NUM, SD_BLK_SIZE, SD_BUF_SIZE, SD_ARG, SD_CMD)]
                setup += [DMA_BASE + offset for offset in sorted(DMA_REGS)]
                witness[name] = dict(opcode=cmd, controller_and_dma_setup=[previous[a] for a in setup],
                                     transfer_start=event)
        previous[address] = event

    release, scenario = 'koriki-v1.0', 'sd2-reference'
    committed = memory.committed_record(release, scenario, memory.I)
    with activity('Running original Koriki U-Boot to verified checkpoint I (about 2 minutes)',
                  detail=lambda: f'{sum(counts.values())} SD2/DMA accesses observed'), \
            patch.object(reloc.Runtime, '_mmio_log', observe):
        with reloc.replay(firmware, release, scenario, memory.I, committed['sha256']) as (runtime, reached):
            assert reached['sha256'] == committed['sha256']
            sd2_dmas = sum(d['slot'] == 2 for d in runtime.dma.transfers)
            commands = runtime.sd[2].card.commands
            first_scr = next(i for i, cmd in enumerate(commands) if cmd == [51, 0, True])
            assert commands[first_scr - 1][0] == 55
            sector = sector_reference(runtime.release.disk)

    assert {label: row['opcode'] for label, row in witness.items()} == {
        'first_data': 51, 'first_cmd17': 17, 'first_cmd18': 18,
    }
    assert counts['read', SD2 + SD_DAT] == counts['write', SD2 + SD_DAT] == 0
    assert all(int(row['controller_and_dma_setup'][0]['value'], 16) & BSEL for row in witness.values())
    return dict(release=release, scenario=scenario, checkpoint=memory.I, checkpoint_sha256=committed['sha256'],
                observer_scope='Original U-Boot MMIO instructions through checkpoint I with modeled devices and card',
                observed_cpu_reads_of_sd2_dat=counts['read', SD2 + SD_DAT],
                observed_cpu_writes_of_sd2_dat=counts['write', SD2 + SD_DAT],
                sd2_modeled_dma_completions=sd2_dmas, witness=witness, sector_reference=sector)


class SyntheticDisk:
    def sectors(self, block, count):
        assert (block, count) == (2, 1)
        return bytes(range(256)) * 2

def control(bsel, start_dma):
    commits = []
    card = BackedSdCard(SyntheticDisk(), 512 * 1024)
    card.state = 'tran'
    host = OwlSdHost(2, SD2, card)
    dma = OwlDma(lambda addr, data: commits.append((addr, hashlib.sha256(data).hexdigest())))
    dma_regs = {DMA_MODE: READ_DMA_MODES[2], DMA_SRC: SD2 + SD_DAT, DMA_DST: 0x8000,
                DMA_FRAME_LEN: 512, DMA_FRAME_CNT: 1, DMA_START: int(start_dma)}
    for offset, value in dma_regs.items():
        dma.write(DMA_BASE + offset, value)
    for offset, value in ((SD_EN, 0x480 | bsel), (SD_ARG, 2), (SD_CMD, 17),
                          (SD_BLK_NUM, 1), (SD_BLK_SIZE, 512), (SD_BUF_SIZE, 512)):
        host.write(SD2 + offset, value, dma)
    try:
        host.write(SD2 + SD_CTL, SD_CTL_TS | 4, dma)
        result = 'completed'
    except Unmodeled as e:
        result = str(e)
    try:
        host.read(SD2 + SD_DAT)
        pio = 'read accepted'
    except Unmodeled as e:
        pio = str(e)
    return {'result': result, 'dma_commits': commits, 'cpu_dat_read': pio}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('firmware', type=Path, help='Directory containing the verified koriki-v1.0.img')
    args = parser.parse_args()
    result = observe_replay(args.firmware)
    print('Checking synthetic BSEL and DMA-start controls', file=sys.stderr, flush=True)
    controls = {
        'bsel_set_dma_started': control(BSEL, True),
        'bsel_clear_dma_started': control(0, True),
        'bsel_clear_dma_absent': control(0, False),
    }
    assert controls['bsel_set_dma_started'] == controls['bsel_clear_dma_started']
    assert controls['bsel_clear_dma_absent']['result'] == 'SD data transfer without a started DMA channel'
    assert all('before any write' in row['cpu_dat_read'] for row in controls.values())
    result['model_controls'] = controls
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
