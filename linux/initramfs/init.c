// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * ATM7039S first modern Linux experiment - minimal initramfs /init (PR #12 part 2).
 *
 * NOT APPROVED FOR PHYSICAL EXECUTION. Development artifact until Part 3 establishes an approved procedure.
 *
 * Built against the kernel tree's own header-only C library (tools/include/nolibc of the pinned Linux revision)
 * with the pinned clang, statically, with no other runtime: see tools/linux_build.py and linux/README.md.
 *
 * What it does (checkpoint CP9 of specifications/linux-boot-checkpoints.json, plus a small CP10 subset):
 *   1. mounts devtmpfs, proc, sysfs and tmpfs (/run, /tmp) and makes /dev/console its stdin/stdout/stderr;
 *   2. records userspace entry in the kernel log (/dev/kmsg) and prints the banner with the build identity and the
 *      kernel's /proc/version;
 *   3. reports CPU, memory, interrupts, clocksource/clockevent and framebuffer/console devices;
 *   4. draws the CP9 marker tile (marker_design of the checkpoint specification) through /dev/fb0;
 *   5. stays in a bounded, observable loop: a heartbeat line every HEARTBEAT_SECONDS with the uptime and the
 *      timer interrupt count, redrawing the marker. It never exits (init exiting would panic the kernel) and
 *      never reboots or powers off: no PMIC, /dev/mem or other hardware access happens here (Part 2 policy).
 *
 * Everything it reads is a /proc or /sys text file or /dev/fb0 geometry; everything it writes is the console,
 * mount points and framebuffer pixels (RAM owned by simplefb). Reads that could change hardware state are not
 * made: no /dev/mem, no device ioctl besides the framebuffer geometry query.
 */
#include "nolibc.h"

#ifndef ATM_BUILD_ID
#error "ATM_BUILD_ID must be defined by the build (tools/linux_build.py)"
#endif

#define HEARTBEAT_SECONDS 10
/* CP9 marker (specifications/linux-boot-checkpoints.json marker_design): tile x = 16 * 9, y = 0..15, then the
 * 32-bit checkpoint word as 32 one-pixel columns below it, white = 1. */
#define CP_NUMBER 9
#define CP9_COLOUR 0xff00c000u          /* opaque green (a8r8g8b8) */
#define CP9_WORD 0x41540009u            /* 'A' 'T' 0x00 CP number */
#define FBIOGET_VSCREENINFO 0x4600
#define FBIOGET_FSCREENINFO 0x4602

static const char banner[] = "ATM7039S-USERSPACE-OK";

/* nolibc (v6.12) has no memchr; small local helper. */
static int has_inner_newline(const char *s, int n)
{
	for (int i = 0; i < n - 1; i++)
		if (s[i] == '\n')
			return 1;
	return 0;
}

static void out(const char *s)
{
	write(1, s, strlen(s));
}

static void out_u(unsigned long v)
{
	char b[24];
	int i = sizeof(b);

	b[--i] = 0;
	do {
		b[--i] = '0' + v % 10;
		v /= 10;
	} while (v && i);
	out(&b[i]);
}

static void out_x(unsigned long v)
{
	char b[16];
	int i = sizeof(b);

	b[--i] = 0;
	do {
		b[--i] = "0123456789abcdef"[v & 15];
		v >>= 4;
	} while (v && i > 2);
	b[--i] = 'x';
	b[--i] = '0';
	out(&b[i]);
}

/* Reads a whole small text file into buf (NUL-terminated); returns the length or -1. */
static int slurp(const char *path, char *buf, int size)
{
	int fd = open(path, O_RDONLY), n = 0, r;

	if (fd < 0)
		return -1;
	while (n < size - 1 && (r = read(fd, buf + n, size - 1 - n)) > 0)
		n += r;
	close(fd);
	buf[n] = 0;
	return n;
}

static void show_file(const char *label, const char *path, int size_limit)
{
	static char buf[4096];
	int n = slurp(path, buf, size_limit < (int)sizeof(buf) ? size_limit : (int)sizeof(buf));

	out(label);
	if (n < 0) {
		out(" unavailable (");
		out(path);
		out(")\n");
		return;
	}
	out(has_inner_newline(buf, n) ? ":\n" : ": ");
	out(buf);
	if (!n || buf[n - 1] != '\n')
		out("\n");
}

/* Prints the lines of a /proc file that start with one of the given prefixes. */
static void show_lines(const char *label, const char *path, const char *const *prefixes)
{
	static char buf[8192];
	char *line, *next;
	int n = slurp(path, buf, sizeof(buf));

	out(label);
	out(":\n");
	if (n < 0) {
		out("  unavailable\n");
		return;
	}
	for (line = buf; *line; line = next) {
		next = strchr(line, '\n');
		next = next ? next + 1 : line + strlen(line);
		for (const char *const *p = prefixes; *p; p++) {
			if (!strncmp(line, *p, strlen(*p))) {
				out("  ");
				write(1, line, next - line);
				break;
			}
		}
	}
}

static void list_dir(const char *label, const char *path, const char *prefix)
{
	static char buf[2048];
	int fd = open(path, O_RDONLY | O_DIRECTORY), n, any = 0;

	out(label);
	out(":");
	if (fd < 0) {
		out(" unavailable\n");
		return;
	}
	while ((n = getdents64(fd, (struct linux_dirent64 *)buf, sizeof(buf))) > 0) {
		for (int off = 0; off < n;) {
			struct linux_dirent64 *d = (struct linux_dirent64 *)(buf + off);

			if (d->d_name[0] != '.' && !strncmp(d->d_name, prefix, strlen(prefix))) {
				out(" ");
				out(d->d_name);
				any = 1;
			}
			off += d->d_reclen;
		}
	}
	close(fd);
	out(any ? "\n" : " (none)\n");
}

static void mount_fs(const char *src, const char *dst, const char *type, unsigned long flags)
{
	mkdir(dst, 0755);
	if (mount(src, dst, type, flags, "") && errno != EBUSY) {
		out("init: mount ");
		out(dst);
		out(" failed, errno ");
		out_u(errno);
		out("\n");
	}
}

/* Clock-event interrupt count from /proc/interrupts: the CPU0 column of the line whose action name (last token)
 * is "owl-timer" (drivers/clocksource/timer-owl.c, T1 on SPI 11, the target) or "gt" (ARM global timer, used only
 * under the separately labelled generic ARM emulation). Returns -1 when no such line exists. */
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

struct fb_geometry {
	unsigned int width, height, bpp, stride;
	int ok;
};

/* FBIOGET_VSCREENINFO / FBIOGET_FSCREENINFO through fixed offsets of the UAPI structures (linux/fb.h):
 * var: xres @0, yres @4, bits_per_pixel @24; fix (32-bit ABI: char id[16], unsigned long smem_start, u32 smem_len,
 * type, type_aux, visual, u16 xpanstep, ypanstep, ywrapstep, pad): line_length @44. */
static struct fb_geometry fb_query(int fd)
{
	unsigned int var[40], fix[20];
	struct fb_geometry g = { 0 };

	if (ioctl(fd, FBIOGET_VSCREENINFO, var) || ioctl(fd, FBIOGET_FSCREENINFO, fix))
		return g;
	g.width = var[0];
	g.height = var[1];
	g.bpp = var[6];
	g.stride = fix[11];
	g.ok = 1;
	return g;
}

/* Draws the CP9 tile and word: only framebuffer pixels (RAM owned by simplefb), written with pwrite-style seeks. */
static int draw_marker(void)
{
	static unsigned int row[32];
	struct fb_geometry g;
	int fd = open("/dev/fb0", O_RDWR);

	if (fd < 0)
		return -1;
	g = fb_query(fd);
	if (!g.ok || g.bpp != 32 || g.stride < 4 * g.width || g.width < 16 * (CP_NUMBER + 2) || g.height < 20) {
		close(fd);
		return -2;
	}
	for (int i = 0; i < 16; i++)
		row[i] = CP9_COLOUR;
	for (int y = 0; y < 16; y++) {
		lseek(fd, (off_t)y * g.stride + 4 * 16 * CP_NUMBER, SEEK_SET);
		write(fd, row, 16 * 4);
	}
	for (int b = 0; b < 32; b++)
		row[b] = (CP9_WORD >> (31 - b)) & 1 ? 0xffffffffu : 0xff000000u;
	for (int y = 16; y < 20; y++) {
		lseek(fd, (off_t)y * g.stride + 4 * 16 * CP_NUMBER, SEEK_SET);
		write(fd, row, 32 * 4);
	}
	close(fd);
	return 0;
}

static void framebuffer_report(void)
{
	int fd = open("/dev/fb0", O_RDONLY);
	struct fb_geometry g;

	out("framebuffer /dev/fb0: ");
	if (fd < 0) {
		out("absent\n");
		return;
	}
	g = fb_query(fd);
	close(fd);
	if (!g.ok) {
		out("geometry query failed\n");
		return;
	}
	out_u(g.width);
	out("x");
	out_u(g.height);
	out(" bpp ");
	out_u(g.bpp);
	out(" stride ");
	out_u(g.stride);
	out("\n");
	show_file("fb0 driver", "/sys/class/graphics/fb0/name", 64);
}

int main(void)
{
	static const char *const cpu_keys[] = { "processor", "model name", "Features", "CPU implementer",
						"CPU architecture", "CPU variant", "CPU part", "CPU revision",
						"Hardware", NULL };
	static const char *const mem_keys[] = { "MemTotal", "MemFree", "MemAvailable", NULL };
	static char buf[256];
	unsigned long beat = 0;
	int fd;

	mount_fs("devtmpfs", "/dev", "devtmpfs", 0);
	fd = open("/dev/console", O_RDWR);
	if (fd >= 0) {
		dup2(fd, 0);
		dup2(fd, 1);
		dup2(fd, 2);
		if (fd > 2)
			close(fd);
	}
	setsid();
	mount_fs("proc", "/proc", "proc", 0);
	mount_fs("sysfs", "/sys", "sysfs", 0);
	mount_fs("tmpfs", "/run", "tmpfs", 0);
	mount_fs("tmpfs", "/tmp", "tmpfs", 0);

	/* Durable record of userspace entry in the kernel log (dmesg, and the printk buffer a later diagnostic or an
	 * emulator can read back); it is also printed on tty0 as a kernel message. */
	fd = open("/dev/kmsg", O_WRONLY);
	if (fd >= 0) {
		static const char kmsg[] = "atm7039s-init: ATM7039S-USERSPACE-OK (CP9) build " ATM_BUILD_ID "\n";

		write(fd, kmsg, sizeof(kmsg) - 1);
		close(fd);
	}
	out("\n==== ");
	out(banner);
	out(" ====\n");
	out("ATM7039S experimental initramfs (NOT approved for physical execution)\n");
	out("init build identity: " ATM_BUILD_ID "\n");
	out("init pid: ");
	out_u(getpid());
	out("\n");
	show_file("kernel", "/proc/version", 512);
	show_file("command line", "/proc/cmdline", 1024);
	show_lines("cpu", "/proc/cpuinfo", cpu_keys);
	show_lines("memory", "/proc/meminfo", mem_keys);
	show_file("interrupts", "/proc/interrupts", 4096);
	show_file("clocksource", "/sys/devices/system/clocksource/clocksource0/current_clocksource", 64);
	show_file("clockevent", "/sys/devices/system/clockevents/clockevent0/current_device", 64);
	show_file("consoles", "/proc/consoles", 512);
	framebuffer_report();
	list_dir("devices", "/dev", "");
	fd = draw_marker();
	out("CP9 marker: ");
	out(fd == 0 ? "drawn" : "not drawn");
	out(" (word ");
	out_x(CP9_WORD);
	out(")\n");
	out("init: initial report complete; heartbeat every ");
	out_u(HEARTBEAT_SECONDS);
	out(" s. No power-down in Part 2: the device stays on.\n");

	for (;;) {
		long irqs;

		sleep(HEARTBEAT_SECONDS);
		beat++;
		if (slurp("/proc/uptime", buf, sizeof(buf)) > 0) {
			char *sp = strchr(buf, ' ');
			if (sp)
				*sp = 0;
		} else {
			strcpy(buf, "?");
		}
		irqs = timer_irqs();
		out("ATM7039S-HEARTBEAT ");
		out_u(beat);
		out(" build " ATM_BUILD_ID);
		out(" uptime ");
		out(buf);
		out(" s timer-irqs ");
		if (irqs < 0)
			out("?");
		else
			out_u(irqs);
		out("\n");
		draw_marker();
	}
	return 0;
}
