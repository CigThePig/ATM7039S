// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#ifndef ATM7039S_CONTROLLER_SCREEN_H
#define ATM7039S_CONTROLLER_SCREEN_H

static const unsigned int shell = 0xff223139u, selected_fill = 0xff9fe5d8u;
static const unsigned int untested = 0xff394954u, tested = 0xff246754u;
static const unsigned int held = 0xffacefd9u, unavailable = 0xff32383fu;
static const unsigned int unknown = 0xffefbe72u;

struct controller_checks {
	unsigned int seen, verified;
	struct {
		unsigned int presses, releases;
	} counts[INPUT_KEY_COUNT];
};

static void controller_frame(struct controller_checks *checks, const struct input_frame *old,
			     const struct input_frame *current)
{
	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		unsigned int bit = 1u << i;

		if (old->key[i].presses != current->key[i].presses) {
			input_count(&checks->counts[i].presses);
			checks->seen |= bit;
		}
		if (old->key[i].releases != current->key[i].releases && (checks->seen & bit)) {
			input_count(&checks->counts[i].releases);
			checks->verified |= bit;
			checks->seen &= ~bit;
		}
	}
}

static unsigned int controller_count(unsigned int bits)
{
	unsigned int count = 0;

	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++)
		count += (bits >> i) & 1u;
	return count;
}

static unsigned int display_count(unsigned int count)
{
	return count > 999 ? 999 : count;
}

static void controller_draw(const struct controller_checks *checks,
			    const struct input_stream *stream)
{
	static const struct { int x, y; const char *label; } tiles[INPUT_KEY_COUNT] = {
		[INPUT_UP] = { 117, 159, "Up" },
		[INPUT_DOWN] = { 117, 267, "Down" },
		[INPUT_LEFT] = { 42, 213, "Left" },
		[INPUT_RIGHT] = { 192, 213, "Right" },
		[INPUT_A] = { 530, 213, "A" },
		[INPUT_B] = { 455, 267, "B" },
		[INPUT_X] = { 455, 159, "X" },
		[INPUT_Y] = { 380, 213, "Y" },
		[INPUT_START] = { 361, 339, "Start" },
		[INPUT_SELECT] = { 207, 339, "Select" },
		[INPUT_L1] = { 51, 98, "L1" },
		[INPUT_R1] = { 521, 98, "R1" },
		[INPUT_L2] = { 128, 98, "L2" },
		[INPUT_R2] = { 444, 98, "R2" },
		[INPUT_MENU] = { 284, 339, "Menu" },
		[INPUT_VOLUME_UP] = { 247, 98, "Vol +" },
		[INPUT_VOLUME_DOWN] = { 324, 98, "Vol -" },
	};
	unsigned int verified = controller_count(checks->verified), down = 0;
	unsigned int supported = controller_count(available_keys);
	int known = stream->state_known && !stream->dropping;

	screen_rect(28, 147, 584, 246, shell);
	screen_rect(25, 164, 5, 207, shell);
	screen_rect(610, 164, 5, 207, shell);
	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		unsigned int bit = 1u << i;
		int x = tiles[i].x, y = tiles[i].y;
		int supported_key = !!(available_keys & bit);
		int pressed_now = supported_key && known && stream->current.key[i].down;
		unsigned int fill = !supported_key ? unavailable : !known ? unknown :
				    pressed_now ? held : checks->verified & bit ? tested : untested;
		unsigned int fg = fill == held || fill == unknown ? bg : ink;

		down += pressed_now;
		screen_rect(x, y, 70, 45, fill);
		screen_text(x + 6, y + 6, tiles[i].label, 1, fg, fill);
		if (!supported_key) {
			screen_text(x + 6, y + 24, "N/A", 1, muted, fill);
		} else if (!known) {
			screen_text(x + 6, y + 24, "?", 1, fg, fill);
		} else {
			screen_number(x + 6, y + 24, display_count(checks->counts[i].presses), 1, fg, fill);
			screen_text(x + 30, y + 24, "/", 1, fg, fill);
			screen_number(x + 38, y + 24, display_count(checks->counts[i].releases), 1, fg, fill);
		}
	}

	screen_text(27, 72, "Tested", 2, ink, bg);
	screen_number(129, 72, verified, 2, ink, bg);
	screen_text(164, 72, "/", 2, muted, bg);
	screen_number(184, 72, supported, 2, ink, bg);
	if (known && verified == supported && supported)
		screen_text(226, 72, "Complete", 2, selected_fill, bg);
	screen_text(392, 72, "Held", 2, ink, bg);
	if (known)
		screen_number(469, 72, down, 2, ink, bg);
	else
		screen_text(469, 72, "?", 2, ink, bg);

	screen_rect(28, 406, 10, 10, untested);
	screen_text(44, 406, "Untested", 1, muted, bg);
	screen_rect(125, 406, 10, 10, tested);
	screen_text(141, 406, "Tested", 1, muted, bg);
	screen_rect(204, 406, 10, 10, held);
	screen_text(220, 406, "Held", 1, muted, bg);
	screen_text(278, 406, "Press/Release", 1, muted, bg);
	screen_text(408, 406, "Input loss", 1, muted, bg);
	screen_number(498, 406, stream->dropped, 1, stream->dropped ? unknown : muted, bg);
	if (stream->dropping)
		screen_text(27, 424, "Synchronizing controller state...", 1, unknown, bg);
	else if (stream->dropped)
		screen_text(27, 424, "State recovered. Counts exclude missed events.", 1, unknown, bg);
	else if (supported < INPUT_KEY_COUNT)
		screen_text(27, 424, "N/A = control unavailable", 1, muted, bg);
	screen_text(27, 451, "Hold Up + B for 1s to return", 2, muted, bg);
}

#endif
