"""Narrow, stateful peripheral models for post-relocation RG35XX U-Boot execution.

Each model answers only the registers whose use was traced to executed
firmware instructions. Unknown registers raise ``Unmodeled`` so the caller can
stop at a classified dependency boundary instead of inventing a value.
"""
from dataclasses import dataclass, field
import hashlib
import json


def digest(value):
    """Deterministic content digest for histories that are too large to embed in a checkpoint."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class Unmodeled(Exception):
    def __init__(self, reason, address=None):
        super().__init__(reason)
        self.reason, self.address = reason, address


@dataclass(frozen=True)
class Rule:
    """A documented single-register response with the linked PCs it was traced to.

    Not used by the runtime executor, whose reset hypotheses are register-global (see
    ``uboot_relocation.RESET_HYPOTHESES``): the consuming sites are observed and recorded, not enforced.
    """
    address: int
    value: int
    kind: str                     # 'reset-hypothesis', 'synthetic-status', ...
    sites: tuple                  # linked instruction addresses allowed to consume it
    evidence: str
    consumer: str                 # what the firmware does with the value

    def record(self):
        return dict(address=self.address, value=self.value, kind=self.kind, sites=list(self.sites),
                    evidence=self.evidence, consumer=self.consumer)


# I2C controller register offsets as used by the firmware driver at linked
# 0x05021e40..0x050220fc (stock 230309/Koriki); bit names from the vendor
# drivers/i2c/owl_i2c.c at the pinned rg35xx-cfw/u-boot_s500 revision.
CTL, CLKDIV, STAT, ADDR, TXDAT, RXDAT, CMD, FIFOCTL, FIFOSTAT, DATCNT, RCNT = (
    0x00, 0x04, 0x08, 0x0c, 0x10, 0x14, 0x18, 0x1c, 0x20, 0x24, 0x28)
CMD_SBE, CMD_RBE = 1, 1 << 4
FIFOSTAT_CECB, FIFOSTAT_RNB = 1, 2


class OwlI2C:
    """One I2C controller with byte FIFOs and devices that answer 16-bit registers.

    Timing is synthetic: a command completes before the next status read. The
    FIFO-status word reports only CECB and RNB because the executed driver
    tests only those bits. The PMIC answers registers from the inherited PMIC
    register file; registers never written and without an inherited value are
    an explicit dependency boundary.
    """

    def __init__(self, base, devices):
        self.base, self.devices = base, devices
        self.regs = {}
        self.tx, self.rx = [], []
        self.fifostat = 0
        self.transactions = []

    def owns(self, address):
        return self.base <= address < self.base + 0x30

    def state(self):
        return dict(base=self.base, regs={hex(k): v for k, v in sorted(self.regs.items())}, tx=list(self.tx),
                    rx=list(self.rx), fifostat=self.fifostat, transactions=len(self.transactions),
                    transactions_sha256=hashlib.sha256(json.dumps(self.transactions).encode()).hexdigest(),
                    devices=sorted(self.devices))

    def write(self, address, value):
        offset = address - self.base
        if offset == TXDAT:
            self.tx.append(value & 0xff)
        elif offset == FIFOSTAT:
            self.fifostat &= ~value  # write-one-to-clear
        elif offset == FIFOCTL:
            self.regs[offset] = value
            if value & 6:  # reset both FIFOs; the bits self-clear
                self.tx.clear()
                self.rx.clear()
                self.regs[offset] = value & ~6
            return
        elif offset == CMD:
            self.regs[offset] = value
            if value & CMD_SBE:
                self._execute(value)
            return
        elif offset in (CTL, CLKDIV, DATCNT, ADDR):
            if offset == CTL and not value & 0x80:
                self.tx.clear()
                self.rx.clear()
                self.fifostat = 0
        else:
            raise Unmodeled('unmodeled I2C register write', address)
        self.regs[offset] = value

    def read(self, address):
        offset = address - self.base
        if offset == FIFOSTAT:
            return self.fifostat
        if offset == RXDAT:
            if not self.rx:
                raise Unmodeled('I2C receive FIFO underflow', address)
            return self.rx.pop(0)
        if offset in (CMD, FIFOCTL, CTL, CLKDIV, DATCNT):
            return self.regs.get(offset, 0) if offset in self.regs else self._unknown(address)
        raise Unmodeled('unmodeled I2C register read', address)

    def _unknown(self, address):
        raise Unmodeled('I2C register read before any write', address)

    def _execute(self, command):
        tx, self.tx = self.tx, []
        address_bytes = (command >> 1) & 7
        row = dict(command=command, tx=tx, datcnt=self.regs.get(DATCNT, 0))
        self.transactions.append(row)
        if not tx:
            raise Unmodeled('I2C command without slave address')
        slave = tx[0] >> 1
        device = self.devices.get(slave)
        if device is None or tx[0] & 1:
            row['result'] = 'nack'
            self.fifostat |= FIFOSTAT_RNB | FIFOSTAT_CECB
            return
        header = tx[1:address_bytes]
        if command & CMD_RBE:
            if len(tx) != address_bytes + 1 or tx[address_bytes] != tx[0] | 1:
                raise Unmodeled('unsupported I2C restart framing')
            count = self.regs.get(DATCNT, 0)
            data = device.read(header, count)
            row.update(slave=slave, kind='read', register=header, data=list(data), result='ack')
            self.rx.extend(data)
        elif address_bytes == 1 and len(tx) == 1:
            row.update(slave=slave, kind='probe', register=[], data=[], result='ack')
        else:
            payload = tx[address_bytes:]
            device.write(header, payload)
            row.update(slave=slave, kind='write', register=header, data=payload, result='ack')
        self.fifostat |= FIFOSTAT_CECB


class Atc260xPmic:
    """Big-endian 16-bit register access over I2C onto the inherited PMIC register file.

    Framing follows the executed driver: slave byte, one register byte, then a
    restart for reads or two data bytes per register for writes.
    """

    def __init__(self, pmic, known=None, hypotheses=None, survey_default=None):
        self.pmic = pmic
        self.survey_default = survey_default  # exploration only; never used by reference runs
        # reg -> value for documented research hypotheses about unwritten registers
        self.hypotheses = dict(hypotheses or {})
        self.hypothesis_reads = []
        # Registers with an inherited value: loader defaults or earlier stores.
        self.known = set(pmic.regs) if known is None else set(known)
        self.accesses = []

    def snapshot(self):
        """State that changes later answers: the register file is the inherited loader PMIC (bound separately)."""
        return dict(known=sorted(self.known), hypotheses={hex(k): v for k, v in sorted(self.hypotheses.items())},
                    hypothesis_reads=list(self.hypothesis_reads), survey_default=self.survey_default,
                    accesses=len(self.accesses), accesses_sha256=digest(self.accesses))

    def read(self, header, count):
        if len(header) != 1 or count % 2:
            raise Unmodeled('unsupported PMIC read framing')
        reg = header[0]
        out = []
        for index in range(count // 2):
            r = reg + index
            if r not in self.known and r not in self.hypotheses and self.survey_default is not None:
                self.hypotheses[r] = self.survey_default
            if r not in self.known and r in self.hypotheses:
                self.pmic.regs[r] = self.hypotheses[r]
                self.known.add(r)
                self.hypothesis_reads.append(r)
            if r not in self.known:
                raise Unmodeled(f'PMIC register {r:#04x} read without an inherited or written value')
            value = self.pmic.read(r)
            self.accesses.append(('r', r, value))
            out += [value >> 8, value & 0xff]
        return out

    def write(self, header, payload):
        if len(header) != 1 or len(payload) % 2:
            raise Unmodeled('unsupported PMIC write framing')
        reg = header[0]
        for index in range(len(payload) // 2):
            value = payload[2 * index] << 8 | payload[2 * index + 1]
            self.pmic.write(reg + index, value)
            self.known.add(reg + index)
            self.accesses.append(('w', reg + index, value))


# ---------------------------------------------------------------- SD/MMC host
# Register offsets, control bits and the response packing follow the vendor
# driver drivers/mmc/owl_mmc.c and arch-owl/owl_mmc.h at the pinned
# rg35xx-cfw/u-boot_s500 revision. The firmware instructions that consume each
# register are recorded by the runtime observer.
SD_EN, SD_CTL, SD_STATE, SD_CMD, SD_ARG = 0x00, 0x04, 0x08, 0x0c, 0x10
SD_RSPBUF = (0x14, 0x18, 0x1c, 0x20, 0x24)
SD_DAT, SD_BLK_SIZE, SD_BLK_NUM, SD_BUF_SIZE = 0x28, 0x2c, 0x30, 0x34
SD_CTL_TS = 1 << 7
SD_STATE_DAT0S, SD_STATE_CLNR = 1 << 7, 1 << 4
DMA_BASE, DMA_CHANNEL_STRIDE = 0xb0260100, 0x100
DMA_MODE, DMA_SRC, DMA_DST, DMA_FRAME_LEN, DMA_FRAME_CNT = 0x00, 0x04, 0x08, 0x0c, 0x10
DMA_START = 0x24
DMA_DSE = 1
# Stride-mode FIFO->DDR read modes from owl_mmc.h for SDC0/1/2.
READ_DMA_MODES = {0: 0x00080802, 1: 0x00080803, 2: 0x00080804}


def crc7(data):
    crc = 0
    for byte in data:
        for bit in range(7, -1, -1):
            crc <<= 1
            if ((byte >> bit) & 1) ^ ((crc >> 7) & 1):
                crc ^= 0x09
            crc &= 0x7f
    return crc


class BackedSdCard:
    """Read-only SDHC card answering from the verified backing image.

    Register contents (CID, CSD capacity from the image length, SCR and switch
    status) are synthetic but self-consistent. Writes, erases and unknown
    commands raise ``Unmodeled``.
    """

    def __init__(self, disk, size):
        if size % (512 * 1024):
            raise ValueError('card size must be a multiple of 512 KiB for a CSD v2 capacity')
        self.disk, self.size = disk, size
        self.state = 'idle'
        self.app = False
        self.rca = 0x1234
        self.blocklen = 512
        self.reads = []
        self.commands = []
        self.width = 1

    def snapshot(self):
        """Every field that changes the answer to the next command, plus digest-bound histories."""
        return dict(state=self.state, app=self.app, rca=self.rca, blocklen=self.blocklen, width=self.width,
                    size=self.size, backing=getattr(self.disk, 'identity', None) or type(self.disk).__name__,
                    commands=len(self.commands), commands_sha256=digest(self.commands),
                    reads=len(self.reads), reads_sha256=digest(self.reads))

    def cid(self):
        raw = bytes([0x00, 0x41, 0x54]) + b'ATMEMU' [:5] + bytes([0x10, 0, 0, 0, 1, 0x01, 0x6a])
        return int.from_bytes(raw + bytes([(crc7(raw) << 1) | 1]), 'big')

    def csd(self):
        c_size = self.size // (512 * 1024) - 1
        v = 1 << 126                                  # CSD_STRUCTURE = 1 (version 2.0)
        v |= 0x0e << 112                               # TAAC
        v |= 0x32 << 96                                # TRAN_SPEED 25 MHz
        v |= 0x5b5 << 84                               # CCC
        v |= 9 << 80                                   # READ_BL_LEN 512
        v |= c_size << 48
        v |= 1 << 46 | 0x7f << 39 | 2 << 26 | 9 << 22  # ERASE_BLK_EN, SECTOR_SIZE, R2W, WRITE_BL_LEN
        raw = v.to_bytes(16, 'big')[:15]
        return int.from_bytes(raw + bytes([(crc7(raw) << 1) | 1]), 'big')

    def status(self):
        states = dict(idle=0, ready=1, ident=2, stby=3, tran=4, data=5)
        return states[self.state] << 9 | 1 << 8 | (1 << 5 if self.app else 0)

    def command(self, index, arg, data_read):
        """Return (response kind, value, data bytes or None)."""
        app, self.app = self.app, False
        self.commands.append([index, arg, app])
        if app and index not in (41, 6, 51, 13):
            raise Unmodeled(f'unmodeled SD application command {index}')
        if app:
            if index == 41:
                if self.state == 'idle':
                    self.state = 'ready'
                return 'r3', 0x80000000 | 0x40000000 | 0xff8000, None
            if index == 6:
                self.width = 4 if arg & 3 == 2 else 1
                return 'r1', self.status(), None
            if index == 51:
                return 'r1', self.status(), bytes([0x02, 0x35, 0x80, 0, 0, 0, 0, 0])
            if index == 13:
                return 'r1', self.status(), bytes(64)
        if index == 0:
            self.state = 'idle'
            return 'none', 0, None
        if index == 8:
            return 'r7', arg & 0xfff, None
        if index == 55:
            self.app = True
            return 'r1', self.status() | 1 << 5, None
        if index == 2:
            self.state = 'ident'
            return 'r2', self.cid(), None
        if index == 3:
            self.state = 'stby'
            return 'r6', self.rca << 16 | 0x0500, None
        if index == 9:
            return 'r2', self.csd(), None
        if index == 10:
            return 'r2', self.cid(), None
        if index == 7:
            self.state = 'tran' if arg >> 16 == self.rca else 'stby'
            return 'r1', self.status(), None
        if index == 13:
            return 'r1', self.status(), None
        if index == 16:
            self.blocklen = arg
            return 'r1', self.status(), None
        if index == 6:
            # Switch status: group 1 supports default and high speed, current function as requested.
            data = bytearray(64)
            data[0:2] = (100).to_bytes(2, 'big')
            data[12:14] = (0x8003).to_bytes(2, 'big')
            data[16] = (arg & 0xf) if arg & 0xf != 0xf else 0
            return 'r1', self.status(), bytes(data)
        if index in (17, 18):
            return 'r1', self.status(), 'read'
        if index == 12:
            return 'r1b', self.status(), None
        raise Unmodeled(f'unmodeled SD command {index}')

    def read_blocks(self, block, count):
        start = block * 512
        if start + count * 512 > self.size:
            raise Unmodeled('SD read beyond card capacity')
        data = self.disk.sectors(block, count)
        self.reads.append(dict(lba=block, blocks=count, sha256=hashlib.sha256(data).hexdigest()))
        return data


class OwlSdHost:
    """SD host controller and its DMA consumer on channel 0."""

    # Values returned by a read that precedes any store. Declared hypotheses:
    # the vendor driver only read-modify-writes these, keeping delay fields.
    RESET_HYPOTHESIS = {SD_EN: 0, SD_CTL: 0}

    def __init__(self, slot, base, card=None):
        self.slot, self.base, self.card = slot, base, card
        self.regs = {}
        self.hypothesis_reads = []
        self.state_value = SD_STATE_DAT0S
        self.transfers = []
        self.pending_dma = None

    def owns(self, address):
        return self.base <= address < self.base + 0x38

    def snapshot(self):
        return dict(slot=self.slot, base=self.base, regs={hex(k): v for k, v in sorted(self.regs.items())},
                    state=self.state_value, transfers=len(self.transfers),
                    transfers_sha256=hashlib.sha256(json.dumps(self.transfers).encode()).hexdigest(),
                    hypothesis_reads=list(self.hypothesis_reads), pending_dma=self.pending_dma,
                    card=None if self.card is None else self.card.snapshot())

    def read(self, address):
        offset = address - self.base
        if offset == SD_STATE:
            return self.state_value
        if offset in self.regs:
            return self.regs[offset]
        if offset in self.RESET_HYPOTHESIS:
            self.hypothesis_reads.append(offset)
            return self.RESET_HYPOTHESIS[offset]
        raise Unmodeled('SD host register read before any write', address)

    def write(self, address, value, dma):
        offset = address - self.base
        if offset == SD_CTL and value & SD_CTL_TS:
            self.regs[offset] = value
            self._start(value, dma)
            return
        if offset in (SD_EN, SD_CTL, SD_CMD, SD_ARG, SD_BLK_SIZE, SD_BLK_NUM, SD_BUF_SIZE):
            self.regs[offset] = value
            return
        if offset == SD_STATE:
            self.state_value &= ~value | SD_STATE_DAT0S
            return
        raise Unmodeled('unmodeled SD host register write', address)

    def _respond(self, kind, value, index):
        if kind == 'r2':
            for i in range(4):
                self.regs[SD_RSPBUF[i]] = (value >> (32 * i)) & 0xffffffff
            return
        frame = (index & 0x3f) << 40 | (value & 0xffffffff) << 8
        if kind == 'r3':
            frame = 0x3f << 40 | (value & 0xffffffff) << 8 | 0xff
        else:
            raw = frame.to_bytes(6, 'big')[:5]
            frame |= crc7(raw) << 1 | 1
        self.regs[SD_RSPBUF[0]] = frame & 0xffffffff
        self.regs[SD_RSPBUF[1]] = frame >> 32

    def _start(self, ctl, dma):
        mode = ctl & 0xf
        index, arg = self.regs.get(SD_CMD, 0), self.regs.get(SD_ARG, 0)
        row = dict(ctl=ctl, mode=mode, cmd=index, arg=arg)
        self.transfers.append(row)
        self.state_value = SD_STATE_DAT0S
        if mode == 8:                                   # 80 initialization clocks
            row['result'] = 'init-clocks'
        elif self.card is None:
            row['result'] = 'no-card'
            if mode:
                self.state_value |= SD_STATE_CLNR
        else:
            kind, value, data = self.card.command(index, arg, mode == 4)
            row['response'] = kind
            if kind != 'none':
                self._respond(kind, value, index)
            if mode == 5:
                raise Unmodeled('SD write data transfer requested; backing image is read-only')
            if mode == 4:
                blocks, size = self.regs.get(SD_BLK_NUM, 0), self.regs.get(SD_BLK_SIZE, 0)
                if data == 'read':
                    if size != 512:
                        raise Unmodeled('SD block read with non-512 block size')
                    data = self.card.read_blocks(arg, blocks)
                elif data is None or len(data) != blocks * size:
                    raise Unmodeled('SD data command length differs from block registers')
                row.update(blocks=blocks, blocksize=size)
                dma.complete(self, data, row)
        self.regs[SD_CTL] = ctl & ~SD_CTL_TS


class OwlDma:
    """DMA channel 0 as configured by the MMC driver: FIFO->memory only."""

    RESET_HYPOTHESIS = {DMA_START: 0}  # stop_dma() read-modify-writes the start bit

    def __init__(self, write_memory):
        self.regs = {}
        self.hypothesis_reads = []
        self.write_memory = write_memory
        self.transfers = []

    def owns(self, address):
        return DMA_BASE <= address < DMA_BASE + 0x50

    def snapshot(self):
        return dict(regs={hex(k): v for k, v in sorted(self.regs.items())}, transfers=len(self.transfers),
                    transfers_sha256=hashlib.sha256(json.dumps(self.transfers).encode()).hexdigest(),
                    hypothesis_reads=list(self.hypothesis_reads))

    def read(self, address):
        offset = address - DMA_BASE
        if offset in self.regs:
            return self.regs[offset]
        if offset in self.RESET_HYPOTHESIS:
            self.hypothesis_reads.append(offset)
            return self.RESET_HYPOTHESIS[offset]
        raise Unmodeled('DMA register read before any write', address)

    def write(self, address, value):
        offset = address - DMA_BASE
        if offset not in (DMA_MODE, DMA_SRC, DMA_DST, DMA_FRAME_LEN, DMA_FRAME_CNT, DMA_START):
            raise Unmodeled('unmodeled DMA register write', address)
        self.regs[offset] = value

    def complete(self, host, data, row):
        r = self.regs
        if not r.get(DMA_START, 0) & DMA_DSE:
            raise Unmodeled('SD data transfer without a started DMA channel')
        if (r.get(DMA_MODE), r.get(DMA_SRC)) != (READ_DMA_MODES.get(host.slot), host.base + SD_DAT):
            raise Unmodeled('DMA channel is not configured as this controller FIFO-to-memory read')
        if r.get(DMA_FRAME_LEN, 0) * r.get(DMA_FRAME_CNT, 0) != len(data):
            raise Unmodeled('DMA frame geometry differs from the SD transfer length')
        destination = r[DMA_DST]
        self.write_memory(destination, data)
        self.transfers.append(dict(slot=host.slot, destination=destination, length=len(data),
                                   sha256=hashlib.sha256(data).hexdigest(), cmd=row['cmd'], arg=row['arg']))
        row['dma_destination'] = destination
        r[DMA_START] &= ~DMA_DSE


class SpsPowerGate:
    """SPS_PG_CTL at 0xb01b0100 (vendor actions_reg_atm7059.h).

    The vendor display driver (drivers/video/owl_dss.c) sets bit 9 (PWR_DS)
    and polls bit 13 ("DS ACK"). Only that documented pair is modeled: the
    acknowledge bit follows the power bit after a store. Other bits behave as
    a register file. The value before the first store is a declared reset
    hypothesis.
    """
    address = 0xb01b0100
    PAIRS = {9: 13}

    def __init__(self, reset=0):
        self.value = reset
        self.reset = reset
        self.writes = []

    def owns(self, address):
        return address == self.address

    def snapshot(self):
        return dict(value=self.value, reset_hypothesis=self.reset, writes=list(self.writes))

    def read(self, address):
        return self.value

    def write(self, address, value):
        for power, ack in self.PAIRS.items():
            value = value | (1 << ack) if value & (1 << power) else value & ~(1 << ack)
        self.value = value & 0xffffffff
        self.writes.append(self.value)
