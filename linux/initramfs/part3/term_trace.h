/* SPDX-License-Identifier: (GPL-2.0+ OR MIT) */
/* Linux L0 only. Observation of the pinned diag-2 object through its Linux access primitives. */
#ifndef ATM7039S_L0_TERM_TRACE_H
#define ATM7039S_L0_TERM_TRACE_H

enum { TRACE_CAP = 112, TRACE_OPS = 3, TRACE_NA = 0xffffffffu };
enum { PH_IDENTITY = 1, PH_POWER, PH_CTL1, PH_CTL0, PH_UPDATE0, PH_UPDATE3, PH_FINAL };
enum { TX_COMMAND = 1, TX_ACCESS_ERROR = 2, TX_CLEANUP = 4, TX_PRE = 8, TX_DONE = 16,
       TX_CMD_RB = 32, TX_POLL = 64, TX_CLOCK_BEGIN = 128, TX_CLOCK_END = 256 };
enum { OP_UNATTEMPTED, OP_INITIAL_READ, OP_WRITE, OP_READBACK, OP_UNCHANGED, OP_MODIFIED,
       OP_PRESERVED, OP_VERIFIED, OP_FINAL_SENT, OP_FINAL_ALREADY_CLEAR };

struct trace_xfer {
	u32 phase, flags, tx_count, rx_count;
	u32 tx, rx, cmd, cmd_rb;
	u32 fifo_pre, stat_pre, fifo_first, fifo_last;
	u32 cmd_done, stat_done, polls, begin_us, end_us, fault_addr;
};

struct trace_op {
	u32 reg, mask, requested, first, count, rc, classification, before, expected, observed;
};

struct trace_gate {
	u32 phase, count, valid, gate, ctl, div;
};

static struct trace_xfer trace_xfers[TRACE_CAP];
static struct trace_op trace_ops[TRACE_OPS];
static struct trace_gate trace_gates[PH_FINAL + 1];
static struct trace_xfer *trace_current;
static u32 trace_phase, trace_count, trace_dropped, trace_issued;
static const char *trace_reason;
static char l0_klog[16384];
static u32 l0_klog_n, l0_klog_state;       /* 0 unavailable, 1 complete in retained ring, 2 truncated */
static char l0_up[3][16];
static long l0_irq[3];

static u32 raw_read32(u32 addr);
static void raw_i2c_write32(u32 addr, u32 value);

static int trace_time(u32 *value)
{
	struct { long long sec, ns; } t;

	if (my_syscall2(__NR_clock_gettime64, CLOCK_MONOTONIC, &t) < 0)
		return 0;
	*value = (u32)t.sec * 1000000u + (u32)t.ns / 1000u;
	return 1;
}

static void trace_finish(void)
{
	struct trace_xfer *x = trace_current;

	if (!x)
		return;
	if (!(x->flags & TX_CLOCK_END) && trace_time(&x->end_us))
		x->flags |= TX_CLOCK_END;
	trace_current = NULL;
}

static void trace_begin(u32 phase)
{
	trace_finish();
	trace_phase = phase;
}

static void trace_gate(unsigned field, int status, u32 value)
{
	struct trace_gate *g = &trace_gates[trace_phase];

	if (!trace_phase)
		return;
	if (!field) {
		g->phase = trace_phase;
		g->count++;
		g->valid = 0;
	}
	if (status != ST_OK)
		return;
	g->valid |= 1u << field;
	if (!field)
		g->gate = value;
	else if (field == 1)
		g->ctl = value;
	else
		g->div = value;
}

static int trace_snapshot_allowed(const struct trace_xfer *x, u32 cmd)
{
	/* The final write can remove the bus and the CPU. Keep its original MMIO sequence. */
	return x->phase != PH_FINAL || cmd != 0x8d05;
}

static void trace_write32(u32 address, u32 value)
{
	struct trace_xfer *x;
	const u32 off = address - I2C1;

	if (trace_phase && off == 0) {
		trace_finish();
		if (trace_count == TRACE_CAP) {
			trace_dropped++;
		} else {
			trace_current = &trace_xfers[trace_count++];
			trace_current->phase = trace_phase;
		}
	}
	x = trace_current;
	if (x && !probe_fault.kind && off == 0x18) {
		if (trace_snapshot_allowed(x, value)) {
			x->fifo_pre = raw_read32(I2C1 + 0x20);
			x->stat_pre = raw_read32(I2C1 + 0x08);
			if (!probe_fault.kind)
				x->flags |= TX_PRE;
			/* Observation status cannot replace the result of the original access. */
			probe_fault.kind = 0;
		}
		if (trace_time(&x->begin_us))
			x->flags |= TX_CLOCK_BEGIN;
	}
	raw_i2c_write32(address, value);
	if (!x)
		return;
	if (probe_fault.kind) {
		if (!(x->flags & TX_ACCESS_ERROR))
			x->fault_addr = address;
		x->flags |= TX_ACCESS_ERROR;
		return;
	}
	if (off == 0x10 && x->tx_count < 4) {
		x->tx = (x->tx << 8) | (value & 0xffu);
		x->tx_count++;
	}
	if (off == 0x18) {
		x->cmd = value;
		x->flags |= TX_COMMAND;
		if (x->phase == PH_FINAL && value == 0x8d05)
			trace_issued = 1; /* CPU store observed, physical acceptance still unknown */
	}
	if (off == 0x1c)
		x->flags |= TX_CLEANUP;
}

static u32 trace_read32(u32 address)
{
	u32 value = raw_read32(address);
	struct trace_xfer *x = trace_current;
	const u32 off = address - I2C1;

	if (!x)
		return value;
	if (probe_fault.kind) {
		if (!(x->flags & TX_ACCESS_ERROR))
			x->fault_addr = address;
		x->flags |= TX_ACCESS_ERROR;
		return value;
	}
	if (off == 0x18 && !(x->flags & TX_CMD_RB)) {
		x->cmd_rb = value;
		x->flags |= TX_CMD_RB;
	}
	if (off == 0x14 && x->rx_count < 2) {
		x->rx = (x->rx << 8) | (value & 0xffu);
		x->rx_count++;
	}
	if (off == 0x20 && !(x->flags & TX_CLEANUP)) {
		if (!x->polls)
			x->fifo_first = value;
		x->polls++;
		x->fifo_last = value;
		x->flags |= TX_POLL;
		if (value & 3u) {
			if (trace_snapshot_allowed(x, x->cmd)) {
				x->cmd_done = raw_read32(I2C1 + 0x18);
				x->stat_done = raw_read32(I2C1 + 0x08);
				if (!probe_fault.kind)
					x->flags |= TX_DONE;
				probe_fault.kind = 0;
			}
			if (trace_time(&x->end_us))
				x->flags |= TX_CLOCK_END;
		}
	}
	return value;
}

static int trace_write_verified(unsigned index, u8 reg, u16 mask, u16 value, u16 *before, u16 *after)
{
	struct trace_op *op = &trace_ops[index];
	u32 first = trace_count;
	int rc = pmic_write_verified(reg, mask, value, before, after);

	trace_finish();
	*op = (struct trace_op){ reg, mask, value, first, trace_count - first, (u32)rc,
				 OP_INITIAL_READ, TRACE_NA, TRACE_NA, TRACE_NA };
	if (op->count == 0 || trace_xfers[first].rx_count != 2 || (trace_xfers[first].flags & TX_ACCESS_ERROR))
		return rc;
	op->before = *before;
	op->expected = (op->before & ~mask) | (value & mask);
	if (reg == 1) {
		op->classification = rc != ST_OK ? OP_WRITE :
			(op->before == op->expected ? OP_FINAL_ALREADY_CLEAR : OP_FINAL_SENT);
		return rc;
	}
	u32 write_needed = op->before != op->expected;
	if (rc != ST_OK && write_needed && op->count == 2) {
		op->classification = OP_WRITE;
		return rc;
	}
	op->classification = OP_READBACK;
	if ((rc != ST_OK && rc != ST_INVALID) || op->count != 2 + write_needed)
		return rc;
	op->observed = *after;
	if (rc == ST_OK)
		op->classification = OP_VERIFIED;
	else if (op->observed == op->before)
		op->classification = OP_UNCHANGED;
	else if ((op->observed ^ op->before) & ~mask)
		op->classification = OP_PRESERVED;
	else
		op->classification = OP_MODIFIED;
	return rc;
}

static void l0_capture_klog(void)
{
	/* READ_ALL returns the tail if the buffer is short. SIZE_UNREAD is a conservative
	 * bound because /init has not consumed the syslog cursor. Overflow of the kernel
	 * ring prior to CP9 cannot be established through this interface. */
	long unread = my_syscall3(__NR_syslog, 9, 0, 0);
	long n = my_syscall3(__NR_syslog, 3, l0_klog, sizeof(l0_klog));

	if (n > 0 && n <= (long)sizeof(l0_klog)) {
		l0_klog_n = (u32)n;
		l0_klog_state = n == (long)sizeof(l0_klog) || unread > n ? 2 : 1;
	}
}

#endif
