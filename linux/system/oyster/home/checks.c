// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* Run the target backend's format and storage guards on host fixtures. */
#define main device_main
#include "handheld.c"
#undef main
#include <assert.h>

static void controls(const char *sequence)
{
	const char *keys = " udlrabxy[]sfmv";
	for (; *sequence; sequence++) {
		const char *k = strchr(keys, *sequence);
		assert(k);
		input(k - keys);
	}
}
static void test_dirs(void)
{
	int here = open(".", O_DIRECTORY | O_RDONLY);
	assert(here >= 0);
	scan(here, "missing");
	scan(here, "alias");
	scan(here, "roms");
	close(here);
	assert(ui.count == 5 && !strcmp(ui.games[4].type, "GBA") && strlen(ui.games[4].title) == 79);
	controls("]ff");
	assert(ui.game == 4);
	draw();
	controls("aa");
	assert(ui.page == NOTICE && !ui.request);
	controls("bb");
	assert(ui.page == LIBRARY);
	for (int i = 0; i < 100; i++)
		found("B\xff\001", "NES");
	assert(ui.count == MAX_GAMES);
	controls("u");
	assert(ui.game == MAX_GAMES - 1);
	draw();
}
static void test_format(void)
{
	struct fb_fix_screeninfo f = {.line_length = 2560, .smem_len = 1228800, .id = "simple"};
	struct fb_var_screeninfo v = {.xres = 640,
				      .yres = 480,
				      .bits_per_pixel = 32,
				      .red = {16, 8, 0},
				      .green = {8, 8, 0},
				      .blue = {0, 8, 0}};
	assert(compatible(&v, &f));
	v.xoffset = 1;
	assert(!compatible(&v, &f));
	v.xoffset = 0;
	f.smem_len--;
	assert(!compatible(&v, &f));
	f.smem_len++;
	f.line_length = 2048;
	assert(!compatible(&v, &f));
	f.line_length = 2560;
	strcpy(f.id, "atm7039s-flip");
	assert(!compatible(&v, &f));
}
static void test_controls(void)
{
	init(0);
	controls("b");
	assert(ui.page == NOTICE && !ui.request);
	controls("b");
	controls("]f");
	assert(ui.filter == 1);
	controls("a");
	assert(ui.page == LIBRARY);
	controls("ffxfx");
	assert(ui.filter == 1 && !ui.games[0].star);
	controls("bmdram");
	assert(!ui.quick && !ui.still);
	controls("]]dddda");
	assert(ui.page == NOTICE && !ui.request);
	controls("b");
	assert(!ui.request);
	controls("aa");
	assert(ui.request == SPEAKER);
	init(0);
	controls("rra");
	assert(ui.page == DETAIL && !ui.games[2].ready);
	controls("a");
	assert(!ui.request && ui.page == NOTICE);
	controls("b");
	ui.games[2].ready = 1;
	controls("a");
	assert(ui.request == LTRIS);
	init(0);
	controls("aa");
	for (int i = 0; i < 3; i++) {
		controls((const char *[]){"ddddrrrrrruuuu", "ddrrrdrdluuuur", "ddrddrrrrruuulllu"}[i]);
		assert(ui.won);
		controls("a");
	}
	controls("bbrs");
	assert(ui.page == PLAY && ui.game == 1);
	controls("uulladrradrra");
	assert(ui.won);
	controls("bb");
	assert(ui.page == HOME);
}
static void stress(void)
{
	init(1);
	draw();
	static uint32_t final[PIXELS];
	memcpy(final, frame, sizeof frame);
	remember();
	int dir = input(RIGHT);
	draw();
	assert(memcmp(frame, final, sizeof frame));
	memcpy(final, frame, sizeof frame);
	animate(dir, -1);
	animate(dir, 80);
	assert(memcmp(frame, final, sizeof frame));
	animate(dir, 160);
	assert(!memcmp(frame, final, sizeof frame));
	unsigned seed = 93;
	for (int i = 0; i < 4096; i++) {
		if (i % 64 == 0)
			init(1);
		seed = 1664525u * seed + 1013904223u;
		int k = 1 + (seed >> 16) % VOLUME;
		if (i % 64 < 4)
			k = (int[]){OK, OK, BACK, BACK}[i % 64];
		input(k);
		draw();
		assert(ui.game >= 0 && ui.game < ui.count && ui.page >= 0 && ui.page <= NOTICE);
	}
}
int main(void)
{
	init(0);
	test_format();
	test_dirs();
	test_controls();
	stress();
	puts("Home controls, permissions, puzzles, framebuffer and 4096 renders passed");
}
