// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#ifndef ATM7039S_INTERACTIVE_H
#define ATM7039S_INTERACTIVE_H

enum ui_page { UI_HOME, UI_INPUT, UI_ABOUT };
struct ui_state { enum ui_page page; unsigned int selected; };
static const char *const ui_names[] = { "Home", "Input status", "About this build" };

static void ui_draw(const struct ui_state *ui, const struct input_stream *stream)
{
	const unsigned int panel = 0xff263444u, highlight = 0xff93e2b6u;

	screen_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, bg);
	screen_text(24, 18, "OpenOyster prototype", 3, ink, bg);
	screen_text(24, 56, INPUT_PROFILE "  " ATM_BUILD_ID, 2, muted, bg);
	screen_text(24, 106, ui_names[ui->page], 3, ink, bg);
	if (ui->page == UI_HOME) {
		for (unsigned int i = 0; i < 2; i++) {
			int y = 174 + 74 * i;
			int active = ui->selected == i;
			unsigned int fill = active ? highlight : panel;

			screen_rect(24, y, 592, 58, fill);
			screen_text(44, y + 18, ui_names[i + 1], 3, active ? bg : ink, fill);
		}
		screen_text(24, 390, "Up/Down: choose   Right: open", 2, muted, bg);
	} else {
		if (ui->page == UI_INPUT) {
			for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
				int y = 169 + 46 * i;
				const struct input_key *key = &stream->current.key[i];

				screen_text(28, y, key_labels[i], 2, muted, bg);
				screen_text(144, y, !stream->state_known || stream->dropping ?
					    "UNKNOWN" : key->down ? "HELD" : "RELEASED", 2, ink, bg);
				screen_text(310, y, "Presses", 2, muted, bg);
				screen_number(456, y, key->presses, 2, ink, bg);
			}
		} else {
			screen_text(24, 174, "Linux 6.12  /  ATM7039S", 2, ink, bg);
			screen_text(24, 220, "Runs from RAM", 2, ink, bg);
			screen_text(24, 266, "No new storage or power drivers", 2, muted, bg);
		}
		screen_text(24, 390, "Left: back", 2, muted, bg);
	}
	if (stream->dropped)
		screen_text(24, 420, "Input resynced; counts incomplete", 2, ink, bg);
	screen_text(24, 446, "Hold POWER ~10s. Release at restart.", 2, muted, bg);
}

static void ui_report(const struct ui_state *ui)
{
	out("UI ");
	out(ui_names[ui->page]);
	out(" selected=");
	out_number(ui->selected);
	out("\n");
}

/* Only one new press in a completed, loss-free frame may navigate. */
static void ui_press(struct ui_state *ui, const struct input_frame *before,
		     const struct input_frame *after)
{
	int key = -1;

	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		if (after->key[i].presses != before->key[i].presses) {
			if (key >= 0)
				return;
			key = i;
		}
	}
	if (ui->page != UI_HOME) {
		if (key == 2)
			ui->page = UI_HOME;
	} else if (key == 0) {
		ui->selected = 0;
	} else if (key == 1) {
		ui->selected = 1;
	} else if (key == 3) {
		ui->page = UI_INPUT + ui->selected;
	}
}

static void ui_error(const char *message)
{
	screen_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, bg);
	screen_text(24, 24, "OpenOyster prototype", 3, ink, bg);
	screen_text(24, 108, message, 2, ink, bg);
	screen_text(24, 446, "Hold POWER ~10s. Release at restart.", 2, muted, bg);
	out(message);
	out("\n");
}

static void ui_run(int fd, struct input_stream *stream)
{
	struct ui_state ui = { 0 };
	struct pollfd poll_input = { .fd = fd, .events = POLLIN };
	struct input_event events[16];

	if (input_read_snapshot(fd, stream) < 0)
		goto error;
	ui_draw(&ui, stream);
	ui_report(&ui);
	for (;;) {
		int status = input_wait(&poll_input, 1, -1);
		int size, changed = 0;
		struct ui_state before_ui = ui;

		if (status < 0 && errno == EINTR)
			continue;
		if (status <= 0 || poll_input.revents & (POLLHUP | POLLERR | POLLNVAL))
			break;
		if (!(poll_input.revents & POLLIN))
			continue;
		size = read(fd, events, sizeof(events));
		if (size < 0 && (errno == EAGAIN || errno == EINTR))
			continue;
		if (size <= 0 || size % (int)sizeof(events[0]))
			break;
		for (unsigned int i = 0; i < (unsigned int)size / sizeof(events[0]); i++) {
			struct input_frame old = stream->current;
			int was_dropping = stream->dropping;
			enum input_action action = input_event_update(stream, &events[i]);

			if (action == INPUT_RESYNC) {
				if (input_read_snapshot(fd, stream) < 0)
					goto error;
				changed = 1;
				break; /* Drop stale events in the remainder of this read. */
			}
			if (action == INPUT_FRAME && !stream->dropping) {
				ui_press(&ui, &old, &stream->current);
				changed |= memcmp(&old, &stream->current, sizeof(old)) != 0;
			}
			changed |= was_dropping != stream->dropping;
		}
		if (before_ui.page != ui.page || before_ui.selected != ui.selected ||
		    (changed && (ui.page == UI_INPUT || stream->dropped)))
			ui_draw(&ui, stream);
		if (before_ui.page != ui.page || before_ui.selected != ui.selected)
			ui_report(&ui);
	}

error:
	ui_error("Input I/O error");
}

#endif
