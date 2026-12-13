// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#define _GNU_SOURCE
#include "home.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/sysinfo.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>
#define MAX_INPUTS 8
#include "../evdev.h"

#define LIGHT "/sys/class/backlight/backlight/"
#define RUN "/run/oyster/home"
static unsigned char *screen;
static unsigned stride;
static struct stats {
	unsigned frames, over, events, worst, slow_input;
	unsigned long long render_us;
} stats;
static long long micros(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1000000LL + t.tv_nsec / 1000;
}
static void mark(void)
{
	int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
	if (fd >= 0) {
		dprintf(fd, "OYSTER HOME page=%d game=%d tool=%d quick=%d\n", ui.page, ui.game, ui.tool,
			ui.quick);
		close(fd);
	}
}
/* The launcher owns KD_GRAPHICS throughout. No mode set or flip device. */
static int compatible(const struct fb_var_screeninfo *v, const struct fb_fix_screeninfo *f)
{
	return v->xres == 640 && v->yres == 480 && v->bits_per_pixel == 32 && !v->xoffset && !v->yoffset &&
	       v->red.offset == 16 && v->green.offset == 8 && !v->blue.offset && v->red.length == 8 &&
	       v->green.length == 8 && v->blue.length == 8 && !strncmp(f->id, "simple", 6) &&
	       f->line_length >= 2560 && f->line_length <= f->smem_len / 480;
}
static int acquire(void)
{
	struct fb_var_screeninfo v;
	struct fb_fix_screeninfo f;
	int fd = open("/dev/fb0", O_RDWR | O_CLOEXEC);
	if (fd < 0)
		return -1;
	if (ioctl(fd, FBIOGET_VSCREENINFO, &v) || ioctl(fd, FBIOGET_FSCREENINFO, &f) || !compatible(&v, &f)) {
		close(fd);
		return -1;
	}
	stride = f.line_length;
	screen = mmap(NULL, (size_t)stride * 480, PROT_WRITE, MAP_SHARED, fd, 0);
	close(fd);
	return screen == MAP_FAILED ? -1 : 0;
}
static void present(int motion, long long start)
{
	int first = motion ? 106 : 0, last = motion ? 430 : 480;
	if (motion == 2 || motion == -2)
		last = 319;
	for (int y = first; y < last; y++)
		memcpy(screen + y * stride, frame + y * 640, 2560);
	unsigned dt = micros() - start;
	stats.frames++;
	stats.render_us += dt;
	stats.over += dt > 16667;
	if (dt > stats.worst)
		stats.worst = dt;
}
static void read_line(const char *path, char *out, size_t n)
{
	FILE *f = fopen(path, "r");
	if (!f || !fgets(out, n, f))
		snprintf(out, n, "Unknown");
	out[strcspn(out, "\n")] = 0;
	if (f)
		fclose(f);
}
static int level(const char *path)
{
	char buf[24], *end;
	read_line(path, buf, sizeof buf);
	long value = strtol(buf, &end, 10);
	return *end || value < 0 || value > 65535 ? -1 : (int)value;
}
void set_light(int b)
{
	char buf[20];
	int len = snprintf(buf, sizeof buf, "%d", b);
	if (b < 64 || b > ui.maximum)
		return;
	int fd = open(LIGHT "brightness", O_WRONLY | O_CLOEXEC);
	int ok = fd >= 0 && write(fd, buf, len) == len;
	if (fd >= 0)
		close(fd);
	int now = level(LIGHT "brightness");
	if (ok && now >= 64 && now <= ui.maximum)
		ui.brightness = now;
	else
		ui.maximum = 0;
}
/* Enumerate bounded, flat directories using directory fds. Never follow
 * card links, open a ROM, interpret a filename as a command or mount media. */
static void scan(int base, const char *name)
{
	int fd = openat(base, name, O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
	if (fd < 0)
		return;
	DIR *d = fdopendir(fd);
	if (!d) {
		close(fd);
		return;
	}
	struct dirent *e;
	for (int n = 0; n < 256 && ui.count < MAX_GAMES && (e = readdir(d)); n++) {
		char *ext = strrchr(e->d_name, '.');
		if (!ext || e->d_name[0] == '.')
			continue;
		static const char *const types[] = {"GBA", "GB", "GBC", "NES", "SFC", "SMC"};
		for (unsigned i = 0; i < sizeof types / sizeof *types; i++) {
			if (strcasecmp(ext + 1, types[i]))
				continue;
			struct stat st;
			if (fstatat(fd, e->d_name, &st, AT_SYMLINK_NOFOLLOW) || !S_ISREG(st.st_mode) ||
			    !st.st_size)
				break;
			char title[80];
			snprintf(title, sizeof title, "%.*s", (int)(ext - e->d_name), e->d_name);
			for (char *p = title; *p; p++)
				if ((unsigned char)*p < 32 || (unsigned char)*p > 126)
					*p = '?';
			found(title, types[i]);
			break;
		}
	}
	closedir(d);
}
static void discover(void)
{
	struct sysinfo si;
	struct utsname sys;
	if (!sysinfo(&si))
		ui.ram = (unsigned long long)si.totalram * si.mem_unit >> 20;
	if (!uname(&sys))
		snprintf(ui.kernel, sizeof ui.kernel, "%.60s", sys.release);
	read_line("/sys/devices/system/cpu/online", ui.cpu, sizeof ui.cpu);
	FILE *f = fopen("/etc/openoyster-profile", "r");
	if (f) {
		char s[128];
		while (fgets(s, sizeof s, f))
			if (sscanf(s, "OPENOYSTER_BUILD=%63s", ui.build) == 1)
				break;
		fclose(f);
	}
	ui.maximum = level(LIGHT "max_brightness");
	ui.brightness = level(LIGHT "brightness");
	if (ui.maximum < 64 || ui.brightness < 0 || ui.brightness > ui.maximum)
		ui.maximum = 0;
	for (int p = 1; p <= 8 && ui.count < MAX_GAMES; p++) {
		char path[64];
		snprintf(path, sizeof path, "/media/mmcblk0p%d", p);
		int fd = open(path, O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
		if (fd < 0)
			continue;
		struct statvfs v;
		if (!fstatvfs(fd, &v) && (v.f_flag & ST_RDONLY)) {
			ui.tf1 = 1;
			scan(fd, "roms");
			int sub = openat(fd, "openoyster", O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
			if (sub >= 0) {
				scan(sub, "roms");
				close(sub);
			}
		}
		close(fd);
	}
	ui.games[2].ready = !access("/media/devfs/usr/bin/ltris", X_OK);
	ui.games[3].ready = !access("/media/devfs/usr/bin/lbreakout2", X_OK);
}
static void report(void)
{
	struct rusage ru = {0};
	getrusage(RUSAGE_SELF, &ru);
	int fd = open(RUN ".tmp", O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
	if (fd < 0)
		return;
	int n = dprintf(fd,
			"{\"frames\":%u,\"render_and_copy_us\":%llu,\"max_us\":%u,"
			"\"over_16667us\":%u,\"events\":%u,\"max_dispatch_to_copy_us\":%u,"
			"\"process_peak_kib\":%ld}\n",
			stats.frames, stats.render_us, stats.worst, stats.over, stats.events, stats.slow_input,
			ru.ru_maxrss);
	if (!close(fd) && n > 0)
		rename(RUN ".tmp", RUN ".json");
}
struct session {
	struct stats sums;
	unsigned char stars[MAX_GAMES], accent, still;
};
static void session(int restore)
{
	struct session s = {0};
	int fd = open(RUN ".session",
		      O_NOFOLLOW | O_CLOEXEC | (restore ? O_RDONLY : O_WRONLY | O_CREAT | O_TRUNC), 0600);
	if (fd < 0)
		return;
	if (restore) {
		if (read(fd, &s, sizeof s) == sizeof s) {
			stats = s.sums;
			ui.accent = s.accent % 3;
			ui.still = !!s.still;
			for (int i = 0; i < ui.count; i++)
				ui.games[i].star = !!s.stars[i];
		}
	} else {
		s.sums = stats;
		s.accent = ui.accent;
		s.still = ui.still;
		for (int i = 0; i < ui.count; i++)
			s.stars[i] = ui.games[i].star;
		if (write(fd, &s, sizeof s) != sizeof s)
			unlink(RUN ".session");
	}
	close(fd);
}
int main(int argc, char **argv)
{
	static const int buttons[] = {NONE,  UP,   DOWN, LEFT,	RIGHT,	OK,    BACK,  FAVE,
				      EXTRA, PREV, NEXT, START, FILTER, QUICK, VOLUME};
	int resume = argc > 1 ? atoi(argv[1]) : 0;
	if (acquire())
		return 2;
	input_open();
	if (!input_count)
		return 3;
	init(0);
	discover();
	if (resume >= LTRIS && resume < ACTION_END) {
		session(1);
		if (resume <= BREAKOUT) {
			ui.page = DETAIL;
			ui.game = resume - LTRIS + 2;
		} else {
			ui.page = ui.tab = TOOLS;
			ui.tool = resume - SUITE;
		}
	}
	long long start = micros();
	draw();
	present(0, start);
	mark();
	report();
	int dir = 0;
	long long began = 0, next = 0;
	while (!ui.request) {
		long long now = micros();
		int wait = dir ? (int)((next > now ? next - now : 0) + 999) / 1000 : -1;
		int k = key_wait(wait);
		start = micros();
		if (k) {
			stats.events++;
			int motion = input(buttons[k]);
			if (ui.request)
				break;
			dir = ui.still ? 0 : motion;
			if (dir)
				remember();
			draw();
			if (dir) {
				animate(dir, -1);
				began = micros();
				next = began + 16667;
			}
			present(0, start);
			unsigned delay = micros() - start;
			if (delay > stats.slow_input)
				stats.slow_input = delay;
			mark();
			if (!dir)
				report();
		} else if (dir && start >= next) {
			int elapsed = (start - began) / 1000;
			animate(dir, elapsed);
			present(dir, start);
			next = began + ((micros() - began) / 16667 + 1) * 16667;
			if (elapsed >= 160) {
				dir = 0;
				report();
			}
		}
	}
	if (ui.request != QUIT)
		session(0);
	report();
	input_close();
	munmap(screen, stride * 480);
	return ui.request == QUIT ? 0 : ui.request;
}
