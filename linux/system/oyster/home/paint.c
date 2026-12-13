// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#include "home.h"
#include <stdio.h>
#include <string.h>
#include "atlas.h"

enum { COVER = 600 * 196 + 1024, GLYPH = 32 * 36 + 1, FONT = 4 * COVER, ICON = FONT + 380 * GLYPH };
_Static_assert(sizeof atlas == ICON + 16 * 1024, "atlas dimensions");
typedef uint32_t Color;
Color frame[PIXELS];
static Color old[PIXELS], target[PIXELS];
static const Color white = 0xfffaf9ff, dim = 0xffbcb9d9, ink = 0xff171733, bg = 0xff191a36, pane = 0xff292b50;
static Color accent;
static const Color tones[] = {0xff83f4d4, 0xffffce76, 0xffff9dad};
static const char *const names[] = {"Lagoon", "Apricot", "Coral"};
static Color blend(Color a, Color b, unsigned k)
{
	unsigned rb = 0xff00ff;
	return 0xff000000 | (((a & rb) * (256 - k) + (b & rb) * k) >> 8 & rb) |
	       (((a & 0xff00) * (256 - k) + (b & 0xff00) * k) >> 8 & 0xff00);
}
static void box(int x, int y, int w, int h, Color c)
{
	for (int j = y; j < y + h; j++)
		for (int i = x; i < x + w; i++)
			frame[j * WIDTH + i] = c;
}
static void pill(int x, int y, int w, int h, int r, Color c)
{
	box(x, y + r, w, h - 2 * r, c);
	for (int j = 0; j < r; j++) {
		int a = r - j - 1, b = r;
		while (a * a + b * b > r * r)
			b--;
		int dx = r - b;
		box(x + dx, y + j, w - 2 * dx, 1, c);
		box(x + dx, y + h - j - 1, w - 2 * dx, 1, c);
	}
}
static void mask(int x, int y, const unsigned char *p, int size, int h, int pitch, Color c)
{
	for (int j = 0; j < h; j++) {
		if ((unsigned)(j + y) >= HEIGHT)
			continue;
		for (int i = 0; i < size; i++) {
			unsigned k = p[(j * 32 / h) * pitch + i * pitch / size];
			if (k && (unsigned)(i + x) < WIDTH) {
				Color *d = frame + (j + y) * WIDTH + x + i;
				*d = blend(*d, c, k + 1);
			}
		}
	}
}
static void icon(int x, int y, int id, int size, Color c)
{
	mask(x, y, atlas + ICON + id * 1024, size, size, 32, c);
}
static const unsigned char *glyph(int f, unsigned char k)
{
	if (k < 32 || k > 126)
		k = '?';
	return atlas + FONT + (f * 95 + k - 32) * GLYPH;
}
static int width(const char *s, int f)
{
	int n = 0;
	while (*s)
		n += *glyph(f, *s++);
	return n;
}
static int text(int x, int y, const char *s, int f, Color c, int avail)
{
	int end = x + avail;
	int cut = width(s, f) > avail;
	if (cut)
		end -= width("...", f);
	while (*s) {
		const unsigned char *g = glyph(f, *s++);
		if (x + *g > end)
			break;
		for (int j = 0; j < 36; j++) {
			int yy = y + j - 23 + (int[]){5, 6, 7, 10}[f];
			if ((unsigned)yy >= HEIGHT)
				continue;
			for (int i = 0; i < 32; i++) {
				unsigned k = g[1 + 32 * j + i];
				if (k && (unsigned)(i + x) < WIDTH) {
					Color *p = frame + yy * WIDTH + i + x;
					*p = blend(*p, c, k + 1);
				}
			}
		}
		x += *g;
	}
	if (cut && avail >= width("...", f))
		return text(x, y, "...", f, c, width("...", f));
	return x;
}
static void center(int x, int y, const char *s, int f, Color c) { text(x - width(s, f) / 2, y, s, f, c, 640); }
static void right(int x, int y, const char *s, int f, Color c) { text(x - width(s, f), y, s, f, c, 640); }
static void cover(int id, int x, int y, int w, int h, int r, int crop)
{
	const unsigned char *p = atlas + COVER * id;
	Color colors[256];
	memcpy(colors, p, 1024);
	int sx[600];
	for (int i = 0; i < w; i++)
		sx[i] = crop ? 301 + i * 293 / w : i * 600 / w;
	for (int j = 0; j < h; j++) {
		int a = j < r ? r - j - 1 : j >= h - r ? j - (h - r) : 0, b = r;
		while (a * a + b * b > r * r)
			b--;
		const unsigned char *src = p + 1024 + 600 * (196 * j / h);
		for (int i = r - b; i < w - r + b; i++)
			frame[(y + j) * WIDTH + x + i] = colors[src[sx[i]]];
	}
}
static int key(int x, const char *button, const char *label, Color c)
{
	int w = width(button, 0) + 14;
	if (w < 25)
		w = 25;
	pill(x, 441, w, 26, 11, c);
	center(x + w / 2 - 1, 454, button, 0, ink);
	return text(x + w + 6, 454, label, 1, white, 640 - x - w - 6) + 20;
}
static void bar(void)
{
	static const char *const tabs[] = {"Home", "Library", "Tools", "Settings"};
	icon(20, 11, 0, 32, accent);
	text(59, 27, "OpenOyster", 2, white, 200);
	if (ui.sim)
		right(620, 27, "DESKTOP   /   SIMULATED", 0, dim);
	else {
		icon(404, 17, 6, 20, dim);
		text(429, 27, ui.tf1 ? "TF1  read-only" : "TF1  offline", 0, dim, 121);
		right(620, 27, "L0-MEDIA", 0, accent);
	}
	pill(19, 57, 602, 44, 17, 0xff10112a);
	for (int i = 0; i < 4; i++) {
		int x = 61 + 129 * i, on = ui.tab == i;
		if (on)
			pill(x, 60, 128, 38, 14, 0xff595195);
		icon(x + 10, 68, i + 1, 21, on ? white : dim);
		text(x + 37, 79, tabs[i], 1, on ? white : dim, 88);
	}
	for (int i = 0; i < 2; i++) {
		int x = 27 + i * 557;
		pill(x, 67, 29, 24, 7, dim);
		center(x + 14, 79, i ? "R" : "L", 0, ink);
	}
}
static void home(void)
{
	int g = ui.game;
	pill(20, 118, 600, 196, 16, 0xff0d0e27);
	cover(g, 20, 114, 600, 196, 16, 0);
	struct game *a = &ui.games[g];
	pill(46, 261, 141, 31, 14, ink);
	center(116, 276, a->ready ? (g < 2 ? "BUILT IN" : "TF1   /   SDL") : "NEEDS DEVFS", 0,
	       a->ready ? accent : dim);
	if (a->star)
		icon(574, 131, 5, 27, white);
	for (int i = 0; i < 4; i++) {
		int x = 20 + i * 153, y = 331;
		if (i == g) {
			pill(x - 3, y - 5, 147, 76, 13, accent);
			pill(x, y - 2, 141, 70, 10, ink);
		}
		cover(i, x + 3, y + 1, 135, 64, 8, 1);
		center(x + 70, 411, ui.games[i].title, 1, i == g ? accent : dim);
		if (ui.games[i].star) {
			pill(x + 8, y + 6, 26, 26, 9, ink);
			icon(x + 12, y + 10, 5, 18, accent);
		}
		if (!ui.games[i].ready) {
			pill(x + 106, y + 6, 26, 26, 9, ink);
			icon(x + 110, y + 10, 13, 18, white);
		}
	}
	key(20, "MENU", "Quick", dim);
	key(176, "X", "Favourite", dim);
	int x = key(440, "B", "Exit", dim);
	key(x, "A", "Details", accent);
}
static void detail(void)
{
	int g = ui.game;
	struct game *a = ui.games + g;
	if (g < 4)
		cover(g, 20, 114, 600, 196, 16, 0);
	else {
		pill(20, 114, 600, 196, 16, pane);
		icon(282, 152, 6, 76, accent);
		center(320, 264, a->type, 2, white);
	}
	text(23, 342, a->title, 3, white, 419);
	if (a->star)
		icon(585, 330, 5, 25, accent);
	const char *desc = g == 0     ? "Collect all three pearls before your air runs out."
			   : g == 1   ? "Light up the mountain. Each tap flips a cross."
			   : g > 3    ? "File found on TF1. No emulator is installed."
			   : a->ready ? "SDL game  /  Hold L1 + R1 for 2 seconds to stop."
				      : "Requires the optional TF1 development image.";
	text(23, 381, desc, 1, dim, 598);
	text(23, 408,
	     a->ready ? (g < 2 ? "Built in   /   Puzzle   /   1 player" : "TF1   /   SDL   /   Experimental")
		      : "Unavailable",
	     0, accent, 594);
	key(20, "X", a->star ? "Remove favourite" : "Favourite", dim);
	int x = key(445, "B", "Back", dim);
	key(x, "A", a->ready ? "Play" : "Why?", accent);
}
static void row(int y, int id, const char *name, const char *value, int selected, int heart)
{
	Color c = selected ? ink : white;
	pill(20, y, 600, 44, 12, selected ? accent : pane);
	if (id < 0)
		cover(-id - 1, 28, y + 3, 69, 38, 7, 1);
	else
		icon(34, y + 9, id, 26, c);
	int x = id < 0 ? 108 : 75;
	text(x, y + 22, name, 1, c, 555 - x - width(value, 0));
	if (heart)
		icon(560 - width(value, 0), y + 15, 5, 19, c);
	right(594, y + 22, value, 0, selected ? ink : dim);
}
static void library(void)
{
	int idx[MAX_GAMES], n = collection(idx), k = 0;
	const char *filter[] = {"All games", "Favourites", "TF1 files"};
	text(20, 138, filter[ui.filter], 2, white, 370);
	while (k < n && idx[k] != ui.game)
		k++;
	char count[40];
	snprintf(count, sizeof count, "%d / %d", n ? k + 1 : 0, n);
	right(616, 138, count, 1, accent);
	if (!n) {
		icon(291, 201, ui.filter == 1 ? 5 : 6, 58, accent);
		center(320, 297, ui.filter == 1 ? "No favourites yet" : "No game files found", 2, white);
		center(320, 337,
		       ui.filter == 1 ? "Press X on a game to save it for this session."
				      : "Looking in roms and openoyster/roms on TF1.",
		       1, dim);
	}
	for (int i = k > 3 ? k - 3 : 0, j = 0; i < n && j < 5; i++, j++) {
		int g = idx[i];
		struct game *a = ui.games + g;
		row(162 + j * 54, g < 4 ? -1 - g : 6, a->title,
		    a->ready ? a->type
		    : g < 4  ? "Needs devfs"
			     : a->type,
		    i == k, a->star);
	}
	key(20, "SELECT", "Filter", dim);
	if (n) {
		key(205, "X", "Favourite", dim);
		key(492, "A", "Details", accent);
	} else
		key(492, "B", "Home", dim);
}
static void lists(void)
{
	int tools_page = ui.tab == TOOLS;
	int ids[] = {3, 9, 6, 7, 11, 11, 10, 4, 12};
	int options[] = {9, 0, 8, 7, 12};
	const char *labels[] = {"Transitions", "Accent colour", "Brightness", "System information",
				"Return to launcher"};
	char light[32] = "Unavailable";
	if (ui.maximum)
		snprintf(light, sizeof light, "%d%%", 100 * ui.brightness / ui.maximum);
	const char *values[] = {ui.still ? "Off" : "On", names[ui.accent], light, "View", "Exit"};
	const char *hints[] = {"Animate changes between games and menus.", "Choose a highlight colour.",
			       "Adjust the backlight with Left and Right.",
			       "View the kernel, memory and display.",
			       "Close Home and return to Applications."};
	int k = tools_page ? ui.tool : ui.setting, start = tools_page && k > 3 ? (k == 8 ? 4 : k - 3) : 0;
	text(20, 137, tools_page ? "Developer tools" : "Session settings", 2, white, 400);
	char counter[32];
	snprintf(counter, sizeof counter, "%d / 9", k + 1);
	right(617, 137, tools_page ? counter : "RAM ONLY", 0, accent);
	for (int j = 0; j < 5; j++) {
		int i = start + j;
		if (tools_page && i >= 9)
			break;
		row(161 + j * 47, tools_page ? ids[i] : options[i], tools_page ? tools[i] : labels[i],
		    tools_page ? ">" : values[i], i == k, 0);
	}
	text(22, 411, tools_page ? tips[k] : hints[k], 0, dim, 595);
	key(20, "MENU", "Quick", dim);
	int x = key(403, "B", "Home", dim);
	key(x, "A", tools_page || k >= 3 ? "Open" : "Adjust", accent);
}
static void info(void)
{
	char mem[40];
	snprintf(mem, sizeof mem, "%d MiB", ui.ram);
	const char *left[] = {"System", "Kernel", "CPU online", "Memory", "Display", "Build"};
	const char *values[] = {ui.sim ? "RG35XX   /   Simulated" : "RG35XX   /   ATM7039S",
				ui.kernel,
				ui.cpu,
				mem,
				"640 x 480   /   Software",
				ui.build};
	text(20, 138, "System information", 2, white, 500);
	pill(20, 165, 600, 252, 14, pane);
	for (int i = 0; i < 6; i++) {
		text(38, 186 + 42 * i, left[i], 1, dim, 150);
		text(206, 186 + 42 * i, values[i], 1, white, 390);
	}
	key(500, "B", "Back", dim);
}
static void modal(void)
{
	if (ui.quick) {
		pill(96, 82, 448, 318, 21, ink);
		pill(96, 78, 448, 318, 21, pane);
		text(124, 116, "Quick settings", 3, white, 364);
		char pct[28] = "Unavailable";
		if (ui.maximum)
			snprintf(pct, sizeof pct, "%d%%", 100 * ui.brightness / ui.maximum);
		const char *label[] = {"Brightness", "Transitions", "Accent colour"};
		const char *value[] = {pct, ui.still ? "Off" : "On", names[ui.accent]};
		for (int i = 0; i < 3; i++) {
			int y = 150 + i * 60;
			Color c = ui.row == i ? ink : white;
			pill(116, y, 408, 50, 13, ui.row == i ? accent : bg);
			icon(128, y + 13, (int[]){8, 9, 0}[i], 23, c);
			text(162, y + 25, label[i], 1, c, 180);
			right(508, y + 25, value[i], 1, c);
		}
		center(320, 360, "Left / Right   Adjust       B   Close", 1, dim);
	} else {
		pill(55, 134, 530, 212, 18, pane);
		center(320, 191, ui.message, 2, white);
		center(320, 238, ui.hint, 1, dim);
		center(320, 303, ui.action ? "B   Cancel        A   Continue" : "B   Back", 1, accent);
	}
}
static void play(void)
{
	int g = ui.game;
	text(20, 79, ui.games[g].title, 3, white, 300);
	char buf[50];
	snprintf(buf, sizeof buf, g ? "Trail %d   /   %d taps" : "Reef %d   /   %d air", ui.level + 1,
		 ui.steps);
	right(616, 79, buf, 1, accent);
	for (int i = 0; i < (g ? 25 : 35); i++) {
		int x = 320 + (i % (g ? 5 : 7) - (g ? 2 : 3)) * 62 - 28, y = 113 + i / (g ? 5 : 7) * 56;
		if (g) {
			pill(x, y, 56, 50, 10, ui.cursor == i ? white : pane);
			pill(x + 4, y + 4, 48, 42, 8, ui.tiles[i] ? 0xffffb249 : 0xff43426c);
			if (ui.tiles[i])
				icon(x + 14, y + 11, 8, 28, ink);
		} else {
			pill(x, y, 56, 50, 10, legal(i) ? 0xff265988 : 0xff373454);
			if (!legal(i)) {
				pill(x + 12, y + 22, 31, 15, 7, 0xff786591);
				pill(x + 21, y + 13, 21, 19, 8, 0xff9a80a0);
				pill(x + 25, y + 16, 11, 5, 2, 0xffd8afac);
			}
			if (ui.tiles[i]) {
				pill(x + 16, y + 13, 24, 24, 12, 0xffffcfcc);
				pill(x + 21, y + 17, 9, 9, 4, white);
			}
			if (ui.player == i) {
				pill(x + 2, y + 2, 52, 46, 9, accent);
				icon(x + 12, y + 8, 0, 32, ink);
			}
		}
	}
	center(320, 411,
	       ui.won	  ? "Cleared! Press A for the next board."
	       : g	  ? "A flips the selected light and its neighbours."
	       : ui.steps ? "Gather all three pearls before you run out of air."
			  : "Out of air! Press Y to retry.",
	       1, white);
	key(20, "Y", "Restart", dim);
	key(498, "B", "Leave", accent);
}
void draw(void)
{
	accent = tones[ui.accent];
	for (int y = 0; y < HEIGHT; y++)
		box(0, y, WIDTH, 1, blend(0xff30305b, 0xff11132b, y * 256 / HEIGHT));
	box(0, 430, WIDTH, 50, 0xff101127);
	bar();
	switch (ui.page == NOTICE ? ui.back : ui.page) {
	case HOME:
		home();
		break;
	case LIBRARY:
		library();
		break;
	case SETTINGS:
	case TOOLS:
		lists();
		break;
	case DETAIL:
		detail();
		break;
	case INFO:
		info();
		break;
	case PLAY:
		box(0, 53, WIDTH, 51, bg);
		play();
		break;
	}
	if (ui.quick || ui.page == NOTICE) {
		for (int i = 0; i < PIXELS; i++)
			frame[i] = blend(frame[i], 0xff08091d, 172);
		modal();
	}
}
void remember(void) { memcpy(old, frame, sizeof old); }
/* Cache both endpoints. No text, artwork scaling or blending in the animation loop. */
void animate(int direction, int elapsed)
{
	if (elapsed < 0) {
		memcpy(target, frame, sizeof target);
		elapsed = 0;
	}
	if (elapsed >= 160) {
		memcpy(frame, target, sizeof target);
		return;
	}
	int d = 160 - elapsed, shift = d * d * d / 6400;
	int moved = 640 - shift;
	for (int y = 0; y < 480; y++) {
		int i = y * 640;
		if (y < 106 || y >= 430 || ((direction == 2 || direction == -2) && y >= 319)) {
			memcpy(frame + i, target + i, WIDTH * 4);
			continue;
		}
		if (direction > 0) {
			memcpy(frame + i, old + i + moved, shift * 4);
			memcpy(frame + i + shift, target + i, moved * 4);
		} else {
			memcpy(frame + i, target + i + shift, moved * 4);
			memcpy(frame + i + moved, old + i, shift * 4);
		}
	}
}
