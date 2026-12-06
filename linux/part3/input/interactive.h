// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#ifndef ATM7039S_INTERACTIVE_H
#define ATM7039S_INTERACTIVE_H

enum ui_page { UI_HOME, UI_INPUT, UI_ABOUT };
struct ui_state { enum ui_page page; unsigned int selected; };
#ifdef ATM_GAMEPAD
#include "controller_screen.h"
static struct controller_checks diagnostics;
static const char *const ui_names[] = { "Home", "Controller", "About this build" };
#else
static const char *const ui_names[] = { "Home", "Input status", "About this build" };
#endif

#ifndef ATM_GAMEPAD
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

#else
static void ui_draw(const struct ui_state *ui, const struct input_stream *stream)
{
	screen_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, bg);
	screen_rect(0, 0, SCREEN_WIDTH, 58, shell);
	screen_rect(0, 56, SCREEN_WIDTH, 2, selected_fill);
	screen_text(27, 17, "OpenOyster", 3, selected_fill, shell);
	if (ui->page == UI_INPUT) {
		screen_text(430, 23, "Controller", 2, ink, shell);
		controller_draw(&diagnostics, stream);
		return;
	}
	if (ui->page == UI_HOME) {
		for (unsigned int i = 0; i < 2; i++) {
			int y = 111 + 83 * i;
			int active = ui->selected == i;
			unsigned int fill = active ? selected_fill : shell;

			screen_rect(27, y, 586, 62, fill);
			screen_text(49, y + 20, ui_names[i + 1], 3, active ? bg : ink, fill);
		}
		screen_text(27, 392, "D-pad Move    A Open", 2, muted, bg);
	} else {
		screen_text(27, 109, "About this build", 3, ink, bg);
		screen_text(27, 172, "Original Anbernic RG35XX", 2, ink, bg);
		screen_text(27, 210, "Linux 6.12  /  Actions ATM7039S", 2, ink, bg);
		screen_text(27, 248, ATM_BUILD_ID "  /  Runs from RAM", 2, muted, bg);
		screen_text(27, 392, "B Back", 2, muted, bg);
	}
	screen_text(27, 451, "Hold POWER ~10s. Release at restart.", 2, muted, bg);
}
#endif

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
#ifdef ATM_GAMEPAD
	if (ui->page == UI_ABOUT) {
		if (key == INPUT_B)
			ui->page = UI_HOME;
	} else if (ui->page == UI_HOME) {
		if (key == INPUT_UP || key == INPUT_LEFT)
			ui->selected = 0;
		else if (key == INPUT_DOWN || key == INPUT_RIGHT)
			ui->selected = 1;
		else if (key == INPUT_A) {
			ui->page = UI_INPUT + ui->selected;
			if (ui->page == UI_INPUT)
				diagnostics.seen = 0;
		}
	}
#else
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
#endif
}

static void ui_error(const char *message)
{
	screen_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, bg);
	screen_text(24, 24, "OpenOyster prototype", 3, ink, bg);
	screen_text(24, 108, message, 2, ink, bg);
#ifdef ATM_GAMEPAD
	screen_text(24, 152, "Controller status unknown.", 2, muted, bg);
#endif
	screen_text(24, 446, "Hold POWER ~10s. Release at restart.", 2, muted, bg);
	out(message);
	out("\n");
}

#ifdef ATM_GAMEPAD
/* A loss cancels an in-flight exit. Re-arm only after observing the keys up. */
struct exit_chord {
	unsigned int start;
	int timing, blocked;
};

static int chord_timeout(struct exit_chord *chord, const struct input_stream *stream)
{
	unsigned int now;

	if (!stream->current.key[INPUT_UP].down || !stream->current.key[INPUT_B].down) {
		chord->timing = 0;
		chord->blocked = 0;
		return -1;
	}
	if (chord->blocked || clock_ms(&now) < 0)
		return -1;
	if (!chord->timing) {
		chord->start = now;
		chord->timing = 1;
	}
	return now - chord->start >= 1000u ? 0 : 1000u - (now - chord->start);
}
#endif

static void ui_run(int fd, struct input_stream *stream)
{
	struct ui_state ui = { 0 };
	struct pollfd poll_input = { .fd = fd, .events = POLLIN };
	struct input_event events[32];
#ifdef ATM_GAMEPAD
	struct exit_chord chord = { .blocked = 1 };
#endif

	if (input_read_snapshot(fd, stream) < 0)
		goto error;
	ui_draw(&ui, stream);
	ui_report(&ui);
	for (;;) {
		int timeout = -1, status, size, changed = 0;
		struct ui_state before_ui = ui;

#ifdef ATM_GAMEPAD
		if (ui.page == UI_INPUT && !stream->dropping)
			timeout = chord_timeout(&chord, stream);
#endif
		status = input_wait(&poll_input, 1, timeout);
#ifdef ATM_GAMEPAD
		if (status == 0) {
			if (chord_timeout(&chord, stream) == 0) {
				ui.page = UI_HOME;
				ui_draw(&ui, stream);
				ui_report(&ui);
				chord = (struct exit_chord){ .blocked = 1 };
			}
			continue;
		}
#endif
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

#ifdef ATM_GAMEPAD
			if (!was_dropping && stream->dropping) {
				diagnostics.seen = 0;
				chord = (struct exit_chord){ .blocked = 1 };
			}
#endif
			if (action == INPUT_RESYNC) {
				if (input_read_snapshot(fd, stream) < 0)
					goto error;
				changed = 1;
				break; /* Drop stale events in the remainder of this read. */
			}
			if (action == INPUT_FRAME && !stream->dropping) {
#ifdef ATM_GAMEPAD
				if (ui.page == UI_INPUT) {
					controller_frame(&diagnostics, &old, &stream->current);
					/* Observe releases even when queued with a new press. */
					if (!stream->current.key[INPUT_UP].down ||
					    !stream->current.key[INPUT_B].down)
						chord = (struct exit_chord){ 0 };
				} else
#endif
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
