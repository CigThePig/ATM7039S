// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * oyster-padkeys: run a program with the RG35XX gamepad presented as a keyboard.
 *
 *     oyster-padkeys PROGRAM [ARGS...]
 *
 * The gamepad driver reports gamepad codes (BTN_DPAD_*, BTN_SOUTH, ...). Programs written for
 * a keyboard, such as SDL 1.2 framebuffer-console games, never see them: SDL 1.2 reads keys from
 * the virtual terminal and only treats devices with absolute axes as joysticks. This helper reads
 * the gamepad (without a grab, so the launcher's L1+R1 stop keeps working), creates a uinput
 * keyboard and forwards a fixed mapping. The keyboard is destroyed when the program exits.
 *
 * Mapping: D-pad -> arrows; A -> Enter; B -> Escape; X -> Space; Y -> Left Ctrl;
 * Start -> Enter; Select -> Escape; L1 -> Page Up; R1 -> Page Down; L2 -> Tab; R2 -> Backspace;
 * Menu -> F1. Volume keys are already KEY_VOLUMEUP/DOWN and pass through the gamepad device.
 *
 * Exit status: the program's, or 127 if it cannot be started, 3 without /dev/uinput or gamepad.
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <unistd.h>

static const struct { unsigned short from, to; } map[] = {
	{ BTN_DPAD_UP, KEY_UP }, { BTN_DPAD_DOWN, KEY_DOWN },
	{ BTN_DPAD_LEFT, KEY_LEFT }, { BTN_DPAD_RIGHT, KEY_RIGHT },
	{ BTN_EAST, KEY_ENTER }, { BTN_SOUTH, KEY_ESC }, { BTN_NORTH, KEY_SPACE }, { BTN_WEST, KEY_LEFTCTRL },
	{ BTN_START, KEY_ENTER }, { BTN_SELECT, KEY_ESC }, { BTN_TL, KEY_PAGEUP }, { BTN_TR, KEY_PAGEDOWN },
	{ BTN_TL2, KEY_TAB }, { BTN_TR2, KEY_BACKSPACE }, { BTN_MODE, KEY_F1 },
};
#define NMAP (sizeof(map) / sizeof(map[0]))

static volatile sig_atomic_t child_done;

static void on_child(int sig) { (void)sig; child_done = 1; }

static int open_gamepad(void)
{
	char path[64], name[128];
	DIR *d = opendir("/dev/input");
	struct dirent *e;
	int fd = -1;

	if (!d)
		return -1;
	while (fd < 0 && (e = readdir(d))) {
		if (strncmp(e->d_name, "event", 5))
			continue;
		snprintf(path, sizeof(path), "/dev/input/%s", e->d_name);
		fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
		if (fd < 0)
			continue;
		if (ioctl(fd, EVIOCGNAME(sizeof(name)), name) < 0 || !strstr(name, "Gamepad")) {
			close(fd);
			fd = -1;
		}
	}
	closedir(d);
	return fd;
}

static int open_uinput(void)
{
	struct uinput_setup us = { .id = { .bustype = BUS_VIRTUAL, .vendor = 0x0e5c, .product = 0x7039 } };
	int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
	unsigned int i;

	if (fd < 0)
		return -1;
	strcpy(us.name, "OpenOyster pad keyboard");
	if (ioctl(fd, UI_SET_EVBIT, EV_KEY) < 0)
		goto fail;
	for (i = 0; i < NMAP; i++)
		if (ioctl(fd, UI_SET_KEYBIT, map[i].to) < 0)
			goto fail;
	if (ioctl(fd, UI_DEV_SETUP, &us) < 0 || ioctl(fd, UI_DEV_CREATE) < 0)
		goto fail;
	return fd;
fail:
	close(fd);
	return -1;
}

static void emit(int fd, unsigned short type, unsigned short code, int value)
{
	struct input_event ev = { .type = type, .code = code, .value = value };

	if (write(fd, &ev, sizeof(ev)) != sizeof(ev))
		fprintf(stderr, "oyster-padkeys: uinput write: %s\n", strerror(errno));
}

int main(int argc, char **argv)
{
	int pad, ui, status;
	pid_t pid, waited = -1;
	bool held[NMAP] = { 0 };
	unsigned char pressed[KEY_MAX + 1] = { 0 };

	if (argc < 2) {
		fprintf(stderr, "usage: oyster-padkeys PROGRAM [ARGS...]\n");
		return 2;
	}
	pad = open_gamepad();
	ui = pad >= 0 ? open_uinput() : -1;
	if (pad < 0 || ui < 0) {
		fprintf(stderr, "oyster-padkeys: %s\n", pad < 0 ? "no gamepad event device" : "no /dev/uinput");
		if (pad >= 0)
			close(pad);
		return 3;
	}
	fprintf(stderr, "PADKEYS ready (%zu keys)\n", NMAP);
	signal(SIGCHLD, on_child);
	pid = fork();
	if (pid == 0) {
		execvp(argv[1], argv + 1);
		_exit(127);
	}
	while (!child_done && pid > 0) {
		struct pollfd p = { .fd = pad, .events = POLLIN };
		struct input_event ev;
		unsigned int i;

		if (poll(&p, 1, 200) <= 0)
			continue;
		if (p.revents & (POLLERR | POLLHUP | POLLNVAL)) {
			kill(pid, SIGKILL);
			break;
		}
		while (read(pad, &ev, sizeof(ev)) == sizeof(ev)) {
			if (ev.type == EV_SYN && ev.code == SYN_DROPPED) {
				for (i = 0; i < NMAP; i++)
					if (pressed[map[i].to]) {
						pressed[map[i].to] = 0;
						emit(ui, EV_KEY, map[i].to, 0);
					}
				memset(held, 0, sizeof(held));
				emit(ui, EV_SYN, SYN_REPORT, 0);
			}
			if (ev.type != EV_KEY || ev.value < 0 || ev.value > 1)
				continue;
			for (i = 0; i < NMAP; i++) {
				unsigned short key = map[i].to;

				if (map[i].from != ev.code || held[i] == ev.value)
					continue;
				held[i] = ev.value;
				if (ev.value ? ++pressed[key] == 1 : --pressed[key] == 0) {
					emit(ui, EV_KEY, key, ev.value);
					emit(ui, EV_SYN, SYN_REPORT, 0);
				}
			}
		}
	}
	if (pid > 0)
		do {
			waited = waitpid(pid, &status, 0);
		} while (waited < 0 && errno == EINTR);
	ioctl(ui, UI_DEV_DESTROY);
	close(ui);
	close(pad);
	if (pid < 0 || waited < 0)
		return 127;
	return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
