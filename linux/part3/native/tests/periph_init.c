// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * GENERIC ARM EMULATION ONLY. /init for tests/periph_emulation.py on QEMU
 * vexpress-a9:
 *   - the forward-ported TWD watchdog (soft mode) on QEMU's Cortex-A9
 *     private watchdog model, with the suite's watchdog steps;
 *   - pwm-backlight on the forward-ported PWM and the upstream S500 CMU,
 *     both on reserved RAM pages that the host reads after each step.
 * Results go to the kernel log as "EMU" lines; the host reads the printk ring.
 */
#include "nolibc.h"
#include <linux/watchdog.h>

#define WDT_SYS "/sys/class/watchdog/watchdog0/"

static void say(const char *a, const char *b)
{
	char line[160];
	int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);

	char *end = line;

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

static void show(const char *label, const char *path)
{
	char value[64] = "?";
	int fd = open(path, O_RDONLY | O_CLOEXEC), n;

	if (fd >= 0) {
		n = read(fd, value, sizeof(value) - 1);
		value[n > 0 ? n : 0] = '\0';
		if (n > 0 && value[n - 1] == '\n')
			value[n - 1] = '\0';
		close(fd);
	}
	say(label, value);
}

static int wdt_open(int timeout)
{
	int fd = open("/dev/watchdog0", O_WRONLY | O_CLOEXEC);

	if (fd >= 0 && ioctl(fd, WDIOC_SETTIMEOUT, &timeout) < 0) {
		write(fd, "V", 1);
		close(fd);
		return -1;
	}
	return fd;
}

static void wdt_close(int fd)
{
	write(fd, "V", 1);
	close(fd);
}

#define BL "/sys/class/backlight/backlight/"
#define DISP "/sys/bus/platform/devices/6fd50000.display/"

/* Reports each line of the display driver's state with a label. */
static void display_state(const char *label)
{
	char state[800], *line, *end;
	int fd = open(DISP "state", O_RDONLY | O_CLOEXEC), n = -1;

	if (fd >= 0) {
		n = read(fd, state, sizeof(state) - 1);
		close(fd);
	}
	state[n > 0 ? n : 0] = '\0';
	for (line = state; *line; line = end + 1) {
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

/* The adopted state, then a flip that cannot latch on RAM registers. */
static void display_steps(void)
{
	int fd, ok;

	display_state("display ");
	fd = open(DISP "flip", O_WRONLY | O_CLOEXEC);
	ok = fd >= 0 && write(fd, "1000", 4) == 4;
	if (fd >= 0)
		close(fd);
	say("display-flip ", ok ? "accepted" : "refused");
	display_state("display-after ");
	say("display-step ", "done");
	msleep(1500);
}

/* Sets a brightness, reports it, and holds it while the host reads the registers. */
static void backlight_step(const char *level)
{
	int fd = open(BL "brightness", O_WRONLY | O_CLOEXEC);

	if (fd >= 0) {
		write(fd, level, strlen(level));
		close(fd);
	}
	show("actual_brightness ", BL "actual_brightness");
	say("backlight-step ", level);
	msleep(2500);
}

int main(void)
{
	char text[24];
	int fd, left = -1;

	mount("devtmpfs", "/dev", "devtmpfs", 0, "");
	mount("sysfs", "/sys", "sysfs", 0, "");
	display_steps();
	show("bl-max ", BL "max_brightness");
	show("bl-boot ", BL "brightness");
	say("backlight-step ", "boot");
	msleep(2500);
	backlight_step("100");
	backlight_step("1024");
	backlight_step("0");
	backlight_step("400");
	show("identity ", WDT_SYS "identity");
	show("boot_control ", WDT_SYS "boot_control");
	show("expiries-before ", WDT_SYS "soft_expiries");

	fd = wdt_open(4);
	say("open ", fd >= 0 ? "ok" : "failed");
	if (fd >= 0) {
		ioctl(fd, WDIOC_KEEPALIVE, 0);
		msleep(1000);
		ioctl(fd, WDIOC_GETTIMELEFT, &left);
		number(text, left);
		say("timeleft-after-1s ", text);
		show("state-running ", WDT_SYS "state");
		wdt_close(fd);
		show("state-after-magic-close ", WDT_SYS "state");
	}
	/* Pings keep it alive past its timeout: 4 x 1 s with a 2 s timeout. */
	fd = wdt_open(2);
	for (int i = 0; fd >= 0 && i < 4; i++) {
		msleep(1000);
		ioctl(fd, WDIOC_KEEPALIVE, 0);
	}
	show("expiries-after-pings ", WDT_SYS "soft_expiries");
	/* No ping: the soft expiry is counted and nothing resets. */
	msleep(3500);
	show("expiries-after-no-ping ", WDT_SYS "soft_expiries");
	if (fd >= 0)
		wdt_close(fd);
	say("DONE", "");
	for (;;)
		msleep(1000);
	return 0;
}
