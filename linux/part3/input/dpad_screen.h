// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
#ifndef ATM7039S_DPAD_SCREEN_H
#define ATM7039S_DPAD_SCREEN_H

#include <linux/fb.h>
#include <linux/kd.h>
#include "../../../baremetal/diag/third_party/font8x8/font8x8_basic.h"

enum { SCREEN_WIDTH = 640, SCREEN_HEIGHT = 480, TILE_WIDTH = 180, TILE_HEIGHT = 92 };
static volatile unsigned int *screen_pixels;
static const unsigned int bg = 0xff111923u, ink = 0xfff1f5f9u;
static const unsigned int muted = 0xffb0bdccu;
#ifndef ATM_INTERACTIVE
static const unsigned int idle = 0xff263444u, pressed = 0xff93e2b6u, uncertain = 0xfff6c875u;
#endif

static int screen_open(void)
{
	struct fb_var_screeninfo var;
	struct fb_fix_screeninfo fix;
	size_t length = SCREEN_WIDTH * SCREEN_HEIGHT * sizeof(*screen_pixels);
	int fd = open("/dev/fb0", O_RDWR | O_CLOEXEC);
	int tty;
	void *pixels = MAP_FAILED;

	if (fd < 0)
		return -1;
	if (!ioctl(fd, FBIOGET_VSCREENINFO, &var) && !ioctl(fd, FBIOGET_FSCREENINFO, &fix) &&
	    !memcmp(fix.id, "simple", sizeof("simple")) &&
	    fix.type == FB_TYPE_PACKED_PIXELS && fix.visual == FB_VISUAL_TRUECOLOR &&
	    fix.line_length == SCREEN_WIDTH * 4 && fix.smem_len >= length &&
	    var.xres == SCREEN_WIDTH && var.yres == SCREEN_HEIGHT &&
	    var.xres_virtual == SCREEN_WIDTH && var.yres_virtual == SCREEN_HEIGHT &&
	    var.xoffset == 0 && var.yoffset == 0 && var.bits_per_pixel == 32 &&
	    var.red.offset == 16 && var.green.offset == 8 && var.blue.offset == 0 &&
	    var.transp.offset == 24 && var.red.length == 8 && var.green.length == 8 &&
	    var.blue.length == 8 && var.transp.length == 8 &&
	    !var.red.msb_right && !var.green.msb_right && !var.blue.msb_right && !var.transp.msb_right)
		pixels = mmap(NULL, length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	close(fd);
	if (pixels == MAP_FAILED)
		return -1;

	/* Stop fbcon cursor/blanking updates while PID 1 owns the screen. A reset
	 * returns to recovery, which takes over the inherited surface as usual.
	 */
	tty = open("/dev/tty0", O_RDWR | O_CLOEXEC | O_NOCTTY);
	if (tty < 0 || ioctl(tty, KDSETMODE, (void *)KD_GRAPHICS) < 0) {
		if (tty >= 0)
			close(tty);
		munmap(pixels, length);
		return -1;
	}
	close(tty);
	screen_pixels = pixels;
	return 0;
}

static void screen_rect(int x, int y, int width, int height, unsigned int color)
{
	for (int row = 0; row < height; row++)
		for (int col = 0; col < width; col++)
			screen_pixels[(y + row) * SCREEN_WIDTH + x + col] = color;
}

static void screen_text(int x, int y, const char *text, int scale,
			unsigned int fg, unsigned int background)
{
	for (; *text; text++, x += 8 * scale) {
		const char *glyph = font8x8_basic[(unsigned char)*text < 128 ? (unsigned char)*text : '?'];

		for (int gy = 0; gy < 8; gy++)
			for (int gx = 0; gx < 8; gx++)
				screen_rect(x + gx * scale, y + gy * scale, scale, scale,
					    (glyph[gy] >> gx) & 1 ? fg : background);
	}
}

static void screen_number(int x, int y, unsigned int value, int scale,
			  unsigned int fg, unsigned int background)
{
	char digits[11];

	screen_text(x, y, decimal(value, digits), scale, fg, background);
}

#ifndef ATM_INTERACTIVE
static void screen_tile(unsigned int i, const struct input_key *key, int known)
{
	static const int x[] = { 230, 230, 38, 422 };
	static const int y[] = { 94, 298, 196, 196 };
	unsigned int fill = !known ? uncertain : key->down ? pressed : idle;
	unsigned int fg = fill == idle ? ink : bg;
	const char *state = !known ? "UNKNOWN" : key->down ? "HELD" : "RELEASED";

	screen_rect(x[i], y[i], TILE_WIDTH, TILE_HEIGHT, fill);
	screen_text(x[i] + 12, y[i] + 10, key_labels[i], 3, fg, fill);
	screen_text(x[i] + 12, y[i] + 43, state, 2, fg, fill);
	screen_text(x[i] + 12, y[i] + 66, "Press", 1, fg, fill);
	screen_text(x[i] + 94, y[i] + 66, "Release", 1, fg, fill);
	screen_number(x[i] + 12, y[i] + 78, key->presses, 1, fg, fill);
	screen_number(x[i] + 94, y[i] + 78, key->releases, 1, fg, fill);
}

static void screen_draw(const struct input_stream *stream, unsigned int seconds, const char *status)
{
	static struct input_frame previous;
	static int previous_known = -1;
	static unsigned int previous_seconds = ~0u, previous_loss = ~0u;
	static const char *previous_status;
	int known = stream->state_known && !stream->dropping;

	if (!screen_pixels)
		return;
	if (!previous_status) {
		screen_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, bg);
		screen_text(24, 18, "D-pad tester", 4, ink, bg);
		screen_text(24, 62, "L0-INPUT-GFX  " ATM_BUILD_ID, 2, muted, bg);
		screen_text(24, 446, "Hold POWER ~10s. Release at restart.", 2, muted, bg);
	}
	for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++)
		if (known != previous_known ||
		    memcmp(&previous.key[i], &stream->current.key[i], sizeof(previous.key[i])))
			screen_tile(i, &stream->current.key[i], known);
	previous = stream->current;
	previous_known = known;

	if (seconds != previous_seconds || stream->dropped != previous_loss || status != previous_status) {
		screen_rect(24, 407, 592, 28, bg);
		screen_text(24, 412, status, 2, ink, bg);
		if (seconds) {
			screen_number(355, 412, seconds, 2, ink, bg);
			screen_text(389, 412, "s", 2, ink, bg);
		}
		screen_text(436, 412, "Loss", 2, muted, bg);
		screen_number(516, 412, stream->dropped, 1, ink, bg);
		previous_seconds = seconds;
		previous_loss = stream->dropped;
		previous_status = status;
	}
}
#endif
#endif
