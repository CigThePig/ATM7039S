// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#pragma once
#include <stdint.h>
#include <stddef.h>
enum { WIDTH = 640, HEIGHT = 480, PIXELS = WIDTH * HEIGHT, MAX_GAMES = 48 };
enum Button { NONE, UP, DOWN, LEFT, RIGHT, OK, BACK, FAVE, EXTRA, PREV, NEXT, START, FILTER, QUICK, VOLUME };
enum Page { HOME, LIBRARY, TOOLS, SETTINGS, DETAIL, INFO, PLAY, NOTICE };
enum Action {
	QUIT = 1,
	LTRIS = 40,
	BREAKOUT,
	SUITE,
	MONITOR,
	STORAGE,
	REPORT,
	SPEAKER,
	PHONES,
	FLIP,
	USBINFO,
	RECOVERY,
	ACTION_END
};
enum { MOTION, HUE, BRIGHT, DETAILS, LEAVE };
struct game {
	char title[80], type[20];
	int ready, star;
};
struct model {
	struct game games[MAX_GAMES];
	int count, tab, page, game, filter, tool, setting, quick, row, accent, still, sim;
	int brightness, maximum, tf1, ram;
	char kernel[64], build[64], cpu[32];
	const char *message, *hint;
	int back, action, request;
	int level, player, steps, won, tiles[35], cursor;
};
extern struct model ui;
extern const char *const tools[], *const tips[];
extern uint32_t frame[PIXELS];
void init(int simulated);
int input(int key); /* Direction of motion, or 0 for an instant change. */
void draw(void);
void animate(int direction, int elapsed);
void remember(void);
void set_light(int level);
void notice(const char *message, const char *hint, int action);
int collection(int *indices);
void found(const char *name, const char *type);
int legal(int pos);
