// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* Synthetic syscall and evdev fixtures. These tests open no real device. */
#include "nolibc.h"

static int fixture_open(const char *path, int flags);
static int fixture_close(int fd);
static int fixture_read(int fd, void *buf, unsigned int length);
static int fixture_ioctl(int fd, unsigned long request, void *data);
static int fixture_poll(struct pollfd *fds, unsigned int count, int timeout);
static long fixture_clock(void *data);

#undef my_syscall2
#define my_syscall2(number, clock, data) fixture_clock(data)
#if defined(__arm__)
#undef my_syscall3
#define my_syscall3(number, fds, count, timeout) fixture_poll(fds, count, timeout)
#endif
#define main offline_init_main
#define open fixture_open
#define close fixture_close
#define read fixture_read
#define ioctl fixture_ioctl
#define poll fixture_poll
#define INPUT_WINDOW_MS 1000u
#define ATM_BUILD_ID "synthetic-fixture"
#include "../init.c"
#undef main

#define CHECK(expr) do { if (!(expr)) { out("FAIL: " #expr "\n"); exit(1); } } while (0)

static unsigned int now, target_event, acquired, frame_mode, reads, snapshots, poll_calls;
static unsigned int broken_snapshot;
static int unavailable, bad_identity, device_error, wait_budget;

static int fixture_open(const char *path, int flags)
{
	CHECK(flags & O_NONBLOCK);
	if (!strncmp(path, "/sys/class/input/event", 22)) {
		unsigned int expected_len = target_event >= 10 ? 2 : 1;

		if (unavailable || atoi(path + 22) != (int)target_event)
			return -1;
		CHECK(!strcmp(path + 22 + expected_len, "/device/name"));
		return 3;
	}
	CHECK(!strncmp(path, "/dev/input/event", 16));
	CHECK(atoi(path + 16) == (int)target_event);
	CHECK(flags & O_NOFOLLOW);
	++acquired;
	return 4;
}

static int fixture_close(int fd)
{
	CHECK(fd == 3 || fd == 4);
	return 0;
}

static int fixture_read(int fd, void *buffer, unsigned int length)
{
	if (fd == 3) {
		static const char name[] = "RG35XX D-pad\n";

		CHECK(length >= sizeof(name));
		memcpy(buffer, name, sizeof(name) - 1);
		return sizeof(name) - 1;
	}
	CHECK(fd == 4);
	if (frame_mode == 2 && ++reads == 1) {
		const struct input_event stream[] = {
			{ .type = EV_SYN, .code = SYN_DROPPED },
			{ .type = EV_SYN, .code = SYN_REPORT },
			{ .type = EV_KEY, .code = BTN_DPAD_RIGHT, .value = 1 },
			{ .type = EV_SYN, .code = SYN_REPORT },
		};

		memcpy(buffer, stream, sizeof(stream));
		return sizeof(stream);
	}
	if (frame_mode == 1 && ++reads == 1) {
		const struct input_event stream[] = {
			{ .type = EV_KEY, .code = BTN_DPAD_UP, .value = 1 },
			{ .type = EV_KEY, .code = BTN_DPAD_LEFT, .value = 1 },
			{ .type = EV_SYN, .code = SYN_REPORT },
		};

		memcpy(buffer, stream, sizeof(stream));
		return sizeof(stream);
	}
	errno = EAGAIN;
	return -1;
}

static int fixture_ioctl(int fd, unsigned long request, void *data)
{
	unsigned char *buffer = data;

	CHECK(fd == 4);
	if (request == EVIOCGNAME(32)) {
		memcpy(buffer, expected_name, sizeof(expected_name));
		return sizeof(expected_name);
	}
	if (request == EVIOCGBIT(EV_KEY, KEY_BYTES)) {
		for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++)
			buffer[input_codes[i] / 8] |= 1u << (input_codes[i] % 8);
		if (bad_identity)
			buffer[KEY_POWER / 8] |= 1u << (KEY_POWER % 8);
		return KEY_BYTES;
	}
	CHECK(request == EVIOCGKEY(KEY_BYTES));
	++snapshots;
	if (snapshots == broken_snapshot) {
		errno = EIO;
		return -1;
	}
	return KEY_BYTES;
}

static int fixture_poll(struct pollfd *fds, unsigned int count, int timeout)
{
	CHECK(count == 1 && timeout > 0 && timeout <= 250 && fds->fd == 4);
	now += timeout;
	++poll_calls;
	wait_budget += timeout;
	if (device_error) {
		fds->revents = POLLHUP;
		return 1;
	}
	if (frame_mode && reads == 0) {
		fds->revents = POLLIN;
		return 1;
	}
	return 0;
}

static long fixture_clock(void *data)
{
	long long stamp[] = { now / 1000, (now % 1000) * 1000000u };

	memcpy(data, stamp, sizeof(stamp));
	return 0;
}

static void send_event(struct input_stream *stream, unsigned short type,
		       unsigned short code, int value, int action)
{
	struct input_event event = { .type = type, .code = code, .value = value };
	const unsigned char *bytes = (const unsigned char *)&event;

	CHECK(!input_bytes(stream, bytes, 3));
	CHECK(input_bytes(stream, bytes + 3, sizeof(event) - 3) == action);
}

static void test_events(void)
{
	struct input_stream stream = { 0 };

	/* A held key at open remains untested until a real edge is received. */
	input_snapshot(&stream, 1u << 1);
	CHECK(stream.current.key[1].down && !stream.current.key[1].presses);
	CHECK(!stream.current.key[0].down && !stream.current.key[0].presses);
	send_event(&stream, EV_KEY, BTN_DPAD_UP, 1, 0);
	send_event(&stream, EV_KEY, BTN_DPAD_LEFT, 1, 0);
	CHECK(!stream.current.key[0].down && !stream.current.key[2].down);
	send_event(&stream, EV_SYN, SYN_REPORT, 0, 0);
	CHECK(stream.current.key[0].down && stream.current.key[2].down);
	CHECK(stream.current.key[0].presses == 1 && stream.current.key[2].presses == 1);

	send_event(&stream, EV_KEY, KEY_POWER, 1, 0);
	send_event(&stream, EV_KEY, BTN_DPAD_LEFT, 3, 0);
	send_event(&stream, EV_KEY, BTN_DPAD_UP, 2, 0);
	send_event(&stream, EV_KEY, BTN_DPAD_LEFT, 0, 0);
	send_event(&stream, EV_SYN, SYN_REPORT, 0, 0);
	CHECK(stream.current.key[0].presses == 1 && stream.current.key[0].repeats == 1);
	CHECK(!stream.current.key[2].down && stream.current.key[2].releases == 1);
	CHECK(stream.current.last_code == BTN_DPAD_LEFT && !stream.current.last_value);

	send_event(&stream, EV_KEY, BTN_DPAD_UP, 0, 0);
	send_event(&stream, EV_SYN, SYN_DROPPED, 0, 0);
	send_event(&stream, EV_KEY, BTN_DPAD_DOWN, 0, 0);
	send_event(&stream, EV_SYN, SYN_REPORT, 0, 1);
	CHECK(stream.dropped == 1 && stream.current.key[0].down && !stream.current.key[0].releases);
	input_snapshot(&stream, 1u << 3);
	CHECK(!stream.dropping && !stream.current.key[0].down && !stream.current.key[1].down);
	CHECK(stream.current.key[3].down && !stream.current.key[3].presses);

	stream.current.key[0].presses = ~0u;
	stream.pending = stream.current;
	send_event(&stream, EV_KEY, BTN_DPAD_UP, 1, 0);
	send_event(&stream, EV_SYN, SYN_REPORT, 0, 0);
	CHECK(stream.current.key[0].presses == ~0u);
	out("PASS synthetic partial records, frame commit, held snapshot, diagonal, release, repeat, unknown, loss and saturation\n");
}

int main(void)
{
	struct input_stream stream = { 0 };

	test_events();
	unavailable = 1;
	CHECK(find_input() == -1 && !acquired);
	unavailable = 0;
	target_event = 7;
	CHECK(find_input() == 4 && acquired == 1);
	target_event = 31;
	CHECK(find_input() == 4 && acquired == 2);
	bad_identity = 1;
	CHECK(find_input() == -1 && acquired == 3);
	out("PASS synthetic missing device, exact capability identity, one- and two-digit paths\n");

	frame_mode = 1;
	CHECK(input_trial(4, &stream) == TRIAL_COMPLETE);
	CHECK(snapshots == 1 && poll_calls == 4 && wait_budget == 1000 && reads == 1);
	CHECK(stream.current.key[0].down && stream.current.key[2].down);
	show_result(TRIAL_COMPLETE, &stream);
	device_error = 1;
	CHECK(input_trial(4, &stream) == TRIAL_IO);
	show_result(TRIAL_UNAVAILABLE, &stream);
	out("PASS synthetic evdev/poll flow, bounded 1 s test window and HUP\n");

	device_error = 0;
	stream = (struct input_stream){ 0 };
	reads = snapshots = 0;
	broken_snapshot = 1;
	CHECK(input_trial(4, &stream) == TRIAL_IO);
	CHECK(!stream.state_known && !reads);
	show_result(TRIAL_IO, &stream);

	reads = snapshots = 0;
	broken_snapshot = 2;
	frame_mode = 2;
	CHECK(input_trial(4, &stream) == TRIAL_IO);
	CHECK(stream.state_known && stream.dropping && stream.dropped == 1);
	CHECK(!stream.current.key[3].presses && !stream.pending.key[3].presses);
	out("PASS synthetic failed initial snapshot and failed loss resync discard the trailing event\n");
	return 0;
}
