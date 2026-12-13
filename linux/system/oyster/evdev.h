// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#pragma once
enum key { K_NONE, K_UP, K_DOWN, K_LEFT, K_RIGHT, K_A, K_B, K_X, K_Y, K_L, K_R, K_START, K_FILTER, K_MENU, K_VOLUME };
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
	case BTN_START: return K_START;
	case BTN_SELECT: return K_FILTER;
	case BTN_MODE: return K_MENU;
	case KEY_VOLUMEUP: case KEY_VOLUMEDOWN: return K_VOLUME;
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
