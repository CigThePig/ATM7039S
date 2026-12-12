// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * oyster: the OpenOyster development launcher for the original RG35XX.
 *
 * A small framebuffer + evdev program run by BusyBox init on the console VT.
 * It draws on /dev/fb0 (the inherited simple-framebuffer, 640x480 XRGB8888)
 * and reads every evdev device with keys. Navigation uses only controls with
 * a fixed pin in both Koriki wiring groups: the D-pad, A, B, X, Y, L1 and R1
 * (keyboard arrows, Enter and Escape also work, for generic test machines).
 *
 * Functions are external programs wherever practical. Applications are
 * descriptor files (*.app, key=value) in /usr/share/oyster/apps and in
 * openoyster/apps on any mounted card partition:
 *
 *   name=Storage read speed
 *   exec=/usr/bin/oyster-storage bench /dev/mmcblk0
 *   mode=text            text: output shown in a scrolling viewer
 *                        graphical: the program owns screen and input
 *   timeout=180          seconds before a text program is stopped
 *   about=One line shown under the list
 *
 * A relative exec path is resolved against the descriptor's directory.
 *
 * Serial/kmsg lines for automated checks:
 *   OYSTER READY <build>    OYSTER UI <page> selected=<n>
 *   OYSTER RUN <name>       OYSTER EXIT <name> status=<n>
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <linux/kd.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/sysinfo.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "font8x8_basic.h"

#ifndef OYSTER_BUILD_ID
#define OYSTER_BUILD_ID "unversioned"
#endif
#ifndef OYSTER_PROFILE
#define OYSTER_PROFILE "L0-SYSTEM"
#endif

static char profile_name[32] = OYSTER_PROFILE;
static char profile_build[64] = OYSTER_BUILD_ID;

#define APP_DIR "/usr/share/oyster/apps"
#define MEDIA "/media"
#define BACKLIGHT "/sys/class/backlight/backlight/"
#define MAX_APPS 48
#define MAX_INPUTS 8
#define MAX_LINES 4000
#define OUTPUT_LIMIT (256 * 1024)
#define BRIGHTNESS_FLOOR 64 /* never darker than this from the launcher */

/* ------------------------------------------------------------------ screen */
static struct {
	int fd, tty;
	uint8_t *map;
	uint32_t *back;
	unsigned int width, height, stride, bpp;
	size_t size;
} fb = { .fd = -1, .tty = -1 };

enum { BG = 0x101418, PANEL = 0x1c232b, INK = 0xe8e8e8, MUTED = 0x8a96a3, ACCENT = 0x3fb6a8,
       SELECT = 0x24524d, WARN = 0xe0b040, BAD = 0xe05050, GOOD = 0x60d070 };

static void kmsg(const char *fmt, ...)
{
	char line[256];
	va_list ap;
	int n;

	va_start(ap, fmt);
	n = vsnprintf(line, sizeof(line), fmt, ap);
	va_end(ap);
	if (n < 0)
		return;
	if (n >= (int)sizeof(line))
		n = sizeof(line) - 1;
	fputs(line, stdout);
	fflush(stdout);
	int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
	if (fd >= 0) {
		if (write(fd, line, n) < 0) { /* best effort */ }
		close(fd);
	}
}

static int screen_open(void)
{
	struct fb_var_screeninfo var;
	struct fb_fix_screeninfo fix;

	fb.fd = open("/dev/fb0", O_RDWR | O_CLOEXEC);
	if (fb.fd < 0)
		return -1;
	if (ioctl(fb.fd, FBIOGET_VSCREENINFO, &var) < 0 || ioctl(fb.fd, FBIOGET_FSCREENINFO, &fix) < 0)
		return -1;
	if (var.bits_per_pixel != 32)
		return -1;
	fb.width = var.xres;
	fb.height = var.yres;
	fb.stride = fix.line_length;
	fb.bpp = var.bits_per_pixel;
	fb.size = (size_t)fix.line_length * var.yres;
	fb.map = mmap(NULL, fb.size, PROT_READ | PROT_WRITE, MAP_SHARED, fb.fd, 0);
	if (fb.map == MAP_FAILED)
		return -1;
	fb.back = calloc((size_t)fb.width * fb.height, 4);
	if (!fb.back)
		return -1;
	return 0;
}

/* Graphics mode keeps fbcon from drawing over the launcher; text mode for programs that print. */
static void vt_mode(int graphics)
{
	if (fb.tty < 0)
		fb.tty = open("/dev/tty0", O_RDWR | O_CLOEXEC);
	if (fb.tty >= 0)
		ioctl(fb.tty, KDSETMODE, graphics ? KD_GRAPHICS : KD_TEXT);
}

static void present(void)
{
	for (unsigned int y = 0; y < fb.height; y++)
		memcpy(fb.map + (size_t)y * fb.stride, fb.back + (size_t)y * fb.width, fb.width * 4);
}

static void fill(int x, int y, int w, int h, uint32_t color)
{
	if (x < 0) { w += x; x = 0; }
	if (y < 0) { h += y; y = 0; }
	if (x + w > (int)fb.width) w = fb.width - x;
	if (y + h > (int)fb.height) h = fb.height - y;
	for (int j = 0; j < h; j++) {
		uint32_t *row = fb.back + (size_t)(y + j) * fb.width + x;
		for (int i = 0; i < w; i++)
			row[i] = 0xff000000u | color;
	}
}

/* Glyphs are 8x8; sx/sy scale them (menus 2x2, viewer 1x2). Returns the x after the text. */
static int text(int x, int y, const char *s, int sx, int sy, uint32_t color)
{
	for (; *s; s++, x += 8 * sx) {
		unsigned char c = (unsigned char)*s;

		if (c == '\t')
			c = ' ';
		if (c >= 128)
			c = '?';
		if (x + 8 * sx > (int)fb.width)
			break;
		for (int row = 0; row < 8; row++) {
			unsigned char bits = (unsigned char)font8x8_basic[c][row];

			for (int col = 0; col < 8; col++)
				if (bits & (1u << col))
					fill(x + col * sx, y + row * sy, sx, sy, color);
		}
	}
	return x;
}

static void header(const char *title)
{
	fill(0, 0, fb.width, fb.height, BG);
	fill(0, 0, fb.width, 44, PANEL);
	text(16, 14, title, 2, 2, INK);
	text(fb.width - 8 * 2 * 9 - 16, 14, "OpenOyster", 2, 2, ACCENT);
}

static void footer(const char *hint)
{
	fill(0, fb.height - 36, fb.width, 36, PANEL);
	text(16, fb.height - 26, hint, 2, 2, MUTED);
}

/* ------------------------------------------------------------------- input */
enum key { K_NONE, K_UP, K_DOWN, K_LEFT, K_RIGHT, K_A, K_B, K_X, K_Y, K_L, K_R };
static int inputs[MAX_INPUTS], input_count;
static enum key held;

static void input_close(void)
{
	for (int i = 0; i < input_count; i++)
		close(inputs[i]);
	input_count = 0;
	held = K_NONE;
}

static void input_open(void)
{
	DIR *d = opendir("/dev/input");
	struct dirent *e;

	input_close();
	if (!d)
		return;
	while ((e = readdir(d)) && input_count < MAX_INPUTS) {
		char path[64];
		unsigned long bits[(KEY_MAX + 1) / (8 * sizeof(long)) + 1] = { 0 };
		int fd;

		if (strncmp(e->d_name, "event", 5))
			continue;
		snprintf(path, sizeof(path), "/dev/input/%s", e->d_name);
		fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
		if (fd < 0)
			continue;
		if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(bits)), bits) < 0) {
			close(fd);
			continue;
		}
		inputs[input_count++] = fd;
	}
	closedir(d);
}

static enum key translate(unsigned int code)
{
	switch (code) {
	case BTN_DPAD_UP: case KEY_UP: return K_UP;
	case BTN_DPAD_DOWN: case KEY_DOWN: return K_DOWN;
	case BTN_DPAD_LEFT: case KEY_LEFT: return K_LEFT;
	case BTN_DPAD_RIGHT: case KEY_RIGHT: return K_RIGHT;
	case BTN_EAST: case KEY_ENTER: return K_A;      /* RG35XX A (0x131) */
	case BTN_SOUTH: case KEY_ESC: case KEY_BACKSPACE: return K_B; /* RG35XX B (0x130) */
	case BTN_NORTH: case KEY_X: return K_X;
	case BTN_WEST: case KEY_Y: return K_Y;
	case BTN_TL: case KEY_PAGEUP: return K_L;
	case BTN_TR: case KEY_PAGEDOWN: return K_R;
	default: return K_NONE;
	}
}

/* Millisecond monotonic deadlines; queued releases take priority over repeat. */
static long long key_now(void)
{
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	return (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

/* Next key press, or K_NONE after timeout_ms (-1 waits forever). */
static enum key key_wait(int timeout_ms)
{
	struct pollfd p[MAX_INPUTS];
	long long deadline = timeout_ms < 0 ? -1 : key_now() + timeout_ms;
	static long long repeat_ms;

	for (;;) {
		long long now = key_now();
		int wait = deadline < 0 ? -1 : now >= deadline ? 0 : (int)(deadline - now);
		int directional = held >= K_UP && held <= K_RIGHT;
		int ready;

		if (directional) {
			int until = now >= repeat_ms ? 0 : (int)(repeat_ms - now);
			if (wait < 0 || wait > until)
				wait = until;
		}
		for (int i = 0; i < input_count; i++)
			p[i] = (struct pollfd){ .fd = inputs[i], .events = POLLIN };
		ready = poll(p, input_count, wait);
		if (ready < 0) {
			if (errno == EINTR)
				continue;
			held = K_NONE;
			return K_NONE;
		}
		if (ready > 0) {
			for (int i = 0; i < input_count; i++) {
				struct input_event ev;
				enum key k;

				if (!(p[i].revents & POLLIN)) {
					if (p[i].revents & (POLLHUP | POLLERR | POLLNVAL)) {
						close(inputs[i]);
						inputs[i] = -1;
						held = K_NONE;
					}
					continue;
				}
				/* Read exactly one event: the next call can still see the
				 * release and subsequent presses in the kernel queue. */
				if (read(inputs[i], &ev, sizeof(ev)) != sizeof(ev)) {
					if (p[i].revents & (POLLHUP | POLLERR | POLLNVAL)) {
						close(inputs[i]);
						inputs[i] = -1;
						held = K_NONE;
					}
					continue;
				}
				if (ev.type != EV_KEY || (k = translate(ev.code)) == K_NONE)
					continue;
				if (ev.value == 1) {
					held = k;
					repeat_ms = key_now() + 400;
					return k;
				}
				if (ev.value == 0 && held == k)
					held = K_NONE;
			}
			/* Drain pending events before synthesizing any repeat, but
			 * bound a finite wait even if non-key events keep arriving. */
			if (deadline >= 0 && key_now() >= deadline)
				return K_NONE;
			continue;
		}
		now = key_now();
		if (held >= K_UP && held <= K_RIGHT && now >= repeat_ms) {
			repeat_ms = now + 120;
			return held;
		}
		if (deadline >= 0 && now >= deadline)
			return K_NONE;
	}
}

/* -------------------------------------------------------------- utilities */
static int read_file(const char *path, char *buf, size_t size)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	ssize_t n;

	if (fd < 0)
		return -1;
	n = read(fd, buf, size - 1);
	close(fd);
	if (n < 0)
		return -1;
	buf[n] = 0;
	while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == ' '))
		buf[--n] = 0;
	return (int)n;
}

static void load_profile(void)
{
	char buf[512];

	/* Packaged initramfs supplies the identity. An experimental SD root
	 * inherits the same values from /init. */
	if (read_file("/etc/openoyster-profile", buf, sizeof(buf)) > 0) {
		for (char *p = strtok(buf, "\n"); p; p = strtok(NULL, "\n")) {
			if (!strncmp(p, "OPENOYSTER_PROFILE=", 19))
				snprintf(profile_name, sizeof(profile_name), "%s", p + 19);
			if (!strncmp(p, "OPENOYSTER_BUILD=", 17))
				snprintf(profile_build, sizeof(profile_build), "%s", p + 17);
		}
	} else {
		const char *value = getenv("OPENOYSTER_PROFILE");

		if (value && *value)
			snprintf(profile_name, sizeof(profile_name), "%s", value);
		value = getenv("OPENOYSTER_BUILD");
		if (value && *value)
			snprintf(profile_build, sizeof(profile_build), "%s", value);
	}
}

static int write_file(const char *path, const char *value)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	ssize_t n;

	if (fd < 0)
		return -1;
	n = write(fd, value, strlen(value));
	close(fd);
	return n == (ssize_t)strlen(value) ? 0 : -1;
}

static long read_long(const char *path, long fallback)
{
	char buf[32];

	return read_file(path, buf, sizeof(buf)) > 0 ? strtol(buf, NULL, 10) : fallback;
}

static void human(char *out, size_t size, unsigned long long bytes)
{
	const char *unit[] = { "B", "KiB", "MiB", "GiB", "TiB" };
	double v = (double)bytes;
	int u = 0;

	while (v >= 1024 && u < 4) {
		v /= 1024;
		u++;
	}
	snprintf(out, size, u ? "%.1f %s" : "%.0f %s", v, unit[u]);
}

/* ------------------------------------------------------------ text viewer */
static struct {
	char *data;
	size_t length;
	const char *lines[MAX_LINES];
	int count;
} view;

static void view_split(void)
{
	view.count = 0;
	if (!view.data)
		return;
	for (char *p = view.data; p && *p && view.count < MAX_LINES;) {
		char *nl = strchr(p, '\n');

		view.lines[view.count++] = p;
		if (!nl)
			break;
		*nl = 0;
		p = nl + 1;
	}
}

static void view_show(const char *title, const char *status);

static void view_message(const char *title, const char *message)
{
	free(view.data);
	view.data = NULL;
	view.count = 0;
	view_show(title, message);
}

static void view_show(const char *title, const char *status)
{
	enum { ROWS = 24, COLS = 78 };
	int top = view.count > ROWS ? view.count - ROWS : 0;
	int left = 0;

	for (;;) {
		char line[COLS + 1];

		header(title);
		for (int i = 0; i < ROWS && top + i < view.count; i++) {
			const char *s = view.lines[top + i];
			size_t len = strlen(s);

			if ((size_t)left < len) {
				snprintf(line, sizeof(line), "%s", s + left);
				text(8, 52 + i * 16, line, 1, 2, INK);
			}
		}
		if (status)
			text(8, fb.height - 58, status, 1, 2, ACCENT);
		{
			char hint[64];

			snprintf(hint, sizeof(hint), "Lines %d-%d/%d  B back", view.count ? top + 1 : 0,
				 top + ROWS < view.count ? top + ROWS : view.count, view.count);
			footer(hint);
		}
		present();
		kmsg("OYSTER UI Viewer selected=%d\n", top);
		switch (key_wait(-1)) {
		case K_UP: if (top) top--; break;
		case K_DOWN: if (top + ROWS < view.count) top++; break;
		case K_L: top = top > ROWS ? top - ROWS : 0; break;
		case K_R: top = top + 2 * ROWS < view.count ? top + ROWS : (view.count > ROWS ? view.count - ROWS : 0); break;
		case K_LEFT: left = left > 40 ? left - 40 : 0; break;
		case K_RIGHT: left += 40; break;
		case K_B: return;
		default: break;
		}
	}
}

/* --------------------------------------------------------------- programs */
struct app {
	char name[48], exec[256], dir[160], about[80], source[16];
	int graphical, timeout;
};

static int split_args(char *cmd, char **argv, int max, const char *dir, char *resolved, size_t rsize)
{
	int argc = 0;

	for (char *p = strtok(cmd, " \t"); p && argc < max - 1; p = strtok(NULL, " \t"))
		argv[argc++] = p;
	argv[argc] = NULL;
	if (argc && argv[0][0] != '/' && dir && *dir) {
		snprintf(resolved, rsize, "%s/%s", dir, argv[0]);
		argv[0] = resolved;
	}
	return argc;
}

/* Generic test machines only: "oyster.echo=1" on the kernel command line copies program output to kmsg. */
static int echo_enabled(void)
{
	static int enabled = -1;
	char cmdline[1024];

	if (enabled < 0)
		enabled = read_file("/proc/cmdline", cmdline, sizeof(cmdline)) > 0 && strstr(cmdline, "oyster.echo=1");
	return enabled;
}

static void echo_output(const char *data, size_t length)
{
	size_t start = 0;

	if (!echo_enabled())
		return;
	for (size_t i = 0; i <= length; i++) {
		if (i == length || data[i] == '\n') {
			if (i > start)
				kmsg("OYSTER OUT %.*s\n", (int)(i - start > 200 ? 200 : i - start), data + start);
			start = i + 1;
		}
	}
}

/*
 * Keep the session leader unreaped until the group is cleaned up. Its
 * PID remains reserved and identifies the session's process group, even
 * if a wrapper exited first or closed its output while still running.
 */
static int app_exited(pid_t pid)
{
	siginfo_t info = { 0 };
	int rc;

	do {
		rc = waitid(P_PID, pid, &info, WEXITED | WNOHANG | WNOWAIT);
	} while (rc < 0 && errno == EINTR);
	return rc < 0 ? -1 : info.si_pid != 0;
}

/* The launcher is a subreaper and supervises exactly one application at a
 * time. Suite workers have their own groups; once a parent dies they are
 * adopted here. Signal direct children without relying on their group ID.
 * An unreaped child PID cannot be reused while we inspect and signal it.
 */
static void signal_app_children(int sig)
{
	DIR *dir = opendir("/proc");
	struct dirent *ent;

	if (!dir)
		return;
	while ((ent = readdir(dir))) {
		char *end, path[64], statline[512], *tail;
		long n = strtol(ent->d_name, &end, 10);
		long parent;
		char state;
		FILE *fp;

		if (*end || n <= 0)
			continue;
		snprintf(path, sizeof(path), "/proc/%ld/stat", n);
		fp = fopen(path, "r");
		if (!fp)
			continue;
		tail = fgets(statline, sizeof(statline), fp) ? strrchr(statline, ')') : NULL;
		fclose(fp);
		if (tail && sscanf(tail + 1, " %c %ld", &state, &parent) == 2 &&
		    parent == (long)getpid())
			kill((pid_t)n, sig);
	}
	closedir(dir);
}

/* Return -1 if descendants cannot be confirmed gone. The caller then
 * holds the recovery screen rather than allowing a second workload.
 */
static int finish_app(pid_t pid)
{
	int status, result = 125;
	pid_t reaped;
	long long deadline;
	struct timespec grace = { .tv_nsec = 300000000 };

	kill(-pid, SIGTERM);
	signal_app_children(SIGTERM);
	while (nanosleep(&grace, &grace) < 0 && errno == EINTR)
		;
	kill(-pid, SIGKILL); /* leader has not been reaped, so its group is still reserved */
	deadline = key_now() + 5000;
	for (;;) {
		/* Repeatedly kill newly adopted descendants, even those in
		 * separate groups or sessions. No other launcher jobs are active. */
		signal_app_children(SIGKILL);
		do {
			reaped = waitpid(-1, &status, WNOHANG);
			if (reaped == pid)
				result = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
		} while (reaped > 0 || (reaped < 0 && errno == EINTR));
		if (reaped < 0 && errno == ECHILD)
			return result;
		if (key_now() >= deadline)
			return -1;
		usleep(20000);
	}
}

static void cleanup_blocked(void)
{
	vt_mode(1);
	header("Recovery required");
	text(16, 100, "Application cleanup could not be confirmed.", 2, 2, INK);
	text(16, 150, "Hold POWER to recover; do not launch another test.", 1, 2, INK);
	present();
	kmsg("OYSTER ERROR application descendants remain; recover with POWER\n");
	for (;;)
		sleep(1);
}

static pid_t start_app(const struct app *a, char **argv, int output)
{
	int ready[2], status;
	char marker;
	pid_t pid;
	ssize_t n;

	if (pipe2(ready, O_CLOEXEC) < 0)
		return -1;
	pid = fork();
	if (pid == 0) {
		close(ready[0]);
		/* A background process group of the console session gets SIGTTOU. */
		if (setsid() < 0 || write(ready[1], "1", 1) != 1)
			_exit(125);
		close(ready[1]);
		signal(SIGPIPE, SIG_DFL);
		if (output >= 0) {
			int null = open("/dev/null", O_RDONLY | O_CLOEXEC);

			if (dup2(output, STDOUT_FILENO) < 0 || dup2(output, STDERR_FILENO) < 0 ||
			    null < 0 || dup2(null, STDIN_FILENO) < 0)
				_exit(125);
			close(null);
		}
		if (!a->dir[0] || !chdir(a->dir))
			execv(argv[0], argv);
		dprintf(STDERR_FILENO, "cannot run %s: %s\n", argv[0], strerror(errno));
		_exit(127);
	}
	close(ready[1]);
	if (pid < 0) {
		close(ready[0]);
		return -1;
	}
	do {
		n = read(ready[0], &marker, 1);
	} while (n < 0 && errno == EINTR);
	close(ready[0]);
	if (n == 1)
		return pid;
	while (waitpid(pid, &status, 0) < 0 && errno == EINTR)
		;
	errno = EIO;
	return -1;
}

/* Text program: stdout+stderr into the viewer, with a deadline and B to stop. */
static int run_text(const struct app *a)
{
	char cmd[256], resolved[256], *argv[24], status[96];
	int pipefd[2], rc, stopped = 0;
	struct timespec start, now;
	size_t cap = 16384;
	pid_t pid;

	snprintf(cmd, sizeof(cmd), "%s", a->exec);
	if (!split_args(cmd, argv, 24, a->dir, resolved, sizeof(resolved)) || pipe2(pipefd, O_CLOEXEC) < 0)
		return -1;
	free(view.data);
	view.data = malloc(cap);
	view.length = 0;
	if (!view.data || fcntl(pipefd[0], F_SETFL, O_NONBLOCK) < 0) {
		close(pipefd[0]);
		close(pipefd[1]);
		view_message(a->name, "Cannot prepare application output.");
		return 125;
	}
	kmsg("OYSTER RUN %s\n", a->name);
	pid = start_app(a, argv, pipefd[1]);
	close(pipefd[1]);
	if (pid < 0) {
		close(pipefd[0]);
		kmsg("OYSTER EXIT %s status=125\n", a->name);
		view_message(a->name, "Cannot start an application session.");
		return 125;
	}
	clock_gettime(CLOCK_MONOTONIC, &start);
	for (;;) {
		struct pollfd p[1 + MAX_INPUTS];
		long elapsed;
		int n = 0;
		int exited = app_exited(pid);
		char seconds[48];

		clock_gettime(CLOCK_MONOTONIC, &now);
		elapsed = now.tv_sec - start.tv_sec - (now.tv_nsec < start.tv_nsec);
		header(a->name);
		text(16, 80, "Running...", 2, 2, ACCENT);
		snprintf(seconds, sizeof(seconds), "%ld s of at most %d s", elapsed, a->timeout);
		text(16, 120, seconds, 2, 2, MUTED);
		snprintf(seconds, sizeof(seconds), "%zu bytes of output", view.length);
		text(16, 160, seconds, 2, 2, MUTED);
		footer("B stop");
		present();
		p[n++] = (struct pollfd){ .fd = pipefd[0], .events = POLLIN };
		for (int i = 0; i < input_count; i++)
			p[n++] = (struct pollfd){ .fd = inputs[i], .events = POLLIN };
		poll(p, n, exited ? 0 : 100);
		if (p[0].revents & (POLLIN | POLLHUP)) {
			/* Limit each drain so a noisy app cannot starve B or the deadline. */
			for (int blocks = 0; blocks < (exited ? 64 : 8); blocks++) {
				ssize_t r;

				if (view.length + 4096 + 1 > cap && cap < OUTPUT_LIMIT) {
					char *grown = realloc(view.data, cap * 2);

					if (grown) {
						view.data = grown;
						cap *= 2;
					}
				}
				if (view.length + 1 >= cap) {
					char sink[4096];

					r = read(pipefd[0], sink, sizeof(sink));
				} else {
					r = read(pipefd[0], view.data + view.length, cap - view.length - 1);
					if (r > 0)
						view.length += r;
				}
				if (r == 0) {
					close(pipefd[0]);
					pipefd[0] = -1;
				}
				if (r <= 0)
					break;
			}
		}
		for (int i = 1; i < n; i++) {
			struct input_event ev[8];
			ssize_t r;

			if (!(p[i].revents & POLLIN))
				continue;
			r = read(p[i].fd, ev, sizeof(ev));
			for (int j = 0; j < r / (ssize_t)sizeof(ev[0]); j++)
				if (ev[j].type == EV_KEY && ev[j].value == 1 && translate(ev[j].code) == K_B)
					stopped = 1;
		}
		if (!stopped && !exited && elapsed >= a->timeout)
			stopped = 2;
		if (exited || stopped)
			break;
	}
	if (pipefd[0] >= 0)
		close(pipefd[0]);
	rc = finish_app(pid);
	if (rc < 0)
		cleanup_blocked();
	view.data[view.length] = 0;
	echo_output(view.data, view.length);
	view_split();
	if (stopped == 1)
		snprintf(status, sizeof(status), "Stopped by B.");
	else if (stopped == 2)
		snprintf(status, sizeof(status), "Stopped after %d s.", a->timeout);
	else
		snprintf(status, sizeof(status), "Exit status %d.", rc);
	if (stopped)
		kmsg("OYSTER STOP %s (%s)\n", a->name, stopped == 1 ? "B" : "timeout");
	kmsg("OYSTER EXIT %s status=%d\n", a->name, rc);
	view_show(a->name, status);
	return stopped == 2 ? 124 : rc;
}

/*
 * Graphical program: it owns the framebuffer and the controller until it exits. The launcher
 * keeps reading the controller without a grab, and stops the program when L1 and R1 are held
 * together for two seconds, so programs without their own exit (the hardware suite) return.
 */
static int run_graphical(const struct app *a)
{
	char cmd[256], resolved[256], *argv[24];
	int rc, l = 0, r = 0, chord = 0, stopped = 0;
	struct timespec since = { 0 }, t;
	pid_t pid;

	snprintf(cmd, sizeof(cmd), "%s", a->exec);
	if (!split_args(cmd, argv, 24, a->dir, resolved, sizeof(resolved)))
		return -1;
	header(a->name);
	text(16, 80, "Starting...", 2, 2, ACCENT);
	text(16, 130, "To return here at any time:", 2, 2, INK);
	text(16, 166, "hold L1 and R1 together for 2 s.", 2, 2, INK);
	present();
	kmsg("OYSTER RUN %s\n", a->name);
	/* No pause here: the hint stays on screen until the program draws. A pause let the launch
	 * press end before the program opened the controller, and the suite waits for a first
	 * controller event before it draws (with time32 syscalls missing, this sleep(1) used to
	 * return at once, which is the timing every earlier test exercised). */
	pid = start_app(a, argv, -1);
	if (pid < 0) {
		kmsg("OYSTER EXIT %s status=125\n", a->name);
		view_message(a->name, "Cannot start an application session.");
		return 125;
	}
	while (!app_exited(pid)) {
		struct pollfd p[MAX_INPUTS];

		for (int i = 0; i < input_count; i++)
			p[i] = (struct pollfd){ .fd = inputs[i], .events = POLLIN };
		poll(p, input_count, 100);
		for (int i = 0; i < input_count; i++) {
			struct input_event ev[16];
			ssize_t n;

			if (!(p[i].revents & POLLIN))
				continue;
			n = read(inputs[i], ev, sizeof(ev));
			for (int j = 0; j < n / (ssize_t)sizeof(ev[0]); j++) {
				if (ev[j].type != EV_KEY || ev[j].value == 2)
					continue;
				if (translate(ev[j].code) == K_L)
					l = ev[j].value;
				else if (translate(ev[j].code) == K_R)
					r = ev[j].value;
			}
		}
		clock_gettime(CLOCK_MONOTONIC, &t);
		if (l && r && !chord) {
			chord = 1;
			since = t;
		} else if (!(l && r)) {
			chord = 0;
		}
		if (chord && (t.tv_sec - since.tv_sec) * 1000 + (t.tv_nsec - since.tv_nsec) / 1000000 >= 2000) {
			kmsg("OYSTER STOP %s (L1+R1)\n", a->name);
			stopped = 1;
			break;
		}
	}
	rc = finish_app(pid);
	if (rc < 0)
		cleanup_blocked();
	vt_mode(1);
	input_open(); /* drops events queued while the program ran */
	kmsg("OYSTER EXIT %s status=%d\n", a->name, rc);
	if (rc && !stopped) {
		char status[80];

		snprintf(status, sizeof(status), "Application exited with status %d.", rc);
		view_message(a->name, status);
	}
	return rc;
}

static int run_app(const struct app *a)
{
	return a->graphical ? run_graphical(a) : run_text(a);
}

static int run_command(const char *name, const char *exec, int timeout)
{
	struct app a = { .timeout = timeout };

	snprintf(a.name, sizeof(a.name), "%s", name);
	snprintf(a.exec, sizeof(a.exec), "%s", exec);
	return run_text(&a);
}

/* ------------------------------------------------------------ app catalog */
static struct app apps[MAX_APPS];
static int app_count;

static void load_app(const char *dir, const char *file, const char *source)
{
	char path[320], line[320];
	struct app *a;
	FILE *f;

	if (app_count >= MAX_APPS)
		return;
	snprintf(path, sizeof(path), "%s/%s", dir, file);
	f = fopen(path, "re");
	if (!f)
		return;
	a = &apps[app_count];
	memset(a, 0, sizeof(*a));
	a->timeout = 60;
	snprintf(a->source, sizeof(a->source), "%s", source);
	if (strcmp(source, "built-in"))
		snprintf(a->dir, sizeof(a->dir), "%s", dir);
	while (fgets(line, sizeof(line), f)) {
		char *eq = strchr(line, '='), *v;

		line[strcspn(line, "\r\n")] = 0;
		if (!eq || line[0] == '#')
			continue;
		*eq = 0;
		v = eq + 1;
		if (!strcmp(line, "name"))
			snprintf(a->name, sizeof(a->name), "%s", v);
		else if (!strcmp(line, "exec"))
			snprintf(a->exec, sizeof(a->exec), "%s", v);
		else if (!strcmp(line, "about"))
			snprintf(a->about, sizeof(a->about), "%s", v);
		else if (!strcmp(line, "mode"))
			a->graphical = !strcmp(v, "graphical");
		else if (!strcmp(line, "timeout"))
			a->timeout = atoi(v) > 0 ? atoi(v) : 60;
	}
	fclose(f);
	if (a->name[0] && a->exec[0])
		app_count++;
}

static int by_name(const void *x, const void *y)
{
	return strcmp(*(const char *const *)x, *(const char *const *)y);
}

static void load_dir(const char *dir, const char *source)
{
	DIR *d = opendir(dir);
	struct dirent *e;
	char *names[MAX_APPS];
	int n = 0;

	if (!d)
		return;
	while ((e = readdir(d)) && n < MAX_APPS) {
		size_t len = strlen(e->d_name);

		if (len > 4 && !strcmp(e->d_name + len - 4, ".app"))
			names[n++] = strdup(e->d_name);
	}
	closedir(d);
	qsort(names, n, sizeof(names[0]), by_name);
	for (int i = 0; i < n; i++) {
		load_app(dir, names[i], source);
		free(names[i]);
	}
}

static void load_apps(void)
{
	DIR *d;
	struct dirent *e;

	app_count = 0;
	load_dir(APP_DIR, "built-in");
	d = opendir(MEDIA);
	if (!d)
		return;
	while ((e = readdir(d))) {
		char dir[160];
		DIR *sub;
		struct dirent *s;

		if (e->d_name[0] == '.')
			continue;
		/* openoyster/apps/NAME/X.app on a mounted partition, NAME in sorted order */
		snprintf(dir, sizeof(dir), MEDIA "/%s/openoyster/apps", e->d_name);
		sub = opendir(dir);
		if (!sub)
			continue;
		{
			char *names[MAX_APPS];
			int n = 0;

			while ((s = readdir(sub)) && n < MAX_APPS)
				if (s->d_name[0] != '.')
					names[n++] = strdup(s->d_name);
			closedir(sub);
			qsort(names, n, sizeof(names[0]), by_name);
			for (int i = 0; i < n; i++) {
				char appdir[320];

				snprintf(appdir, sizeof(appdir), "%s/%s", dir, names[i]);
				load_dir(appdir, e->d_name);
				free(names[i]);
			}
		}
	}
	closedir(d);
}

/* ------------------------------------------------------------------- menus */
struct menu {
	const char *title;
	const char *const *items;
	int count, selected;
	const char *hint;
};

static void menu_draw(const struct menu *m, const char *const *notes)
{
	enum { ROWS = 11 };
	int first = m->selected >= ROWS ? m->selected - ROWS + 1 : 0;

	header(m->title);
	for (int i = 0; i < ROWS && first + i < m->count; i++) {
		int y = 56 + i * 32, index = first + i;

		if (index == m->selected)
			fill(8, y - 4, fb.width - 16, 30, SELECT);
		text(24, y + 3, m->items[index], 2, 2, index == m->selected ? INK : MUTED);
	}
	if (notes && notes[m->selected])
		text(16, fb.height - 60, notes[m->selected], 1, 2, ACCENT);
	footer(m->hint ? m->hint : "A open   B back");
	present();
	kmsg("OYSTER UI %s selected=%d\n", m->title, m->selected);
}

/* Returns the chosen index, or -1 for B. */
static int menu_run(struct menu *m, const char *const *notes)
{
	for (;;) {
		menu_draw(m, notes);
		switch (key_wait(-1)) {
		case K_UP: m->selected = m->selected ? m->selected - 1 : m->count - 1; break;
		case K_DOWN: m->selected = m->selected + 1 < m->count ? m->selected + 1 : 0; break;
		case K_L: m->selected = m->selected > 10 ? m->selected - 10 : 0; break;
		case K_R: m->selected = m->selected + 10 < m->count ? m->selected + 10 : m->count - 1; break;
		case K_A: return m->selected;
		case K_B: return -1;
		default: break;
		}
	}
}

/* ------------------------------------------------------------ applications */
static void page_apps(void)
{
	const char *items[MAX_APPS], *notes[MAX_APPS];
	char labels[MAX_APPS][64];
	struct menu m = { .title = "Applications", .items = items, .hint = "A run   B back" };

	load_apps();
	if (!app_count) {
		view_message("Applications", "No applications found.");
		return;
	}
	for (int i = 0; i < app_count; i++) {
		if (strcmp(apps[i].source, "built-in"))
			snprintf(labels[i], sizeof(labels[i]), "%s [%s]", apps[i].name, apps[i].source);
		else
			snprintf(labels[i], sizeof(labels[i]), "%s", apps[i].name);
		items[i] = labels[i];
		notes[i] = apps[i].about;
	}
	m.count = app_count;
	for (int choice; (choice = menu_run(&m, notes)) >= 0;)
		run_app(&apps[choice]);
}

/* ---------------------------------------------------------------- files */
static void browse(const char *start)
{
	char path[512];

	snprintf(path, sizeof(path), "%s", start);
	for (;;) {
		static char names[256][96];
		static char labels[256][64];
		const char *items[256];
		struct dirent *e;
		struct menu m = { .items = items, .hint = "A open  X hash  B up" };
		int n = 0;
		DIR *d = opendir(path);

		if (!d)
			return;
		while ((e = readdir(d)) && n < 256) {
			if (!strcmp(e->d_name, "."))
				continue;
			snprintf(names[n], sizeof(names[n]), "%s", e->d_name);
			n++;
		}
		closedir(d);
		qsort(names, n, sizeof(names[0]), (int (*)(const void *, const void *))strcmp);
		for (int i = 0; i < n; i++) {
			char full[640];
			struct stat st;

			snprintf(full, sizeof(full), "%s/%s", path, names[i]);
			if (!stat(full, &st) && S_ISDIR(st.st_mode)) {
				snprintf(labels[i], sizeof(labels[i]), "%.30s/", names[i]);
			} else {
				char size[24];

				human(size, sizeof(size), st.st_size);
				snprintf(labels[i], sizeof(labels[i]), "%-26.26s %10s", names[i], size);
			}
			items[i] = labels[i];
		}
		m.title = path;
		m.count = n;
		if (!n)
			return;
		for (;;) {
			char full[640];
			struct stat st;
			enum key k;

			menu_draw(&m, NULL);
			k = key_wait(-1);
			if (k == K_UP)
				m.selected = m.selected ? m.selected - 1 : n - 1;
			else if (k == K_DOWN)
				m.selected = m.selected + 1 < n ? m.selected + 1 : 0;
			else if (k == K_L)
				m.selected = m.selected > 10 ? m.selected - 10 : 0;
			else if (k == K_R)
				m.selected = m.selected + 10 < n ? m.selected + 10 : n - 1;
			else if (k == K_B) {
				char *slash = strrchr(path, '/');

				if (!strcmp(path, start) || !slash || slash == path)
					return;
				*slash = 0;
				break;
			} else if (k == K_A || k == K_X) {
				snprintf(full, sizeof(full), "%s/%s", path, names[m.selected]);
				if (stat(full, &st))
					continue;
				if (S_ISDIR(st.st_mode) && k == K_A) {
					if (!strcmp(names[m.selected], "..")) {
						char *slash = strrchr(path, '/');

						if (strcmp(path, start) && slash && slash != path) {
							*slash = 0;
							break;
						}
						continue;
					}
					snprintf(path, sizeof(path), "%s", full);
					break;
				}
				if (S_ISREG(st.st_mode)) {
					char exec[700];

					/* A: first 4 KiB as text/hex; X: SHA-256 of the whole file. */
					if (k == K_X)
						snprintf(exec, sizeof(exec), "/usr/bin/sha256sum %s", full);
					else
						snprintf(exec, sizeof(exec), "/usr/bin/hexdump -C -n 4096 %s", full);
					if (strchr(full, ' ')) {
						view_message("File", "Names with spaces are not supported here.");
					} else {
						run_command(names[m.selected], exec, 120);
					}
				}
			}
		}
	}
}

static void page_files(void)
{
	static const char *const items[] = { "Storage overview", "Browse mounted partitions",
		"Verify reference files", "Read-only checks", "Read speed (TF1)", "Rescan and mount (read-only)" };
	static const char *const notes[] = { "Partitions, filesystems, mount points and the read-only state",
		"/media: every card partition, mounted read-only", "SHA-256 of known Koriki and package files",
		"Negative controls: write open, file creation and remount must be refused",
		"O_DIRECT sequential and random reads", "Discover partitions again; never mounts read-write" };
	struct menu m = { .title = "Files and storage", .items = items, .count = 6 };

	for (int choice; (choice = menu_run(&m, notes)) >= 0;) {
		switch (choice) {
		case 0: run_command("Storage overview", "/usr/bin/oyster-storage status", 30); break;
		case 1: browse(MEDIA); break;
		case 2: run_command("Verify reference files", "/usr/bin/oyster-storage verify", 600); break;
		case 3: run_command("Read-only checks", "/usr/bin/oyster-storage rotest", 60); break;
		case 4: run_command("Read speed", "/usr/bin/oyster-storage bench /dev/mmcblk0", 300); break;
		case 5: run_command("Rescan", "/usr/bin/oyster-storage scan", 60); break;
		}
	}
}

/* --------------------------------------------------------------- monitor */
struct cpu_sample { unsigned long long busy, total; };

static void cpu_sample(struct cpu_sample *s)
{
	unsigned long long v[8] = { 0 };
	char buf[256];

	s->busy = s->total = 0;
	if (read_file("/proc/stat", buf, sizeof(buf)) < 0)
		return;
	sscanf(buf, "cpu %llu %llu %llu %llu %llu %llu %llu %llu", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5],
	       &v[6], &v[7]);
	for (int i = 0; i < 8; i++)
		s->total += v[i];
	s->busy = s->total - v[3] - v[4];
}

static int find_class(const char *base, const char *want, char *out, size_t size)
{
	DIR *d = opendir(base);
	struct dirent *e;

	if (!d)
		return -1;
	while ((e = readdir(d))) {
		char path[256], name[64];

		if (e->d_name[0] == '.')
			continue;
		snprintf(path, sizeof(path), "%s/%s/name", base, e->d_name);
		if (read_file(path, name, sizeof(name)) > 0 && strstr(name, want)) {
			snprintf(out, size, "%s/%s", base, e->d_name);
			closedir(d);
			return 0;
		}
	}
	closedir(d);
	return -1;
}

static void page_monitor(void)
{
	struct cpu_sample before, after;
	char hwmon[160] = "", iio[160] = "";

	find_class("/sys/class/hwmon", "tsensor", hwmon, sizeof(hwmon));
	find_class("/sys/bus/iio/devices", "atc2603c", iio, sizeof(iio));
	cpu_sample(&before);
	for (;;) {
		char line[96], a[24], b[24], path[200];
		struct sysinfo si;
		int y = 60;

		header("System monitor");
		cpu_sample(&after);
		if (after.total > before.total)
			snprintf(line, sizeof(line), "CPU0 load     %3llu %%",
				 100 * (after.busy - before.busy) / (after.total - before.total));
		else
			snprintf(line, sizeof(line), "CPU0 load     ?");
		before = after;
		text(16, y, line, 2, 2, INK);
		y += 32;
		if (!sysinfo(&si)) {
			snprintf(line, sizeof(line), "Uptime        %lu:%02lu:%02lu", si.uptime / 3600, si.uptime / 60 % 60,
				 si.uptime % 60);
			text(16, y, line, 2, 2, INK);
			y += 32;
			snprintf(line, sizeof(line), "Load average  %.2f %.2f %.2f", si.loads[0] / 65536.0,
				 si.loads[1] / 65536.0, si.loads[2] / 65536.0);
			text(16, y, line, 2, 2, INK);
			y += 32;
			human(a, sizeof(a), (unsigned long long)si.totalram * si.mem_unit);
			human(b, sizeof(b), (unsigned long long)si.freeram * si.mem_unit);
			snprintf(line, sizeof(line), "Memory        %s free of %s", b, a);
			text(16, y, line, 2, 2, INK);
			y += 32;
			snprintf(line, sizeof(line), "Processes     %u", si.procs);
			text(16, y, line, 2, 2, INK);
			y += 32;
		}
		{
			char meminfo[2048], *avail;

			if (read_file("/proc/meminfo", meminfo, sizeof(meminfo)) > 0 &&
			    (avail = strstr(meminfo, "MemAvailable:"))) {
				human(a, sizeof(a), strtoull(avail + 13, NULL, 10) * 1024ull);
				snprintf(line, sizeof(line), "Available     %s", a);
				text(16, y, line, 2, 2, INK);
				y += 32;
			}
		}
		if (hwmon[0]) {
			snprintf(path, sizeof(path), "%s/temp1_input", hwmon);
			long t = read_long(path, -1000000);

			snprintf(line, sizeof(line), t > -1000000 ? "SoC temp      %.1f C" : "SoC temp      unavailable",
				 t / 1000.0);
			text(16, y, line, 2, 2, t > 80000 ? WARN : INK);
			y += 32;
		}
		if (iio[0]) {
			static const char *const channels[][2] = { { "in_voltage0_raw", "BAT" }, { "in_voltage1_raw", "WALL" },
				{ "in_voltage2_raw", "VBUS" }, { "in_voltage7_raw", "SYS" } };

			for (unsigned int i = 0; i < 4; i++) {
				long raw;

				snprintf(path, sizeof(path), "%s/%s", iio, channels[i][0]);
				raw = read_long(path, -1);
				if (raw < 0)
					continue;
				snprintf(line, sizeof(line), "PMIC %-8s raw %ld", channels[i][1], raw);
				text(16, y, line, 2, 2, MUTED);
				y += 32;
			}
		}
		footer("Updates every second   B back");
		present();
		kmsg("OYSTER UI Monitor selected=0\n");
		if (key_wait(1000) == K_B)
			return;
	}
}

/* ------------------------------------------------------------- brightness */
static void page_brightness(void)
{
	long max = read_long(BACKLIGHT "max_brightness", -1);
	long original = read_long(BACKLIGHT "brightness", -1), level = original;

	if (max <= 0 || original < 0) {
		view_message("Brightness", "No backlight device in this profile.");
		return;
	}
	for (;;) {
		char line[64];
		int width = fb.width - 64;

		header("Brightness");
		snprintf(line, sizeof(line), "Level %ld of %ld", level, max);
		text(32, 80, line, 2, 2, INK);
		fill(32, 140, width, 40, PANEL);
		fill(32, 140, (int)((long long)width * level / max), 40, ACCENT);
		text(32, 210, "Left/Right: step 32   L1/R1: step 128", 2, 2, MUTED);
		text(32, 250, "Not saved: the card is never written.", 2, 2, MUTED);
		snprintf(line, sizeof(line), "Lowest allowed here: %d", BRIGHTNESS_FLOOR);
		text(32, 290, line, 2, 2, MUTED);
		footer("A keep   B restore and back");
		present();
		kmsg("OYSTER UI Brightness selected=%ld\n", level);
		switch (key_wait(-1)) {
		case K_LEFT: level -= 32; break;
		case K_RIGHT: level += 32; break;
		case K_L: level -= 128; break;
		case K_R: level += 128; break;
		case K_A: return;
		case K_B:
			snprintf(line, sizeof(line), "%ld", original);
			write_file(BACKLIGHT "brightness", line);
			return;
		default: continue;
		}
		if (level < BRIGHTNESS_FLOOR)
			level = BRIGHTNESS_FLOOR;
		if (level > max)
			level = max;
		snprintf(line, sizeof(line), "%ld", level);
		write_file(BACKLIGHT "brightness", line);
	}
}

/* ----------------------------------------------------------- diagnostics */
static void page_diagnostics(void)
{
	static const char *const items[] = { "OpenOyster hardware suite", "Kernel log", "Bound drivers",
		"Interrupts", "Clocks (debugfs)", "Input devices" };
	static const char *const notes[] = { "The PR #15 suite: controller, CMU, DMA, TF1, PMIC, PWM, display",
		"dmesg", "Platform devices and their drivers", "/proc/interrupts", "/sys/kernel/debug/clk/clk_summary",
		"/proc/bus/input/devices" };
	struct menu m = { .title = "Hardware diagnostics", .items = items, .count = 6 };

	for (int choice; (choice = menu_run(&m, notes)) >= 0;) {
		struct app suite = { .name = "Hardware suite", .exec = "/usr/libexec/oyster/suite", .graphical = 1 };

		switch (choice) {
		case 0: run_app(&suite); break;
		case 1: run_command("Kernel log", "/bin/dmesg", 20); break;
		case 2: run_command("Bound drivers", "/usr/bin/oyster-storage drivers", 20); break;
		case 3: run_command("Interrupts", "/bin/cat /proc/interrupts", 20); break;
		case 4: run_command("Clocks", "/bin/cat /sys/kernel/debug/clk/clk_summary", 20); break;
		case 5: run_command("Input devices", "/bin/cat /proc/bus/input/devices", 20); break;
		}
	}
}

/* ---------------------------------------------------------- information */
static void page_info(void)
{
	struct utsname u;
	char buf[4096], *p;
	size_t used = 0;

	free(view.data);
	view.data = malloc(sizeof(buf) * 2);
	if (!view.data)
		return;
	view.data[0] = 0;
#define ADD(...) used += snprintf(view.data + used, 2 * sizeof(buf) - used, __VA_ARGS__)
	ADD("Profile      %s\n", profile_name);
	ADD("Build        %s\n", profile_build);
	if (read_file("/etc/openoyster-release", buf, sizeof(buf)) > 0)
		ADD("%s\n", buf);
	if (!uname(&u))
		ADD("Kernel       %s %s\n             %s\n", u.sysname, u.release, u.version);
	if (read_file("/proc/cmdline", buf, sizeof(buf)) > 0)
		ADD("Command line %s\n", buf);
	if (read_file("/sys/firmware/devicetree/base/model", buf, sizeof(buf)) > 0)
		ADD("Model        %s\n", buf);
	if (read_file("/proc/cpuinfo", buf, sizeof(buf)) > 0) {
		if ((p = strstr(buf, "model name")))
			ADD("CPU          %.*s\n", (int)strcspn(strchr(p, ':') + 2, "\n"), strchr(p, ':') + 2);
		if ((p = strstr(buf, "Features")))
			ADD("Features     %.*s\n", (int)strcspn(strchr(p, ':') + 2, "\n"), strchr(p, ':') + 2);
	}
	ADD("CPUs online  %ld (SMP is not enabled in this profile)\n", sysconf(_SC_NPROCESSORS_ONLN));
	ADD("Userspace    BusyBox + musl, ARMv7-A Thumb-2, hard-float, NEON\n");
	ADD("Storage      TF1 read-only (driver); partitions mounted ro\n");
	ADD("Audio        %s\n", strcmp(profile_name, "L0-MEDIA") ? "disabled in profile" :
	    (access("/sys/bus/platform/devices/b0100000.audio/state", R_OK) ? "driver unavailable" :
	     "ATM7039S playback driver available"));
	ADD("USB          %s\n", strcmp(profile_name, "L0-USB") ? "disabled in profile" :
	    (access("/dev/ttyGS0", F_OK) ? "serial gadget unavailable" : "serial gadget available"));
	ADD("Disabled     networking, PMIC power control\n");
	ADD("\nThis build is NOT approved for physical execution without\nowner confirmation of its exact files.\n");
#undef ADD
	view_split();
	view_show("System information", NULL);
}

static void page_exit(void)
{
	static const char *const lines =
		"Linux power-off and restart are not supported yet.\n"
		"Nothing on the card is written by this system, so it is\n"
		"safe to switch off at any time.\n"
		"\n"
		"To switch off or return to the stock system:\n"
		"  1. Hold POWER for about 10 seconds.\n"
		"  2. Release it when the screen restarts.\n"
		"  3. Leave the recovery prompt alone: it powers off.\n"
		"  4. Restore the card's Koriki boot files with the\n"
		"     host tools (restore) before using Koriki again.\n"
		"\n"
		"If this launcher stops responding, init restarts it.\n"
		"If the screen stays dark, hold POWER as above.\n";

	free(view.data);
	view.data = strdup(lines);
	view_split();
	view_show("Exit and recovery", NULL);
}

/* ------------------------------------------------------------------- main */
int main(int argc, char **argv)
{
	static const char *const items[] = { "Applications", "Files and storage", "System monitor", "Brightness",
		"Hardware diagnostics", "System information", "Exit and recovery" };
	static const char *const notes[] = { "Programs from the system and from the card",
		"Partitions, read-only mounts, file checks, read speed", "CPU, memory, temperature, PMIC ADC",
		"Backlight level (PWM0)", "Hardware suite, kernel log, drivers, interrupts",
		"Build, kernel, CPU and policy", "How to switch off safely" };
	struct menu home = { .title = "OpenOyster", .items = items, .count = 7, .hint = "A open" };

	signal(SIGPIPE, SIG_IGN);
	setvbuf(stdout, NULL, _IOLBF, 0);
	load_profile();
	if (argc > 1 && !strcmp(argv[1], "--version")) {
		printf("oyster %s %s\n", profile_name, profile_build);
		return 0;
	}
	if (prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) < 0) {
		kmsg("OYSTER ERROR cannot supervise applications: %s\n", strerror(errno));
		sleep(5);
		return 1;
	}
	if (screen_open() < 0) {
		kmsg("OYSTER ERROR framebuffer unavailable: %s\n", strerror(errno));
		sleep(5);
		return 1;
	}
	vt_mode(1);
	input_open();
	kmsg("OYSTER READY %s %s inputs=%d\n", profile_name, profile_build, input_count);
	for (;;) {
		switch (menu_run(&home, notes)) {
		case 0: page_apps(); break;
		case 1: page_files(); break;
		case 2: page_monitor(); break;
		case 3: page_brightness(); break;
		case 4: page_diagnostics(); break;
		case 5: page_info(); break;
		case 6: page_exit(); break;
		default: break;
		}
	}
}
