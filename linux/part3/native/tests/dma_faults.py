#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Execute the candidate DMA IRQ and stop functions against W1C registers."""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile


def function(source, name):
    match = re.search(rf"^static [^\n]+ {name}\(", source, re.M)
    if not match:
        raise ValueError(f"{name} is missing from the patched driver")
    return source[match.start():source.index("\n}", match.end()) + 2]


FIXTURE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

typedef uint32_t u32;
typedef int irqreturn_t;
#define BIT(n) (1u << (n))
#define OWL_DMAX_START 1
#define OWL_DMAX_INT_CTL 2
#define OWL_DMAX_INT_STATUS 3
#define OWL_DMA_IRQ_EN0 4
#define OWL_DMA_IRQ_PD0 5
#define OWL_DMA_IDLE_STAT 6
#define OWL_DMA_INTSTAT_BLOCK BIT(0)
#define OWL_DMA_INTSTAT_SUPER_BLOCK BIT(1)
#define OWL_DMA_INTSTAT_ERRORS (BIT(5) | BIT(6))
#define OWL_DMA_INTSTAT_ALL 0x7f
#define ATM7039S_DMA 1
#define IRQ_HANDLED 1
#define IRQ_NONE 0
#define DMA_TRANS_ABORTED 3
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define dev_err(...) ((void)0)
#define spin_lock(l) ((void)(l))
#define spin_unlock(l) ((void)(l))
#define spin_lock_irqsave(l, f) ((void)(l), (f) = 0)
#define spin_unlock_irqrestore(l, f) ((void)(l), (void)(f))
#define readl_poll_timeout_atomic(addr, v, cond, delay, time) \
	((v) = *(addr), (void)(delay), (void)(time), (cond) ? 0 : -110)

struct virt_dma_desc {
	struct { int cookie; } tx;
	struct { int result; unsigned int residue; } tx_result;
};
struct owl_dma_txd { struct virt_dma_desc vd; bool cyclic; };
struct owl_dma_vchan {
	struct { int lock; struct virt_dma_desc *cyclic; } vc;
	struct owl_dma_txd *txd;
	struct owl_dma_pchan *pchan;
	int failed_cookie;
	u32 failed_residue;
};
struct owl_dma_pchan { u32 id; struct owl_dma_vchan *vchan; u32 regs[4]; };
struct owl_dma {
	struct { void *dev; } dma;
	int lock, nr_pchans, devid;
	struct owl_dma_pchan *pchans;
	u32 *base;
	bool unsafe;
};
static int periods, completed;
static u32 inject_on_ack;
static u32 dma_readl(struct owl_dma *d, int reg) { return d->base[reg]; }
static void dma_writel(struct owl_dma *d, int reg, u32 val) { d->base[reg] &= ~val; }
static void dma_update(struct owl_dma *d, int reg, u32 val, bool enable)
{
	d->base[reg] = enable ? d->base[reg] | val : d->base[reg] & ~val;
}
static u32 pchan_readl(struct owl_dma_pchan *p, int reg) { return p->regs[reg]; }
static void pchan_writel(struct owl_dma_pchan *p, int reg, u32 val)
{
	if (reg == OWL_DMAX_INT_STATUS) {
		p->regs[reg] = (p->regs[reg] & ~val) | inject_on_ack;
		inject_on_ack = 0;
	} else {
		p->regs[reg] = val;
	}
}
static void owl_dma_clear_pchan_status(struct owl_dma *d, struct owl_dma_pchan *p)
{
	(void)d;
	pchan_writel(p, OWL_DMAX_INT_STATUS, OWL_DMA_INTSTAT_ALL);
}
static u32 owl_dma_getbytes_chan(struct owl_dma_vchan *v) { assert(v->txd); return 109; }
#define vchan_cyclic_callback(vd) ((void)(vd), periods++)
#define vchan_cookie_complete(vd) ((void)(vd), completed++)
#define vchan_next_desc(vc) ((void)(vc), false)
#define owl_dma_phy_alloc_and_start(v) ((void)(v))
"""

CONTROLS = r"""
int main(void)
{
	const u32 done = OWL_DMA_INTSTAT_SUPER_BLOCK, period = OWL_DMA_INTSTAT_BLOCK;
	const u32 errors[] = { BIT(5), BIT(6) };
	for (int test = 0; test < 9; test++) {
		u32 global[8] = { [OWL_DMA_IRQ_EN0] = 1, [OWL_DMA_IRQ_PD0] = 1,
				  [OWL_DMA_IDLE_STAT] = test != 5 };
		struct owl_dma_txd tx = { .vd = { .tx.cookie = 41 }, .cyclic = test >= 7 };
		struct owl_dma_pchan p = { .regs = { [OWL_DMAX_START] = 1,
			[OWL_DMAX_INT_CTL] = done | period | OWL_DMA_INTSTAT_ERRORS } };
		struct owl_dma_vchan v = { .pchan = &p, .txd = &tx };
		struct owl_dma d = { .pchans = &p, .nr_pchans = 1, .base = global,
				     .devid = ATM7039S_DMA };
		p.vchan = &v;
		completed = periods = inject_on_ack = 0;
		p.regs[OWL_DMAX_INT_STATUS] = (u32[]){ done, errors[0], done | errors[1],
			0, done, done | errors[0], done, period, period | errors[0] }[test];
		if (test == 4 || test == 7)
			global[OWL_DMA_IRQ_PD0] = 0;
		if (test == 6)
			inject_on_ack = errors[1];

		atm7039s_dma_interrupt(0, &d);
		if (test == 3) {
			assert(!completed && !periods && v.txd == &tx && !v.failed_cookie);
		} else if (test == 5) {
			assert(d.unsafe && !completed && !periods);
			assert(v.txd == &tx && p.vchan == &v && v.failed_cookie == 41);
		} else if (test == 7) {
			for (int i = 0; i < 3; i++) {
				p.regs[OWL_DMAX_INT_STATUS] = period;
				atm7039s_dma_interrupt(0, &d);
			}
			assert(periods == 4 && !completed && v.txd == &tx);
			/* Confirmed stop clears channel ownership and the IRQ source. */
			assert(!owl_dma_terminate_pchan(&d, &p, NULL));
			atm7039s_dma_interrupt(0, &d);
			assert(periods == 4 && !p.vchan && !p.regs[OWL_DMAX_START]);
		} else {
			const bool fault = test == 1 || test == 2 || test == 6 || test == 8;
			assert(completed == 1 && !periods && !v.txd && !p.vchan);
			assert((tx.vd.tx_result.result == DMA_TRANS_ABORTED) == fault);
			assert(v.failed_cookie == (fault ? 41 : 0));
			assert(v.failed_residue == (fault ? 109u : 0u));
		}
	}
	return 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linux-src", type=Path, required=True)
    args = parser.parse_args()
    source = (args.linux_src / "drivers/dma/owl-dma.c").read_text()
    with tempfile.TemporaryDirectory(prefix="atm-dma-") as tmp:
        path = Path(tmp) / "dma.c"
        binary = path.with_suffix("")
        path.write_text("\n".join((FIXTURE, function(source, "owl_dma_terminate_pchan"),
                                   function(source, "atm7039s_dma_interrupt"), CONTROLS)))
        subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                        "-Wno-unused-parameter", str(path), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)
    print("DMA: nine IRQ/containment controls passed (actual C functions, synthetic MMIO)")


if __name__ == "__main__":
    main()
