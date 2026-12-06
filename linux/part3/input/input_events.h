// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#ifndef ATM7039S_INPUT_EVENTS_H
#define ATM7039S_INPUT_EVENTS_H

#include <linux/input.h>

enum input_button {
	INPUT_UP, INPUT_DOWN, INPUT_LEFT, INPUT_RIGHT,
#ifdef ATM_GAMEPAD
	INPUT_A, INPUT_B, INPUT_X, INPUT_Y, INPUT_START, INPUT_SELECT,
	INPUT_L1, INPUT_R1, INPUT_L2, INPUT_R2, INPUT_MENU,
	INPUT_VOLUME_UP, INPUT_VOLUME_DOWN,
#endif
	INPUT_KEY_COUNT,
};
static const unsigned short input_codes[INPUT_KEY_COUNT] = {
	BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT,
#ifdef ATM_GAMEPAD
	BTN_EAST, BTN_SOUTH, BTN_NORTH, BTN_WEST, BTN_START, BTN_SELECT,
	BTN_TL, BTN_TR, BTN_TL2, BTN_TR2, BTN_MODE, KEY_VOLUMEUP, KEY_VOLUMEDOWN,
#endif
};

struct input_key {
	unsigned int presses, releases, repeats;
	int down;
};

struct input_frame {
	struct input_key key[INPUT_KEY_COUNT];
	unsigned short last_code;
	int last_value;
	int has_event;
};

struct input_stream {
	struct input_frame current, pending;
	unsigned char partial[sizeof(struct input_event)];
	unsigned int used, dropped;
	int dropping, state_known;
};

enum input_action { INPUT_CONTINUE, INPUT_FRAME, INPUT_RESYNC };

static void input_count(unsigned int *count)
{
	if (*count != ~0u)
		++*count;
}

/* A snapshot recovers held state without claiming a press or release. */
static void input_snapshot(struct input_stream *stream, unsigned int down)
{
	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++)
		stream->current.key[i].down = !!(down & (1u << i));
	stream->pending = stream->current;
	stream->state_known = 1;
	stream->dropping = 0;
	stream->used = 0;
}

static enum input_action input_event_update(struct input_stream *stream,
					    const struct input_event *event)
{
	struct input_key *key;

	if (event->type == EV_SYN && event->code == SYN_DROPPED) {
		input_count(&stream->dropped);
		stream->pending = stream->current;
		stream->dropping = 1;
		return INPUT_CONTINUE;
	}
	if (event->type == EV_SYN && event->code == SYN_REPORT) {
		if (stream->dropping)
			return INPUT_RESYNC;
		stream->current = stream->pending;
		return INPUT_FRAME;
	}
	if (stream->dropping || event->type != EV_KEY ||
	    event->value < 0 || event->value > 2)
		return INPUT_CONTINUE;

	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		if (event->code != input_codes[i])
			continue;

		key = &stream->pending.key[i];
		if (event->value == 2) {
			input_count(&key->repeats);
		} else {
			key->down = event->value;
			input_count(event->value ? &key->presses : &key->releases);
		}
		stream->pending.last_code = event->code;
		stream->pending.last_value = event->value;
		stream->pending.has_event = 1;
		break;
	}
	return INPUT_CONTINUE;
}

#ifndef ATM_INTERACTIVE
/* True requests EVIOCGKEY now. Discard the rest of the already-read batch. */
static int input_bytes(struct input_stream *stream,
		       const unsigned char *bytes, unsigned int len)
{
	while (len) {
		struct input_event event;
		unsigned int count = sizeof(event) - stream->used;

		if (count > len)
			count = len;
		memcpy(stream->partial + stream->used, bytes, count);
		stream->used += count;
		bytes += count;
		len -= count;
		if (stream->used == sizeof(event)) {
			memcpy(&event, stream->partial, sizeof(event));
			stream->used = 0;
			if (input_event_update(stream, &event) == INPUT_RESYNC)
				return 1;
		}
	}
	return 0;
}
#endif
#endif
