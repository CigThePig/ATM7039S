// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* Offline L0-INPUT /init. Uses the inherited framebuffer console and evdev. */
#include "nolibc.h"
#include "input_events.h"

#ifndef ATM_BUILD_ID
#error "ATM_BUILD_ID is required"
#endif
#ifndef INPUT_WINDOW_MS
#define INPUT_WINDOW_MS 60000u
#endif

#if defined(ATM_GAMEPAD)
#define INPUT_PROFILE "L0-GAMEPAD"
#elif defined(ATM_INTERACTIVE)
#define INPUT_PROFILE "L0-UI"
#elif defined(ATM_GRAPHICAL)
#define INPUT_PROFILE "L0-INPUT-GFX"
#else
#define INPUT_PROFILE "L0-INPUT"
#endif

enum { KEY_BYTES = (KEY_CNT + 7) / 8, MAX_EVENTS = 32 };
enum trial_result { TRIAL_COMPLETE, TRIAL_UNAVAILABLE, TRIAL_IO, TRIAL_CLOCK };
#ifdef ATM_GAMEPAD
static const char expected_name[] = "RG35XX Gamepad";
static unsigned int available_keys;
#else
static const char expected_name[] = "RG35XX D-pad";
static const char *const key_labels[] = { "Up", "Down", "Left", "Right" };
#endif

#if defined(__arm__)
_Static_assert(sizeof(struct input_event) == 16, "ARM evdev ABI");
#endif

static void out(const char *s)
{
	write(1, s, strlen(s));
}

static const char *decimal(unsigned int value, char digits[11])
{
	char *pos = digits + 10;

	*pos = 0;
	do {
		*--pos = '0' + value % 10;
		value /= 10;
	} while (value);
	return pos;
}

static void out_number(unsigned int value)
{
	char digits[11];

	out(decimal(value, digits));
}

#ifdef ATM_GRAPHICAL
#include "dpad_screen.h"
#endif

#if !defined(ATM_INTERACTIVE) || defined(ATM_GAMEPAD)
static int clock_ms(unsigned int *ms)
{
	struct { long long seconds, nanoseconds; } stamp;
	long ret;

#if __SIZEOF_LONG__ == 4
	ret = my_syscall2(__NR_clock_gettime64, 1, &stamp);
#else
	ret = my_syscall2(__NR_clock_gettime, 1, &stamp);
#endif
	if (ret)
		return -1;
	*ms = (unsigned int)stamp.seconds * 1000u +
	      (unsigned int)stamp.nanoseconds / 1000000u;
	return 0;
}

#endif

static int input_wait(struct pollfd *fds, unsigned int count, int timeout_ms)
{
#if defined(__arm__)
	/* The locked ARM kernel omits ppoll_time32, which nolibc prefers.
	 * ARM's poll syscall takes milliseconds directly.
	 */
	return __sysret(my_syscall3(__NR_poll, fds, count, timeout_ms));
#else
	return poll(fds, count, timeout_ms);
#endif
}

static unsigned int key_mask(const unsigned char *bits)
{
	unsigned int mask = 0;

	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		unsigned short code = input_codes[i];

		if (bits[code / 8] & (1u << (code % 8)))
			mask |= 1u << i;
	}
	return mask;
}

static int input_read_snapshot(int fd, struct input_stream *stream)
{
	unsigned char bits[KEY_BYTES] = { 0 };

	if (ioctl(fd, EVIOCGKEY(sizeof(bits)), bits) < 0)
		return -1;
	input_snapshot(stream, key_mask(bits));
	return 0;
}

static int expected_device(int fd)
{
	char name[32] = { 0 };
	unsigned char bits[KEY_BYTES] = { 0 };
	unsigned char expected[KEY_BYTES] = { 0 };

	if (ioctl(fd, EVIOCGNAME(sizeof(name)), name) != sizeof(expected_name) ||
	    memcmp(name, expected_name, sizeof(expected_name)) ||
	    ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(bits)), bits) < 0)
		return 0;

	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++)
		expected[input_codes[i] / 8] |= 1u << (input_codes[i] % 8);
	#ifdef ATM_GAMEPAD
	/* Show unavailable controls if a reduced version of this pad binds. */
	for (unsigned int i = 0; i < KEY_BYTES; i++)
		if (bits[i] & ~expected[i])
			return 0;
	available_keys = key_mask(bits);
	return available_keys != 0;
#else
	return !memcmp(bits, expected, sizeof(bits));
#endif
}

static int find_input(void)
{
	char sys_path[] = "/sys/class/input/event00/device/name";
	char dev_path[] = "/dev/input/event00";

	for (unsigned int i = 0; i < MAX_EVENTS; i++) {
		char name[32];
		const char *suffix = i < 10 ? "/device/name" : "0/device/name";
		int fd, size;

		sys_path[22] = '0' + (i < 10 ? i : i / 10);
		strcpy(sys_path + 23, suffix);
		if (i >= 10)
			sys_path[23] = '0' + i % 10;
		fd = open(sys_path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
		if (fd < 0)
			continue;
		size = read(fd, name, sizeof(name));
		close(fd);
		if (size != sizeof(expected_name) ||
		    memcmp(name, expected_name, sizeof(expected_name) - 1) ||
		    name[sizeof(expected_name) - 1] != '\n')
			continue;

		dev_path[16] = sys_path[22];
		dev_path[17] = i < 10 ? '\0' : sys_path[23];
		fd = open(dev_path, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOFOLLOW);
		if (fd < 0)
			return -1;
		if (expected_device(fd))
			return fd;
		close(fd);
		return -1;
	}
	return -1;
}

#ifdef ATM_INTERACTIVE
#include "interactive.h"
#else
static void show_state(const struct input_stream *stream, unsigned int seconds)
{
	#ifdef ATM_GRAPHICAL
	screen_draw(stream, seconds, stream->dropping ? "Resynchronizing" :
		    stream->dropped ? "Counts incomplete" : "Press the D-pad");
#endif
	out("\r\033[K");
	out_number(seconds);
	out("s");
	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		const struct input_key *key = &stream->current.key[i];

		out("  ");
		out(key_labels[i]);
		out(stream->dropping ? ":?" : key->down ? ":down" : ":up");
	}
	if (stream->dropping) {
		out("  resync");
	} else if (stream->current.has_event) {
		out("  ");
		out_number(stream->current.last_code);
		out("/");
		out_number(stream->current.last_value);
	}
#ifdef ATM_GRAPHICAL
	out("\n");
#endif
}

static enum trial_result input_trial(int fd, struct input_stream *stream)
{
	unsigned int start, now, next_update = 0;
	struct pollfd poll_input = { .fd = fd, .events = POLLIN };
	unsigned char bytes[16 * sizeof(struct input_event)];

	if (input_read_snapshot(fd, stream) < 0)
		return TRIAL_IO;
	if (clock_ms(&start) < 0)
		return TRIAL_CLOCK;

	for (;;) {
		unsigned int elapsed, remaining;
		int status;

		if (clock_ms(&now) < 0)
			return TRIAL_CLOCK;
		elapsed = now - start;
		if (elapsed >= INPUT_WINDOW_MS)
			return TRIAL_COMPLETE;
		if (elapsed >= next_update) {
			show_state(stream, (INPUT_WINDOW_MS - elapsed + 999u) / 1000u);
			next_update = elapsed + 250u;
		}

		remaining = INPUT_WINDOW_MS - elapsed;
		status = input_wait(&poll_input, 1, remaining < 250u ? remaining : 250u);
		if (status < 0 && errno != EINTR)
			return TRIAL_IO;
		if (status <= 0)
			continue;
		if (poll_input.revents & (POLLHUP | POLLERR | POLLNVAL))
			return TRIAL_IO;
		if (poll_input.revents & POLLIN) {
			int size = read(fd, bytes, sizeof(bytes));

			if (size < 0 && (errno == EAGAIN || errno == EINTR))
				continue;
			if (size <= 0)
				return TRIAL_IO;
			if (input_bytes(stream, bytes, size) &&
			    input_read_snapshot(fd, stream) < 0)
				return TRIAL_IO;
#ifdef ATM_GRAPHICAL
			show_state(stream, (remaining + 999u) / 1000u);
#endif
		}
	}
}

static void show_result(enum trial_result result, const struct input_stream *stream)
{
	unsigned int observed = 0;

	out("\n" INPUT_PROFILE " ");
	switch (result) {
	case TRIAL_COMPLETE: out("COMPLETE (window ended)\n"); break;
	case TRIAL_UNAVAILABLE: out("INCOMPLETE (expected evdev device unavailable)\n"); break;
	case TRIAL_IO: out("INCOMPLETE (input I/O error)\n"); break;
	case TRIAL_CLOCK: out("INCOMPLETE (monotonic clock error)\n"); break;
	}
	if (result == TRIAL_UNAVAILABLE)
		return;
	out("Button     Press  Release  Repeat  Last known state\n");
	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		const struct input_key *key = &stream->current.key[i];

		out(key_labels[i]); out("        ");
		out_number(key->presses); out("      ");
		out_number(key->releases); out("       ");
		out_number(key->repeats); out("      ");
		if (key->presses && key->releases)
			observed++;
		if (stream->dropping || !stream->state_known)
			out("unknown\n");
		else
			out(key->down ? "down\n" : "up\n");
	}
	out("Directions observed (press and release): ");
	out_number(observed);
	out("/4\n");
	out("Queue loss notices "); out_number(stream->dropped); out("\n");
	if (stream->dropping)
		out("Final current state is unknown after queue loss.\n");
	else if (stream->dropped)
		out("State resynced. Counts exclude lost events.\n");
}

#endif

int main(void)
{
	static struct input_stream stream;
#ifndef ATM_INTERACTIVE
	enum trial_result result = TRIAL_UNAVAILABLE;
#endif
	int fd;

	mount("devtmpfs", "/dev", "devtmpfs", 0, "");
	mount("sysfs", "/sys", "sysfs", 0, "");
	fd = open("/dev/console", O_WRONLY | O_CLOEXEC);
	if (fd >= 0) {
		dup2(fd, 1);
		if (fd != 1)
			close(fd);
	}
	out("\nATM7039S-USERSPACE-OK (CP9) " INPUT_PROFILE " build " ATM_BUILD_ID "\n");
	out("NOT approved for physical execution without owner confirmation\n");
#ifdef ATM_GRAPHICAL
	if (screen_open() < 0) {
		out(INPUT_PROFILE " INCOMPLETE (framebuffer or graphic VT unavailable)\n");
		goto wait_for_power;
	}
#endif
	fd = find_input();
#ifdef ATM_INTERACTIVE
	if (fd >= 0) {
		ui_run(fd, &stream);
		close(fd);
	} else {
		#ifdef ATM_GAMEPAD
		ui_error("Controller unavailable");
#else
		ui_error("No D-pad device");
#endif
	}
#else
	if (fd >= 0) {
		out("RG35XX D-pad registered. Press and release each direction.\n");
		out("Latest observed event is code/value.\n");
		result = input_trial(fd, &stream);
		close(fd);
	}
#ifdef ATM_GRAPHICAL
	if (result == TRIAL_COMPLETE)
		screen_draw(&stream, 0, stream.dropped ? "Complete: lost edges" : "Window complete");
	else {
		stream.state_known = 0;
		screen_draw(&stream, 0, result == TRIAL_UNAVAILABLE ? "No D-pad device" :
			    result == TRIAL_IO ? "Input I/O error" : "Clock error");
	}
#endif
	show_result(result, &stream);
#endif
#ifdef ATM_GRAPHICAL
wait_for_power:
#endif
	out("Linux PMIC shutdown disabled. Waiting in low-activity state.\n");
	out("To exit: hold POWER ~10 s, release at restart.\nLeave recovery alone to power off.\n");
	for (;;)
		input_wait(NULL, 0, 60000);
}
