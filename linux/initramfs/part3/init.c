// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * ATM7039S PR #12 part 3 initramfs /init: profiles L0/L1 (0), L0-DEV (1) and L2 (2).
 *
 * NOT APPROVED FOR PHYSICAL EXECUTION without the separate owner approval of a specific build (Part 4).
 *
 * Static nolibc program of the pinned Linux tree (as Part 2), linked with three objects compiled from the diag-2
 * sources UNCHANGED: pmic.c (the physically demonstrated I2C1/ATC2603C transport and verified write), lib.c (CRC-32,
 * SHA-256, mem*) and, for L2, export.c + the vendored QR encoder (optical frame protocol v1). This file supplies the
 * Linux-side primitives those objects call (probe_read32, i2c_write32, hw_read, timer_now, fb_rect ...).
 *
 * Sequence (both profiles):  CP9 userspace entered -> report (identities, CPU, memory, interrupts, timer) -> timer
 * progression check -> heartbeat -> [L2: record validation, S3/S4 observations, export, CP10] -> CP11 termination.
 * L0-DEV instead displays the completion state and sleeps. It has no register or termination backend.
 *
 * Hardware access (linux/initramfs/part3/linux-measurements.json): only through O_SYNC /dev/mem mappings of the
 * pages containing allowlisted registers, 32-bit aligned; every address is checked against the allowlist before
 * the access (a refused address is recorded, never accessed). Driver-owned blocks (GIC, Owl timer) are never read.
 * The PMIC is reached only through the diag-2 transport; the only PMIC writes are the three termination rows.
 *
 * Backends: "atm7039s" when /proc/device-tree/compatible names the original RG35XX and ATM7039S; otherwise "SIMULATED" (generic ARM
 * emulation): the same transport code runs against an in-process model of the I2C1 controller and PMIC register
 * file, and the result is labelled SIMULATED everywhere. A simulated power-down is never reported as a power-off.
 */
#include "nolibc.h"

#ifndef ATM_BUILD_ID
#error "ATM_BUILD_ID must be defined by tools/part3_build.py"
#endif
#ifndef ATM_PROFILE
#error "ATM_PROFILE must be defined (0 = L0/L1, 1 = L0-DEV, 2 = L2)"
#endif
#if ATM_PROFILE == 1
#ifdef ATM_L0_DIAG
#error "L0-DEV cannot include shutdown diagnostics"
#endif
#define PROFILE_NAME "L0-DEV"
#else
#include "init_meas.h"
#endif

#if defined(ATM_L0_DIAG)
#define PROFILE_NAME "L0"
#elif ATM_PROFILE != 1
#define PROFILE_NAME (ATM_PROFILE == 2 ? "L2" : "L0/L1")
#endif

#define HEARTBEATS 3
#define HEARTBEAT_SECONDS 10
#define TERMINATION_COUNTDOWN 10
#define POWER_RELEASE_MS 10000u
#define POWER_SAMPLE_MS 100u
#define POWER_KEY_DOWN 0x8000u
#define CP_COLOUR 0xff00c000u
#define FBIOGET_VSCREENINFO 0x4600
#define FBIOGET_FSCREENINFO 0x4602
#define KDSETMODE 0x4B3A
#define CLOCK_MONOTONIC 1

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;

#if ATM_PROFILE != 1
/* ------------------------------------------------------------------------------------- shared with diag-2 */
struct probe_fault { volatile u32 kind, pc, fsr, far; };
volatile struct probe_fault probe_fault;
u32 timer_source = 1;              /* pmic.c bounds its polls with elapsed_ms() when this is 1 */
_Bool timer_verified = 1;
extern _Bool pmic_identity_ok;          /* defined by pmic.c */
int pmic_read(u8 reg, u16 *value);
int pmic_write_verified(u8 reg, u16 mask, u16 value, u16 *before, u16 *after);
_Bool pmic_bus_ready(void);
u32 crc32(u32 crc, const void *data, unsigned int n);
struct sha256 { u32 h[8]; u8 buf[64]; u64 len; u32 used; };
void sha256_init(struct sha256 *s);
void sha256_update(struct sha256 *s, const void *data, unsigned int n);
void sha256_final(struct sha256 *s, u8 out[32]);
enum { ST_OK = 0, ST_DABORT = 2, ST_SKIP_GATE = 3, ST_TIMEOUT = 5, ST_NACK = 6, ST_INVALID = 7,
       ST_UNSAFE = 11, ST_UNSUPPORTED = 12, ST_NOT_ATTEMPTED = 13 };
#endif

/* --------------------------------------------------------------------------------------------- output */
static void out(const char *s) { write(1, s, strlen(s)); }

static char *u2s(char *b, u32 v, u32 base, int width)
{
	char t[24];
	int i = 0;

	do {
		t[i++] = "0123456789abcdef"[v % base];
		v /= base;
	} while (v && i < 22);
	while (i < width)
		t[i++] = '0';
	while (i)
		*b++ = t[--i];
	*b = 0;
	return b;
}

static void out_u(u32 v) { char b[24]; u2s(b, v, 10, 0); out(b); }
static __attribute__((unused)) void out_x(u32 v, int w) { char b[24]; out("0x"); u2s(b, v, 16, w); out(b); }

/* CLOCK_MONOTONIC through clock_gettime64 (nolibc has no clock_gettime); 32-bit arithmetic only. */
static void mono(u32 *sec, u32 *nsec)
{
	struct { long long s, ns; } ts = { 0, 0 };

	my_syscall2(__NR_clock_gettime64, CLOCK_MONOTONIC, &ts);
	*sec = (u32)ts.s;
	*nsec = (u32)ts.ns;
}

static __attribute__((unused)) u64 now_ns(void) { u32 s, ns; mono(&s, &ns); return (u64)s * 1000000000u + ns; }
static u32 now_ms(void) { u32 s, ns; mono(&s, &ns); return s * 1000u + ns / 1000000u; }

#if ATM_PROFILE != 1
/* Device-tree compatibles are NUL-terminated strings, not a text search. */
static int is_original_rg35xx(const char *buf, int len)
{
	int board = 0, soc = 0;

	for (int start = 0, end = 0; end < len; end++) {
		if (buf[end])
			continue;
		if (end == start)
			return 0;
		board |= !strcmp(buf + start, "anbernic,rg35xx-atm7039s");
		soc |= !strcmp(buf + start, "actions,atm7039s");
		start = end + 1;
	}
	return len > 0 && !buf[len - 1] && board && soc;
}

#endif

static int slurp(const char *path, char *buf, int size)
{
	int fd = open(path, O_RDONLY), n = 0, r;

	if (fd < 0)
		return -1;
	r = 0;
	while (n < size - 1 && (r = read(fd, buf + n, size - 1 - n)) > 0)
		n += r;
	close(fd);
	buf[n] = 0;
	return r < 0 ? -1 : n;
}

static void show_file(const char *label, const char *path, int limit)
{
	static char buf[4096];
	int n = slurp(path, buf, limit < (int)sizeof(buf) ? limit : (int)sizeof(buf));

	out(label);
	out(": ");
	out(n < 0 ? "unavailable\n" : buf);
	if (n > 0 && buf[n - 1] != '\n')
		out("\n");
}

static void kmsg(const char *s)
{
	int fd = open("/dev/kmsg", O_WRONLY);

	if (fd >= 0) {
		write(fd, s, strlen(s));
		close(fd);
	}
}

/* -------------------------------------------------------------------------------------- framebuffer */
static volatile u32 *fb;
static u32 fb_w, fb_h, fb_stride_px;

static void fb_open(void)
{
	unsigned int var[40], fix[20];
	int fd = open("/dev/fb0", O_RDWR);

	if (fd < 0)
		return;
	if (!ioctl(fd, FBIOGET_VSCREENINFO, var) && !ioctl(fd, FBIOGET_FSCREENINFO, fix) && var[6] == 32) {
		void *p = (void *)my_syscall6(__NR_mmap2, 0, fix[11] * var[1], PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);

		if ((unsigned long)p < -4095UL) {
			fb = p;
			fb_w = var[0];
			fb_h = var[1];
			fb_stride_px = fix[11] / 4;
		}
	}
	close(fd);
}

void fb_rect(int x, int y, int w, int h, u32 colour)
{
	if (!fb)
		return;
	for (int j = 0; j < h; j++)
		for (int i = 0; i < w; i++)
			if ((u32)(x + i) < fb_w && (u32)(y + j) < fb_h)
				fb[(u32)(y + j) * fb_stride_px + (u32)(x + i)] = colour;
}

#include "font8x8_basic.h"
static __attribute__((unused)) void fb_text(int x, int y, const char *s, u32 fg, u32 bg, int sx, int sy)
{
	for (; *s; s++, x += 8 * sx) {
		const char *g = font8x8_basic[(unsigned char)*s < 128 ? (unsigned char)*s : '?'];

		for (int gy = 0; gy < 8; gy++)
			for (int gx = 0; gx < 8; gx++)
				fb_rect(x + gx * sx, y + gy * sy, sx, sy, (g[gy] >> gx) & 1 ? fg : bg);
	}
}

static void marker(int n, u32 word)
{
	fb_rect(16 * n, 0, 16, 16, CP_COLOUR);
	for (int b = 0; b < 32; b++)
		fb_rect(16 * n + b, 16, 1, 4, (word >> (31 - b)) & 1 ? 0xffffffffu : 0xff000000u);
}

static __attribute__((unused)) int graphics_mode(int on)
{
	int fd = open("/dev/tty0", O_RDWR);

	if (fd < 0)
		return 0;
	int rc = ioctl(fd, KDSETMODE, (void *)(long)(on ? 1 : 0));

	close(fd);
	return rc == 0;
}

#if ATM_PROFILE != 1
/* ------------------------------------------------------------------------------- register backends */
static int sim;                          /* 1: generic ARM emulation, in-process I2C1/PMIC model */
static volatile u32 *page_va[LM_PAGES];
static int page_state[LM_PAGES];         /* 0 not mapped, 1 mapped, -1 mapping refused */
static u32 refused_accesses;

static volatile u32 *phys_map(u32 phys, u32 len)
{
	int fd = open("/dev/mem", O_RDWR | O_SYNC);
	void *p;

	if (fd < 0)
		return 0;
	/* mmap2 takes a page offset: no signed off_t arithmetic for addresses >= 2 GiB */
	p = (void *)my_syscall6(__NR_mmap2, 0, len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, phys >> 12);
	close(fd);
	return (unsigned long)p >= -4095UL ? 0 : p;
}

static volatile u32 *reg_ptr(u32 address)
{
	for (int i = 0; i < LM_PAGES; i++) {
		if (LM_PAGE[i] == (address & ~0xfffu)) {
			if (!page_state[i]) {
				page_va[i] = phys_map(LM_PAGE[i], 0x1000);
				page_state[i] = page_va[i] ? 1 : -1;
			}
			return page_state[i] > 0 ? (volatile u32 *)((volatile u8 *)page_va[i] + (address & 0xfff)) : 0;
		}
	}
	return 0;
}

/* In-process model for the generic emulation only (stock U-Boot framing, ATC2603C register file). */
static u32 sim_fifostat, sim_tx[8], sim_ntx, sim_rx[4], sim_nrx, sim_rxpos;
static u16 sim_pmic[256];
static int sim_powered_off, sim_writes;

#ifdef ATM_L0_DIAG
/* These are injected model alternatives, never used for ATM7039S hardware. */
enum sim_fault {
	SIM_NORMAL, SIM_DROP_CTL3, SIM_DELAY_CTL3, SIM_STALE_RX, SIM_STICKY_CECB, SIM_PREMATURE_CECB,
	SIM_BUSY, SIM_LOST_CMD, SIM_NACK, SIM_NACK_WITH_CECB, SIM_READBACK_NACK, SIM_INITIAL_NACK,
	SIM_FIFO, SIM_PROTECTED_BITS, SIM_POWER_STAYS
};
static enum sim_fault sim_fault;
static u32 sim_exec, sim_reads_ctl3;
static u16 sim_ctl3_before, sim_ctl3_pending;
#endif

static void sim_init(void)
{
	sim_pmic[0xff] = 0x00ca;
	sim_pmic[0x00] = 0xe0df;
	sim_pmic[0x01] = 0x004f;
	sim_pmic[0x02] = 0x2680;
	sim_pmic[0x03] = 0x4080;
}

static u32 sim_read(u32 off)
{
#ifdef ATM_L0_DIAG
	if (off == 0x18)
		return sim_exec ? 0x8d05 : 0;
	if (off == 0x08)
		return sim_exec || (sim_fault == SIM_BUSY && sim_ntx == 4 && sim_tx[1] == 3) ? 0xd4 : 0x94;
	if (off == 0x20 && sim_fault == SIM_PREMATURE_CECB && sim_ntx == 4 && sim_tx[1] == 3)
		return sim_fifostat & ~1u;
#endif
	if (off == 0x20)
		return sim_fifostat;
	if (off == 0x14)
		return sim_rxpos < sim_nrx ? sim_rx[sim_rxpos++] : 0;
	if (off == 0x00)
		return 0x80;
	if (off == 0x04)
		return 0x10;
	return 0;
}

#ifdef ATM_L0_DIAG
static u32 sim_ctl3_read(u16 *value)
{
	sim_reads_ctl3++;
	if (sim_reads_ctl3 == 1 && sim_fault == SIM_INITIAL_NACK)
		return 2;
	if (sim_reads_ctl3 == 2) {
		if (sim_fault == SIM_READBACK_NACK)
			return 2;
		if (sim_fault == SIM_DELAY_CTL3)
			sim_pmic[3] = sim_ctl3_pending; /* Visible after bytes for this read were selected. */
		if (sim_fault == SIM_STALE_RX || sim_fault == SIM_FIFO)
			*value = sim_ctl3_before;
		if (sim_fault == SIM_FIFO)
			return 5;  /* Inject contradictory FIFO metadata alongside two bytes. */
	}
	return 0x201;
}

static u32 sim_ctl3_write(u16 value)
{
	sim_ctl3_before = sim_pmic[3];
	switch (sim_fault) {
	case SIM_DROP_CTL3:
		return 1;
	case SIM_DELAY_CTL3:
		sim_ctl3_pending = value;
		return 1;
	case SIM_STICKY_CECB:
	case SIM_PREMATURE_CECB:
		sim_exec = 1;
		return 1;
	case SIM_BUSY:
		sim_exec = 1;
		return 0;
	case SIM_LOST_CMD:
		return 0;
	case SIM_NACK:
		return 2;
	case SIM_NACK_WITH_CECB:
		return 3;
	case SIM_PROTECTED_BITS:
		sim_pmic[3] = value ^ 0x20u;
		return 1;
	default:
		sim_pmic[3] = value;
		return 1;
	}
}
#endif

static void sim_write(u32 off, u32 v)
{
#ifdef ATM_L0_DIAG
	if (off == 0x00 && sim_exec &&
	    (sim_fault == SIM_STICKY_CECB || sim_fault == SIM_PREMATURE_CECB))
		sim_exec = 0; /* Assumption: the next transfer aborts the unfinished command. */
#endif
	if (off == 0x10 && sim_ntx < 8)
		sim_tx[sim_ntx++] = v & 0xff;
	else if (off == 0x20)
		sim_fifostat &= ~v;
	else if (off == 0x1c)
		sim_ntx = sim_nrx = sim_rxpos = 0;
	else if (off == 0x18) {
		sim_fifostat &= ~3u;
		if (v == 0x8f35 && sim_ntx == 3 && sim_tx[0] == 0xca) {
			u16 r = sim_pmic[sim_tx[1]];

#ifdef ATM_L0_DIAG
			sim_fifostat = sim_tx[1] == 3 ? sim_ctl3_read(&r) : 0x201;
#else
			sim_fifostat |= 1;
#endif
			sim_rx[0] = r >> 8;
			sim_rx[1] = r & 0xff;
			sim_nrx = 2;
			sim_rxpos = 0;
		} else if (v == 0x8d05 && sim_ntx == 4 && sim_tx[0] == 0xca) {
			u8 reg = sim_tx[1];
			u16 value = (u16)(sim_tx[2] << 8 | sim_tx[3]);

			sim_writes++;
#ifdef ATM_L0_DIAG
			if (reg == 3)
				sim_fifostat = sim_ctl3_write(value);
			else
#endif
			{
				sim_pmic[reg] = value;
				sim_fifostat |= 1;
			}
			if (reg == 0x01 && !(sim_pmic[1] & 1))
#ifdef ATM_L0_DIAG
				sim_powered_off = sim_fault != SIM_POWER_STAYS;
#else
				sim_powered_off = 1;
#endif
		} else {
			sim_fifostat |= 3;
		}
		sim_ntx = 0;
	}
}

#define I2C1 0xb0174000u
static int i2c_reg(u32 a) { return a >= I2C1 && a < I2C1 + 0x28 && !(a & 3); }

static int allowlisted(u32 a)
{
	if (i2c_reg(a))
		return 1;
#if ATM_PROFILE == 2
	for (int i = 0; i < LM_COUNT; i++)
		if (LMEAS[i].address == a && LMEAS[i].access == LA_PASSIVE)
			return 1;
	return 0;
#else
	return a == LMEAS[LM_CMU_DEVCLKEN1].address;
#endif
}

#ifdef ATM_L0_DIAG
#include "term_trace.h"
#define READ_PRIMITIVE raw_read32
#define WRITE_PRIMITIVE raw_i2c_write32
#else
#define READ_PRIMITIVE probe_read32
#define WRITE_PRIMITIVE i2c_write32
#endif

#ifdef ATM_L0_DIAG
static
#endif
u32 READ_PRIMITIVE(u32 a)
{
	volatile u32 *p;

	if (!allowlisted(a)) {
		refused_accesses++;
		probe_fault.kind = 2;
		return 0;
	}
	if (sim)
		return i2c_reg(a) ? sim_read(a - I2C1) : (a == LMEAS[LM_CMU_DEVCLKEN1].address ? 0xffffffffu : 0);
	p = reg_ptr(a);
	if (!p) {
		probe_fault.kind = 2;
		return 0;
	}
	u32 v = *p;

	__sync_synchronize();
	return v;
}

static const u32 I2C_WRITABLE[] = { 0x00, 0x10, 0x18, 0x1c, 0x20, 0x24 };   /* diag-2 allowed_writes */

#ifdef ATM_L0_DIAG
static
#endif
void WRITE_PRIMITIVE(u32 a, u32 v)
{
	volatile u32 *p;
	int ok = 0;

	if (probe_fault.kind)
		return;
	for (unsigned i = 0; i < sizeof(I2C_WRITABLE) / 4; i++)
		ok |= a == I2C1 + I2C_WRITABLE[i];
	if (!ok) {
		refused_accesses++;
		probe_fault.kind = 2;
		return;
	}
	if (sim) {
		sim_write(a - I2C1, v);
		return;
	}
	p = reg_ptr(a);
	if (!p) {
		probe_fault.kind = 2;
		return;
	}
	*p = v;
	__sync_synchronize();
}

#ifdef ATM_L0_DIAG
u32 probe_read32(u32 address)
{
	return trace_phase ? trace_read32(address) : raw_read32(address);
}

void i2c_write32(u32 address, u32 value)
{
	if (trace_phase)
		trace_write32(address, value);
	else
		raw_i2c_write32(address, value);
}
#endif

u32 hw_read(int index, int *status)
{
	u32 v;

	if (index < 0 || index >= LM_COUNT || LMEAS[index].kind != LK_MMIO || LMEAS[index].access != LA_PASSIVE) {
		*status = ST_UNSAFE;
		return 0;
	}
	probe_fault.kind = 0;
	v = probe_read32(LMEAS[index].address);
	*status = probe_fault.kind ? ST_DABORT : ST_OK;
	return v;
}

void capture_record(int index, int status, int sample, u32 value) { (void)index; (void)status; (void)sample; (void)value; }
u32 timer_now(void) { u32 s, ns; mono(&s, &ns); return (s * 1000000u + ns / 1000u) * 24u; }  /* diag-2 unit */
u32 elapsed_ms(u32 since) { return (timer_now() - since) / 24000u; }
void diag_assert_fail(const char *file, int line) { out("assertion failed in "); out(file); out(" line "); out_u(line); out("\n"); for (;;) sleep(60); }

#endif

/* ------------------------------------------------------------------------------------------ report */
static long timer_irqs(void)
{
	static char buf[8192];
	char *line, *next;

	if (slurp("/proc/interrupts", buf, sizeof(buf)) < 0)
		return -1;
	for (line = buf; *line; line = next) {
		char *end, *name, *colon;

		next = strchr(line, '\n');
		if (next)
			*next++ = 0;
		else
			next = line + strlen(line);
		end = line + strlen(line);
		while (end > line && end[-1] == ' ')
			*--end = 0;
		name = strrchr(line, ' ');
		colon = strchr(line, ':');
		if (!name || !colon || name < colon)
			continue;
		name++;
		if (!strcmp(name, "owl-timer") || !strcmp(name, "gt"))
			return strtol(colon + 1, NULL, 10);
	}
	return -1;
}

static char kernel_build[24];

static void read_kernel_build(void)
{
	static char v[512];
	char *h;

	kernel_build[0] = 0;
	if (slurp("/proc/version", v, sizeof(v)) > 0 && (h = strchr(v, '#'))) {
		int i = 0;

		for (h++; *h && *h != ' ' && i < 20; h++)
			kernel_build[i++] = *h;
		kernel_build[i] = 0;
	}
}

/* ------------------------------------------------------------------------------- L2: record + export */
#if ATM_PROFILE == 2
#include "record.h"
#define EXPORT_CAP (96 * 1024)
static u8 exp_buf[EXPORT_CAP + 32];
static u32 exp_len, exp_sections;
static volatile u8 *rec;
static u32 rec_base = REC_BASE, rec_size = REC_SIZE;
static char obs[8192];
static u32 obs_len;
static u8 lxmm[12 * 2 * LM_COUNT];
static u32 lxmm_n;
static const char *record_state = "not read";

static void obs_add(const char *k, const char *v)
{
	u32 kl = strlen(k), vl = strlen(v);

	if (obs_len + kl + vl + 2 >= sizeof(obs))
		return;
	memcpy(obs + obs_len, k, kl);
	obs_len += kl;
	obs[obs_len++] = '=';
	for (u32 i = 0; i < vl; i++)
		obs[obs_len++] = v[i] == '\n' ? ';' : v[i];
	obs[obs_len++] = '\n';
}

static void obs_num(const char *k, u32 v) { char b[24]; u2s(b, v, 10, 0); obs_add(k, b); }

static void obs_file(const char *k, const char *path)
{
	static char b[1024];
	int n = slurp(path, b, sizeof(b));

	if (n < 0) {
		obs_add(k, "<unavailable>");
		return;
	}
	while (n > 0 && b[n - 1] == '\n')
		b[--n] = 0;
	obs_add(k, b);
}

static u32 be32(const u8 *p) { return (u32)p[0] << 24 | (u32)p[1] << 16 | (u32)p[2] << 8 | p[3]; }

/* Record address from Linux's own view of the device tree: the reserved-memory child named diag-record[@...];
 * without such a node the record is treated as absent (nothing is mapped). */
static int find_record(void)
{
	static char dirbuf[1024], path[160];
	static u8 b[16];
	int dfd = open("/proc/device-tree/reserved-memory", O_RDONLY | O_DIRECTORY), n, found = 0;

	if (dfd < 0) {
		obs_add("record.dt_node", "absent");
		return 0;
	}
	while (!found && (n = getdents64(dfd, (struct linux_dirent64 *)dirbuf, sizeof(dirbuf))) > 0) {
		for (int off = 0; off < n && !found;) {
			struct linux_dirent64 *d = (struct linux_dirent64 *)(dirbuf + off);

			if (!strncmp(d->d_name, "diag-record", 11) && strlen(d->d_name) < 100) {
				int fd;

				int pl = 0;

				for (const char *q = "/proc/device-tree/reserved-memory/"; *q; q++)
					path[pl++] = *q;
				for (const char *q = d->d_name; *q; q++)
					path[pl++] = *q;
				for (const char *q = "/reg"; *q; q++)
					path[pl++] = *q;
				path[pl] = 0;
				fd = open(path, O_RDONLY);
				if (fd >= 0) {
					if (read(fd, b, 8) == 8) {
						rec_base = be32(b);
						rec_size = be32(b + 4);
						found = 1;
					}
					close(fd);
				}
			}
			off += d->d_reclen;
		}
	}
	close(dfd);
	obs_add("record.dt_node", found ? "present" : "absent");
	return found;
}

static void wr32(volatile u8 *p, u32 v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }
static u32 rd32(const volatile u8 *p) { return p[0] | p[1] << 8 | p[2] << 16 | (u32)p[3] << 24; }

static int record_valid(void)
{
	static u8 h[REC_HDR + REC_SECTIONS * 16];

	if (!rec)
		return 0;
	for (u32 i = 0; i < sizeof(h); i++)
		h[i] = rec[i];
	if (memcmp(h, "A7DR", 4) || rd32(h + 4) != (REC_SCHEMA | REC_HDR << 16) || rd32(h + 8) != REC_SIZE)
		return 0;
	if (rd32(h + 52) != REC_DIR_OFF || (rd32(h + 56) & 0xffff) != REC_SECTIONS)
		return 0;
	return crc32(crc32(0, h, 60), h + REC_DIR_OFF, REC_SECTIONS * 16) == rd32(h + 60);
}

static void checkpoint_slot(u32 code, u32 status, u32 aux0)
{
	static u8 s[REC_CP_SLOT];
	long long t;

	if (!rec || !record_valid())
		return;
	for (u32 i = 0; i < REC_CP_SLOTS; i++) {
		volatile u8 *d = rec + REC_CP_OFF + i * REC_CP_SLOT;

		if (d[0] == CP_MARKER)
			continue;
		memset(s, 0, sizeof(s));
		s[1] = CP_WRITER_USER;
		s[2] = code & 0xff;
		s[3] = code >> 8;
		wr32(s + 4, status);
		wr32(s + 8, CP_TIME_MONO);
		t = now_ns();
		wr32(s + 12, (u32)t);
		wr32(s + 16, (u32)(t >> 32));
		wr32(s + 20, aux0);
		s[0] = CP_MARKER;
		wr32(s + 28, crc32(0, s, 28));
		for (u32 k = 1; k < REC_CP_SLOT; k++)
			d[k] = s[k];
		__sync_synchronize();
		d[0] = s[0];                          /* marker last */
		__sync_synchronize();
		return;
	}
}

static void lxmm_stage(int stage)
{
	for (int i = 0; i < LM_COUNT && lxmm_n < sizeof(lxmm) / 12; i++) {
		const struct lmeas *m = &LMEAS[i];
		u8 *r = lxmm + 12 * lxmm_n;
		int st;
		u32 v = 0;

		if (m->kind == LK_MMIO && m->access == LA_PASSIVE) {
			v = sim ? 0 : hw_read(i, &st);
			if (sim)
				st = ST_UNSUPPORTED;       /* no ATM7039S register exists on the generic machine */
		} else if (m->kind == LK_PMIC) {
			if (stage != 4)
				continue;
			u16 pv = 0;

			st = pmic_bus_ready() ? pmic_read((u8)m->pmic_reg, &pv) : ST_SKIP_GATE;
			v = pv;
		} else {
			if (stage != 3)
				continue;
			st = ST_UNSAFE;                    /* driver-owned: listed, never read */
		}
		r[0] = i;
		r[1] = i >> 8;
		r[2] = st;
		r[3] = stage;
		wr32(r + 4, v);
		wr32(r + 8, now_ms());
		lxmm_n++;
	}
}

static void exp_section(const char *type, const void *data, u32 n)
{
	if (exp_len + 12 + n + 3 > EXPORT_CAP)
		return;
	memcpy(exp_buf + exp_len, type, 4);
	wr32(exp_buf + exp_len + 4, n);
	wr32(exp_buf + exp_len + 8, crc32(0, data, n));
	memcpy(exp_buf + exp_len + 12, data, n);
	exp_len += 12 + ((n + 3) & ~3u);
	exp_sections++;
}

static void collect_observations(int stage)
{
	static char k[64];
	char *p = k;

	p = u2s(k, stage, 10, 0);
	(void)p;
	if (stage == 3) {
		obs_file("S3.kernel.version", "/proc/version");
		obs_file("S3.kernel.cmdline", "/proc/cmdline");
		obs_file("S3.clocksource", "/sys/devices/system/clocksource/clocksource0/current_clocksource");
		obs_file("S3.clockevent", "/sys/devices/system/clockevents/clockevent0/current_device");
		obs_file("S3.fb0.name", "/sys/class/graphics/fb0/name");
		obs_file("S3.consoles", "/proc/consoles");
		obs_file("S3.uptime", "/proc/uptime");
		obs_num("S3.monotonic_ms", now_ms());
		obs_num("S3.timer_irqs", (u32)timer_irqs());
	} else {
		obs_file("S4.uptime", "/proc/uptime");
		obs_num("S4.monotonic_ms", now_ms());
		obs_num("S4.timer_irqs", (u32)timer_irqs());
		obs_file("S4.meminfo", "/proc/meminfo");
	}
}

static char klog[16384];
static char bigbuf[16384];

static void build_export(u32 t_collect)
{
	static u8 recd[REC_FREE_OFF];
	int n;

	exp_len = 32;
	exp_sections = 0;
	if (rec) {
		for (u32 i = 0; i < REC_FREE_OFF; i++)
			recd[i] = rec[i];
		exp_section("RECD", recd, REC_FREE_OFF);
	}
	obs_num("collection_ms", now_ms() - t_collect);
	exp_section("OBSV", obs, obs_len);
	exp_section("LXMM", lxmm, lxmm_n * 12);
	n = my_syscall3(__NR_syslog, 3, klog, sizeof(klog));      /* SYSLOG_ACTION_READ_ALL (last 16 KiB) */
	if (n > 0)
		exp_section("KLOG", klog, n);
	n = slurp("/proc/iomem", bigbuf, sizeof(bigbuf));
	if (n > 0)
		exp_section("IOMM", bigbuf, n);
	{
		int fd = open("/sys/firmware/fdt", O_RDONLY), m = 0, r;

		if (fd >= 0) {
			while (m < (int)sizeof(bigbuf) && (r = read(fd, bigbuf + m, sizeof(bigbuf) - m)) > 0)
				m += r;
			close(fd);
			exp_section("FDT_", bigbuf, m);
		}
	}
	memcpy(exp_buf, "A7DX", 4);
	wr32(exp_buf + 4, 1 | 32 << 16);
	wr32(exp_buf + 8, exp_len);
	memset(exp_buf + 12, 0, 16);
	memcpy(exp_buf + 12, ATM_BUILD_ID, strlen(ATM_BUILD_ID) < 16 ? strlen(ATM_BUILD_ID) : 16);
	wr32(exp_buf + 28, exp_sections);
	{
		struct sha256 s;

		sha256_init(&s);
		sha256_update(&s, exp_buf, exp_len);
		sha256_final(&s, exp_buf + exp_len);
	}
}

/* export.c (diag-2, unchanged) */
#define EXPORT_QR_RIGHT (12 + (97 + 8) * 4)
u32 export_prepare(const u8 *capture, u32 len, u32 capture_id, const u8 sha[32], const char build_id[16],
		   u32 inventory_tag, u16 flags, int checkpoint, void (*progress)(u32 done, u32 total));
void export_draw(u32 index);

static void progress_cb(u32 done, u32 total) { (void)done; (void)total; }

static int run_export(void)
{
	static char b16[16];
	static char line[64];
	u32 frames, id = crc32(0, exp_buf, 32) ^ now_ms();
	u32 t0 = now_ms();

	memset(b16, 0, 16);
	memcpy(b16, ATM_BUILD_ID, strlen(ATM_BUILD_ID) < 16 ? strlen(ATM_BUILD_ID) : 16);
	frames = export_prepare(exp_buf, exp_len + 32, id, exp_buf + exp_len, b16, LM_INVENTORY_TAG, 0, 3, progress_cb);
	if (!frames || !fb) {
		out(frames ? "export: no framebuffer\n" : "export: payload too large\n");
		return 0;
	}
	out("export: ");
	out_u(frames);
	out(" QR frames x 3 cycles (about ");
	out_u(frames * 3 * 9 / 10 + 1);
	out(" s); film the screen\n");
	sleep(2);
	graphics_mode(1);
	for (int c = 0; c < 3; c++) {
		for (u32 f = 0; f < frames; f++) {
			int x = EXPORT_QR_RIGHT + 8;
			char *p;

			if (!f)
				fb_rect(0, 0, fb_w, fb_h, 0xff000000u);
			fb_rect(0, 0, fb_w, 24, 0xff2050d0u);
			fb_text(8, 4, "L2 LINUX EXPORT: FILM ALL QR FRAMES", 0xffffffffu, 0xff2050d0u, 1, 2);
			export_draw(f);
			fb_rect(x, 40, fb_w - x, 200, 0xff000000u);
			fb_text(x, 40, "FRAME", 0xffffffffu, 0xff000000u, 2, 2);
			p = u2s(line, f + 1, 10, 0);
			*p++ = '/';
			u2s(p, frames, 10, 0);
			fb_text(x, 64, line, 0xffe0c000u, 0xff000000u, 2, 3);
			p = u2s(line + 6, c + 1, 10, 0);
			memcpy(line, "cycle ", 6);
			memcpy(p, "/3", 3);
			fb_text(x, 100, line, 0xffffffffu, 0xff000000u, 1, 2);
			p = line;
			memcpy(p, "id ", 3);
			u2s(p + 3, id, 16, 8);
			fb_text(x, 120, line, 0xffffffffu, 0xff000000u, 1, 2);
			fb_text(x, 140, "linux export", 0xff808080u, 0xff000000u, 1, 2);
			p = u2s(line, ((frames * 3) - (c * frames + f + 1)) * 9 / 10, 10, 0);
			memcpy(p, " s left", 8);
			fb_text(x, 160, line, 0xff808080u, 0xff000000u, 1, 2);
			fb_rect(x, 190, (int)((fb_w - x - 8) * (c * frames + f + 1) / (frames * 3)), 8, 0xff00a0b0u);
			__sync_synchronize();
			msleep(900);
		}
	}
	graphics_mode(0);
	out("export: complete (");
	out_u(now_ms() - t0);
	out(" ms); termination follows regardless of decoding\n");
	return 1;
}
#endif

#if ATM_PROFILE != 1
#ifdef ATM_L0_DIAG
#include "l0_diagnostics.h"
#define TRACE_PHASE(p) trace_begin(p)
#define TRACE_GATE(f, s, v) trace_gate(f, s, v)
#define TERM_UPDATE(i, r, m, v, b, a) trace_write_verified(i, r, m, v, b, a)
#else
#define TRACE_PHASE(p) ((void)0)
#define TRACE_GATE(f, s, v) ((void)0)
#define TERM_UPDATE(i, r, m, v, b, a) pmic_write_verified(r, m, v, b, a)
#endif

/* -------------------------------------------------------------------------------------- termination */
/* The diag-2 transport caches bus readiness. Termination needs a fresh gate check before
 * each key sample and each shutdown step. Check the gate before touching I2C1 itself. */
static int termination_bus_ready(void)
{
	int status;
#ifdef ATM_L0_DIAG
	trace_finish();
#endif
	u32 v = hw_read(LM_CMU_DEVCLKEN1, &status);

	TRACE_GATE(0, status, v);
	if (status != ST_OK || !(v & (1u << 15)))
		return 0;
	v = hw_read(LM_I2C1_CTL, &status);
	TRACE_GATE(1, status, v);
	if (status != ST_OK || !(v & 0x80u))
		return 0;
	v = hw_read(LM_I2C1_CLKDIV, &status);
	TRACE_GATE(2, status, v);
	return status == ST_OK && v != 0;
}

static const char *verify_power_release(void)
{
	u32 start = now_ms();

	for (unsigned i = 0; i < POWER_RELEASE_MS / POWER_SAMPLE_MS; i++) {
		u16 key;

		if (now_ms() - start >= POWER_RELEASE_MS)
			break;
		if (!termination_bus_ready())
			return "I2C1 became unavailable while checking POWER release";
		if (pmic_read(0x02, &key) != ST_OK)
			return "SYS_CTL2 read failed while checking POWER release";
		if (now_ms() - start >= POWER_RELEASE_MS)
			break;
		/* Pending flags do not describe the current button level. */
		if (!(key & POWER_KEY_DOWN))
			return 0;
		if (!i)
			out("release the POWER button ...\n");
		if (i + 1 < POWER_RELEASE_MS / POWER_SAMPLE_MS)
			msleep(POWER_SAMPLE_MS);
	}
	return "POWER release not verified before the deadline (key held or sampling timed out)";
}

static void termination(void)
{
	u16 saddr = 0, ctl0 = 0, ctl1 = 0, b0 = 0, a0 = 0, b3 = 0, a3 = 0, b1 = 0, a1 = 0;
	const char *why = 0;

	out("\n==== CP11 TERMINATION (reviewed PMIC power-down, diag-2 sequence) ====\n");
	out(sim ? "backend: SIMULATED (generic ARM emulation: in-process I2C1/PMIC model; NOT a power-off)\n"
		: "backend: atm7039s (/dev/mem O_SYNC mapping of I2C1 and the CMU gate register)\n");
	for (int s = TERMINATION_COUNTDOWN; s > 0; s--) {
		out("automatic power-off in ");
		out_u(s);
#ifdef ATM_L0_DIAG
		out(" s   \r");
#else
		out(" s\n");
#endif
		sleep(1);
	}
#ifdef ATM_L0_DIAG
	out("\n");
#endif
	TRACE_PHASE(PH_IDENTITY);
	if (!termination_bus_ready())
		why = "I2C1 not ready (clock gate/enable/divider)";
	else if (pmic_read(0xff, &saddr) != ST_OK || saddr != 0x00ca)
		why = "PMIC identity not confirmed";
	else {
		TRACE_PHASE(PH_POWER);
		why = verify_power_release();
	}
	if (!why) {
		TRACE_PHASE(PH_CTL1);
		if (pmic_read(0x01, &ctl1) != ST_OK || !(ctl1 & 1u))
			why = "SYS_CTL1.EN_S1 not read as 1";
	}
	if (!why) {
		TRACE_PHASE(PH_CTL0);
		if (pmic_read(0x00, &ctl0) != ST_OK || !(ctl0 & (1u << 13)))
			why = "ONOFF_LONG wake not enabled";
	}
	if (!why)
		TRACE_PHASE(PH_UPDATE0);
	if (!why && !termination_bus_ready())
		why = "I2C1 unavailable before the shutdown sequence";
#if ATM_PROFILE == 2
	checkpoint_slot(why ? 0xb1 : 11, why ? 2 : 3, refused_accesses);
#endif
	if (!why) {
		kmsg("atm7039s-init: CP11 power-down sequence initiated\n");
		out("CP11: power-down sequence initiated (SYS_CTL0 wake sources, SYS_CTL3 S4, SYS_CTL1 EN_S1)\n");
		if (TERM_UPDATE(0, TERM_REG0, TERM_MASK0, TERM_VALUE0, &b0, &a0) != ST_OK)
			why = "SYS_CTL0 write/verify failed: stopped before EN_S1";
		if (!why)
			TRACE_PHASE(PH_UPDATE3);
		if (!why && !termination_bus_ready())
			why = "I2C1 unavailable before SYS_CTL3: stopped before EN_S1";
		if (!why && TERM_UPDATE(1, TERM_REG1, TERM_MASK1, TERM_VALUE1, &b3, &a3) != ST_OK)
			why = "SYS_CTL3 write/verify failed: stopped before EN_S1";
		if (!why)
			TRACE_PHASE(PH_FINAL);
		if (!why && !termination_bus_ready())
			why = "I2C1 unavailable before SYS_CTL1: stopped before EN_S1";
		if (!why && TERM_UPDATE(2, TERM_REG2, TERM_MASK2, TERM_VALUE2, &b1, &a1) != ST_OK)
			why = "SYS_CTL1 write failed";
		if (!why) {
			if (sim && sim_powered_off) {
#ifdef ATM_L0_DIAG
				TRACE_PHASE(0);
				trace_reason = "simulated termination";
				l0_build_export();
				kmsg("atm7039s-init: L0 diagnostic record built in RAM\n");
#endif
				out("SIMULATED: the model removed power after exactly ");
				out_u(sim_writes);
				out(" PMIC writes. This is NOT a power-off. ATM7039S-SIMULATED-POWER-DOWN-REACHED\n");
				kmsg("atm7039s-init: SIMULATED power-down reached (generic emulation, not a power-off)\n");
				for (;;)
					sleep(60);
			}
			sleep(3);
#ifdef ATM_L0_DIAG
			why = trace_issued ? "still running 3 s after EN_S1 request" : "EN_S1 already clear; device still running";
#else
			why = "still running 3 s after EN_S1 was cleared (charger connected?)";
#endif
		}
	}
#ifdef ATM_L0_DIAG
	TRACE_PHASE(0);
	kmsg("atm7039s-init: termination failed (not retried)\n");
	l0_report_failure(why);
#else
	out("SHUTDOWN FAILED - NOT RETRIED: ");
	out(why);
	out("\nSYS_CTL0 ");
	out_x(b0, 4); out(">"); out_x(a0, 4);
	out("  SYS_CTL3 ");
	out_x(b3, 4); out(">"); out_x(a3, 4);
	out("  SYS_CTL1 ");
	out_x(b1, 4); out(">"); out_x(a1, 4);
	out("\nSADDR ");
	out_x(saddr, 4);
	out("  CTL0 ");
	out_x(ctl0, 4);
	out("  CTL1 ");
	out_x(ctl1, 4);
	out("\nNo further PMIC command will be sent. Keep USB disconnected. Record this screen and\n"
	    "follow the operator guide's hardware recovery procedure.\n");
	kmsg("atm7039s-init: termination failed (not retried)\n");
#endif
}

#endif

/* ----------------------------------------------------------------------------------------------- main */
static void mount_fs(const char *src, const char *dst, const char *type)
{
	mkdir(dst, 0755);
	mount(src, dst, type, 0, "");
}

int main(void)
{
	static char buf[512];
	static char cmsg[160];
	long irq0, irq1;
	u32 t_start;
	int fd, compatible_len;
#if ATM_PROFILE == 1
	long previous_irq;
	int timer_complete, timer_advancing = 1;
#endif

	mount_fs("devtmpfs", "/dev", "devtmpfs");
	fd = open("/dev/console", O_RDWR);
	if (fd >= 0) {
		dup2(fd, 0);
		dup2(fd, 1);
		dup2(fd, 2);
		if (fd > 2)
			close(fd);
	}
	setsid();
	mount_fs("proc", "/proc", "proc");
	mount_fs("sysfs", "/sys", "sysfs");
	mount_fs("tmpfs", "/run", "tmpfs");
	mount_fs("tmpfs", "/tmp", "tmpfs");
	t_start = now_ms();
	(void)t_start;
	{
		char *p = cmsg;

		memcpy(p, "atm7039s-init: ATM7039S-USERSPACE-OK (CP9) profile ", 51);
		p += 51;
		memcpy(p, PROFILE_NAME, strlen(PROFILE_NAME));
		p += strlen(PROFILE_NAME);
		memcpy(p, " build " ATM_BUILD_ID "\n", strlen(" build " ATM_BUILD_ID "\n") + 1);
		kmsg(cmsg);
	}
	out("\n==== ATM7039S-USERSPACE-OK (CP9) ====\n");
	out("ATM7039S part 3 /init, profile ");
	out(PROFILE_NAME);
	out(", init build " ATM_BUILD_ID "\n");
	out("EXPERIMENTAL - NOT approved for physical execution without owner approval of this build\n");
	read_kernel_build();
#ifdef ATM_L0_DIAG
	l0_capture_klog();
	l0_capture_hardware_report();
	kmsg(l0_klog_state == 1 ? "atm7039s-init: L0 early kernel log retained\n" :
	     l0_klog_state == 2 ? "atm7039s-init: L0 early kernel log truncated\n" :
	     "atm7039s-init: L0 early kernel log unavailable\n");
	out("early kernel log: ");
	out(l0_klog_state == 1 ? "retained ring captured\n" :
	    l0_klog_state == 2 ? "truncated\n" : "unavailable\n");
#endif
	out("kernel build identity: ");
	out(kernel_build[0] ? kernel_build : "unknown");
	out("\n");
	show_file("kernel", "/proc/version", 512);
	show_file("command line", "/proc/cmdline", 1024);
	compatible_len = slurp("/proc/device-tree/compatible", buf, sizeof(buf));
#if ATM_PROFILE != 1
	sim = compatible_len == (int)sizeof(buf) - 1 || !is_original_rg35xx(buf, compatible_len);
#endif
	if (compatible_len > 0) {
		for (int i = 0; i < compatible_len - 1; i++)
			if (!buf[i])
				buf[i] = ' ';
		out("machine compatible: ");
		out(buf);
		out("\n");
	}
#if ATM_PROFILE != 1
	if (sim) {
		sim_init();
#ifdef ATM_L0_DIAG
		if (slurp("/proc/cmdline", buf, sizeof(buf)) > 0) {
			static const char key[] = "atm7039s.sim_fault=drop-ctl3";

			for (const char *arg = buf; arg && *arg; ) {
				if (!strncmp(arg, key, sizeof(key) - 1)) {
					char end = arg[sizeof(key) - 1];

					if (!end || end == ' ' || end == '\n') {
						sim_fault = SIM_DROP_CTL3;
						break;
					}
				}
				arg = strchr(arg, ' ');
				if (arg)
					arg++;
			}
		}
#endif
		out("GENERIC MACHINE: register accesses and the power-down use the SIMULATED backend\n");
	}
#endif
	show_file("cpu", "/proc/cpuinfo", 600);
	show_file("memory", "/proc/meminfo", 120);
	show_file("clocksource", "/sys/devices/system/clocksource/clocksource0/current_clocksource", 64);
	show_file("clockevent", "/sys/devices/system/clockevents/clockevent0/current_device", 64);
	fb_open();
	out("framebuffer: ");
	if (fb) {
		out_u(fb_w); out("x"); out_u(fb_h); out(" mmap ok\n");
		marker(9, 0x41540009u);
	} else {
		out("unavailable (marker not drawn)\n");
	}
	irq0 = timer_irqs();
#if ATM_PROFILE == 1
	previous_irq = irq0;
	timer_complete = irq0 >= 0;
#endif
#if ATM_PROFILE == 2
	if (!find_record() || rec_size < REC_FREE_OFF)
		record_state = "no diag-record reservation in the device tree";
	else if (!(rec = (volatile u8 *)phys_map(rec_base, rec_size)))
		record_state = "mapping failed";
	else if (!record_valid())
		record_state = "invalid or absent (header/CRC)";
	else
		record_state = "valid";
	out("pre-Linux record at ");
	out_x(rec_base, 8);
	out(": ");
	out(record_state);
	out("\n");
	obs_add("record.state", record_state);
	obs_add("init.build", ATM_BUILD_ID);
	obs_add("kernel.build", kernel_build);
	obs_add("backend", sim ? "SIMULATED" : "atm7039s");
	if (rec && record_valid()) {
		char lb[17];

		for (int i = 0; i < 16; i++)
			lb[i] = rec[32 + i];
		lb[16] = 0;
		obs_add("record.linux_build_expected", lb);
		obs_add("record.linux_build_matches", strcmp(lb, kernel_build) ? "no" : "yes");
		out("record expects Linux ");
		out(lb);
		out(strcmp(lb, kernel_build) ? " - DIFFERENT from the running kernel\n" : " - matches the running kernel\n");
		checkpoint_slot(9, 0, 0);
		checkpoint_slot(0xa1, 0, 0);
	}
	collect_observations(3);
	lxmm_stage(3);
#endif
	for (int beat = 1; beat <= HEARTBEATS; beat++) {
		sleep(HEARTBEAT_SECONDS);
		irq1 = timer_irqs();
		if (slurp("/proc/uptime", buf, sizeof(buf)) > 0) {
			char *sp = strchr(buf, ' ');

			if (sp)
				*sp = 0;
		} else {
			strcpy(buf, "?");
		}
#ifdef ATM_L0_DIAG
		for (unsigned i = 0; i < sizeof(l0_up[0]) - 1 && buf[i]; i++)
			l0_up[beat - 1][i] = buf[i];
		l0_irq[beat - 1] = irq1;
#endif
		out("ATM7039S-HEARTBEAT ");
		out_u(beat);
		out(" up ");
		out(buf);
		out(" s timer-irqs ");
#if ATM_PROFILE == 1
		if (irq1 < 0 || previous_irq < 0) {
			timer_complete = 0;
			out("unavailable\n");
		} else {
			out_u(irq1);
			out(irq1 > previous_irq ? " advancing\n" : " NOT-ADVANCING\n");
			timer_advancing &= irq1 > previous_irq;
		}
		previous_irq = irq1;
#else
		out_u(irq1 < 0 ? 0 : irq1);
		out(irq1 > irq0 ? " advancing\n" : " NOT-ADVANCING\n");
#endif
		if (fb)
			marker(9, 0x41540009u);
	}
#if ATM_PROFILE == 2
	collect_observations(4);
	lxmm_stage(4);
	build_export(t_start);
	out("diagnostic export: ");
	out_u(exp_len + 32);
	out(" bytes, ");
	out_u(exp_sections);
	out(" sections\n");
	if (run_export())
		checkpoint_slot(10, 0, exp_len);
	else
		checkpoint_slot(10, 2, 0);
#endif
#if ATM_PROFILE == 1
	const char *timer_result = !timer_complete ? "INCONCLUSIVE" : timer_advancing ? "PASS" : "FAIL";
	const char *fb_result = fb ? "PASS" : "FAIL";

	out("\nATM7039S L0-DEV COMPLETE\n");
	out("Init " ATM_BUILD_ID "  Kernel ");
	out(kernel_build[0] ? kernel_build : "unknown");
	out("\nUserspace PASS | Framebuffer mmap ");
	out(fb_result);
	out(" | Timer ");
	out(timer_result);
	out("\nLinux PMIC shutdown DISABLED\n");
	out("To exit: hold POWER ~10 s, release at restart.\n");
	out("Leave recovery alone to power off.\n");
	kmsg("atm7039s-init: ATM7039S L0-DEV COMPLETE; PMIC shutdown disabled\n");
	kmsg(fb ? "atm7039s-init: L0-DEV framebuffer mmap PASS\n" :
	          "atm7039s-init: L0-DEV framebuffer mmap FAIL\n");
	kmsg(!timer_complete ? "atm7039s-init: L0-DEV timer INCONCLUSIVE\n" :
	     timer_advancing ? "atm7039s-init: L0-DEV timer PASS\n" : "atm7039s-init: L0-DEV timer FAIL\n");
#else
	termination();
#endif
	for (;;)
		sleep(60);
	return 0;
}
