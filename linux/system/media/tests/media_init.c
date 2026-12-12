// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * GENERIC ARM EMULATION ONLY. /init for media_emulation.py: the L0-MEDIA
 * target kernel on QEMU vexpress-a9 with the inherited simple-framebuffer and
 * the display node (DE/LCDC on RAM pages). Reports, as "EMU" kernel-log lines,
 * which driver owns fb0 and fb1, which consoles are bound, the display
 * driver's state and what opening each framebuffer does. The host reads the
 * printk ring and the guest framebuffer.
 */
#include "nolibc.h"
#include <linux/fb.h>

#define DISP "/sys/bus/platform/devices/6fd50000.display/"

static void say(const char *a, const char *b)
{
	char line[200], *end = line;
	int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);

	for (const char *const *part = (const char *const[]){ "EMU ", a, b, "\n", NULL }; *part; part++)
		for (const char *c = *part; *c && end < line + sizeof(line) - 1; c++)
			*end++ = *c;
	*end = '\0';
	if (fd >= 0) {
		write(fd, line, strlen(line));
		close(fd);
	}
}

static void number(char *out, long v)
{
	char digits[24];
	int n = 0;

	if (v < 0) {
		*out++ = '-';
		v = -v;
	}
	do
		digits[n++] = (char)('0' + v % 10);
	while ((v /= 10));
	while (n)
		*out++ = digits[--n];
	*out = '\0';
}

/* Every line of a file, each reported with the label. */
static void show(const char *label, const char *path)
{
	char text[800], *line, *end;
	int fd = open(path, O_RDONLY | O_CLOEXEC), n = -1;

	if (fd >= 0) {
		n = read(fd, text, sizeof(text) - 1);
		close(fd);
	}
	if (n <= 0) {
		say(label, "absent");
		return;
	}
	text[n] = '\0';
	for (line = text; *line; line = end + 1) {
		for (end = line; *end && *end != '\n'; end++)
			;
		if (!*end) {
			say(label, line);
			break;
		}
		*end = '\0';
		say(label, line);
	}
}

/* Opens /dev/fbN: the fixed id it reports, or the open error. */
static void open_fb(const char *label, const char *path)
{
	struct fb_fix_screeninfo fix;
	char value[48];
	int fd = open(path, O_RDWR | O_CLOEXEC);

	if (fd < 0) {
		strcpy(value, "error ");
		number(value + 6, errno);
		say(label, value);
		return;
	}
	memset(&fix, 0, sizeof(fix));
	if (ioctl(fd, FBIOGET_FSCREENINFO, &fix) < 0)
		strcpy(value, "ioctl-failed");
	else {
		strcpy(value, "id ");
		memcpy(value + 3, fix.id, sizeof(fix.id));
		value[3 + sizeof(fix.id)] = '\0';
	}
	close(fd);
	say(label, value);
}

int main(void)
{
	mkdir("/proc", 0755);
	mkdir("/sys", 0755);
	mkdir("/dev", 0755);
	mount("proc", "/proc", "proc", 0, NULL);
	mount("sysfs", "/sys", "sysfs", 0, NULL);
	mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
	say("start", "");
	show("fb0-name ", "/sys/class/graphics/fb0/name");
	show("fb1-name ", "/sys/class/graphics/fb1/name");
	show("vtcon0-name ", "/sys/class/vtconsole/vtcon0/name");
	show("vtcon0-bind ", "/sys/class/vtconsole/vtcon0/bind");
	show("vtcon1-name ", "/sys/class/vtconsole/vtcon1/name");
	show("vtcon1-bind ", "/sys/class/vtconsole/vtcon1/bind");
	show("display ", DISP "state");
	open_fb("open-fb0 ", "/dev/fb0");
	open_fb("open-fb1 ", "/dev/fb1");
	show("display-after ", DISP "state");
	say("DONE", "");
	for (;;)
		sleep(60);
}
