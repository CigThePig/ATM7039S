// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * OpenOyster hardware suite /init for the L0-NATIVE and L0-SMP profiles.
 *
 * One graphical test list for every profile. Each test checks a Linux
 * subsystem through its standard interface (evdev, block device, i2c-dev,
 * dmaengine test, debugfs clk, sysfs CPU state, /proc/interrupts) and reports
 * PASS, FAIL, PARTIAL, INCONCLUSIVE, NOT TESTED or N/A when the running
 * profile does not provide the device. Non-interactive tests run in a child
 * with a deadline, so a stalled driver costs only its own group.
 *
 * The controller pages, Koriki selection rule, input framing and screen code
 * are the L0-BENCH implementation, included unchanged from ../bench/init.c
 * with its page logic renamed out of the way.
 *
 * Serial/kmsg lines: "UI <page> selected=<n>", "SUITE <id> <STATUS> <summary>".
 */
#if !defined(ATM_SUITE_PROFILE)
#error "Build with ATM_SUITE_PROFILE"
#endif

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wunused-function"
#pragma clang diagnostic ignored "-Wunused-variable"
#pragma clang diagnostic ignored "-Wunused-const-variable"
#define main bench_main
/* Internal linkage: the bench page logic, and its SD bench path, is not linked. */
static int bench_main(void);
#define ui bench_ui
#define page bench_page
#define ui_draw bench_ui_draw
#define ui_press bench_ui_press
#define ui_report bench_ui_report
#define ui_run bench_ui_run
#define interactive bench_interactive
#define results_draw bench_results_draw
#define page_names bench_page_names
#define home_items bench_home_items
#define test_items bench_test_items
#define HOME_ITEMS BENCH_HOME_ITEMS
#define TEST_ITEMS BENCH_TEST_ITEMS
#define header bench_header
#include "../bench/init.c"
#undef header

/*
 * The bench header draws the logo at scale 3 (x 27..267) and the title from
 * x 222, so the two overlap. The bench keeps its tested drawing; the suite
 * draws a scale-2 logo (x 27..187) and clips the title to the bar.
 */
enum { TITLE_X = 211, TITLE_CHARS = (SCREEN_WIDTH - TITLE_X - 8) / 16 };

static void title_bar(const char *title)
{
	char clipped[TITLE_CHARS + 1];
	unsigned int n = 0;

	for (; title[n] && n < TITLE_CHARS; n++)
		clipped[n] = title[n];
	clipped[n] = '\0';
	screen_rect(0, 0, SCREEN_WIDTH, 58, shell);
	screen_rect(0, 56, SCREEN_WIDTH, 2, selected_fill);
	screen_text(27, 21, "OpenOyster", 2, selected_fill, shell);
	screen_text(TITLE_X, 21, clipped, 2, ink, shell);
}

static void header(const char *title)
{
	screen_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, bg);
	title_bar(title);
}
#undef main
#undef ui
#undef page
#undef ui_draw
#undef ui_press
#undef ui_report
#undef ui_run
#undef interactive
#undef results_draw
#undef page_names
#undef home_items
#undef test_items
#undef HOME_ITEMS
#undef TEST_ITEMS
#pragma clang diagnostic pop

#include <linux/i2c.h>
#include <linux/i2c-dev.h>
#include <linux/watchdog.h>
#include <sound/asound.h>
#include "suite-oracle.h"

#ifndef O_DIRECT
#define O_DIRECT 0200000
#endif

/* ---- Results ---- */

/*
 * BLOCKED: a prerequisite this test depends on is unavailable (for example,
 * secondary CPUs that did not start), so the test did not run. It says nothing
 * about the tested function itself.
 */
enum status { ST_NOT_TESTED, ST_PASS, ST_FAIL, ST_PARTIAL, ST_INCONCLUSIVE, ST_NA, ST_BLOCKED, ST_COUNT };
static const char *const status_names[ST_COUNT] = {
	"NOT TESTED", "PASS", "FAIL", "PARTIAL", "INCONCLUSIVE", "N/A", "BLOCKED",
};

/* Large enough for the per-CPU startup report; one result still fits one pipe write. */
enum { TEXT_BYTES = 1600 };

struct result {
	int status;
	unsigned int len;
	char text[TEXT_BYTES];
	int uncertain;
};

static void add(struct result *r, const char *s)
{
	while (*s && r->len + 1 < sizeof(r->text))
		r->text[r->len++] = *s++;
	r->text[r->len] = '\0';
}

static void addu(struct result *r, unsigned long value)
{
	char digits[21];

	utoa_r(value, digits);
	add(r, digits);
}

static void addx(struct result *r, const unsigned char *bytes, unsigned int count)
{
	static const char hex[] = "0123456789abcdef";
	char pair[3] = { 0 };

	for (unsigned int i = 0; i < count; i++) {
		pair[0] = hex[bytes[i] >> 4];
		pair[1] = hex[bytes[i] & 15];
		add(r, pair);
	}
}

static int verdict(struct result *r, int status, const char *summary)
{
	r->status = status;
	add(r, summary);
	add(r, "\n");
	return status;
}

static char *append(char *dst, const char *src)
{
	strcpy(dst + strlen(dst), src);
	return dst;
}

/* Reads a small text file, without the trailing newline. */
static int read_text(const char *path, char *buffer, unsigned int size)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC), total = 0, n;

	if (fd < 0)
		return -1;
	while (total + 1 < (int)size && (n = read(fd, buffer + total, size - 1 - total)) > 0)
		total += n;
	close(fd);
	while (total && (buffer[total - 1] == '\n' || buffer[total - 1] == ' '))
		total--;
	buffer[total] = '\0';
	return total;
}

static int write_text(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC), ok;

	if (fd < 0)
		return -1;
	ok = write(fd, text, strlen(text)) == (ssize_t)strlen(text);
	close(fd);
	return ok ? 0 : -1;
}

static int exists(const char *path)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);

	if (fd >= 0)
		close(fd);
	return fd >= 0;
}

static const char *find(const char *text, const char *word)
{
	unsigned int n = strlen(word);

	for (; *text; text++)
		if (!memcmp(text, word, n))
			return text;
	return NULL;
}

static unsigned long number_after(const char *text)
{
	unsigned long value = 0;

	while (*text == ' ')
		text++;
	while (*text >= '0' && *text <= '9')
		value = value * 10 + (unsigned long)(*text++ - '0');
	return value;
}

/* ---- SHA-256 (FIPS 180-4) ---- */

struct sha256 {
	unsigned int h[8], used;
	unsigned long long bytes;
	unsigned char block[64];
};

static const unsigned int sha_k[64] = {
	0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
	0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
	0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
	0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
	0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
	0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
	0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
	0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

static unsigned int ror(unsigned int x, int n)
{
	return x >> n | x << (32 - n);
}

static void sha256_block(struct sha256 *s, const unsigned char *p)
{
	unsigned int w[64], v[8];

	for (int i = 0; i < 16; i++)
		w[i] = (unsigned int)p[4 * i] << 24 | (unsigned int)p[4 * i + 1] << 16 |
		       (unsigned int)p[4 * i + 2] << 8 | p[4 * i + 3];
	for (int i = 16; i < 64; i++)
		w[i] = w[i - 16] + (ror(w[i - 15], 7) ^ ror(w[i - 15], 18) ^ w[i - 15] >> 3) + w[i - 7] +
		       (ror(w[i - 2], 17) ^ ror(w[i - 2], 19) ^ w[i - 2] >> 10);
	memcpy(v, s->h, sizeof(v));
	for (int i = 0; i < 64; i++) {
		unsigned int t1 = v[7] + (ror(v[4], 6) ^ ror(v[4], 11) ^ ror(v[4], 25)) +
				  ((v[4] & v[5]) ^ (~v[4] & v[6])) + sha_k[i] + w[i];
		unsigned int t2 = (ror(v[0], 2) ^ ror(v[0], 13) ^ ror(v[0], 22)) +
				  ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));

		memmove(v + 1, v, 7 * sizeof(v[0]));
		v[4] += t1;
		v[0] = t1 + t2;
	}
	for (int i = 0; i < 8; i++)
		s->h[i] += v[i];
}

static void sha256_init(struct sha256 *s)
{
	static const unsigned int iv[8] = {
		0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
		0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
	};

	memcpy(s->h, iv, sizeof(iv));
	s->used = 0;
	s->bytes = 0;
}

static void sha256_add(struct sha256 *s, const unsigned char *p, unsigned long n)
{
	s->bytes += n;
	while (n) {
		unsigned int take = 64 - s->used < n ? 64 - s->used : (unsigned int)n;

		memcpy(s->block + s->used, p, take);
		s->used += take;
		p += take;
		n -= take;
		if (s->used == 64) {
			sha256_block(s, s->block);
			s->used = 0;
		}
	}
}

static void sha256_end(struct sha256 *s, unsigned char out[32])
{
	unsigned long long bits = s->bytes * 8;
	unsigned char pad = 0x80, zero = 0, length[8];

	sha256_add(s, &pad, 1);
	while (s->used != 56)
		sha256_add(s, &zero, 1);
	for (int i = 0; i < 8; i++)
		length[i] = (unsigned char)(bits >> (56 - 8 * i));
	sha256_add(s, length, 8);
	for (int i = 0; i < 32; i++)
		out[i] = (unsigned char)(s->h[i / 4] >> (24 - 8 * (i % 4)));
}

/* ---- Storage: the native MMC block device, read-only ---- */

enum { IO_BYTES = 256 * 1024 };
static unsigned char *io_buffer;

static int io_ready(void)
{
	if (!io_buffer) {
		void *p = mmap(NULL, IO_BYTES, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);

		if (p == MAP_FAILED)
			return -1;
		io_buffer = p;
	}
	return 0;
}

/* Hash `bytes` from `offset` with O_DIRECT reads of at most `chunk` bytes. */
static int hash_region(unsigned long offset, unsigned long bytes, unsigned long chunk,
		       unsigned char digest[32], struct result *r)
{
	struct sha256 s;
	unsigned long done = 0;
	int fd;

	if (io_ready() < 0) {
		add(r, "no I/O buffer\n");
		return -1;
	}
	fd = open(SUITE_DISK, O_RDONLY | O_DIRECT | O_CLOEXEC);
	if (fd < 0) {
		add(r, "open " SUITE_DISK " failed, errno ");
		addu(r, (unsigned long)errno);
		add(r, "\n");
		return -1;
	}
	sha256_init(&s);
	while (done < bytes) {
		unsigned long want = bytes - done < chunk ? bytes - done : chunk;
		unsigned long aligned = (want + 511) & ~511ul;
		ssize_t got;

		if (lseek(fd, (off_t)(offset + done), SEEK_SET) != (off_t)(offset + done) ||
		    (got = read(fd, io_buffer, aligned)) != (ssize_t)aligned) {
			add(r, "read failed at byte ");
			addu(r, offset + done);
			add(r, ", errno ");
			addu(r, (unsigned long)errno);
			add(r, "\n");
			close(fd);
			return -1;
		}
		sha256_add(&s, io_buffer, want);
		done += want;
	}
	close(fd);
	sha256_end(&s, digest);
	return 0;
}

static const char *classify(const unsigned char digest[32])
{
	for (unsigned int i = 0; i < sizeof(tf1_classes) / sizeof(tf1_classes[0]); i++)
		if (!memcmp(digest, tf1_classes[i].sha256, 32))
			return tf1_classes[i].name;
	return "unmatched";
}

/* The profile provides a device when its tree declares the node. */
#define DT_SOC "/sys/firmware/devicetree/base/soc/"
#define DT_CMU DT_SOC "clock-controller@b0160000"
#define DT_DMA DT_SOC "dma-controller@b0260000"
#define DT_MMC DT_SOC "mmc@b0238000"
#define DT_I2C DT_SOC "i2c@b0174000"
#define DT_PWM DT_SOC "pwm@b01b0050"
#define DT_TS DT_SOC "tsensor@b01b00e8"
#define DT_WDT DT_SOC "watchdog@b0020600"
#define DT_BL "/sys/firmware/devicetree/base/backlight"
#define DT_PMIC DT_I2C "/pmic@65"
#define DT_AUDIO DT_SOC "audio@b0100000"
#define DT_USB DT_SOC "usb-glue@b040cd00"
#define DT_DISPLAY DT_SOC "display@b02e0000"
#define BOUND "/sys/bus/platform/devices/"
#define DMA_STATE BOUND "b0260000.dma-controller/containment"

static int dt_available(const char *node)
{
	char path[160], state[16];

	if (!exists(node))
		return 0;
	strcpy(path, node);
	append(path, "/status");
	return read_text(path, state, sizeof(state)) <= 0 ||
	       !strcmp(state, "okay") || !strcmp(state, "ok");
}

static int dma_unconfirmed(void)
{
	char state[32];

	return read_text(DMA_STATE, state, sizeof(state)) > 0 &&
	       !strcmp(state, "unconfirmed");
}

static int storage_present(struct result *r)
{
	if (exists(SUITE_DISK))
		return 1;
	verdict(r, exists(DT_MMC) ? ST_FAIL : ST_NA,
		exists(DT_MMC) ? "native MMC declared but no card disk" : "profile has no storage");
	return 0;
}

static int t_card(struct result *r)
{
	static const char *const files[] = { "type", "name", "scr", "csd", "date", "oemid" };
	char path[64], value[96];
	int sd = 0, scr = 0;

	if (!storage_present(r))
		return r->status;
	for (unsigned int i = 0; i < sizeof(files) / sizeof(files[0]); i++) {
		strcpy(path, SUITE_SYSDISK "/device/");
		append(path, files[i]);
		if (read_text(path, value, sizeof(value)) < 0)
			strcpy(value, "?");
		add(r, files[i]);
		add(r, " ");
		add(r, value);
		add(r, "\n");
		sd |= i == 0 && !strcmp(value, "SD");
		if (!strcmp(files[i], "scr") && strlen(value) == 16) {
			scr = strcmp(value, "0000000000000000") && strcmp(value, "ffffffffffffffff");
			for (unsigned int j = 0; j < 16; j++)
				scr &= strchr("0123456789abcdef", value[j]) != NULL;
		}
	}
	if (read_text("/sys/kernel/debug/mmc0/ios", value, sizeof(value)) > 0) {
		/* First two lines: clock and actual clock. */
		add(r, value);
		add(r, "\n");
	}
	if (!sd)
		return verdict(r, ST_FAIL, "card type unexpected");
	return verdict(r, scr ? ST_PASS : ST_PARTIAL,
		       scr ? "SD card identified and SCR is present" : "SD identified; SCR unavailable or invalid");
}

static int t_protect(struct result *r)
{
	char value[8];
	int fd, ro;

	if (!storage_present(r))
		return r->status;
	ro = read_text(SUITE_SYSDISK "/ro", value, sizeof(value)) > 0 && !strcmp(value, "1");
	add(r, ro ? "block ro 1\n" : "block ro 0\n");
	/* A read-only disk refuses a write open before any I/O is queued. Nothing is written. */
	fd = open(SUITE_DISK, O_WRONLY | O_CLOEXEC);
	if (fd >= 0) {
		close(fd);
		add(r, "write open ALLOWED (closed; nothing written)\n");
	} else {
		add(r, "write open errno ");
		addu(r, (unsigned long)errno);
		add(r, "\n");
	}
	return verdict(r, ro && fd < 0 ? ST_PASS : ST_FAIL,
		       ro && fd < 0 ? "disk read-only; write open refused" : "disk read-only check failed");
}

static int t_sectors(struct result *r)
{
	static const unsigned int lbas[2] = { TF1_LBA, TF1_LBA + 1 };
	static const char *const want[2] = { "base-lba", "lba+1" };
	int correct = 0;

	if (!storage_present(r))
		return r->status;
	for (unsigned int i = 0; i < 2; i++) {
		unsigned char digest[32];
		const char *name;

		add(r, "LBA ");
		addu(r, lbas[i]);
		if (hash_region((unsigned long)lbas[i] * 512, 512, 512, digest, r) < 0)
			return verdict(r, ST_FAIL, "sector read failed");
		name = classify(digest);
		add(r, " ");
		add(r, name);
		add(r, " sha256 ");
		addx(r, digest, 8);
		add(r, "\n");
		correct += !strcmp(name, want[i]);
	}
	return verdict(r, correct == 2 ? ST_PASS : correct ? ST_PARTIAL : ST_FAIL,
		       correct == 2 ? "both single sectors correct after SCR" : "sector data differs");
}

static int region(struct result *r, const struct region *g, unsigned long chunk)
{
	unsigned char digest[32];

	add(r, g->name);
	add(r, " @");
	addu(r, g->offset);
	add(r, " +");
	addu(r, g->bytes);
	add(r, " chunk ");
	addu(r, chunk);
	add(r, "\n");
	if (hash_region(g->offset, g->bytes, chunk, digest, r) < 0)
		return -1;
	add(r, "sha256 ");
	addx(r, digest, 8);
	add(r, memcmp(digest, g->sha256, 32) ? " MISMATCH\n" : " matches catalogue\n");
	return memcmp(digest, g->sha256, 32) ? 1 : 0;
}

static int t_multiblock(struct result *r)
{
	int a, b;

	if (!storage_present(r))
		return r->status;
	a = region(r, &regions[0], 64 * 1024);
	b = a < 0 ? -1 : region(r, &regions[1], IO_BYTES);
	if (a < 0 || b < 0)
		return verdict(r, ST_FAIL, "multiblock read failed");
	return verdict(r, !a && !b ? ST_PASS : a && b ? ST_FAIL : ST_PARTIAL,
		       !a && !b ? "1.7 MiB of multiblock reads match" : "multiblock data differs");
}

static int t_repeat(struct result *r)
{
	int good = 0;

	if (!storage_present(r))
		return r->status;
	for (unsigned int i = 0; i < 3; i++) {
		/* Different request sizes exercise different descriptor chains. */
		static const unsigned long chunks[3] = { 4096, 32 * 1024, IO_BYTES };

		good += region(r, &regions[0], chunks[i]) == 0;
	}
	add(r, "matching passes ");
	addu(r, (unsigned long)good);
	add(r, "/3\n");
	return verdict(r, good == 3 ? ST_PASS : good ? ST_PARTIAL : ST_FAIL,
		       good == 3 ? "3 repeated 1 MiB reads match" : "repeat reads differ");
}

/* ---- DMA engine memcpy through dmatest ---- */

#define DMATEST "/sys/module/dmatest/parameters/"

static int t_dma(struct result *r)
{
	static const char *const settings[][2] = {
		{ "iterations", "16" }, { "test_buf_size", "16384" }, { "max_channels", "1" },
		{ "threads_per_chan", "1" }, { "timeout", "3000" }, { "noverify", "N" },
		{ "channel", "\n" }, { "run", "1" },
	};
	char path[96], line[512], wait[8];
	int kmsg, found = 0;
	unsigned long tests = 0, failures = 0;

	if (!exists(DT_DMA))
		return verdict(r, ST_NA, "profile has no native DMA");
	if (!exists(BOUND "b0260000.dma-controller/driver"))
		return verdict(r, ST_FAIL, "DMA controller declared but not bound");
	kmsg = open("/dev/kmsg", O_RDONLY | O_NONBLOCK | O_CLOEXEC);
	if (kmsg < 0)
		return verdict(r, ST_INCONCLUSIVE, "kernel log unavailable");
	if (lseek(kmsg, 0, SEEK_END) < 0) {
		close(kmsg);
		return verdict(r, ST_INCONCLUSIVE, "kernel log unavailable");
	}
	for (unsigned int i = 0; i < sizeof(settings) / sizeof(settings[0]); i++) {
		strcpy(path, DMATEST);
		append(path, settings[i][0]);
		if (write_text(path, settings[i][1]) < 0) {
			add(r, "cannot set ");
			add(r, settings[i][0]);
			add(r, "\n");
			close(kmsg);
			return verdict(r, ST_FAIL, "dmatest did not start");
		}
	}
	if (read_text(DMATEST "wait", wait, sizeof(wait)) <= 0) {
		close(kmsg);
		r->uncertain = 1;
		return verdict(r, ST_INCONCLUSIVE, "could not confirm dmatest exited");
	}
	for (;;) {
		ssize_t n = read(kmsg, line, sizeof(line) - 1);
		const char *at;

		if (n <= 0)
			break;
		line[n] = '\0';
		if ((at = find(line, "summary ")) != NULL) {
			const char *body = strchr(line, ';');

			tests = number_after(at + 8);
			at = find(at, "tests, ");
			failures = at ? number_after(at + 7) : 1;
			found = 1;
			add(r, body ? body + 1 : line);
		} else if (find(line, "dmatest") || find(line, "dma-owl") || find(line, "-copy")) {
			const char *body = strchr(line, ';');

			add(r, body ? body + 1 : line);
		}
	}
	close(kmsg);
	if (dma_unconfirmed()) {
		r->uncertain = 1;
		return verdict(r, ST_INCONCLUSIVE, "DMA did not go idle; recover before more DMA tests");
	}
	if (!found)
		return verdict(r, ST_INCONCLUSIVE, "dmatest exited; no summary in the kernel log");
	return verdict(r, tests == 16 && !failures ? ST_PASS : ST_FAIL,
		       tests == 16 && !failures ? "16 memcpy transfers verified" : "dmatest reported failures");
}

/* ---- Clocks through the Common Clock Framework ---- */

static int clk_rate(const char *summary, const char *name, unsigned long *rate, int *enabled)
{
	const char *line = find(summary, name);
	unsigned long fields[5];

	if (!line || line[strlen(name)] != ' ')
		return -1;
	line += strlen(name);
	/* enable_cnt prepare_cnt protect_cnt rate accuracy */
	for (unsigned int i = 0; i < 5; i++) {
		while (*line == ' ')
			line++;
		if (*line < '0' || *line > '9')
			return -1;
		fields[i] = number_after(line);
		while (*line >= '0' && *line <= '9')
			line++;
	}
	*enabled = fields[0] != 0;
	*rate = fields[3];
	return 0;
}

static int t_clocks(struct result *r)
{
	static const struct { const char *name; unsigned long rate; } expect[] = {
		{ "dev_pll_clk", 600000000 }, /* DEVPLL 0x1164 inherited, as L0-BENCH checks */
		{ "dev_clk", 600000000 },
		{ "sd2_clk", 0 }, { "dmac_clk", 0 }, { "i2c1_clk", 100000000 },
	};
	static char summary[12288];
	int fd, total = 0, n, good = 0;

	if (!exists(DT_CMU))
		return verdict(r, ST_NA, "profile has no native CMU");
	mkdir("/sys/kernel/debug", 0700);
	mount("debugfs", "/sys/kernel/debug", "debugfs", 0, "");
	fd = open("/sys/kernel/debug/clk/clk_summary", O_RDONLY | O_CLOEXEC);
	if (fd < 0)
		return verdict(r, ST_FAIL, "no clk_summary");
	while (total + 1 < (int)sizeof(summary) &&
	       (n = read(fd, summary + total, sizeof(summary) - 1 - total)) > 0)
		total += n;
	close(fd);
	summary[total] = '\0';
	for (unsigned int i = 0; i < sizeof(expect) / sizeof(expect[0]); i++) {
		unsigned long rate;
		int enabled, ok;

		add(r, expect[i].name);
		if (clk_rate(summary, expect[i].name, &rate, &enabled) < 0) {
			add(r, " missing\n");
			continue;
		}
		ok = !expect[i].rate || rate == expect[i].rate;
		good += ok;
		add(r, " ");
		addu(r, rate);
		add(r, enabled ? " Hz on" : " Hz off");
		add(r, ok ? "\n" : " UNEXPECTED\n");
	}
	return verdict(r, good == 5 ? ST_PASS : good ? ST_PARTIAL : ST_FAIL,
		       good == 5 ? "native CMU reads the inherited rates" : "clock tree differs");
}

/* ---- I2C1 and the ATC2603C identity register ---- */

static int t_pmic(struct result *r)
{
	unsigned char reg = PMIC_CHIP_VER, value[2] = { 0 };
	struct i2c_msg msgs[2] = {
		{ .addr = PMIC_ADDR, .flags = 0, .len = 1, .buf = &reg },
		{ .addr = PMIC_ADDR, .flags = I2C_M_RD, .len = 2, .buf = value },
	};
	struct i2c_rdwr_ioctl_data request = { .msgs = msgs, .nmsgs = 2 };
	char name[48];
	unsigned int version;
	int fd;

	if (!exists(DT_I2C) || dt_available(DT_PMIC))
		return verdict(r, ST_NA, "raw PMIC revision read is for L0-NATIVE");
	if (read_text("/sys/bus/i2c/devices/i2c-1/name", name, sizeof(name)) < 0)
		return verdict(r, ST_FAIL, "I2C1 adapter not registered");
	add(r, "adapter ");
	add(r, name);
	add(r, "\n");
	fd = open("/dev/i2c-1", O_RDWR | O_CLOEXEC);
	if (fd < 0)
		return verdict(r, ST_FAIL, "no /dev/i2c-1");
	/* One register-pointer write and a 2-byte read of CHIP_VER at 0x65. */
	if (ioctl(fd, I2C_RDWR, &request) != 2) {
		add(r, "transfer errno ");
		addu(r, (unsigned long)errno);
		add(r, "\n");
		close(fd);
		return verdict(r, ST_FAIL, "PMIC did not answer at 0x65");
	}
	close(fd);
	version = (unsigned int)value[0] << 8 | value[1];
	add(r, "CHIP_VER 0x");
	addx(r, value, 2);
	add(r, "\n");
	if (version > 31)
		return verdict(r, ST_INCONCLUSIVE, "answered; value outside the ATC2603C range");
	add(r, "revision ");
	{
		char letter[2] = { (char)('A' + __builtin_ctz(version + 1)), 0 };

		add(r, letter);
	}
	add(r, "\n");
	return verdict(r, ST_PASS, "PMIC revision read over native I2C");
}

/* ---- Drivers bound and kernel log health ---- */

static int t_drivers(struct result *r)
{
	static const char *const paths[][3] = {
		{ DT_CMU, BOUND "b0160000.clock-controller/driver", "CMU clock/reset" },
		{ DT_DMA, BOUND "b0260000.dma-controller/driver", "DMA (ATM7039S)" },
		{ DT_MMC, BOUND "b0238000.mmc/driver", "SD2 / TF1 MMC" },
		{ DT_I2C, BOUND "b0174000.i2c/driver", "I2C1" },
		{ DT_PWM, BOUND "b01b0050.pwm/driver", "PWM (forward port)" },
		{ DT_BL, BOUND "backlight/driver", "PWM backlight" },
		{ DT_TS, BOUND "b01b00e8.tsensor/driver", "Temperature sensor (forward port)" },
		{ DT_WDT, BOUND "b0020600.watchdog/driver", "TWD watchdog, soft (forward port)" },
		{ DT_PMIC, "/sys/bus/i2c/devices/1-0065/driver", "ATC2603C MFD" },
		{ DT_PMIC, BOUND "atc2603c-rtc/driver", "PMIC RTC (forward port)" },
		{ DT_PMIC, BOUND "atc2603c-adc/driver", "PMIC ADC (forward port)" },
		{ DT_AUDIO, BOUND "b0100000.audio/driver", "I2S + ATC2603C audio (forward port)" },
		{ DT_USB, BOUND "b040cd00.usb-glue/driver", "USB glue (forward port)" },
		{ DT_USB, BOUND "b0400000.usb/driver", "DWC3 core, peripheral" },
		{ DT_DISPLAY, BOUND "b02e0000.display/driver", "Display DE/LCDC (forward port)" },
		{ "/sys/firmware/devicetree/base/gpio-keys", BOUND "gpio-keys/driver", "Gamepad input" },
	};
	unsigned int bound = 0, expected = 0, cpus;
	char text[16];

	for (unsigned int i = 0; i < sizeof(paths) / sizeof(paths[0]); i++) {
		int here = exists(paths[i][1]);

		if (!dt_available(paths[i][0]))
			continue; /* Not part of this profile. */
		expected++;
		bound += here;
		add(r, paths[i][2]);
		add(r, here ? " bound\n" : " NOT BOUND\n");
	}
	cpus = read_text("/sys/devices/system/cpu/online", text, sizeof(text)) > 0 ? 1 : 0;
	add(r, "CPUs online ");
	add(r, cpus ? text : "?");
	add(r, "\n");
	return verdict(r, bound == expected ? ST_PASS : bound ? ST_PARTIAL : ST_FAIL,
		       bound == expected ? "all profile drivers bound" : "a driver did not bind");
}

/*
 * Appends one kmsg record as "E [  12.345] message": the level letter, the
 * boot-relative time and the message without its trailing newline.
 */
static void log_line(char *out, unsigned int size, const char *record, const char *body, int error)
{
	const char *p = strchr(record, ',');
	unsigned long usec = 0;
	char digits[21];
	unsigned int len;

	p = p ? strchr(p + 1, ',') : NULL;
	if (p)
		usec = number_after(p + 1);
	out[0] = '\0';
	append(out, error ? "E [" : "W [");
	utoa_r(usec / 1000000, digits);
	for (len = (unsigned int)strlen(digits); len < 5; len++)
		append(out, " ");
	append(out, digits);
	append(out, ".");
	utoa_r(usec / 1000 % 1000 + 1000, digits);
	append(out, digits + 1);
	append(out, "] ");
	len = (unsigned int)strlen(out);
	while (*body && *body != '\n' && len + 1 < size)
		out[len++] = *body++;
	out[len] = '\0';
}

enum { LOG_ERRORS = 10, LOG_WARNINGS = 4, LOG_COLS = 200 };

/* Error-level kernel messages first, then the first warnings, each wrapped on screen. */
static int t_log(struct result *r)
{
	static char errors_seen[LOG_ERRORS][LOG_COLS], warnings_seen[LOG_WARNINGS][LOG_COLS];
	char line[512];
	int fd = open("/dev/kmsg", O_RDONLY | O_NONBLOCK | O_CLOEXEC);
	unsigned int errors = 0, warnings = 0;

	if (fd < 0)
		return verdict(r, ST_INCONCLUSIVE, "kernel log unavailable");
	for (;;) {
		ssize_t n = read(fd, line, sizeof(line) - 1);
		unsigned int level;
		char *body;

		if (n < 0 && errno == EPIPE)
			continue;
		if (n <= 0)
			break;
		line[n] = '\0';
		level = (unsigned int)number_after(line) & 7;
		body = strchr(line, ';');
		if (level > 4 || !body)
			continue;
		if (level <= 3 && errors < LOG_ERRORS)
			log_line(errors_seen[errors], LOG_COLS, line, body + 1, 1);
		else if (level == 4 && warnings < LOG_WARNINGS)
			log_line(warnings_seen[warnings], LOG_COLS, line, body + 1, 0);
		if (level <= 3)
			errors++;
		else
			warnings++;
	}
	close(fd);
	add(r, "errors ");
	addu(r, errors);
	add(r, " warnings ");
	addu(r, warnings);
	add(r, errors > LOG_ERRORS || warnings > LOG_WARNINGS ? " (first shown)\n" : "\n");
	for (unsigned int i = 0; i < errors && i < LOG_ERRORS; i++) {
		add(r, errors_seen[i]);
		add(r, "\n");
	}
	for (unsigned int i = 0; i < warnings && i < LOG_WARNINGS; i++) {
		add(r, warnings_seen[i]);
		add(r, "\n");
	}
	return verdict(r, errors ? ST_PARTIAL : ST_PASS,
		       errors ? "kernel reported errors; see E lines" : "no error-level kernel messages");
}

/* ---- Forward-ported peripherals: backlight, temperature, soft watchdog ---- */

#define BL "/sys/class/backlight/backlight/"

/* duty and period of PWM0 from the pwm debugfs summary, in ns. */
static int pwm0_state(unsigned long *period, unsigned long *duty)
{
	static char summary[2048];
	const char *line, *p;

	if (read_text("/sys/kernel/debug/pwm", summary, sizeof(summary)) <= 0)
		return -1;
	line = find(summary, "pwm-0");
	if (!line)
		return -1;
	p = find(line, "period:");
	if (!p)
		return -1;
	*period = number_after(p + 7);
	p = find(line, "duty:");
	if (!p)
		return -1;
	*duty = number_after(p + 5);
	return 0;
}

static int t_backlight(struct result *r)
{
	static const unsigned int levels[] = { 100, 1024 };
	static const char *const level_text[] = { "100", "1024" };
	char value[16], saved[16], restored[16];
	unsigned int good = 0;
	unsigned long max;

	if (!exists(DT_BL))
		return verdict(r, ST_NA, "profile has no native backlight");
	mkdir("/sys/kernel/debug", 0700);
	mount("debugfs", "/sys/kernel/debug", "debugfs", 0, "");
	if (read_text(BL "max_brightness", value, sizeof(value)) <= 0 ||
	    read_text(BL "brightness", saved, sizeof(saved)) <= 0)
		return verdict(r, ST_FAIL, "no backlight device");
	max = number_after(value);
	add(r, "max ");
	add(r, value);
	add(r, " now ");
	add(r, saved);
	add(r, "\n");
	for (unsigned int i = 0; i < sizeof(levels) / sizeof(levels[0]); i++) {
		unsigned long period = 0, duty = 0, got, want;
		const char *text = level_text[i];

		add(r, "level ");
		add(r, text);
		if (levels[i] > max || write_text(BL "brightness", text) < 0) {
			add(r, " refused\n");
			continue;
		}
		msleep(1500); /* Visible on the screen: dim, then full. */
		if (pwm0_state(&period, &duty) < 0) {
			add(r, " no pwm state\n");
			continue;
		}
		/* No divider in this libc: compare duty/period with level/max within 2%. */
		got = duty * max;
		want = period * levels[i];
		add(r, " period ");
		addu(r, period);
		add(r, " duty ");
		addu(r, duty);
		add(r, "\n");
		good += period == 50000 && 50 * (got > want ? got - want : want - got) <= period * max;
	}
	if (write_text(BL "brightness", saved) < 0 ||
	    read_text(BL "actual_brightness", restored, sizeof(restored)) <= 0 ||
	    strcmp(restored, saved))
		return verdict(r, ST_FAIL, "previous brightness could not be confirmed");
	add(r, "restored ");
	add(r, saved);
	add(r, "\nLook: the screen dims, goes bright, then returns.\n");
	return verdict(r, good == 2 ? ST_PASS : good ? ST_PARTIAL : ST_FAIL,
		       good == 2 ? "PWM0 follows brightness; check the screen" : "PWM0 did not follow brightness");
}

static int hwmon_find(const char *name, char *dir, unsigned int size)
{
	char path[64], value[32];

	for (unsigned int i = 0; i < 8; i++) {
		char index[2] = { (char)('0' + i), 0 };

		strcpy(path, "/sys/class/hwmon/hwmon");
		append(path, index);
		append(path, "/");
		strcpy(value, path);
		append(value, "name");
		{
			char got[32];

			if (read_text(value, got, sizeof(got)) > 0 && !strcmp(got, name) && strlen(path) < size) {
				strcpy(dir, path);
				return 0;
			}
		}
	}
	return -1;
}

static int t_thermal(struct result *r)
{
	char dir[48], path[64], value[16];
	long low = 1000000, high = -1000000;
	unsigned int reads = 0;

	if (!exists(DT_TS))
		return verdict(r, ST_NA, "profile has no native temperature sensor");
	if (hwmon_find("atm7039s_tsensor", dir, sizeof(dir)) < 0)
		return verdict(r, ST_FAIL, "no atm7039s_tsensor hwmon device");
	for (unsigned int i = 0; i < 3; i++) {
		long mc;

		strcpy(path, dir);
		append(path, "temp1_input");
		if (read_text(path, value, sizeof(value)) <= 0) {
			add(r, "read failed errno ");
			addu(r, (unsigned long)errno);
			add(r, "\n");
			continue;
		}
		mc = value[0] == '-' ? -(long)number_after(value + 1) : (long)number_after(value);
		reads++;
		low = mc < low ? mc : low;
		high = mc > high ? mc : high;
		add(r, "temp1 ");
		add(r, value);
		strcpy(path, dir);
		append(path, "code");
		if (read_text(path, value, sizeof(value)) > 0) {
			add(r, " mC code ");
			add(r, value);
		}
		add(r, "\n");
		msleep(300);
	}
	if (!reads)
		return verdict(r, ST_FAIL, "sensor did not convert");
	if (reads < 3)
		return verdict(r, ST_PARTIAL, "some conversions failed");
	if (low < 0 || high > 100000)
		return verdict(r, ST_INCONCLUSIVE, "converts; value outside 0-100 C (calibration unknown)");
	return verdict(r, high - low <= 5000 ? ST_PASS : ST_PARTIAL,
		       high - low <= 5000 ? "plausible, stable SoC temperature" : "readings unstable");
}

#define WDT_DEV "/dev/watchdog0"
#define WDT_SYS "/sys/class/watchdog/watchdog0/"

static int wdt_open(int timeout)
{
	int fd = open(WDT_DEV, O_WRONLY | O_CLOEXEC);

	if (fd >= 0 && ioctl(fd, WDIOC_SETTIMEOUT, &timeout) < 0) {
		write(fd, "V", 1);
		close(fd);
		return -1;
	}
	return fd;
}

static void wdt_close(int fd)
{
	write(fd, "V", 1); /* magic close: the driver stops the timer */
	close(fd);
}

static int t_watchdog(struct result *r)
{
	char value[48], before[16], after[16];
	int fd, left = -1, steps = 0;

	if (!exists(DT_WDT))
		return verdict(r, ST_NA, "profile has no native watchdog");
	if (read_text(WDT_SYS "identity", value, sizeof(value)) <= 0 || !find(value, "soft mode"))
		return verdict(r, ST_FAIL, "no soft-mode TWD watchdog device");
	add(r, value);
	add(r, "\n");
	if (read_text(WDT_SYS "boot_control", value, sizeof(value)) > 0) {
		add(r, "control/resetstat ");
		add(r, value);
		add(r, "\n");
	}
	/* 1: start, ping, time left after 1 s checks the derived tick rate. */
	fd = wdt_open(4);
	if (fd < 0)
		return verdict(r, ST_FAIL, "could not start the watchdog");
	ioctl(fd, WDIOC_KEEPALIVE, 0);
	msleep(1000);
	ioctl(fd, WDIOC_GETTIMELEFT, &left);
	wdt_close(fd);
	add(r, "timeout 4 s, after 1 s left ");
	addu(r, left < 0 ? 0 : (unsigned long)left);
	add(r, " s\n");
	steps += left >= 2 && left <= 3;
	/* 2: no ping. The soft expiry is logged and counted; nothing resets. */
	if (read_text(WDT_SYS "soft_expiries", before, sizeof(before)) <= 0)
		strcpy(before, "?");
	fd = wdt_open(2);
	if (fd >= 0) {
		msleep(3500);
		wdt_close(fd);
	}
	if (read_text(WDT_SYS "soft_expiries", after, sizeof(after)) <= 0)
		strcpy(after, "?");
	add(r, "soft expiries ");
	add(r, before);
	add(r, " -> ");
	add(r, after);
	add(r, "\n");
	steps += before[0] != '?' && after[0] != '?' && number_after(after) == number_after(before) + 1;
	return verdict(r, steps == 2 ? ST_PASS : steps ? ST_PARTIAL : ST_FAIL,
		       steps == 2 ? "timer rate and soft expiry as expected; no reset"
				  : "watchdog timing or expiry differs");
}

/* ---- ATC2603C PMIC: MFD core, RTC and auxiliary ADC (read only) ---- */

#define RTC_CLASS "/sys/class/rtc/"
#define RTC_DRIVER "atc2603c-rtc"

/*
 * Finds the class device the ATC2603C driver registered, through its parent
 * device: it is not assumed to be rtc0, since another RTC can register first.
 * Lists every RTC class device, and returns how many exist; dir is set to
 * the PMIC one ("/sys/bus/platform/devices/atc2603c-rtc/rtc/rtcN/") or "".
 */
static int rtc_find(struct result *r, char *dir, unsigned int size)
{
	int seen = 0;

	dir[0] = '\0';
	for (unsigned int i = 0; i < 8; i++) {
		char index[2] = { (char)('0' + i), 0 }, path[80];

		path[0] = '\0';
		append(append(path, RTC_CLASS "rtc"), index);
		if (!exists(path))
			continue;
		seen++;
		path[0] = '\0';
		append(append(path, BOUND RTC_DRIVER "/rtc/rtc"), index);
		add(r, "rtc");
		add(r, index);
		add(r, exists(path) ? " is the PMIC RTC\n" : " is another RTC\n");
		if (exists(path) && !dir[0] && strlen(path) + 2 <= size)
			append(append(dir, path), "/");
	}
	return seen;
}

static int rtc_attr(const char *dir, const char *name, char *buffer, unsigned int size)
{
	char path[96];

	path[0] = '\0';
	append(append(path, dir), name);
	return read_text(path, buffer, size);
}

static int t_rtc(struct result *r)
{
	char dir[64], name[32], first[24], second[24], value[32];
	unsigned long t0, t1;

	if (!exists(DT_PMIC))
		return verdict(r, ST_NA, "profile has no native PMIC");
	if (!rtc_find(r, dir, sizeof(dir)) || !dir[0]) {
		/* Separate a probe failure from a missing class registration. */
		add(r, "driver " RTC_DRIVER);
		add(r, exists(BOUND RTC_DRIVER "/driver") ? " bound\n" : " NOT BOUND\n");
		if (!exists("/sys/bus/i2c/devices/1-0065/driver"))
			add(r, "ATC2603C MFD core not bound (prerequisite)\n");
		return verdict(r, ST_FAIL, exists(BOUND RTC_DRIVER "/driver") ? "PMIC RTC bound but not registered"
										: "no PMIC RTC device");
	}
	add(r, "PMIC RTC at ");
	add(r, dir);
	add(r, "\n");
	if (rtc_attr(dir, "name", name, sizeof(name)) <= 0)
		return verdict(r, ST_INCONCLUSIVE, "RTC registered; no class attributes (kernel lacks RTC_INTF_SYSFS)");
	add(r, name);
	add(r, "\n");
	if (rtc_attr(dir, "rtc_ctl", value, sizeof(value)) > 0) {
		add(r, "RTC_CTL ");
		add(r, value);
		add(r, "\n");
	}
	if (rtc_attr(dir, "since_epoch", first, sizeof(first)) <= 0) {
		add(r, "read errno ");
		addu(r, (unsigned long)errno);
		add(r, "\n");
		return verdict(r, ST_INCONCLUSIVE, "RTC registered; no valid time (not running or unset)");
	}
	if (rtc_attr(dir, "date", value, sizeof(value)) > 0) {
		add(r, value);
		add(r, " ");
	}
	if (rtc_attr(dir, "time", value, sizeof(value)) > 0)
		add(r, value);
	add(r, "\n");
	msleep(2200);
	if (rtc_attr(dir, "since_epoch", second, sizeof(second)) <= 0)
		return verdict(r, ST_PARTIAL, "second read failed");
	t0 = number_after(first);
	t1 = number_after(second);
	add(r, "epoch ");
	add(r, first);
	add(r, " -> ");
	add(r, second);
	add(r, "\n");
	if (t1 < t0 + 2 || t1 > t0 + 3)
		return verdict(r, ST_FAIL, "RTC did not advance about 2 s in 2.2 s");
	return verdict(r, t0 > 1262304000ul ? ST_PASS : ST_PARTIAL,
		       t0 > 1262304000ul ? "PMIC RTC reads and advances" : "advances; date before 2010 (unset)");
}

static int iio_find(const char *name, char *dir, unsigned int size)
{
	char path[64], got[32];

	for (unsigned int i = 0; i < 8; i++) {
		char index[2] = { (char)('0' + i), 0 };

		strcpy(path, "/sys/bus/iio/devices/iio:device");
		append(path, index);
		append(path, "/");
		strcpy(got, "");
		{
			char file[80];

			strcpy(file, path);
			append(file, "name");
			if (read_text(file, got, sizeof(got)) > 0 && !strcmp(got, name) && strlen(path) < size) {
				strcpy(dir, path);
				return 0;
			}
		}
	}
	return -1;
}

static int t_adc(struct result *r)
{
	static const struct { const char *file, *label; long low, high; } chans[] = {
		{ "in_voltage0_batv_input", "BATV mV", 3000, 4400 },
		{ "in_voltage2_syspwrv_input", "SYSPWRV mV", 3000, 5600 },
		{ "in_voltage4_svcc_input", "SVCC mV", 2500, 3700 },
		{ "in_voltage1_vbusv_input", "VBUSV mV", 0, 5600 },
		{ "in_voltage3_wallv_input", "WALLV mV", 0, 5600 },
		{ "in_temp7_ictemp_input", "ICTEMP mC", -20000, 100000 },
	};
	char dir[48], path[96], value[24];
	unsigned int read = 0, plausible = 0;

	if (!exists(DT_PMIC))
		return verdict(r, ST_NA, "profile has no native PMIC");
	if (iio_find("atc2603c-adc", dir, sizeof(dir)) < 0)
		return verdict(r, ST_FAIL, "no atc2603c-adc IIO device");
	strcpy(path, dir);
	append(path, "enables");
	if (read_text(path, value, sizeof(value)) > 0) {
		add(r, "AUXADC_CTL0/1 ");
		add(r, value);
		add(r, "\n");
	}
	for (unsigned int i = 0; i < sizeof(chans) / sizeof(chans[0]); i++) {
		long v;

		strcpy(path, dir);
		append(path, chans[i].file);
		add(r, chans[i].label);
		if (read_text(path, value, sizeof(value)) <= 0) {
			add(r, " read failed\n");
			continue;
		}
		read++;
		v = value[0] == '-' ? -(long)number_after(value + 1) : (long)number_after(value);
		add(r, " ");
		add(r, value);
		if (v >= chans[i].low && v <= chans[i].high) {
			plausible++;
			add(r, "\n");
		} else {
			add(r, " OUT OF RANGE\n");
		}
	}
	if (!read)
		return verdict(r, ST_INCONCLUSIVE, "no valid samples; ADC channel enables may be incomplete");
	if (plausible == sizeof(chans) / sizeof(chans[0]))
		return verdict(r, ST_PASS, "battery, system and die values plausible");
	return verdict(r, ST_PARTIAL, "some channels out of range (disabled channel or calibration)");
}

/* ---- SMP: CPUs, coherency, IPIs and local timers ---- */

/* ---- Audio (forward port: I2S0 + owl-dma + ATC2603C) ---- */

#define AUDIO_STATE BOUND "b0100000.audio/state"
#define AUDIO_PCM "/dev/snd/pcmC0D0p"
#define AUDIO_CTL "/dev/snd/controlC0"
#define AUDIO_AMP 0x04000000 /* approximately -30 dBFS square wave */

static int audio_ctl(const char *name, long value)
{
	struct snd_ctl_elem_value v;
	int fd = open(AUDIO_CTL, O_RDWR | O_CLOEXEC), ret;

	if (fd < 0)
		return -1;
	memset(&v, 0, sizeof(v));
	v.id.iface = SNDRV_CTL_ELEM_IFACE_MIXER;
	for (unsigned int i = 0; name[i] && i < sizeof(v.id.name) - 1; i++)
		v.id.name[i] = (unsigned char)name[i];
	v.value.integer.value[0] = value;
	ret = ioctl(fd, SNDRV_CTL_IOCTL_ELEM_WRITE, &v);
	close(fd);
	return ret;
}

static void hw_mask(struct snd_pcm_hw_params *p, int param, unsigned int bit)
{
	struct snd_mask *m = &p->masks[param - SNDRV_PCM_HW_PARAM_FIRST_MASK];

	memset(m, 0, sizeof(*m));
	m->bits[bit >> 5] = 1u << (bit & 31);
}

static void hw_value(struct snd_pcm_hw_params *p, int param, unsigned int value)
{
	struct snd_interval *i = &p->intervals[param - SNDRV_PCM_HW_PARAM_FIRST_INTERVAL];

	i->min = i->max = value;
	i->openmin = i->openmax = 0;
	i->integer = 1;
}

/*
 * Blocking playback of a square wave through the ALSA PCM ioctls, then
 * DRAIN. A stopped DMA makes the kernel's 10 s write timeout return EIO.
 * Returns 0 and the wall time from the first write to the end of DRAIN.
 */
static int audio_play(unsigned int rate, unsigned int half, unsigned int frames,
		      unsigned int *ms, const char **why)
{
	static int buf[2 * 1024];
	struct snd_pcm_hw_params p;
	unsigned int sent = 0, phase = 0, start, end;
	int fd = open(AUDIO_PCM, O_RDWR | O_CLOEXEC), ret = -1;

	*why = "open " AUDIO_PCM;
	if (fd < 0)
		return -1;
	memset(&p, 0, sizeof(p));
	memset(p.masks, 0xff, sizeof(p.masks));
	for (unsigned int i = 0; i < sizeof(p.intervals) / sizeof(p.intervals[0]); i++)
		p.intervals[i].max = ~0u;
	p.rmask = ~0u;
	hw_mask(&p, SNDRV_PCM_HW_PARAM_ACCESS, SNDRV_PCM_ACCESS_RW_INTERLEAVED);
	hw_mask(&p, SNDRV_PCM_HW_PARAM_FORMAT, SNDRV_PCM_FORMAT_S32_LE);
	hw_mask(&p, SNDRV_PCM_HW_PARAM_SUBFORMAT, SNDRV_PCM_SUBFORMAT_STD);
	hw_value(&p, SNDRV_PCM_HW_PARAM_CHANNELS, 2);
	hw_value(&p, SNDRV_PCM_HW_PARAM_RATE, rate);
	hw_value(&p, SNDRV_PCM_HW_PARAM_PERIOD_SIZE, 1024);
	hw_value(&p, SNDRV_PCM_HW_PARAM_PERIODS, 4);
	*why = "hw_params refused";
	if (ioctl(fd, SNDRV_PCM_IOCTL_HW_PARAMS, &p) < 0)
		goto out;
	*why = "prepare failed";
	if (ioctl(fd, SNDRV_PCM_IOCTL_PREPARE, 0) < 0)
		goto out;
	clock_ms(&start);
	while (sent < frames) {
		struct snd_xferi x = { 0 };
		unsigned int n = frames - sent < 1024 ? frames - sent : 1024;

		for (unsigned int i = 0; i < n; i++) {
			buf[2 * i] = buf[2 * i + 1] = phase < half ? AUDIO_AMP : -AUDIO_AMP;
			if (++phase == 2 * half)
				phase = 0;
		}
		x.buf = buf;
		x.frames = n;
		*why = "write failed (DMA did not consume the buffer)";
		if (ioctl(fd, SNDRV_PCM_IOCTL_WRITEI_FRAMES, &x) < 0 || x.result <= 0)
			goto out;
		sent += (unsigned int)x.result;
	}
	*why = "drain failed";
	if (ioctl(fd, SNDRV_PCM_IOCTL_DRAIN, 0) < 0)
		goto out;
	clock_ms(&end);
	*ms = end - start;
	ret = 0;
out:
	close(fd);
	return ret;
}

/* ms of wall time within 15 % of frames at rate (no division). */
static int audio_on_time(unsigned int ms, unsigned int rate, unsigned int frames)
{
	unsigned int took = ms * rate; /* ms x Hz = frames x 1000 */

	return took >= frames * 850u && took <= frames * 1150u;
}

static int t_audio(struct result *r)
{
	static const struct { unsigned int rate, half, frames; const char *name; } runs[] = {
		{ 48000, 55, 96000, "48 kHz, 2 s" },
		{ 44100, 25, 44100, "44.1 kHz, 1 s" },
	};
	char state[400];
	const char *why, *p;
	int good = 0, failed = 0, setup_ok;

	if (!dt_available(DT_AUDIO))
		return verdict(r, ST_NA, "audio is inactive in this profile");
	if (read_text(AUDIO_STATE, state, sizeof(state)) <= 0)
		return verdict(r, ST_FAIL, "atm7039s-audio did not bind");
	add(r, state);
	p = find(state, "paup ");
	setup_ok = find(state, "i2s0_pads i2s0") && p && p[5] == '0' && p[6] == ' ';
	if (!exists(AUDIO_PCM))
		return verdict(r, ST_FAIL, "no ALSA playback device");
	/* Keep automatic DMA timing silent; the manual speaker page tests routing. */
	if (audio_ctl("Speaker Playback Switch", 0) < 0 ||
	    audio_ctl("PA Playback Volume", 24) < 0)
		return verdict(r, ST_FAIL, "cannot set quiet playback controls");
	for (unsigned int i = 0; i < sizeof(runs) / sizeof(runs[0]); i++) {
		unsigned int ms = 0;

		add(r, runs[i].name);
		if (audio_play(runs[i].rate, runs[i].half, runs[i].frames, &ms, &why) < 0) {
			add(r, ": ");
			add(r, why);
			add(r, "\n");
			failed++;
			continue;
		}
		add(r, " played in ");
		addu(r, ms);
		add(r, " ms\n");
		good += audio_on_time(ms, runs[i].rate, runs[i].frames);
	}
	if (audio_ctl("Speaker Playback Switch", 0) < 0)
		return verdict(r, ST_FAIL, "cannot disable speaker switch");
	if (failed)
		return verdict(r, ST_FAIL, "playback did not complete");
	if (good != 2)
		return verdict(r, ST_PARTIAL, "playback rate differs from the sample rate");
	return verdict(r, setup_ok ? ST_PASS : ST_PARTIAL,
		       setup_ok ? "DMA paced both rates; hearing: Speaker page"
				: "paced, but pad mux or PA power-up differs");
}

/* Owner-answered speaker page: plays in a child bounded to 10 s. */
static int audio_tone(int enabled, unsigned int half)
{
	unsigned int start, now;
	int status = -1;
	pid_t pid = fork();

	if (pid == 0) {
		unsigned int ms;
		const char *why;
		int ok;

		ok = audio_ctl("Speaker Playback Switch", 0) >= 0 &&
		     audio_ctl("PA Playback Volume", 24) >= 0 &&
		     audio_ctl("Speaker Playback Switch", enabled) >= 0 &&
		     audio_play(48000, half, 72000, &ms, &why) == 0;
		if (audio_ctl("Speaker Playback Switch", 0) < 0)
			ok = 0;
		exit(ok ? 0 : 1);
	}
	if (pid < 0)
		return -1;
	clock_ms(&start);
	for (;;) {
		if (waitpid(pid, &status, WNOHANG) == pid) {
			int off = audio_ctl("Speaker Playback Switch", 0);
			return WIFEXITED(status) && !WEXITSTATUS(status) && off >= 0 ? 0 : -1;
		}
		clock_ms(&now);
		if (now - start > 10000) {
			kill(pid, SIGKILL);
			waitpid(pid, NULL, 0);
			(void)audio_ctl("Speaker Playback Switch", 0);
			return -1;
		}
		input_wait(NULL, 0, 50);
	}
}

/* ---- USB device mode (forward port: DWC3 glue + serial gadget) ---- */

#define USB_GLUE_STATE BOUND "b040cd00.usb-glue/state"
#define USB_UDC "/sys/class/udc/b0400000.usb"

static int t_usb(struct result *r)
{
	char state[300], udc[40], fn[40];
	static const char hello[] = "OpenOyster RG35XX USB serial OK\r\n";
	int fd;

	if (!dt_available(DT_USB))
		return verdict(r, ST_NA, "USB is inactive in this profile");
	if (read_text(USB_GLUE_STATE, state, sizeof(state)) <= 0)
		return verdict(r, ST_FAIL, "atm7039s-dwc3 glue did not bind");
	add(r, state);
	if (!exists(USB_UDC))
		return verdict(r, ST_FAIL, "DWC3 did not register a gadget controller");
	if (read_text(USB_UDC "/state", udc, sizeof(udc)) <= 0)
		return verdict(r, ST_FAIL, "UDC state unreadable");
	add(r, "UDC state ");
	add(r, udc);
	add(r, "\n");
	if (read_text(USB_UDC "/function", fn, sizeof(fn)) > 0) {
		add(r, "gadget ");
		add(r, fn);
		add(r, "\n");
	}
	if (strcmp(udc, "configured"))
		return verdict(r, ST_PARTIAL, "controller up; connect USB to a computer, run again");
	fd = open("/dev/ttyGS0", O_WRONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
	if (fd >= 0) {
		int n = write(fd, hello, sizeof(hello) - 1);

		close(fd);
		add(r, n == (int)sizeof(hello) - 1 ? "greeting written to ttyGS0\n" : "ttyGS0 write not accepted\n");
	}
	return verdict(r, ST_PASS, "a computer enumerated and configured the gadget");
}

/* ---- Display engine and LCDC (forward port: adopts the bootloader mode) ---- */

#define DISP_DIR BOUND "b02e0000.display/"

/* The number after "key " in text, or -1. */
static long field(const char *text, const char *key)
{
	const char *p = find(text, key);

	return p ? (long)number_after(p + strlen(key)) : -1;
}

static int t_display(struct result *r)
{
	char state[1024];
	long period, expected;
	int lcdc, de, measured;

	if (!exists(DT_DISPLAY))
		return verdict(r, ST_NA, "profile has no display node");
	if (!exists(DISP_DIR "driver"))
		return verdict(r, ST_FAIL, "atm7039s-display did not bind");
	/* Fails (-ETIMEDOUT) unless nine frame commits latch now. */
	measured = write_text(DISP_DIR "measure", "1") == 0;
	if (read_text(DISP_DIR "state", state, sizeof(state)) <= 0)
		return verdict(r, ST_FAIL, "display state unreadable");
	add(r, state);
	add(r, "\n");
	lcdc = find(state, "lcdc match") != NULL;
	de = find(state, "de match") != NULL;
	period = field(state, "period_us ");
	expected = field(state, "expected_us ");
	if (!measured || period <= 0)
		return verdict(r, ST_FAIL, "frame commit did not latch: no frame timing");
	add(r, "frame period ");
	addu(r, (unsigned long)period);
	add(r, " us, DT ");
	addu(r, (unsigned long)expected);
	add(r, " us\n");
	/* Within 10 %: 10 * |period - expected| <= expected, no division. */
	if (expected <= 0 || 10 * (period > expected ? period - expected : expected - period) > expected)
		return verdict(r, ST_PARTIAL, "frames run, period differs from the DT panel timing");
	if (!lcdc || !de)
		return verdict(r, ST_PARTIAL, !lcdc ? "LCDC registers differ from the vendor values for the DT"
						      : "DE layer differs from the simple-framebuffer");
	return verdict(r, ST_PASS, "running mode matches the DT; frames at the DT period");
}

static unsigned int cpus_possible(void)
{
	char text[16];

	if (read_text("/sys/devices/system/cpu/possible", text, sizeof(text)) <= 0)
		return 1;
	return !strcmp(text, "0") ? 1 : (unsigned int)number_after(text + 2) + 1;
}

static int smp_profile(struct result *r)
{
	if (cpus_possible() > 1)
		return 1;
	verdict(r, ST_NA, "CPU0-only profile");
	return 0;
}

static int pin(unsigned int cpu)
{
	unsigned long mask = 1ul << cpu;

	return (int)my_syscall3(__NR_sched_setaffinity, 0, sizeof(mask), &mask);
}

static int current_cpu(void)
{
	unsigned int cpu = ~0u;

	return my_syscall3(__NR_getcpu, &cpu, NULL, NULL) ? -1 : (int)cpu;
}

static void *shared_page(unsigned long bytes)
{
	void *p = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);

	return p == MAP_FAILED ? NULL : p;
}

/* Starts `count` workers, each pinned to its CPU; returns how many exited 0. */
static unsigned int workers(unsigned int count, int (*body)(unsigned int, void *), void *arg)
{
	pid_t pids[4];
	unsigned int ok = 0;

	for (unsigned int i = 0; i < count; i++) {
		pids[i] = fork();
		if (pids[i] == 0)
			exit(pin(i) ? 90 : body(i, arg));
	}
	for (unsigned int i = 0; i < count; i++) {
		int status = 0;

		if (pids[i] > 0 && waitpid(pids[i], &status, 0) == pids[i] &&
		    WIFEXITED(status) && WEXITSTATUS(status) == 0)
			ok++;
	}
	return ok;
}

#define SMP_REPORT "/sys/kernel/atm7039s_smp/report"

/*
 * The per-CPU dependent tests need CPUs 0-3 online. Without them they would
 * only measure the missing cores again, so they report BLOCKED and name the
 * prerequisite instead of running (OBS-015: CPU0 only).
 */
static int needs_four_cpus(struct result *r)
{
	char text[16] = "";

	if (cpus_possible() < 2)
		return 1; /* The test itself reports N/A. */
	read_text("/sys/devices/system/cpu/online", text, sizeof(text));
	if (!strcmp(text, "0-3"))
		return 1;
	add(r, "CPUs online ");
	add(r, text[0] ? text : "?");
	add(r, ", needs 0-3\nprerequisite: test cpus (secondary CPU startup)\n");
	verdict(r, ST_BLOCKED, "prerequisite unavailable: CPUs 1-3 not online");
	return 0;
}

static int t_cpus(struct result *r)
{
	char text[16], report[1200];
	unsigned int possible = cpus_possible();

	if (!smp_profile(r))
		return r->status;
	read_text("/sys/devices/system/cpu/online", text, sizeof(text));
	add(r, "possible ");
	addu(r, possible);
	add(r, " online ");
	add(r, text);
	add(r, "\n");
	/* The kernel's record of each secondary start: stage, result and registers. */
	if (read_text(SMP_REPORT, report, sizeof(report)) > 0) {
		add(r, report);
		add(r, "\n");
	} else if (exists("/sys/kernel/atm7039s_smp")) {
		add(r, "startup report unreadable\n");
	}
	return verdict(r, !strcmp(text, "0-3") ? ST_PASS : strcmp(text, "0") ? ST_PARTIAL : ST_FAIL,
		       !strcmp(text, "0-3") ? "four CPUs online" : "not all secondary CPUs started");
}

static int run_on(unsigned int cpu, void *arg)
{
	volatile unsigned int *seen = arg;
	unsigned int spin = 0;

	for (unsigned int i = 0; i < 2000000; i++)
		spin += i;
	seen[cpu] = (unsigned int)current_cpu() + 1;
	return spin ? 0 : 1;
}

static int t_percpu(struct result *r)
{
	volatile unsigned int *seen;
	unsigned int good = 0;

	if (!smp_profile(r))
		return r->status;
	seen = shared_page(4096);
	if (!seen)
		return verdict(r, ST_INCONCLUSIVE, "no shared memory");
	workers(4, run_on, (void *)seen);
	for (unsigned int i = 0; i < 4; i++) {
		add(r, "CPU");
		addu(r, i);
		add(r, seen[i] == i + 1 ? " ran its worker\n" : " worker missing\n");
		good += seen[i] == i + 1;
	}
	return verdict(r, good == 4 ? ST_PASS : good > 1 ? ST_PARTIAL : ST_FAIL,
		       good == 4 ? "a pinned worker ran on every CPU" : "some CPUs did not run work");
}

enum { RING_ROUNDS = 4000, RING_WORDS = 16, COUNT_ADDS = 100000 };

struct ring {
	unsigned int token, counter, errors, rounds[4];
	unsigned int pad[12];
	unsigned int payload[RING_WORDS];
};

static unsigned int pattern(unsigned int round, unsigned int cpu, unsigned int word)
{
	return (round * 2654435761u) ^ (cpu << 28) ^ (word * 0x9e3779b9u);
}

/* Token ring: each CPU checks the previous CPU's payload, then writes its own. */
static int ring_worker(unsigned int cpu, void *arg)
{
	struct ring *ring = arg;
	unsigned int previous = (cpu + 3) % 4;
	unsigned int deadline;

	for (unsigned int i = 0; i < COUNT_ADDS; i++)
		__atomic_fetch_add(&ring->counter, 1, __ATOMIC_RELAXED);
	if (clock_ms(&deadline) < 0)
		return 2;
	deadline += 20000;
	for (unsigned int round = 0; round < RING_ROUNDS; round++) {
		unsigned int now;

		while (__atomic_load_n(&ring->token, __ATOMIC_ACQUIRE) != round * 4 + cpu) {
			if (clock_ms(&now) < 0 || (int)(now - deadline) > 0)
				return 3;
			sched_yield();
		}
		for (unsigned int w = 0; w < RING_WORDS && (round || cpu); w++)
			if (ring->payload[w] != pattern(cpu ? round : round - 1, previous, w))
				__atomic_fetch_add(&ring->errors, 1, __ATOMIC_RELAXED);
		for (unsigned int w = 0; w < RING_WORDS; w++)
			ring->payload[w] = pattern(round, cpu, w);
		ring->rounds[cpu]++;
		__atomic_store_n(&ring->token, round * 4 + cpu + 1, __ATOMIC_RELEASE);
	}
	return 0;
}

static int t_coherency(struct result *r)
{
	struct ring *ring;
	unsigned int ok;

	if (!smp_profile(r))
		return r->status;
	ring = shared_page(4096);
	if (!ring)
		return verdict(r, ST_INCONCLUSIVE, "no shared memory");
	ok = workers(4, ring_worker, ring);
	add(r, "atomic adds ");
	addu(r, ring->counter);
	add(r, "/");
	addu(r, 4ul * COUNT_ADDS);
	add(r, "\nring handoffs ");
	addu(r, ring->token);
	add(r, "/");
	addu(r, 4ul * RING_ROUNDS);
	add(r, " payload errors ");
	addu(r, ring->errors);
	add(r, "\n");
	if (ok == 4 && ring->counter == 4 * COUNT_ADDS && ring->token == 4 * RING_ROUNDS && !ring->errors)
		return verdict(r, ST_PASS, "atomics and cross-CPU handoffs coherent");
	return verdict(r, ST_FAIL, ok == 4 ? "coherency check failed" : "a worker stalled or failed");
}

struct irq_counts {
	unsigned long twd[4], resched[4], call[4];
	int have_twd, have_resched;
};

static void count_columns(const char *line, unsigned long out[4])
{
	const char *p = strchr(line, ':');

	for (unsigned int i = 0; p && i < 4; i++) {
		p++;
		out[i] = number_after(p);
		while (*p == ' ')
			p++;
		while (*p >= '0' && *p <= '9')
			p++;
		p--;
	}
}

static void irq_snapshot(struct irq_counts *c)
{
	static char text[8192];
	char *line;
	int fd = open("/proc/interrupts", O_RDONLY | O_CLOEXEC), total = 0, n;

	memset(c, 0, sizeof(*c));
	if (fd < 0)
		return;
	while (total + 1 < (int)sizeof(text) && (n = read(fd, text + total, sizeof(text) - 1 - total)) > 0)
		total += n;
	close(fd);
	text[total] = '\0';
	for (line = text; line && *line; line = strchr(line, '\n') ? strchr(line, '\n') + 1 : NULL) {
		char *end = strchr(line, '\n');

		if (end)
			*end = '\0';
		/* "twd" on the ATM7039S; "arch_timer" on the generic test machine. */
		if (find(line, "twd") || find(line, "arch_timer")) {
			count_columns(line, c->twd);
			c->have_twd = 1;
		} else if (find(line, "Rescheduling")) {
			count_columns(line, c->resched);
			c->have_resched = 1;
		} else if (find(line, "Function call")) {
			/* Remote wake-ups queued on the target CPU arrive as function-call IPIs. */
			count_columns(line, c->call);
		}
		if (end)
			*end = '\n';
	}
}

/*
 * The kernel's view of the local timer from /proc/timer_list: the clock event rate it was
 * configured with (mult/shift; PR #17: the TWD rate now comes from the device tree, not from
 * calibration) and jiffies, which the tick code derives from the clocksource, so the jiffies
 * rate over a measured interval is HZ independently of the TWD.
 */
struct timer_view {
	unsigned long jiffies, rate_hz;
};

static void timer_view(struct timer_view *v)
{
	static char text[32768];
	const char *p;
	int fd = open("/proc/timer_list", O_RDONLY | O_CLOEXEC), total = 0, n;

	memset(v, 0, sizeof(*v));
	if (fd < 0)
		return;
	while (total + 1 < (int)sizeof(text) && (n = read(fd, text + total, sizeof(text) - 1 - total)) > 0)
		total += n;
	close(fd);
	text[total] = '\0';
	p = find(text, "jiffies: ");
	if (p)
		v->jiffies = number_after(p + 9);
	p = find(text, "Clock Event Device: local_timer");
	if (!p)
		p = find(text, "Clock Event Device: arch_sys_timer");
	if (p) {
		const char *mult = find(p, " mult:"), *shift = find(p, " shift:");

		if (mult && shift) {
			unsigned long long m = number_after(mult + 6);
			unsigned int sh = (unsigned int)number_after(shift + 7);

			if (sh && sh < 64)
				v->rate_hz = (unsigned long)((m * 1000000000ull + (1ull << (sh - 1))) >> sh);
		}
	}
}

enum { IRQ_BUSY_MS = 1000, IPI_ROUNDS = 200 };

/* No divider in this libc (no __aeabi_uidiv): shift-subtract, b != 0. */
static unsigned long udiv(unsigned long a, unsigned long b)
{
	unsigned long q = 0, bit = 1;

	while (b <= (a >> 1) && !(b & (1ul << (sizeof(b) * 8 - 1)))) {
		b <<= 1;
		bit <<= 1;
	}
	for (; bit; b >>= 1, bit >>= 1)
		if (a >= b) {
			a -= b;
			q |= bit;
		}
	return q;
}

/* Keeps its CPU busy, so NO_HZ_IDLE cannot stop that CPU's tick during the window. */
static int busy_worker(unsigned int cpu, void *arg)
{
	unsigned int start, now;
	volatile unsigned int spin = 0;

	(void)cpu;
	(void)arg;
	if (clock_ms(&start) < 0)
		return 2;
	do {
		for (unsigned int i = 0; i < 10000; i++)
			spin += i;
		if (clock_ms(&now) < 0)
			return 2;
	} while ((int)(now - start) < IRQ_BUSY_MS);
	return 0;
}

/*
 * One byte bounces IPI_ROUNDS times between a process pinned to `cpu` and one pinned to the
 * next CPU. Each side sleeps in read() between rounds, so every wake-up of the other CPU needs
 * an inter-processor interrupt (rescheduling or function call). Run for every CPU in turn, each
 * CPU is woken about 2 * IPI_ROUNDS times.
 */
static int ipi_pair(unsigned int cpu)
{
	int ping[2], pong[2], status = 0, ok = 1;
	unsigned int peer = (cpu + 1) % 4;
	pid_t pid;
	char byte = 0;

	if (pipe(ping) < 0)
		return 0;
	if (pipe(pong) < 0) {
		close(ping[0]);
		close(ping[1]);
		return 0;
	}
	pid = fork();
	if (pid == 0) {
		int fail = pin(peer) ? 90 : 0;

		for (unsigned int i = 0; !fail && i < IPI_ROUNDS; i++)
			if (read(ping[0], &byte, 1) != 1 || write(pong[1], &byte, 1) != 1)
				fail = 91;
		exit(fail);
	}
	if (pid < 0 || pin(cpu))
		ok = 0;
	for (unsigned int i = 0; ok && i < IPI_ROUNDS; i++)
		if (write(ping[1], &byte, 1) != 1 || read(pong[0], &byte, 1) != 1)
			ok = 0;
	close(ping[0]);
	close(ping[1]);
	close(pong[0]);
	close(pong[1]);
	if (pid > 0 && (waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status)))
		ok = 0;
	return ok;
}

static int t_irqs(struct result *r)
{
	struct irq_counts before, mid, after;
	struct timer_view v0, v1;
	unsigned int t0, t1, ticking = 0, in_range = 0, woken = 0, pairs = 0, busy;
	unsigned long hz = 0, low, high;
	unsigned long mask = 0xful;

	if (!smp_profile(r))
		return r->status;
	/* Phase 1: every CPU busy for IRQ_BUSY_MS; each must tick at about HZ. */
	timer_view(&v0);
	irq_snapshot(&before);
	if (clock_ms(&t0) < 0)
		return verdict(r, ST_INCONCLUSIVE, "no monotonic clock");
	busy = workers(4, busy_worker, NULL);
	clock_ms(&t1);
	irq_snapshot(&mid);
	timer_view(&v1);
	if (t1 != t0 && v1.jiffies != v0.jiffies)
		hz = udiv((v1.jiffies - v0.jiffies) * 1000ul + ((t1 - t0) >> 1), t1 - t0);
	add(r, "timer ");
	addu(r, udiv(v1.rate_hz, 1000));
	add(r, " kHz, HZ ");
	addu(r, hz);
	add(r, " (jiffies over ");
	addu(r, t1 - t0);
	add(r, " ms)\n");
	/* A busy CPU takes HZ ticks a second; a wrong TWD rate scales this (early or late events). */
	low = udiv(hz * IRQ_BUSY_MS * 8, 10000);
	high = udiv(hz * (t1 - t0) * 13, 10000) + 2;
	for (unsigned int i = 0; i < 4; i++) {
		unsigned long d = mid.twd[i] - before.twd[i];

		add(r, "CPU");
		addu(r, i);
		add(r, " busy twd +");
		addu(r, d);
		add(r, d >= low && d <= high ? "\n" : " (out of range)\n");
		ticking += d > 0;
		in_range += hz && d >= low && d <= high;
	}
	add(r, "expected ");
	addu(r, low);
	add(r, "-");
	addu(r, high);
	add(r, " ticks per CPU\n");
	/* Phase 2: deliberate cross-CPU wake-ups; count the IPIs each CPU received. */
	for (unsigned int i = 0; i < 4; i++)
		pairs += ipi_pair(i);
	irq_snapshot(&after);
	my_syscall3(__NR_sched_setaffinity, 0, sizeof(mask), &mask);
	for (unsigned int i = 0; i < 4; i++) {
		unsigned long resched = after.resched[i] - mid.resched[i], call = after.call[i] - mid.call[i];

		add(r, "CPU");
		addu(r, i);
		add(r, " IPI resched +");
		addu(r, resched);
		add(r, " call +");
		addu(r, call);
		add(r, "\n");
		woken += resched + call >= IPI_ROUNDS / 2;
	}
	add(r, "ping-pong pairs ");
	addu(r, pairs);
	add(r, "/4, ");
	addu(r, IPI_ROUNDS);
	add(r, " rounds each, need ");
	addu(r, IPI_ROUNDS / 2);
	add(r, " IPIs per CPU\n");
	if (!mid.have_twd || !after.have_resched)
		return verdict(r, ST_INCONCLUSIVE, "twd or IPI line missing in /proc/interrupts");
	if (!hz || busy != 4 || pairs != 4)
		return verdict(r, ST_INCONCLUSIVE, !hz ? "no jiffies in /proc/timer_list" : "a worker failed");
	if (in_range == 4 && woken == 4)
		return verdict(r, ST_PASS, "local timers tick at HZ and IPIs arrive on all CPUs");
	return verdict(r, ticking && woken ? ST_PARTIAL : ST_FAIL,
		       in_range != 4 ? "a CPU's local timer rate differs from HZ" : "a CPU received too few IPIs");
}

static void stream_hash(unsigned int seed, unsigned char digest[32])
{
	unsigned int block[1024], x = seed * 0x9e3779b9u + 1;
	struct sha256 s;

	sha256_init(&s);
	for (unsigned int b = 0; b < 512; b++) {
		for (unsigned int i = 0; i < 1024; i++) {
			x ^= x << 13;
			x ^= x >> 17;
			x ^= x << 5;
			block[i] = x;
		}
		sha256_add(&s, (const unsigned char *)block, sizeof(block));
	}
	sha256_end(&s, digest);
}

static int compute_worker(unsigned int cpu, void *arg)
{
	unsigned char (*digests)[32] = arg;

	stream_hash(cpu + 1, digests[cpu]);
	return 0;
}

static int t_compute(struct result *r)
{
	unsigned char (*digests)[32], serial[32];
	unsigned int t0, t1, t2, match = 0;

	if (!smp_profile(r))
		return r->status;
	digests = shared_page(4096);
	if (!digests || clock_ms(&t0) < 0)
		return verdict(r, ST_INCONCLUSIVE, "no shared memory or clock");
	workers(4, compute_worker, digests);
	clock_ms(&t1);
	pin(0);
	for (unsigned int i = 0; i < 4; i++) {
		stream_hash(i + 1, serial);
		match += !memcmp(serial, digests[i], 32);
	}
	clock_ms(&t2);
	add(r, "4 x 2 MiB SHA-256: parallel ");
	addu(r, t1 - t0);
	add(r, " ms, CPU0 alone ");
	addu(r, t2 - t1);
	add(r, " ms\nresults matching ");
	addu(r, match);
	add(r, "/4\n");
	return verdict(r, match == 4 ? ST_PASS : ST_FAIL,
		       match == 4 ? "parallel results equal CPU0 results" : "parallel results differ");
}

/* ---- The test table ---- */

enum group { G_NONE, G_STORAGE, G_DMA, G_I2C, G_SMP, G_BACKLIGHT, G_THERMAL, G_WATCHDOG, G_AUDIO, G_USB, G_DISPLAY, G_COUNT };

struct test {
	const char *id, *title;
	int (*run)(struct result *);
	int (*needs)(struct result *); /* 0: prerequisite unavailable, result set BLOCKED */
	enum group group;
	unsigned int timeout_s;
	struct result result;
	unsigned int runs;
};

static struct test tests[] = {
	{ .id = "wiring", .title = "Controller wiring (22 pads)", .run = NULL, .group = G_NONE, .timeout_s = 0 },
	{ .id = "koriki", .title = "Controller (Koriki rule, 17)", .run = NULL, .group = G_NONE, .timeout_s = 0 },
	{ .id = "drivers", .title = "Drivers bound", .run = t_drivers, .group = G_NONE, .timeout_s = 10 },
	{ .id = "clocks", .title = "Clock tree (native CMU)", .run = t_clocks, .group = G_NONE, .timeout_s = 10 },
	{ .id = "dma", .title = "DMA memcpy (dmatest)", .run = t_dma, .group = G_DMA, .timeout_s = 30 },
	{ .id = "card", .title = "TF1 card after SCR", .run = t_card, .group = G_STORAGE, .timeout_s = 10 },
	{ .id = "protect", .title = "TF1 write protection", .run = t_protect, .group = G_STORAGE, .timeout_s = 10 },
	{ .id = "sectors", .title = "TF1 LBA 4097, 4098", .run = t_sectors, .group = G_STORAGE, .timeout_s = 30 },
	{ .id = "multiblock", .title = "TF1 multiblock 1.7 MiB", .run = t_multiblock, .group = G_STORAGE, .timeout_s = 60 },
	{ .id = "repeat", .title = "TF1 repeat reads x3", .run = t_repeat, .group = G_STORAGE, .timeout_s = 90 },
	{ .id = "pmic", .title = "I2C1 PMIC identity", .run = t_pmic, .group = G_I2C, .timeout_s = 10 },
	{ .id = "backlight", .title = "Backlight via PWM0", .run = t_backlight, .group = G_BACKLIGHT, .timeout_s = 15 },
	{ .id = "thermal", .title = "SoC temperature", .run = t_thermal, .group = G_THERMAL, .timeout_s = 10 },
	{ .id = "watchdog", .title = "Watchdog (soft, no reset)", .run = t_watchdog, .group = G_WATCHDOG, .timeout_s = 20 },
	{ .id = "rtc", .title = "PMIC real-time clock", .run = t_rtc, .group = G_I2C, .timeout_s = 10 },
	{ .id = "adc", .title = "PMIC voltages (ADC)", .run = t_adc, .group = G_I2C, .timeout_s = 10 },
	{ .id = "audio", .title = "Audio playback (I2S, DMA)", .run = t_audio, .group = G_AUDIO, .timeout_s = 30 },
	{ .id = "speaker", .title = "Speaker check (you answer)", .run = NULL, .group = G_NONE, .timeout_s = 0 },
	{ .id = "usb", .title = "USB device (to a computer)", .run = t_usb, .group = G_USB, .timeout_s = 10 },
	{ .id = "display", .title = "Display mode and frame rate", .run = t_display, .group = G_DISPLAY, .timeout_s = 10 },
	{ .id = "screen", .title = "Screen check (you answer)", .run = NULL, .group = G_NONE, .timeout_s = 0 },
	{ .id = "cpus", .title = "CPUs online", .run = t_cpus, .group = G_SMP, .timeout_s = 10 },
	{ .id = "percpu", .title = "Per-CPU execution", .run = t_percpu, .needs = needs_four_cpus, .group = G_SMP, .timeout_s = 20 },
	{ .id = "coherency", .title = "Cross-CPU coherency", .run = t_coherency, .needs = needs_four_cpus, .group = G_SMP, .timeout_s = 40 },
	{ .id = "irqs", .title = "Local timers and IPIs", .run = t_irqs, .needs = needs_four_cpus, .group = G_SMP, .timeout_s = 40 },
	{ .id = "compute", .title = "Parallel computation", .run = t_compute, .needs = needs_four_cpus, .group = G_SMP, .timeout_s = 90 },
	{ .id = "log", .title = "Kernel log errors", .run = t_log, .group = G_NONE, .timeout_s = 10 },
};
enum { TEST_COUNT = sizeof(tests) / sizeof(tests[0]) };
static int group_stalled[G_COUNT];
static int dma_stalled;

static int dma_group(enum group group)
{
	return group == G_DMA || group == G_STORAGE || group == G_AUDIO;
}

static void reap_tests(void)
{
	while (waitpid(-1, NULL, WNOHANG) > 0)
		;
}

static void wiring_status(void)
{
	unsigned int n = rows_tested();
	struct result *r = &tests[0].result;

	r->len = 0;
	r->text[0] = '\0';
	add(r, "rows tested ");
	addu(r, n);
	add(r, "/22, input loss ");
	addu(r, raw.dropped);
	add(r, "\n");
	r->status = !n ? ST_NOT_TESTED : n == ROW_COUNT && !raw.dropped ? ST_PASS : ST_PARTIAL;

	r = &tests[1].result;
	n = controller_count(diagnostics.verified);
	r->len = 0;
	r->text[0] = '\0';
	add(r, "Koriki rule ");
	add(r, koriki_names[koriki.choice]);
	add(r, ", controls tested ");
	addu(r, n);
	add(r, "/17\n");
	r->status = !n ? ST_NOT_TESTED :
		    n == 17 && (koriki.choice == KORIKI_DROP_A || koriki.choice == KORIKI_DROP_C) ? ST_PASS :
		    ST_PARTIAL;
}

static void log_result(const struct test *t)
{
	int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
	const char *line = t->result.text, *end;

	out("SUITE ");
	out(t->id);
	out(" ");
	out(status_names[t->result.status]);
	out("\n");
	for (; *line; line = end + 1) {
		char record[200] = "<5>SUITE ";

		end = strchr(line, '\n');
		if (!end)
			end = line + strlen(line);
		append(record, t->id);
		append(record, " ");
		strncat(record, line, (size_t)(end - line) < 150 ? (size_t)(end - line) : 150);
		if (fd >= 0)
			write(fd, record, strlen(record));
		out(record + 3);
		out("\n");
		if (!*end)
			break;
	}
	if (fd >= 0)
		close(fd);
}

/* Runs one non-interactive test in a child, bounded by the test's deadline. */
static void run_test(unsigned int index)
{
	struct test *t = &tests[index];
	struct result *r = &t->result;
	struct pollfd done;
	int pipefd[2], got = 0;
	pid_t pid;
	unsigned int start, now;

	memset(r, 0, sizeof(*r));
	t->runs++;
	reap_tests();
	if (dma_group(t->group) && (dma_stalled || dma_unconfirmed())) {
		verdict(r, ST_NOT_TESTED, "DMA state uncertain; recover before another DMA workload");
		log_result(t);
		return;
	}
	if (t->group && group_stalled[t->group]) {
		verdict(r, ST_NOT_TESTED, "earlier kernel request may still be running; recover before retry");
		log_result(t);
		return;
	}
	if (t->needs && !t->needs(r)) {
		log_result(t);
		return;
	}
	if (pipe(pipefd) < 0) {
		verdict(r, ST_INCONCLUSIVE, "no pipe");
		return;
	}
	pid = fork();
	if (pid == 0) {
		struct result child = { 0 };

		close(pipefd[0]);
		if (setpgid(0, 0) < 0)
			exit(1);
		t->run(&child);
		write(pipefd[1], &child, sizeof(child));
		exit(0);
	}
	if (pid > 0)
		setpgid(pid, pid);
	close(pipefd[1]);
	done = (struct pollfd){ .fd = pipefd[0], .events = POLLIN };
	clock_ms(&start);
	while (pid > 0 && got < (int)sizeof(*r)) {
		int n;

		clock_ms(&now);
		if (now - start >= t->timeout_s * 1000u)
			break;
		if (input_wait(&done, 1, (int)(t->timeout_s * 1000u - (now - start))) <= 0)
			continue;
		n = read(pipefd[0], (char *)r + got, sizeof(*r) - got);
		if (n <= 0)
			break;
		got += n;
	}
	close(pipefd[0]);
	if (got != (int)sizeof(*r)) {
		memset(r, 0, sizeof(*r));
		if (pid > 0) {
			kill(-pid, SIGKILL);
			kill(pid, SIGKILL);
			if (t->group)
				group_stalled[t->group] = 1;
			if (dma_group(t->group))
				dma_stalled = 1;
		}
		verdict(r, ST_INCONCLUSIVE, pid > 0 ? "no result; kernel request may still be running"
					    : "could not start the test");
	} else if (r->uncertain && dma_group(t->group)) {
		dma_stalled = 1;
	}
	reap_tests();
	r->text[sizeof(r->text) - 1] = '\0';
	log_result(t);
}

/* ---- Screens ---- */

enum spage { S_HOME, S_LIST, S_DETAIL, S_WIRING, S_KORIKI, S_RESULTS, S_ABOUT, S_EXPORTED, S_SPEAKER, S_SCREEN };
static const char *const spage_names[] = {
	"Home", "Tests", "Details", "Controller wiring", "Controller (Koriki rule)", "Results",
	"About this build", "Exported", "Speaker check", "Screen check",
};
static const char *const suite_home[] = {
	"Tests", "Run all compatible tests", "Repeat failed tests", "Results", "Export results",
	"About this build",
};
enum { SUITE_HOME_ITEMS = 6, LIST_Y = 66, ROW_H = 20, LIST_ROWS = 18, RESULT_Y = 70, RESULT_H = 12,
       RESULT_LABEL_Y = 60 };
_Static_assert(RESULT_Y + RESULT_H * TEST_COUNT + 4 + 8 <= 428, "Results rows overlap the footer");
/* PR #17 (OBS-016): the 8-pixel profile/build label at y 64 overlapped the first row at y 70. */
_Static_assert(RESULT_LABEL_Y >= 58 && RESULT_LABEL_Y + 8 + 2 <= RESULT_Y,
	       "Results build label overlaps the title bar or the first row");

struct suite {
	enum spage page;
	unsigned int selected, test, scroll; /* scroll: first Details line shown */
};

static unsigned int status_color(int status)
{
	return status == ST_PASS ? selected_fill
	       : status == ST_NOT_TESTED || status == ST_NA || status == ST_BLOCKED ? muted : unknown;
}

static void list_draw(unsigned int selected)
{
	/* A window of LIST_ROWS rows that follows the selection. */
	unsigned int first = selected >= LIST_ROWS ? selected - LIST_ROWS + 1 : 0;

	for (unsigned int i = first; i < TEST_COUNT && i < first + LIST_ROWS; i++) {
		int y = LIST_Y + ROW_H * (int)(i - first);
		unsigned int fill = i == selected ? selected_fill : bg;

		screen_rect(20, y, 600, ROW_H - 2, fill);
		screen_text(28, y + 1, tests[i].title, 2, i == selected ? bg : ink, fill);
		screen_text(500, y + 5, status_names[tests[i].result.status], 1,
			    i == selected ? bg : status_color(tests[i].result.status), fill);
	}
}

enum { WRAP_COLS = 75, DETAIL_Y = 124, DETAIL_LINES = 21, DETAIL_STEP = 10 };

/*
 * Lays text out in screen lines of at most WRAP_COLS characters (scale 1 from
 * x 27), breaking long lines at a space where one is near and indenting the
 * continuation. Draws display lines first .. first + count - 1 from y, and
 * returns the number of display lines the whole text needs.
 */
static unsigned int text_draw(const char *text, unsigned int first, unsigned int count, int y)
{
	char line[WRAP_COLS + 1];
	unsigned int index = 0;

	while (*text) {
		int continued = 0;

		for (;;) {
			unsigned int room = continued ? WRAP_COLS - 2 : WRAP_COLS, len = 0, take;

			while (text[len] && text[len] != '\n')
				len++;
			take = len;
			if (len > room) {
				take = room;
				while (take > room / 2 && text[take] != ' ')
					take--;
				if (text[take] != ' ')
					take = room;
			}
			if (index >= first && index < first + count) {
				unsigned int at = 0;

				if (continued) {
					line[at++] = ' ';
					line[at++] = ' ';
				}
				memcpy(line + at, text, take);
				line[at + take] = '\0';
				screen_text(27, y, line, 1, ink, bg);
				y += 14;
			}
			index++;
			text += take;
			if (take == len)
				break;
			while (*text == ' ')
				text++;
			if (!*text || *text == '\n')
				break;
			continued = 1;
		}
		if (*text == '\n')
			text++;
	}
	return index;
}

static unsigned int detail_lines(unsigned int index)
{
	const struct test *t = &tests[index];

	return t->result.status == ST_NOT_TESTED && !t->result.len ? 1 : text_draw(t->result.text, ~0u, 0, 0);
}

static void detail_draw(unsigned int index, unsigned int scroll)
{
	const struct test *t = &tests[index];
	unsigned int total = detail_lines(index);

	header("Details");
	screen_text(27, 70, t->title, 2, ink, bg);
	screen_text(27, 96, status_names[t->result.status], 2, status_color(t->result.status), bg);
	screen_text(260, 100, "runs", 1, muted, bg);
	screen_number(300, 100, t->runs, 1, ink, bg);
	if (total > DETAIL_LINES) {
		/* "lines a-b of n" */
		screen_text(380, 100, "lines", 1, muted, bg);
		screen_number(428, 100, scroll + 1, 1, ink, bg);
		screen_text(460, 100, "-", 1, muted, bg);
		screen_number(472, 100, scroll + DETAIL_LINES < total ? scroll + DETAIL_LINES : total, 1, ink, bg);
		screen_text(504, 100, "of", 1, muted, bg);
		screen_number(524, 100, total, 1, ink, bg);
	}
	text_draw(t->result.status == ST_NOT_TESTED && !t->result.len ? "Not run yet." : t->result.text,
		  scroll, DETAIL_LINES, DETAIL_Y);
	footer(total > DETAIL_LINES ? "A Run again  Up/Down Scroll  B Back" : "A Run again    B Back");
}

static void suite_results_draw(void)
{
	unsigned int counts[ST_COUNT] = { 0 };

	header("Results");
	screen_text(27, RESULT_LABEL_Y, ATM_SUITE_PROFILE "  " ATM_BUILD_ID, 1, muted, bg);
	for (unsigned int i = 0; i < TEST_COUNT; i++) {
		int y = RESULT_Y + RESULT_H * (int)i;
		const char *first = tests[i].result.text;
		char summary[44];
		unsigned int len = 0;

		/* The last line holds the verdict summary. */
		for (const char *p = first; *p; p++)
			if (*p == '\n' && p[1])
				first = p + 1;
		while (first[len] && first[len] != '\n' && len < sizeof(summary) - 1)
			len++;
		memcpy(summary, first, len);
		summary[len] = '\0';
		counts[tests[i].result.status]++;
		screen_text(27, y, tests[i].id, 1, ink, bg);
		screen_text(123, y, status_names[tests[i].result.status], 1,
			    status_color(tests[i].result.status), bg);
		screen_text(235, y, summary, 1, muted, bg);
	}
	{
		int y = RESULT_Y + RESULT_H * TEST_COUNT + 4, x = 27;

		for (unsigned int s = 1; s < ST_COUNT; s++) {
			screen_text(x, y, status_names[s], 1, status_color((int)s), bg);
			x += 8 * (int)strlen(status_names[s]) + 6;
			screen_number(x, y, counts[s], 1, ink, bg);
			x += 34;
		}
	}
	footer("B Back");
}

/* S_SPEAKER page state: which tones played, and whether each finished. */
static struct {
	int played[2], ok[2];
} speaker;

static void speaker_draw(void)
{
	header("Speaker check (you answer)");
	screen_text(27, 70, "A  Play tone 1: LOW pitch, speaker OFF", 2, ink, bg);
	screen_text(27, 98, "X  Play tone 2: HIGH pitch, speaker ON", 2, ink, bg);
	screen_text(27, 132, "Tone 1", 2, muted, bg);
	screen_text(130, 132, !speaker.played[0] ? "not played" : speaker.ok[0] ? "played" : "FAILED", 2,
		    speaker.played[0] && !speaker.ok[0] ? unknown : ink, bg);
	screen_text(27, 158, "Tone 2", 2, muted, bg);
	screen_text(130, 158, !speaker.played[1] ? "not played" : speaker.ok[1] ? "played" : "FAILED", 2,
		    speaker.played[1] && !speaker.ok[1] ? unknown : ink, bg);
	screen_text(27, 200, "Play both, then answer from the speaker:", 2, ink, bg);
	screen_text(27, 228, "UP     heard only tone 1 (low)", 2, ink, bg);
	screen_text(27, 254, "DOWN   heard only tone 2 (high)", 2, ink, bg);
	screen_text(27, 280, "LEFT   heard both", 2, ink, bg);
	screen_text(27, 306, "RIGHT  heard neither", 2, ink, bg);
	screen_text(27, 340, "Unplug earphones. Quiet test tones.", 2, muted, bg);
	footer("A/X Play    D-pad Answer    B Back");
}

/* Sets the speaker test result from the owner's answer (INPUT_UP .. INPUT_RIGHT). */
static void speaker_answer(struct test *t, int key)
{
	static const char *const heard[] = {
		"owner heard only muted tone 1\n", "owner heard only enabled tone 2\n",
		"owner heard both tones\n", "owner heard neither tone\n",
	};
	struct result *r = &t->result;
	char state[400];

	memset(r, 0, sizeof(*r));
	t->runs++;
	add(r, heard[key - INPUT_UP]);
	if (read_text(AUDIO_STATE, state, sizeof(state)) > 0) {
		const char *line = find(state, "earphone_line ");

		if (line) {
			add(r, "earphone detect line ");
			add(r, line[14] == '1' ? "1\n" : "0\n");
		}
	}
	if (key == INPUT_UP)
		verdict(r, ST_FAIL, "muted tone audible; speaker routing incorrect");
	else if (key == INPUT_DOWN)
		verdict(r, ST_PASS, "speaker plays only with logical switch on");
	else if (key == INPUT_LEFT)
		verdict(r, ST_FAIL, "speaker audible with logical switch off");
	else
		verdict(r, ST_FAIL, "no sound from the speaker");
	log_result(t);
}

/* S_SCREEN page state: the last flip's outcome. */
static struct {
	int shown, ok;
} screen_check;

#define SCREEN_HOLD "4000"

static void screen_draw(void)
{
	header("Screen check (you answer)");
	screen_text(27, 70, "A  Show colour bars for 4 s", 2, ink, bg);
	screen_text(27, 96, "This screen comes back by itself.", 2, muted, bg);
	screen_text(27, 132, "Bars", 2, muted, bg);
	screen_text(130, 132, !screen_check.shown ? "not shown" : screen_check.ok ? "shown, restored" : "FAILED", 2,
		    screen_check.shown && !screen_check.ok ? unknown : ink, bg);
	screen_text(27, 170, "Expected, left to right, 8 bars:", 2, ink, bg);
	screen_text(27, 196, "red green blue white", 2, ink, bg);
	screen_text(27, 222, "cyan magenta yellow black", 2, ink, bg);
	screen_text(27, 262, "UP     saw exactly those bars", 2, ink, bg);
	screen_text(27, 288, "DOWN   saw bars, other colours/order", 2, ink, bg);
	screen_text(27, 314, "RIGHT  screen did not change", 2, ink, bg);
	footer("A Show    D-pad Answer    B Back");
}

/* Flips to the driver's bars, then waits for the in-kernel restore. */
static int screen_flip(void)
{
	char state[1024];
	int i;

	if (write_text(DISP_DIR "flip", SCREEN_HOLD) != 0)
		return -1;
	for (i = 0; i < 60; i++) {
		msleep(100);
		if (read_text(DISP_DIR "state", state, sizeof(state)) > 0 && find(state, "flipped 0"))
			return i >= 30 ? 0 : -1;
	}
	write_text(DISP_DIR "flip", "0");
	return -1;
}

static void screen_answer(struct test *t, int key)
{
	struct result *r = &t->result;
	char state[1024];

	memset(r, 0, sizeof(*r));
	t->runs++;
	add(r, key == INPUT_UP ? "owner saw the 8 bars in order\n"
	       : key == INPUT_DOWN ? "owner saw bars in other colours or order\n"
				   : "owner saw no change\n");
	if (read_text(DISP_DIR "state", state, sizeof(state)) > 0)
		add(r, state);
	if (key == INPUT_UP)
		verdict(r, ST_PASS, "DE scans out a driver-owned buffer; ARGB32 order as the vendor");
	else if (key == INPUT_DOWN)
		verdict(r, ST_PARTIAL, "DE scans out the buffer; colour format differs");
	else
		verdict(r, ST_FAIL, "layer address change not shown");
	log_result(t);
}

static void suite_draw(const struct suite *s)
{
	switch (s->page) {
	case S_HOME:
		header(ATM_SUITE_PROFILE);
		menu_draw(suite_home, SUITE_HOME_ITEMS, s->selected);
		footer("D-pad Move    A Open");
		break;
	case S_LIST:
		header("Tests");
		list_draw(s->selected);
		footer("A Run/open  X Details  B Back");
		break;
	case S_DETAIL:
		detail_draw(s->test, s->scroll);
		break;
	case S_WIRING:
		wiring_draw();
		title_bar("Controller wiring"); /* over the bench's overlapping header */
		break;
	case S_KORIKI:
		header("Koriki rule");
		screen_text(430, 23, koriki_names[koriki.choice], 2, selected_fill, shell);
		controller_draw(&diagnostics, &koriki.stream);
		break;
	case S_RESULTS:
		suite_results_draw();
		break;
	case S_SPEAKER:
		speaker_draw();
		break;
	case S_SCREEN:
		screen_draw();
		break;
	case S_EXPORTED:
		header("Export results");
		screen_text(27, 90, "Written to the console and the", 2, ink, bg);
		screen_text(27, 118, "RAM kernel log as SUITE lines,", 2, ink, bg);
		screen_text(27, 146, "and as JSON (SUITE-JSON lines).", 2, ink, bg);
		screen_text(27, 188, "Photograph the Results page too.", 2, muted, bg);
		footer("B Back");
		break;
	case S_ABOUT:
		header("About this build");
		screen_text(27, 90, "Original Anbernic RG35XX", 2, ink, bg);
		screen_text(27, 128, "Linux 6.12  /  Actions ATM7039S", 2, ink, bg);
		screen_text(27, 166, ATM_SUITE_PROFILE "  /  " ATM_BUILD_ID, 2, muted, bg);
		screen_text(27, 204, ATM_SUITE_ABOUT1, 2, muted, bg);
		screen_text(27, 242, ATM_SUITE_ABOUT2, 2, muted, bg);
		screen_text(27, 280, "Storage is read-only. No card writes.", 2, muted, bg);
		footer("B Back");
		break;
	}
}

static void suite_error(const char *message)
{
	ui_error(message);
	title_bar(ATM_SUITE_PROFILE); /* over the bench's overlapping header */
}

static void suite_report(const struct suite *s)
{
	out("UI ");
	out(spage_names[s->page]);
	out(" selected=");
	out_number(s->selected);
	out("\n");
}

static void busy(unsigned int index, unsigned int done, unsigned int total)
{
	header("Running");
	screen_text(27, 76, tests[index].title, 2, ink, bg);
	screen_text(27, 110, "Test", 2, muted, bg);
	screen_number(100, 110, done + 1, 2, ink, bg);
	screen_text(150, 110, "of", 2, muted, bg);
	screen_number(190, 110, total, 2, ink, bg);
	screen_text(27, 150, "Running. Some tests take a minute.", 2, unknown, bg);
	footer("Do not press POWER yet");
	out("SUITE ");
	out(tests[index].id);
	out(" running\n");
}

static int retry_wanted(int status)
{
	return status == ST_FAIL || status == ST_PARTIAL || status == ST_INCONCLUSIVE || status == ST_BLOCKED;
}

static void export_json(void);

/* all: every automatic test; otherwise those whose last result needs another look. */
static void run_many(int all)
{
	unsigned int total = 0, done = 0;

	for (unsigned int i = 0; i < TEST_COUNT; i++)
		total += tests[i].run && (all || retry_wanted(tests[i].result.status));
	for (unsigned int i = 0; i < TEST_COUNT; i++) {
		if (!tests[i].run || !(all || retry_wanted(tests[i].result.status)))
			continue;
		busy(i, done++, total);
		run_test(i);
	}
	export_json();
}

/* Retry partial writes and never publish a truncated JSON document. */
static int json_write(int fd, const char *data, size_t size)
{
	while (size) {
		ssize_t n = write(fd, data, size);

		if (n < 0 && errno == EINTR)
			continue;
		if (n <= 0)
			return -1;
		data += n;
		size -= (size_t)n;
	}
	return 0;
}

/* Writes s as a JSON string body to fd: quotes, backslashes and controls escaped. */
static int json_string(int fd, const char *s, const char *end)
{
	static const char hex[] = "0123456789abcdef";

	if (json_write(fd, "\"", 1) < 0)
		return -1;
	for (; *s && (!end || s < end); s++) {
		unsigned char c = (unsigned char)*s;

		if (c == '"' || c == '\\') {
			char pair[2] = { '\\', (char)c };

			if (json_write(fd, pair, 2) < 0)
				return -1;
		} else if (c < 0x20 || c >= 0x7f) {
			char esc[6] = { '\\', 'u', '0', '0', hex[c >> 4], hex[c & 15] };

			if (json_write(fd, esc, 6) < 0)
				return -1;
		} else {
			if (json_write(fd, s, 1) < 0)
				return -1;
		}
	}
	if (json_write(fd, "\"", 1) < 0)
		return -1;
	return 0;
}

/*
 * One JSON object per test, on one line: id, title, status, runs, the
 * verdict summary (last line) and every detail line. Parsed by the host
 * tools; the SUITE lines stay for photographs and older tools.
 */
static int json_test(int fd, const struct test *t)
{
	const char *text = t->result.text, *last = text, *p;
	char digits[21];

	for (p = text; *p; p++)
		if (*p == '\n' && p[1])
			last = p + 1;
	if (json_write(fd, "{\"id\":", 6) < 0)
		return -1;
	if (json_string(fd, t->id, NULL) < 0)
		return -1;
	if (json_write(fd, ",\"title\":", 9) < 0)
		return -1;
	if (json_string(fd, t->title, NULL) < 0)
		return -1;
	if (json_write(fd, ",\"status\":", 10) < 0)
		return -1;
	if (json_string(fd, status_names[t->result.status], NULL) < 0)
		return -1;
	if (json_write(fd, ",\"runs\":", 8) < 0)
		return -1;
	utoa_r(t->runs, digits);
	if (json_write(fd, digits, strlen(digits)) < 0)
		return -1;
	if (json_write(fd, ",\"summary\":", 11) < 0)
		return -1;
	p = strchr(last, '\n');
	if (json_string(fd, t->result.len ? last : "", t->result.len && p ? p : NULL) < 0)
		return -1;
	if (json_write(fd, ",\"lines\":[", 10) < 0)
		return -1;
	for (p = text; t->result.len && *p && p < last;) {
		const char *end = strchr(p, '\n');

		if (json_string(fd, p, end) < 0)
			return -1;
		p = end ? end + 1 : p + strlen(p);
		if (*p && p < last)
			if (json_write(fd, ",", 1) < 0)
				return -1;
	}
	if (json_write(fd, "]}", 2) < 0)
		return -1;
	return 0;
}

#define JSON_FILE "/run/oyster/suite.json"

/* SUITE-JSON lines on the console, and the same document in RAM for the USB link. */
static void export_json(void)
{
	int fd, ok;
	char temporary[64] = "/run/oyster/.suite-";
	char digits[21];

	out("SUITE-JSON-BEGIN {\"schema\":1,\"profile\":\"" ATM_SUITE_PROFILE "\",\"build\":\"" ATM_BUILD_ID "\"}\n");
	for (unsigned int i = 0; i < TEST_COUNT; i++) {
		out("SUITE-JSON ");
		json_test(1, &tests[i]);
		out("\n");
	}
	out("SUITE-JSON-END\n");
	mkdir("/run", 0755);
	mkdir("/run/oyster", 0755);
	utoa_r((unsigned long)getpid(), digits);
	append(temporary, digits);
	fd = open(temporary, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
	if (fd < 0)
		return;
	ok = json_write(fd, "{\"schema\":1,\"profile\":\"" ATM_SUITE_PROFILE "\",\"build\":\"" ATM_BUILD_ID "\",\"tests\":[",
	      sizeof("{\"schema\":1,\"profile\":\"" ATM_SUITE_PROFILE "\",\"build\":\"" ATM_BUILD_ID "\",\"tests\":[") - 1) == 0;
	for (unsigned int i = 0; ok && i < TEST_COUNT; i++) {
		if (i && json_write(fd, ",", 1) < 0)
			ok = 0;
		if (ok && json_test(fd, &tests[i]) < 0)
			ok = 0;
	}
	if (ok && json_write(fd, "]}\n", 3) < 0)
		ok = 0;
	if (close(fd) < 0)
		ok = 0;
	/* Same RAM filesystem: readers see either complete old or new JSON.
	 * Use the raw *at syscalls for the freestanding nolibc build. */
	if (ok && my_syscall4(__NR_renameat, AT_FDCWD, temporary, AT_FDCWD, JSON_FILE) == 0)
		return;
	my_syscall3(__NR_unlinkat, AT_FDCWD, temporary, 0);
	out("SUITE export JSON failed; previous document retained\n");
}

static void export_results(void)
{
	wiring_status();
	out("SUITE export " ATM_SUITE_PROFILE " " ATM_BUILD_ID "\n");
	for (unsigned int i = 0; i < TEST_COUNT; i++)
		log_result(&tests[i]);
	export_json();
}

static void suite_press_page(struct suite *s, const struct raw_frame *before);

static void suite_press(struct suite *s, const struct raw_frame *before)
{
	enum spage page = s->page;

	suite_press_page(s, before);
	if (s->page != page)
		s->scroll = 0;
}

static void suite_press_page(struct suite *s, const struct raw_frame *before)
{
	int key = -1;

	for (unsigned int i = 0; i < ROW_COUNT; i++) {
		if (raw.current.key[i].presses != before->key[i].presses) {
			if (key >= 0)
				return;
			key = (int)i;
		}
	}
	if (key < 0)
		return;
	switch (s->page) {
	case S_HOME:
		if (key == INPUT_UP && s->selected)
			s->selected--;
		else if (key == INPUT_DOWN && s->selected + 1 < SUITE_HOME_ITEMS)
			s->selected++;
		else if (key == INPUT_A) {
			unsigned int choice = s->selected;

			s->selected = 0;
			if (choice == 0) {
				s->page = S_LIST;
			} else if (choice == 1 || choice == 2) {
				run_many(choice == 1);
				wiring_status();
				s->page = S_RESULTS;
			} else if (choice == 3) {
				wiring_status();
				s->page = S_RESULTS;
			} else if (choice == 4) {
				export_results();
				s->page = S_EXPORTED;
			} else {
				s->page = S_ABOUT;
			}
		}
		break;
	case S_LIST:
		if (key == INPUT_UP && s->selected)
			s->selected--;
		else if (key == INPUT_DOWN && s->selected + 1 < TEST_COUNT)
			s->selected++;
		else if (key == INPUT_B) {
			s->page = S_HOME;
			s->selected = 0;
		} else if (key == INPUT_X) {
			wiring_status();
			s->test = s->selected;
			s->page = S_DETAIL;
		} else if (key == INPUT_A && s->selected == 0) {
			s->page = S_WIRING;
			wiring_seen = 0;
		} else if (key == INPUT_A && s->selected == 1) {
			s->page = S_KORIKI;
			diagnostics.seen = 0;
		} else if (key == INPUT_A && !tests[s->selected].run && !strcmp(tests[s->selected].id, "speaker")) {
			s->test = s->selected;
			s->page = dt_available(DT_AUDIO) ? S_SPEAKER : S_DETAIL;
			if (!dt_available(DT_AUDIO) && tests[s->test].result.status == ST_NOT_TESTED) {
				verdict(&tests[s->test].result, ST_NA, "audio is inactive in this profile");
				log_result(&tests[s->test]);
			}
		} else if (key == INPUT_A && !tests[s->selected].run && !strcmp(tests[s->selected].id, "screen")) {
			s->test = s->selected;
			s->page = exists(DT_DISPLAY) ? S_SCREEN : S_DETAIL;
			if (!exists(DT_DISPLAY) && tests[s->test].result.status == ST_NOT_TESTED) {
				verdict(&tests[s->test].result, ST_NA, "profile has no display node");
				log_result(&tests[s->test]);
			}
		} else if (key == INPUT_A) {
			s->test = s->selected;
			busy(s->test, 0, 1);
			run_test(s->test);
			s->page = S_DETAIL;
		}
		break;
	case S_DETAIL:
		if (key == INPUT_B) {
			s->page = S_LIST;
			s->selected = s->test;
		} else if (key == INPUT_A && tests[s->test].run) {
			busy(s->test, 0, 1);
			run_test(s->test);
			s->scroll = 0;
		} else if (key == INPUT_UP) {
			s->scroll = s->scroll > DETAIL_STEP ? s->scroll - DETAIL_STEP : 0;
		} else if (key == INPUT_DOWN && s->scroll + DETAIL_LINES < detail_lines(s->test)) {
			s->scroll += DETAIL_STEP;
		}
		break;
	case S_SPEAKER:
		if (key == INPUT_B) {
			s->page = S_LIST;
			s->selected = s->test;
		} else if (key == INPUT_A || key == INPUT_X) {
			int line = key == INPUT_X;

			busy(s->test, 0, 1);
			speaker.played[line] = 1;
			speaker.ok[line] = audio_tone(line, line ? 27 : 73) == 0;
			if (!speaker.ok[line]) {
				struct test *t = &tests[s->test];

				memset(&t->result, 0, sizeof(t->result));
				verdict(&t->result, ST_INCONCLUSIVE, "mixer, playback or cleanup failed; hearing not assessed");
				log_result(t);
			}
			tests[s->test].runs++; /* drains keys pressed while the tone played */
		} else if (key >= INPUT_UP && key <= INPUT_RIGHT && speaker.ok[0] && speaker.ok[1]) {
			speaker_answer(&tests[s->test], key);
			s->page = S_DETAIL;
		}
		break;
	case S_SCREEN:
		if (key == INPUT_B) {
			s->page = S_LIST;
			s->selected = s->test;
		} else if (key == INPUT_A) {
			busy(s->test, 0, 1);
			screen_check.shown = 1;
			screen_check.ok = screen_flip() == 0;
			if (!screen_check.ok) {
				struct test *t = &tests[s->test];

				memset(&t->result, 0, sizeof(t->result));
				verdict(&t->result, ST_INCONCLUSIVE, "flip or restoration could not be confirmed");
				log_result(t);
			}
			tests[s->test].runs++; /* drains keys pressed while the bars showed */
		} else if ((key == INPUT_UP || key == INPUT_DOWN || key == INPUT_RIGHT) && screen_check.ok) {
			screen_answer(&tests[s->test], key);
			s->page = S_DETAIL;
		}
		break;
	case S_RESULTS:
	case S_ABOUT:
	case S_EXPORTED:
		if (key == INPUT_B) {
			s->page = S_HOME;
			s->selected = 0;
		}
		break;
	default:
		break;
	}
}

static int suite_interactive(const struct suite *s)
{
	return s->page == S_WIRING || s->page == S_KORIKI;
}

/* The L0-BENCH event loop with the suite's pages. */
static void suite_run(int fd)
{
	struct suite s = { 0 };
	struct pollfd poll_input = { .fd = fd, .events = POLLIN };
	struct input_event events[32];
	struct exit_chord chord = { .blocked = 1 };
	int draining = 0, started = 0;

	for (;;) {
		int timeout = draining ? 0 : 250, status, size, changed = 0, initialised = 0;
		struct suite before = s;
		unsigned int runs_before = 0;

		reap_tests();
		for (unsigned int i = 0; i < TEST_COUNT; i++)
			runs_before += tests[i].runs;
		if (!draining && suite_interactive(&s) && !raw.dropping)
			timeout = chord_timeout(&chord);
		status = input_wait(&poll_input, 1, timeout);
		if (status == 0) {
			if (draining) {
				draining = 0;
			} else if (suite_interactive(&s) && chord_timeout(&chord) == 0) {
				s.selected = s.page == S_KORIKI;
				s.page = S_LIST;
				wiring_status();
				suite_draw(&s);
				suite_report(&s);
				chord = (struct exit_chord){ .blocked = 1 };
			}
			continue;
		}
		if (status < 0 && errno == EINTR)
			continue;
		if (status <= 0 || poll_input.revents & (POLLHUP | POLLERR | POLLNVAL))
			break;
		if (!(poll_input.revents & POLLIN))
			continue;
		size = read(fd, events, sizeof(events));
		if (size < 0 && (errno == EAGAIN || errno == EINTR))
			continue;
		if (size <= 0 || size % (int)sizeof(events[0]))
			break;
		for (unsigned int i = 0; i < (unsigned int)size / sizeof(events[0]); i++) {
			struct raw_frame old = raw.current;
			struct input_frame old_selected = koriki.stream.current;
			int was_dropping = raw.dropping;
			enum input_action action = raw_update(&raw, &events[i]);

			if (!was_dropping && raw.dropping) {
				diagnostics.seen = 0;
				wiring_seen = 0;
				chord = (struct exit_chord){ .blocked = 1 };
			}
			if (action == INPUT_RESYNC) {
				if (raw_snapshot(fd, &raw) < 0)
					goto error;
				controller_sample(0);
				initialised |= !started;
				started = 1;
				draining = 1;
				changed = 1;
				break;
			}
			if (action == INPUT_FRAME) {
				unsigned int runs_now = 0;

				if (!started && !raw.dropped)
					first_sample();
				controller_sample(started);
				if (!draining && s.page == S_WIRING && before.page == s.page)
					wiring_frame(&old);
				else if (!draining && s.page == S_KORIKI && before.page == s.page)
					controller_frame(&diagnostics, &old_selected, &koriki.stream.current);
				if (suite_interactive(&s)) {
					if (!raw.current.key[INPUT_UP].down || !raw.current.key[INPUT_B].down)
						chord = (struct exit_chord){ 0 };
				} else if (started && !draining && before.page == s.page) {
					suite_press(&s, &old);
					for (unsigned int t = 0; t < TEST_COUNT; t++)
						runs_now += tests[t].runs;
					if (runs_now != runs_before || s.page == S_EXPORTED)
						draining = 1; /* Ignore navigation queued during a run. */
				}
				initialised |= !started;
				started = 1;
				changed |= memcmp(&old, &raw.current, sizeof(old)) != 0 ||
					   memcmp(&old_selected, &koriki.stream.current, sizeof(old_selected)) != 0;
			}
			changed |= was_dropping != raw.dropping;
		}
		{
			unsigned int runs_after = 0;

			for (unsigned int i = 0; i < TEST_COUNT; i++)
				runs_after += tests[i].runs;
			if (initialised || before.page != s.page || before.selected != s.selected ||
			    before.scroll != s.scroll || runs_after != runs_before ||
			    (changed && suite_interactive(&s)))
				suite_draw(&s);
			if (initialised || before.page != s.page || before.selected != s.selected)
				suite_report(&s);
		}
	}

error:
	suite_error("Input I/O error");
}

/* tests/suite_selftest.c supplies its own entry point to drive single tests offline. */
#ifndef ATM_SUITE_SELFTEST
int main(void)
{
	int fd;

	mount("devtmpfs", "/dev", "devtmpfs", 0, "");
	mount("sysfs", "/sys", "sysfs", 0, "");
	mount("proc", "/proc", "proc", 0, "");
	mount("debugfs", "/sys/kernel/debug", "debugfs", 0, "");
	fd = open("/dev/console", O_WRONLY | O_CLOEXEC);
	if (fd >= 0) {
		dup2(fd, 1);
		if (fd != 1)
			close(fd);
	}
	out("\nATM7039S-USERSPACE-OK (CP9) " ATM_SUITE_PROFILE " build " ATM_BUILD_ID "\n");
	out("NOT approved for physical execution without owner confirmation\n");
	if (screen_open() < 0) {
		out(ATM_SUITE_PROFILE " INCOMPLETE (framebuffer or graphic VT unavailable)\n");
		goto wait_for_power;
	}
	fd = find_input();
	if (fd >= 0) {
		suite_run(fd);
		close(fd);
	} else {
		suite_error("Controller unavailable");
	}
wait_for_power:
	out("Linux PMIC shutdown disabled. Waiting in low-activity state.\n");
	out("To exit: hold POWER ~10 s, release at restart.\nLeave recovery alone to power off.\n");
	for (;;)
		input_wait(NULL, 0, 60000);
}
#endif
