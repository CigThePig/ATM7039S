// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#include "home.h"
#include <stdio.h>
#include <string.h>
struct model ui;
const char *const tools[] = {"Hardware suite",		 "System monitor",  "Files and storage",
			     "Audio and display report", "Speaker test",    "Headphone test",
			     "Display page flip",	 "USB diagnostics", "Recovery guide"};
const char *const tips[] = {
    "Controller, clocks, DMA, TF1, sensors and display.", "Live CPU, memory, temperature and battery readings.",
    "Inspect TF1, verify files or benchmark read speed.", "Audio routing, mixer and framebuffer state.",
    "Quiet speaker tones. Lower the volume first.",	  "Plug in headphones before starting the test.",
    "180 frames using the experimental flip driver.",	  "Collect logs and Home timings with oyster-link.",
    "How to return to blue recovery using POWER."};

void found(const char *name, const char *type)
{
	if (ui.count >= MAX_GAMES)
		return;
	struct game *a = ui.games + ui.count++;
	snprintf(a->title, sizeof a->title, "%s", name);
	snprintf(a->type, sizeof a->type, "%s", type);
}
void init(int sim)
{
	memset(&ui, 0, sizeof ui);
	ui.sim = sim;
	found("Pearl Dive", "Built in");
	found("Summit", "Built in");
	found("LTris", "SDL");
	found("LBreakout2", "SDL");
	ui.games[0].ready = ui.games[1].ready = 1;
	if (sim) {
		ui.maximum = 1024;
		ui.brightness = 768;
		ui.ram = 255;
		strcpy(ui.kernel, "6.12   /   Preview");
		strcpy(ui.cpu, "CPU0");
		strcpy(ui.build, "Desktop preview");
	}
}
int collection(int *idx)
{
	int n = 0;
	for (int i = 0; i < ui.count; i++)
		if (!ui.filter || (ui.filter == 1 && ui.games[i].star) || (ui.filter == 2 && i >= 4))
			idx[n++] = i;
	return n;
}
void notice(const char *message, const char *hint, int action)
{
	ui.message = message;
	ui.hint = hint;
	ui.action = action;
	if (ui.page != NOTICE)
		ui.back = ui.page;
	ui.page = NOTICE;
}
static void tab(int n)
{
	ui.page = ui.tab = (n + 4) % 4;
	if (ui.tab == HOME && ui.game >= 4)
		ui.game = 0;
	if (ui.tab == LIBRARY)
		ui.filter = 0;
}
static void adjust(int k, int d)
{
	if (k == MOTION)
		ui.still = !ui.still;
	if (k == HUE)
		ui.accent = (ui.accent + d + 3) % 3;
	if (k == BRIGHT && ui.maximum) {
		int b = ui.brightness + d * 32;
		set_light(b < 64 ? 64 : b > ui.maximum ? ui.maximum : b);
	}
}
static void request(int a)
{
	if (ui.sim && a != QUIT)
		notice("Handheld required", "This tool runs on the RG35XX.", 0);
	else
		ui.request = a;
}
int legal(int pos)
{
	static const int rocks[][6] = {{3, 10, 17, 22, 25, 26}, {8, 9, 11, 18, 22, 26}, {1, 8, 16, 17, 19, 26}};
	for (int i = 0; i < 6; i++)
		if (pos == rocks[ui.level % 3][i])
			return 0;
	return 1;
}
static void toggle(int n)
{
	ui.tiles[n] ^= 1;
	if (n % 5)
		ui.tiles[n - 1] ^= 1;
	if (n % 5 < 4)
		ui.tiles[n + 1] ^= 1;
	if (n >= 5)
		ui.tiles[n - 5] ^= 1;
	if (n < 20)
		ui.tiles[n + 5] ^= 1;
}
static void board(void)
{
	ui.page = PLAY;
	ui.won = 0;
	ui.player = 0;
	ui.cursor = 12;
	ui.steps = ui.game ? 0 : 21;
	for (int i = 0; i < 35; i++)
		ui.tiles[i] = ui.game;
	if (ui.game) {
		for (int i = 0; i < 3 + ui.level % 8; i++)
			toggle((i * 7 + ui.level * 3) % 25);
	} else {
		static const int pearls[][3] = {{6, 28, 34}, {4, 14, 32}, {3, 13, 29}};
		for (int i = 0; i < 3; i++)
			ui.tiles[pearls[ui.level][i]] = 1;
	}
}
static void puzzle(int k)
{
	if (k == BACK) {
		ui.page = DETAIL;
		return;
	}
	if (k == EXTRA) {
		board();
		return;
	}
	if (ui.won) {
		if (k == OK) {
			ui.level = (ui.level + 1) % (ui.game ? 200 : 3);
			board();
		}
		return;
	}
	int w = ui.game ? 5 : 7, n = ui.game ? ui.cursor : ui.player;
	int m = n;
	if (k == LEFT && n % w)
		m--;
	if (k == RIGHT && n % w != w - 1)
		m++;
	if (k == UP && n >= w)
		m -= w;
	if (k == DOWN && n < w * 4)
		m += w;
	if (ui.game) {
		ui.cursor = m;
		if (k == OK) {
			toggle(m);
			ui.steps++;
		}
	} else if (m != n && legal(m) && ui.steps) {
		ui.player = m;
		ui.tiles[m] = 0;
		ui.steps--;
	}
	ui.won = 1;
	for (int i = 0; i < w * 5; i++)
		if (ui.tiles[i] != ui.game)
			ui.won = 0;
}
static void launch(void)
{
	if (!ui.games[ui.game].ready) {
		if (ui.game >= 4)
			notice("No emulator installed", "This file is available for browsing only.", 0);
		else
			notice("Development image needed", "The SDL game was not found on TF1.", 0);
	} else if (ui.game < 2) {
		ui.level = 0;
		board();
	} else
		request(ui.game == 2 ? LTRIS : BREAKOUT);
}
int input(int k)
{
	int d = (k == LEFT || k == UP || k == PREV) ? -1 : 1;
	int move = k >= UP && k <= RIGHT, ok = k == OK || k == START;
	if (ui.page == NOTICE) {
		if (k == BACK || ok) {
			int a = ui.action;
			ui.page = ui.back;
			if (ok && a)
				request(a);
		}
		return 0;
	}
	if (ui.quick) {
		if (k == BACK || k == QUICK)
			ui.quick = 0;
		else if (k == UP || k == DOWN)
			ui.row = (ui.row + d + 3) % 3;
		else if (k == LEFT || k == RIGHT || ok)
			adjust((int[]){BRIGHT, MOTION, HUE}[ui.row], d);
		return 0;
	}
	if (k == QUICK) {
		ui.quick = 1;
		ui.row = 0;
		return 0;
	}
	if (k == VOLUME) {
		notice("Fixed test volume", "Volume adjustment is unavailable in MEDIA.", 0);
		return 0;
	}
	if (ui.page == PLAY) {
		puzzle(k);
		return 0;
	}
	if (ui.page == INFO) {
		if (k == BACK)
			ui.page = SETTINGS;
		return 0;
	}
	if (ui.page == DETAIL) {
		if (k == BACK) {
			ui.page = ui.tab;
			if (ui.filter == 1 && !ui.games[ui.game].star)
				ui.filter = 0;
		}
		if (k == FAVE)
			ui.games[ui.game].star ^= 1;
		if (ok)
			launch();
		return 0;
	}
	if (k == PREV || k == NEXT) {
		tab(ui.tab + d);
		return d;
	}
	if (k == BACK) {
		if (ui.page == HOME)
			notice("Return to launcher?", "Session favourites will be cleared.", QUIT);
		else
			tab(HOME);
		return 0;
	}
	if (ui.page == SETTINGS) {
		if (k == UP || k == DOWN)
			ui.setting = (ui.setting + d + 5) % 5;
		else if (ok || move) {
			if (ui.setting <= BRIGHT)
				adjust(ui.setting, d);
			else if (ok && ui.setting == DETAILS)
				ui.page = INFO;
			else if (ok)
				notice("Return to launcher?", "Session favourites will be cleared.", QUIT);
		}
	} else if (ui.page == TOOLS) {
		if (move)
			ui.tool = (ui.tool + d + 9) % 9;
		if (ok) {
			int a = SUITE + ui.tool;
			if (a == SPEAKER || a == PHONES || a == FLIP)
				notice(tools[ui.tool],
				       a == FLIP     ? "Hold POWER to recover if the bar freezes."
				       : a == PHONES ? "Connect headphones and lower the volume."
						     : "Lower the volume before playing tones.",
				       a);
			else if (a == USBINFO)
				notice("USB snapshot", "Run oyster_link.py snapshot results-media on PC.", 0);
			else
				request(a);
		}
	} else {
		int idx[MAX_GAMES], n = collection(idx), i = 0;
		if (ui.page == HOME) {
			n = 4;
			for (int j = 0; j < 4; j++)
				idx[j] = j;
		}
		while (i < n && idx[i] != ui.game)
			i++;
		if (k == FILTER) {
			if (ui.page == HOME)
				tab(LIBRARY);
			else
				ui.filter = (ui.filter + 1) % 3;
			if (collection(idx))
				ui.game = idx[0];
		} else if (n && move) {
			ui.game = idx[(i + d + n) % n];
			if (ui.page == HOME)
				return 2 * d;
		} else if (n && k == FAVE) {
			ui.games[ui.game].star ^= 1;
			if (ui.page == LIBRARY && ui.filter == 1 && collection(idx))
				ui.game = idx[0];
		} else if (n && ok) {
			ui.page = DETAIL;
			if (k == START)
				launch();
		}
	}
	return 0;
}
