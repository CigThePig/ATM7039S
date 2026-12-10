// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * L0-BENCH /init: several physical questions in one boot.
 *
 *   Controller wiring    all 22 Koriki rows, each shown with its own pad
 *   Controller (Koriki)  the 17 controls after the Koriki selection rule
 *   SD reads N, D, M     read-only SD2 variants through /dev/atm7039s-tf1
 *   Results              one screen to photograph
 *
 * Reuses the L0-GAMEPAD input, screen and controller headers unchanged.
 * Serial lines: "UI <page> selected=<n>" and "BENCH <test> <verdict>".
 */
#include "nolibc.h"
/* The bench tracks all 22 rows itself and uses only the shared types. */
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wunused-function"
#include "../input/input_events.h"
#pragma clang diagnostic pop

#if !defined(ATM_BUILD_ID) || !defined(ATM_GRAPHICAL) || !defined(ATM_INTERACTIVE) || \
	!defined(ATM_GAMEPAD)
#error "Build with ATM_BUILD_ID, ATM_GRAPHICAL, ATM_INTERACTIVE and ATM_GAMEPAD"
#endif

#define INPUT_PROFILE "L0-BENCH"
#define TF1_DEVICE "/dev/atm7039s-tf1"

enum { KEY_BYTES = (KEY_CNT + 7) / 8, MAX_EVENTS = 32, ROW_COUNT = 22, ALT_FIRST = 17,
       SHARED = 5, RESULT_BYTES = 768 };

#if defined(__arm__)
_Static_assert(sizeof(struct input_event) == 16, "ARM evdev ABI");
#endif

static const char expected_name[] = "RG35XX Gamepad";
static unsigned int available_keys;

/* Rows 0-16 follow enum input_button. Rows 17-21 are the alternate pads. */
static const struct {
	unsigned short code;
	const char *label;
} rows[ROW_COUNT] = {
	{ BTN_DPAD_UP, "Up C22" }, { BTN_DPAD_DOWN, "Down C25" },
	{ BTN_DPAD_LEFT, "Left C24" }, { BTN_DPAD_RIGHT, "Right C23" },
	{ BTN_EAST, "A C27" }, { BTN_SOUTH, "B C28" }, { BTN_NORTH, "X C26" },
	{ BTN_WEST, "Y C29" }, { BTN_START, "Start A14" }, { BTN_SELECT, "Select A15" },
	{ BTN_TL, "L1 D18" }, { BTN_TR, "R1 D20" }, { BTN_TL2, "L2 D21" },
	{ BTN_TR2, "R2 D19" }, { BTN_MODE, "Menu A16" }, { BTN_TRIGGER_HAPPY6, "Vol+ A20" },
	{ BTN_TRIGGER_HAPPY7, "Vol- A19" },
	{ BTN_TRIGGER_HAPPY1, "Start C21" }, { BTN_TRIGGER_HAPPY2, "Select C20" },
	{ BTN_TRIGGER_HAPPY3, "Menu C7" }, { BTN_TRIGGER_HAPPY4, "Vol+ C8" },
	{ BTN_TRIGGER_HAPPY5, "Vol- C9" },
};
/* Primary row of each shared control, in alternate-row order. */
static const unsigned char shared_primary[SHARED] = {
	INPUT_START, INPUT_SELECT, INPUT_MENU, INPUT_VOLUME_UP, INPUT_VOLUME_DOWN,
};
static const char *const shared_names[SHARED] = { "Start", "Select", "Menu", "Vol+", "Vol-" };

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

#include "../input/dpad_screen.h"
#include "../input/controller_screen.h"

static struct controller_checks diagnostics;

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
	*ms = (unsigned int)stamp.seconds * 1000u + (unsigned int)stamp.nanoseconds / 1000000u;
	return 0;
}

static int input_wait(struct pollfd *fds, unsigned int count, int timeout_ms)
{
#if defined(__arm__)
	/* The locked ARM kernel omits ppoll_time32. ARM's poll takes milliseconds. */
	return __sysret(my_syscall3(__NR_poll, fds, count, timeout_ms));
#else
	return poll(fds, count, timeout_ms);
#endif
}

/* ---- All 22 rows as the kernel reports them ---- */

struct raw_key {
	unsigned int presses, releases;
	int down;
};

struct raw_frame {
	struct raw_key key[ROW_COUNT];
};

struct raw_state {
	struct raw_frame current, pending;
	unsigned int dropped, frames, first_poll;
	int dropping, known, have_first, pending_poll;
};

static unsigned int raw_mask(const struct raw_frame *frame)
{
	unsigned int mask = 0;

	for (unsigned int i = 0; i < ROW_COUNT; i++)
		mask |= (unsigned int)!!frame->key[i].down << i;
	return mask;
}

/* A snapshot recovers held state without claiming a press or release. */
static int raw_snapshot(int fd, struct raw_state *raw)
{
	unsigned char bits[KEY_BYTES] = { 0 };

	if (ioctl(fd, EVIOCGKEY(sizeof(bits)), bits) < 0)
		return -1;
	for (unsigned int i = 0; i < ROW_COUNT; i++)
		raw->current.key[i].down = !!(bits[rows[i].code / 8] & (1u << (rows[i].code % 8)));
	raw->pending = raw->current;
	raw->known = 1;
	raw->dropping = 0;
	raw->pending_poll = 0;
	return 0;
}

static enum input_action raw_update(struct raw_state *raw, const struct input_event *event)
{
	if (event->type == EV_SYN && event->code == SYN_DROPPED) {
		input_count(&raw->dropped);
		raw->pending = raw->current;
		raw->dropping = 1;
		raw->pending_poll = 0;
		return INPUT_CONTINUE;
	}
	if (event->type == EV_SYN && event->code == SYN_REPORT) {
		if (raw->dropping)
			return INPUT_RESYNC;
		if (!raw->pending_poll)
			return INPUT_CONTINUE;
		raw->pending_poll = 0;
		raw->current = raw->pending;
		raw->known = 1;
		input_count(&raw->frames);
		return INPUT_FRAME;
	}
	if (!raw->dropping && event->type == EV_MSC && event->code == MSC_RAW)
		raw->pending_poll = 1;
	if (raw->dropping || event->type != EV_KEY || event->value < 0 || event->value > 1)
		return INPUT_CONTINUE;
	for (unsigned int i = 0; i < ROW_COUNT; i++) {
		struct raw_key *key = &raw->pending.key[i];

		if (event->code != rows[i].code)
			continue;
		if (key->down != event->value)
			input_count(event->value ? &key->presses : &key->releases);
		key->down = event->value;
		break;
	}
	return INPUT_CONTINUE;
}

/* ---- The Koriki selection rule (PR #13 gamepad_layouts.selecting_events) ---- */

enum koriki_choice { KORIKI_UNDECIDED, KORIKI_DROP_A, KORIKI_DROP_C, KORIKI_UNKNOWN };
static const char *const koriki_names[] = { "undecided", "drop-A", "drop-C", "unknown" };

struct koriki {
	enum koriki_choice choice;
	unsigned int frame;
	int settling;
	struct input_stream stream; /* The 17 controls after selection. */
};

static int all_down(const struct raw_frame *frame, unsigned int a, unsigned int b, unsigned int c)
{
	return frame->key[a].down && frame->key[b].down && frame->key[c].down;
}

/* Until decided: Menu/Vol+/Vol- asserted on the A pads drops the A group,
 * else asserted on C7/C8/C9 drops the C group. Never revisited afterwards.
 * Returns true in the frame that decides.
 */
static int koriki_decide(struct koriki *k, const struct raw_state *raw)
{
	const struct raw_frame *f = &raw->current;

	if (k->choice != KORIKI_UNDECIDED)
		return 0;
	if (raw->dropped) {
		k->choice = KORIKI_UNKNOWN;
		return 0;
	}
	if (all_down(f, INPUT_MENU, INPUT_VOLUME_UP, INPUT_VOLUME_DOWN))
		k->choice = KORIKI_DROP_A;
	else if (all_down(f, ALT_FIRST + 2, ALT_FIRST + 3, ALT_FIRST + 4))
		k->choice = KORIKI_DROP_C;
	else
		return 0;
	k->frame = raw->frames;
	out("BENCH koriki ");
	out(koriki_names[k->choice]);
	out(" frame=");
	out_number(k->frame);
	out("\n");
	return 1;
}

/* Koriki releases the five shared codes in the frame that decides. */
static int koriki_down(const struct koriki *k, const struct raw_frame *f, unsigned int i, int deciding)
{
	for (unsigned int s = 0; s < SHARED; s++) {
		if (shared_primary[s] != i)
			continue;
		return !deciding && k->choice != KORIKI_UNKNOWN &&
		       ((k->choice != KORIKI_DROP_A && f->key[i].down) ||
		       (k->choice != KORIKI_DROP_C && f->key[ALT_FIRST + s].down));
	}
	return f->key[i].down;
}

/* Derive the selected 17-control frame. Edges are counted unless resyncing. */
static void koriki_apply(struct koriki *k, const struct raw_state *raw, int count)
{
	struct input_frame *frame = &k->stream.current;
	int deciding = koriki_decide(k, raw);

	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++) {
		struct input_key *key = &frame->key[i];
		int down = koriki_down(k, &raw->current, i, deciding);
		int shared = 0;

		for (unsigned int s = 0; s < SHARED; s++)
			shared |= shared_primary[s] == i;
		/* A selection transition is not a physical press or release. */
		if (count && down != key->down && !(shared && (deciding || k->settling)))
			input_count(down ? &key->presses : &key->releases);
		key->down = down;
	}
	k->settling = deciding;
	k->stream.pending = k->stream.current;
	k->stream.state_known = raw->known;
	k->stream.dropping = raw->dropping;
	k->stream.dropped = raw->dropped;
}

/* ---- Read-only SD variants ---- */

enum sd_status { SD_NOT_RUN, SD_UNAVAILABLE, SD_SKIPPED, SD_FAILED, SD_EVIDENCE_LOST, SD_DONE };
static const char *const sd_status_names[] = {
	"not-run", "unavailable", "skipped", "fail", "evidence lost", "done",
};
static const char sd_variants[3] = { 'N', 'D', 'M' };
static const char *const sd_titles[3] = {
	"SD read N: two CMD17 reads, no SCR", "SD read D: SCR then CMD17",
	"SD read M: two sectors via CMD18",
};

struct sd_result {
	enum sd_status status;
	char text[RESULT_BYTES + 1];
	char classes[2][12];
	char digest[2][9];
	unsigned int reads;
};

static struct sd_result sd[3];
static int sd_disabled;

static int starts_with(const char *s, const char *prefix)
{
	while (*prefix)
		if (*s++ != *prefix++)
			return 0;
	return 1;
}

static void copy_word(char *dest, unsigned int size, const char *src)
{
	unsigned int i = 0;

	while (i + 1 < size && src[i] && src[i] != ' ' && src[i] != '\n') {
		dest[i] = src[i];
		i++;
	}
	dest[i] = 0;
}

/* Parse "readN class=<name> sha256=<hex>" lines from the driver's result. */
static int sd_parse(struct sd_result *r)
{
	const char *line = r->text;
	int complete = 0;

	r->reads = 0;
	while (*line) {
		if (r->reads < 2 && starts_with(line, r->reads ? "read2 class=" : "read1 class=")) {
			const char *field = line + 12, *digest = field;

			while (*digest && *digest != ' ' && *digest != '\n')
				digest++;
			if (digest != field && starts_with(digest, " sha256=")) {
				unsigned int n = 0;

				digest += 8;
				while (n < 64 && ((digest[n] >= '0' && digest[n] <= '9') ||
						  (digest[n] >= 'a' && digest[n] <= 'f')))
					n++;
				if (n == 64 && digest[n] == '\n') {
					copy_word(r->classes[r->reads], sizeof(r->classes[0]), field);
					copy_word(r->digest[r->reads], sizeof(r->digest[0]), digest);
					r->reads++;
				}
			}
		}
		if (starts_with(line, "result=ok\n"))
			complete = 1;
		while (*line && *line != '\n')
			line++;
		if (*line)
			line++;
	}
	return complete;
}

static int sd_read_text(int fd, struct sd_result *r)
{
	unsigned int used = 0;

	while (used < RESULT_BYTES) {
		int size = read(fd, r->text + used, RESULT_BYTES - used);

		if (size < 0 && errno == EINTR)
			continue;
		if (size < 0)
			return -1;
		if (!size)
			break;
		used += size;
	}
	r->text[used] = 0;
	return used && used < RESULT_BYTES ? 0 : -1;
}

static void sd_report(unsigned int index)
{
	const struct sd_result *r = &sd[index];

	out("BENCH sd ");
	write(1, &sd_variants[index], 1);
	out(" ");
	out(sd_status_names[r->status]);
	for (unsigned int i = 0; i < r->reads; i++) {
		out(i ? "," : " ");
		out(r->classes[i]);
	}
	out("\n");
	if (r->text[0]) {
		out(r->text);
		out("BENCH sd end\n");
	}
}

static void sd_run(unsigned int index)
{
	struct sd_result *r = &sd[index];
	int fd, ret, received, complete = 0;

	if (r->status != SD_NOT_RUN)
		return;
	if (sd_disabled) {
		r->status = SD_SKIPPED;
		sd_report(index);
		return;
	}
	fd = open(TF1_DEVICE, O_RDWR | O_CLOEXEC);
	if (fd < 0) {
		r->status = SD_UNAVAILABLE;
		sd_report(index);
		return;
	}
	do
		ret = write(fd, &sd_variants[index], 1);
	while (ret < 0 && errno == EINTR);
	received = sd_read_text(fd, r);
	close(fd);
	if (!received && starts_with(r->text, "variant=") && r->text[8] == sd_variants[index])
		complete = sd_parse(r);
	else
		r->text[0] = 0;
	if (ret != 1) {
		r->status = SD_FAILED;
		sd_disabled = 1;
	} else if (!complete || r->reads != (sd_variants[index] == 'D' ? 1u : 2u)) {
		r->status = SD_EVIDENCE_LOST;
	} else {
		r->status = SD_DONE;
	}
	sd_report(index);
}

/* ---- Pages ---- */

enum page { P_HOME, P_TESTS, P_WIRING, P_KORIKI, P_SD, P_RESULTS, P_ABOUT };
static const char *const page_names[] = {
	"Home", "Tests", "Controller wiring", "Controller (Koriki rule)", "SD read",
	"Results", "About this build",
};
static const char *const home_items[] = { "Tests", "Results", "About this build" };
static const char *const test_items[] = {
	"Controller wiring (22 pads)", "Controller (Koriki rule)", "SD result N",
	"SD result D", "SD result M", "Run SD reads N, D, then M",
};
enum { HOME_ITEMS = 3, TEST_ITEMS = 6 };

struct ui {
	enum page page;
	unsigned int selected, sd_index;
};

static struct raw_state raw;
static struct koriki koriki;
static unsigned int wiring_seen, wiring_verified;
static unsigned int wiring_presses[ROW_COUNT], wiring_releases[ROW_COUNT];

static unsigned int rows_tested(void)
{
	unsigned int count = 0;

	for (unsigned int i = 0; i < ROW_COUNT; i++)
		count += wiring_verified >> i & 1;
	return count;
}

static void header(const char *title)
{
	screen_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, bg);
	screen_rect(0, 0, SCREEN_WIDTH, 58, shell);
	screen_rect(0, 56, SCREEN_WIDTH, 2, selected_fill);
	screen_text(27, 17, "OpenOyster", 3, selected_fill, shell);
	screen_text(222, 23, title, 2, ink, shell);
}

static void footer(const char *hint)
{
	screen_text(27, 428, hint, 2, muted, bg);
	screen_text(27, 451, "Hold POWER ~10s. Release at restart.", 2, muted, bg);
}

static void menu_draw(const char *const *items, unsigned int count, unsigned int selected)
{
	for (unsigned int i = 0; i < count; i++) {
		int y = 76 + 56 * i;
		unsigned int fill = i == selected ? selected_fill : shell;

		screen_rect(27, y, 586, 46, fill);
		screen_text(45, y + 15, items[i], 2, i == selected ? bg : ink, fill);
	}
}

static void row_counts(int x, int y, unsigned int presses, unsigned int releases,
		       unsigned int fg, unsigned int fill)
{
	screen_number(x, y, display_count(presses), 2, fg, fill);
	screen_text(x + 50, y, "/", 2, fg, fill);
	screen_number(x + 68, y, display_count(releases), 2, fg, fill);
}

/* Two columns of 11 rows. Row i: x = 27 + 306 * (i / 11), y = 72 + 31 * (i % 11). */
static void wiring_draw(void)
{
	int known = raw.known && !raw.dropping;
	header("Controller wiring");
	for (unsigned int i = 0; i < ROW_COUNT; i++) {
		unsigned int bit = 1u << i;
		int x = 27 + 306 * (i / 11), y = 72 + 31 * (i % 11);
		int down = known && raw.current.key[i].down;
		unsigned int fill = !known ? unknown : down ? held :
				    wiring_verified & bit ? tested : untested;
		unsigned int fg = fill == held || fill == unknown ? bg : ink;

		screen_rect(x, y, 280, 27, fill);
		screen_text(x + 6, y + 6, rows[i].label, 2, fg, fill);
		if (known)
			row_counts(x + 172, y + 6, wiring_presses[i], wiring_releases[i], fg, fill);
		else
			screen_text(x + 172, y + 6, "?", 2, fg, fill);
	}
	screen_text(27, 418, "Tested", 1, muted, bg);
	screen_number(83, 418, rows_tested(), 1, ink, bg);
	screen_text(107, 418, "/ 22   Press/Release   Input loss", 1, muted, bg);
	screen_number(379, 418, raw.dropped, 1, raw.dropped ? unknown : muted, bg);
	screen_text(27, 451, "Hold Up + B for 1s to return", 2, muted, bg);
}

static void wiring_frame(const struct raw_frame *old)
{
	for (unsigned int i = 0; i < ROW_COUNT; i++) {
		unsigned int bit = 1u << i;

		if (old->key[i].presses != raw.current.key[i].presses) {
			input_count(&wiring_presses[i]);
			wiring_seen |= bit;
		}
		if (old->key[i].releases != raw.current.key[i].releases && (wiring_seen & bit)) {
			input_count(&wiring_releases[i]);
			wiring_verified |= bit;
			wiring_seen &= ~bit;
		}
	}
}

static void sd_lines(const char *text, int y, int max_lines)
{
	char line[(SCREEN_WIDTH - 2 * 27) / 8 + 1];

	while (*text && max_lines-- > 0) {
		unsigned int n = 0;

		while (n < sizeof(line) - 1 && text[n] && text[n] != '\n') {
			line[n] = text[n];
			n++;
		}
		line[n] = 0;
		screen_text(27, y, line, 1, ink, bg);
		y += 12;
		text += n;
		if (*text == '\n')
			text++;
	}
}

static const char *sd_verdict(const struct sd_result *r, char buffer[40])
{
	unsigned int n = 0;

	if (r->status != SD_DONE)
		return sd_status_names[r->status];
	for (unsigned int i = 0; i < r->reads; i++) {
		const char *word = r->classes[i];

		if (i)
			buffer[n++] = ',';
		while (*word && n < 38)
			buffer[n++] = *word++;
	}
	buffer[n] = 0;
	return buffer;
}

static void sd_draw(unsigned int index)
{
	const struct sd_result *r = &sd[index];
	char verdict[40];

	header("SD read");
	screen_text(27, 76, sd_titles[index], 2, ink, bg);
	screen_text(27, 110, "Result", 2, muted, bg);
	screen_text(147, 110, sd_verdict(r, verdict), 2, r->status == SD_DONE ? selected_fill : unknown, bg);
	if (r->status == SD_UNAVAILABLE)
		screen_text(27, 150, "No SD bench device. See boot messages.", 1, ink, bg);
	else if (r->status == SD_SKIPPED)
		screen_text(27, 150, "Not run: an earlier SD read failed this boot.", 1, ink, bg);
	sd_lines(r->text, 150, 21);
	footer("B Back");
}

static void results_draw(void)
{
	unsigned int tested = controller_count(diagnostics.verified);
	char verdict[40];

	header("Results");
	screen_text(27, 70, INPUT_PROFILE "  " ATM_BUILD_ID, 1, muted, bg);
	screen_text(27, 88, "Koriki rule", 2, ink, bg);
	screen_text(235, 88, koriki_names[koriki.choice], 2, selected_fill, bg);
	screen_text(400, 88, "Tested", 2, ink, bg);
	screen_number(510, 88, tested, 2, ink, bg);
	screen_text(550, 88, "/17", 2, muted, bg);
	screen_text(27, 118, "Shared   A pad  first p/r     C pad  first p/r", 1, muted, bg);
	for (unsigned int s = 0; s < SHARED; s++) {
		unsigned int a = shared_primary[s], c = ALT_FIRST + s;
		int y = 134 + 18 * s;

		screen_text(27, y, shared_names[s], 1, ink, bg);
		screen_text(99, y, rows[a].label + strlen(shared_names[s]) + 1, 1, ink, bg);
		screen_text(155, y, !raw.have_first ? "?" : raw.first_poll >> a & 1 ? "HELD" : "up", 1, ink, bg);
		screen_number(203, y, display_count(wiring_presses[a]), 1, ink, bg);
		screen_text(235, y, "/", 1, ink, bg);
		screen_number(243, y, display_count(wiring_releases[a]), 1, ink, bg);
		screen_text(291, y, rows[c].label + strlen(shared_names[s]) + 1, 1, ink, bg);
		screen_text(347, y, !raw.have_first ? "?" : raw.first_poll >> c & 1 ? "HELD" : "up", 1, ink, bg);
		screen_number(395, y, display_count(wiring_presses[c]), 1, ink, bg);
		screen_text(427, y, "/", 1, ink, bg);
		screen_number(435, y, display_count(wiring_releases[c]), 1, ink, bg);
	}
	screen_text(27, 232, "Wiring tested", 1, muted, bg);
	screen_number(147, 232, rows_tested(), 1, ink, bg);
	screen_text(179, 232, "/22   Input loss", 1, muted, bg);
	screen_number(315, 232, raw.dropped, 1, ink, bg);
	for (unsigned int i = 0; i < 3; i++) {
		const struct sd_result *r = &sd[i];
		int y = 258 + 50 * i;
		char name[] = "SD x";

		name[3] = sd_variants[i];
		screen_text(27, y, name, 2, ink, bg);
		screen_text(117, y, sd_verdict(r, verdict), 2,
			    r->status == SD_DONE ? selected_fill : muted, bg);
		for (unsigned int j = 0; j < r->reads; j++) {
			screen_text(117 + 150 * j, y + 22, "sha256 ", 1, muted, bg);
			screen_text(173 + 150 * j, y + 22, r->digest[j], 1, ink, bg);
		}
	}
	footer("B Back");
}

static void ui_draw(const struct ui *ui)
{
	switch (ui->page) {
	case P_HOME:
		header("Bench");
		menu_draw(home_items, HOME_ITEMS, ui->selected);
		footer("D-pad Move    A Open");
		break;
	case P_TESTS:
		header("Tests");
		menu_draw(test_items, TEST_ITEMS, ui->selected);
		footer("D-pad Move    A Run    B Back");
		break;
	case P_WIRING:
		wiring_draw();
		break;
	case P_KORIKI:
		header("Koriki rule");
		screen_text(430, 23, koriki_names[koriki.choice], 2, selected_fill, shell);
		controller_draw(&diagnostics, &koriki.stream);
		break;
	case P_SD:
		sd_draw(ui->sd_index);
		break;
	case P_RESULTS:
		results_draw();
		break;
	case P_ABOUT:
		header("About this build");
		screen_text(27, 90, "Original Anbernic RG35XX", 2, ink, bg);
		screen_text(27, 128, "Linux 6.12  /  Actions ATM7039S", 2, ink, bg);
		screen_text(27, 166, ATM_BUILD_ID "  /  Runs from RAM", 2, muted, bg);
		screen_text(27, 204, "SD: read-only, one fixed sector", 2, muted, bg);
		screen_text(27, 242, "No storage, power or USB drivers", 2, muted, bg);
		footer("B Back");
		break;
	}
}

static void ui_report(const struct ui *ui)
{
	out("UI ");
	out(page_names[ui->page]);
	out(" selected=");
	out_number(ui->selected);
	out("\n");
}

static void sd_busy(unsigned int index)
{
	header("SD read");
	screen_text(27, 76, sd_titles[index], 2, ink, bg);
	screen_text(27, 120, "Running. This takes a few seconds.", 2, unknown, bg);
	footer("Do not press POWER yet");
	out("BENCH sd ");
	write(1, &sd_variants[index], 1);
	out(" running\n");
}

static void run_sd_tests(struct ui *ui)
{
	for (unsigned int i = 0; i < sizeof(sd_variants); i++) {
		if (sd[i].status == SD_NOT_RUN && !sd_disabled)
			sd_busy(i);
		sd_run(i);
	}
	ui->page = P_RESULTS;
	ui->selected = 0;
}

/* Only one new press among the 22 rows in a completed, loss-free frame navigates. */
static void ui_press(struct ui *ui, const struct raw_frame *before)
{
	int key = -1;
	unsigned int count = ui->page == P_HOME ? HOME_ITEMS : TEST_ITEMS;

	for (unsigned int i = 0; i < ROW_COUNT; i++) {
		if (raw.current.key[i].presses != before->key[i].presses) {
			if (key >= 0)
				return;
			key = i;
		}
	}
	if (key < 0)
		return;
	if (ui->page == P_HOME || ui->page == P_TESTS) {
		if (key == INPUT_UP && ui->selected)
			ui->selected--;
		else if (key == INPUT_DOWN && ui->selected + 1 < count)
			ui->selected++;
		else if (key == INPUT_B && ui->page == P_TESTS) {
			ui->page = P_HOME;
			ui->selected = 0;
		} else if (key == INPUT_A && ui->page == P_HOME) {
			ui->page = ui->selected == 0 ? P_TESTS : ui->selected == 1 ? P_RESULTS : P_ABOUT;
			ui->selected = 0;
		} else if (key == INPUT_A) {
			if (ui->selected == 0) {
				ui->page = P_WIRING;
				wiring_seen = 0;
			} else if (ui->selected == 1) {
				ui->page = P_KORIKI;
				diagnostics.seen = 0;
			} else if (ui->selected < 5) {
				ui->page = P_SD;
				ui->sd_index = ui->selected - 2;
			} else {
				run_sd_tests(ui);
			}
		}
	} else if (key == INPUT_B && (ui->page == P_SD || ui->page == P_ABOUT || ui->page == P_RESULTS)) {
		ui->page = ui->page == P_SD ? P_TESTS : P_HOME;
		ui->selected = ui->page == P_TESTS ? (ui->sd_index + 2) : 0;
	}
}

/* A loss cancels an in-flight exit. Re-arm only after observing the keys up. */
struct exit_chord {
	unsigned int start;
	int timing, blocked;
};

static int chord_timeout(struct exit_chord *chord)
{
	unsigned int now;

	if (!raw.current.key[INPUT_UP].down || !raw.current.key[INPUT_B].down) {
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

static int interactive(const struct ui *ui)
{
	return ui->page == P_WIRING || ui->page == P_KORIKI;
}

static void ui_error(const char *message)
{
	header("Bench");
	screen_text(27, 108, message, 2, ink, bg);
	screen_text(27, 152, "Controller status unknown.", 2, muted, bg);
	footer("");
	out(message);
	out("\n");
}

static void first_sample(void)
{
	raw.first_poll = raw_mask(&raw.current);
	raw.have_first = 1;
	out("BENCH first-poll held=");
	for (unsigned int i = 0; i < ROW_COUNT; i++)
		if (raw.first_poll >> i & 1) {
			out(rows[i].label);
			out(",");
		}
	out("\n");
}

static void controller_sample(int count)
{
	enum koriki_choice before = koriki.choice;

	koriki_apply(&koriki, &raw, count);
	if (before == koriki.choice)
		return;

	for (unsigned int s = 0; s < SHARED; s++) {
		unsigned int key = shared_primary[s];

		diagnostics.seen &= ~(1u << key);
		diagnostics.verified &= ~(1u << key);
		memset(&diagnostics.counts[key], 0, sizeof(diagnostics.counts[key]));
	}
}

static void ui_run(int fd)
{
	struct ui ui = { 0 };
	struct pollfd poll_input = { .fd = fd, .events = POLLIN };
	struct input_event events[32];
	struct exit_chord chord = { .blocked = 1 };
	int draining = 0, started = 0;

	for (;;) {
		int timeout = draining ? 0 : -1, status, size, changed = 0, initialised = 0;
		struct ui before_ui = ui;

		if (!draining && interactive(&ui) && !raw.dropping)
			timeout = chord_timeout(&chord);
		status = input_wait(&poll_input, 1, timeout);
		if (status == 0) {
			if (draining) {
				draining = 0;
			} else if (interactive(&ui) && chord_timeout(&chord) == 0) {
				ui.selected = ui.page == P_KORIKI;
				ui.page = P_TESTS;
				ui_draw(&ui);
				ui_report(&ui);
				chord = (struct exit_chord){ .blocked = 1 };
			}
			continue;
		}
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
			struct raw_frame old = raw.current;
			struct input_frame old_selected = koriki.stream.current;
			int was_dropping = raw.dropping;
			enum input_action action = raw_update(&raw, &events[i]);

			if (!was_dropping && raw.dropping) {
				diagnostics.seen = 0;
				wiring_seen = 0;
				chord = (struct exit_chord){ .blocked = 1 };
			}
			if (action == INPUT_RESYNC) {
				if (raw_snapshot(fd, &raw) < 0)
					goto error;
				controller_sample(0);
				initialised |= !started;
				started = 1;
				draining = 1;
				changed = 1;
				break; /* Drop stale events in the remainder of this read. */
			}
			if (action == INPUT_FRAME) {
				if (!started && !raw.dropped)
					first_sample();
				controller_sample(started);
				/* Each check counts only while its page is open. */
				if (!draining && ui.page == P_WIRING && before_ui.page == ui.page)
					wiring_frame(&old);
				else if (!draining && ui.page == P_KORIKI && before_ui.page == ui.page)
					controller_frame(&diagnostics, &old_selected, &koriki.stream.current);
				if (interactive(&ui)) {
					/* Observe releases even when queued with a new press. */
					if (!raw.current.key[INPUT_UP].down || !raw.current.key[INPUT_B].down)
						chord = (struct exit_chord){ 0 };
				} else if (started && !draining && before_ui.page == ui.page) {
					ui_press(&ui, &old);
					if (ui.page != before_ui.page && (ui.page == P_SD || ui.page == P_RESULTS))
						draining = 1; /* Ignore navigation queued during SD I/O. */
				}
				initialised |= !started;
				started = 1;
				changed |= memcmp(&old, &raw.current, sizeof(old)) != 0 ||
					   memcmp(&old_selected, &koriki.stream.current, sizeof(old_selected)) != 0;
			}
			changed |= was_dropping != raw.dropping;
		}
		if (initialised || before_ui.page != ui.page || before_ui.selected != ui.selected ||
		    (changed && interactive(&ui)))
			ui_draw(&ui);
		if (initialised || before_ui.page != ui.page || before_ui.selected != ui.selected)
			ui_report(&ui);
	}

error:
	ui_error("Input I/O error");
}

static int expected_device(int fd)
{
	char name[32] = { 0 };
	unsigned char bits[KEY_BYTES] = { 0 };
	unsigned char expected[KEY_BYTES] = { 0 };
	unsigned char msc = 0;

	if (ioctl(fd, EVIOCGNAME(sizeof(name)), name) != sizeof(expected_name) ||
	    memcmp(name, expected_name, sizeof(expected_name)) ||
	    ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(bits)), bits) < 0 ||
	    ioctl(fd, EVIOCGBIT(EV_MSC, sizeof(msc)), &msc) < 0 || !(msc & (1u << MSC_RAW)))
		return 0;
	for (unsigned int i = 0; i < ROW_COUNT; i++)
		expected[rows[i].code / 8] |= 1u << (rows[i].code % 8);
	/* All 22 rows or nothing: a partial pad cannot answer the wiring question. */
	if (memcmp(bits, expected, sizeof(bits)))
		return 0;
	available_keys = (1u << INPUT_KEY_COUNT) - 1;
	return 1;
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

int main(void)
{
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
	if (screen_open() < 0) {
		out(INPUT_PROFILE " INCOMPLETE (framebuffer or graphic VT unavailable)\n");
		goto wait_for_power;
	}
	fd = find_input();
	if (fd >= 0) {
		ui_run(fd);
		close(fd);
	} else {
		ui_error("Controller unavailable");
	}
wait_for_power:
	out("Linux PMIC shutdown disabled. Waiting in low-activity state.\n");
	out("To exit: hold POWER ~10 s, release at restart.\nLeave recovery alone to power off.\n");
	for (;;)
		input_wait(NULL, 0, 60000);
}
