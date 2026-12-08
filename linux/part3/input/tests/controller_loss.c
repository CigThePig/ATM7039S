// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* Drive the actual interactive loop through an evdev queue loss and snapshot. */
#include "nolibc.h"
#include <linux/input.h>

static int fixture_poll(struct pollfd *fds, unsigned int count, int timeout);
static int fixture_read(int fd, void *data, size_t size);
static int fixture_ioctl(int fd, unsigned long request, void *data);

#if defined(__arm__)
#undef my_syscall3
#define my_syscall3(number, fds, count, timeout) fixture_poll(fds, count, timeout)
#endif
#define poll fixture_poll
#define read fixture_read
#define ioctl fixture_ioctl
#define main candidate_main
#include "../init.c"
#undef main

#define CHECK(expr) do { if (!(expr)) { out("FAIL: " #expr "\n"); exit(1); } } while (0)
#define KEY(c, v) { .type = EV_KEY, .code = c, .value = v }
#define SYN(c) { .type = EV_SYN, .code = c }

static unsigned int reads, snapshots;
static unsigned int backing[SCREEN_WIDTH * SCREEN_HEIGHT];

static int fixture_poll(struct pollfd *fds, unsigned int count, int timeout)
{
	CHECK(count == 1 && timeout == -1 && fds->fd == 4);
	fds->revents = reads < 4 ? POLLIN : POLLHUP;
	return 1;
}

static int fixture_read(int fd, void *data, size_t size)
{
	static const struct input_event first[] = {
		KEY(BTN_EAST, 1), SYN(SYN_REPORT), KEY(BTN_EAST, 0), SYN(SYN_REPORT),
		KEY(BTN_NORTH, 1), SYN(SYN_REPORT),
	};
	static const struct input_event loss[] = {
		SYN(SYN_DROPPED), KEY(BTN_NORTH, 0), KEY(BTN_DPAD_UP, 1),
	};
	static const struct input_event resync[] = {
		KEY(BTN_SOUTH, 1), SYN(SYN_REPORT),
		KEY(BTN_WEST, 1), SYN(SYN_REPORT),
	};
	static const struct input_event final[] = {
		KEY(BTN_NORTH, 0), SYN(SYN_REPORT),
		KEY(BTN_WEST, 1), SYN(SYN_REPORT), KEY(BTN_WEST, 0), SYN(SYN_REPORT),
	};
	static const struct { const struct input_event *events; size_t bytes; } chunks[] = {
		{ first, sizeof(first) }, { loss, sizeof(loss) },
		{ resync, sizeof(resync) }, { final, sizeof(final) },
	};
	unsigned int i = reads++;

	CHECK(fd == 4 && i < sizeof(chunks) / sizeof(chunks[0]) && size >= chunks[i].bytes);
	if (i == 2)
		CHECK(backing[72 * SCREEN_WIDTH + 469] == bg && backing[159 * SCREEN_WIDTH + 455] == unknown);
	memcpy(data, chunks[i].events, chunks[i].bytes);
	return chunks[i].bytes;
}

static int fixture_ioctl(int fd, unsigned long request, void *data)
{
	unsigned char *bitmap = data;

	CHECK(fd == 4 && request == EVIOCGKEY(KEY_BYTES));
	if (++snapshots == 2) {
		CHECK(diagnostics.seen == 0 && diagnostics.counts[INPUT_X].presses == 1);
		bitmap[BTN_NORTH / 8] |= 1u << (BTN_NORTH % 8);
	}
	return KEY_BYTES;
}

int main(void)
{
	struct input_stream stream = { 0 };

	screen_pixels = backing;
	available_keys = (1u << INPUT_KEY_COUNT) - 1;
	ui_run(4, &stream);
	CHECK(snapshots == 2 && stream.dropped == 1 && stream.state_known && !stream.dropping);
	CHECK(diagnostics.verified == (1u << INPUT_Y));
	CHECK(diagnostics.counts[INPUT_A].releases == 0 && diagnostics.counts[INPUT_X].releases == 0);
	CHECK(diagnostics.counts[INPUT_Y].presses == 1 && diagnostics.counts[INPUT_Y].releases == 1);
	CHECK(!stream.current.key[INPUT_X].down && !stream.current.key[INPUT_Y].down &&
	      !stream.current.key[INPUT_B].down && !stream.current.key[INPUT_UP].down);
	out("PASS: queue loss, held snapshot, stale-frame discard, and recovery of verified controls\n");
	return 0;
}
