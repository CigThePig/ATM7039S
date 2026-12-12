// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * oyster-fbflip: exercise a double-buffered framebuffer with page flipping.
 *
 *     oyster-fbflip [DEVICE [FRAMES]]        (defaults /dev/fb1, 180)
 *
 * Draws a moving bar into the back page, flips with FBIOPAN_DISPLAY (yoffset 0 / yres) and
 * waits for the frame with FBIO_WAITFORVSYNC, then reports frame-time statistics:
 *
 *   FBFLIP device /dev/fb1 id atm7039s-flip 640x480 virtual 640x960 bpp 32
 *   FBFLIP frames 180 mean_us 16539 min_us 16480 max_us 16610 over_1.5x 0 pan_errors 0
 *   FBFLIP RESULT PASS|FAIL reason
 *
 * PASS needs every pan and wait to succeed, a mean frame time within 25 % of the driver's
 * reported period (or 10-40 ms when none is reported) and no frame over 1.5x the mean.
 * Closing the device returns the scan-out to the console framebuffer (driver behaviour).
 */
#include <fcntl.h>
#include <linux/fb.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#ifndef FBIO_WAITFORVSYNC
#define FBIO_WAITFORVSYNC _IOW('F', 0x20, uint32_t)
#endif

static uint64_t now_us(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint64_t)ts.tv_sec * 1000000u + ts.tv_nsec / 1000;
}

static unsigned int driver_period(void)
{
	FILE *f = fopen("/sys/bus/platform/drivers/atm7039s-display/b02e0000.display/state", "r");
	char line[256];
	unsigned int p = 0, e;

	if (!f)
		return 0;
	while (fgets(line, sizeof(line), f))
		if (sscanf(line, "period_us %u expected_us %u", &p, &e) >= 1)
			break;
	fclose(f);
	return p;
}

int main(int argc, char **argv)
{
	const char *dev = argc > 1 ? argv[1] : "/dev/fb1";
	unsigned int frames = argc > 2 ? strtoul(argv[2], NULL, 0) : 180;
	struct fb_var_screeninfo var;
	struct fb_fix_screeninfo fix;
	uint64_t t, prev, sum = 0, min = UINT64_MAX, max = 0, *dt;
	unsigned int i, over = 0, errors = 0, period;
	uint8_t *map;
	size_t len;
	int fd;

	if (frames < 10 || frames > 10000)
		frames = 180;
	fd = open(dev, O_RDWR | O_CLOEXEC);
	if (fd < 0 || ioctl(fd, FBIOGET_VSCREENINFO, &var) || ioctl(fd, FBIOGET_FSCREENINFO, &fix)) {
		printf("FBFLIP RESULT FAIL cannot open %s\n", dev);
		return 1;
	}
	printf("FBFLIP device %s id %.16s %ux%u virtual %ux%u bpp %u\n", dev, fix.id, var.xres, var.yres,
	       var.xres_virtual, var.yres_virtual, var.bits_per_pixel);
	if (var.bits_per_pixel != 32 || var.yres_virtual < 2 * var.yres) {
		printf("FBFLIP RESULT FAIL not a double-buffered 32 bpp framebuffer\n");
		return 1;
	}
	len = (size_t)fix.line_length * var.yres_virtual;
	map = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	dt = calloc(frames, sizeof(*dt));
	if (map == MAP_FAILED || !dt) {
		printf("FBFLIP RESULT FAIL mmap\n");
		return 1;
	}
	prev = now_us();
	for (i = 0; i < frames; i++) {
		unsigned int page = (i + 1) & 1, y, x, bar = (i * 8) % var.xres;
		uint32_t *base = (uint32_t *)(map + (size_t)page * var.yres * fix.line_length);

		for (y = 0; y < var.yres; y++) {
			uint32_t *row = base + (size_t)y * (fix.line_length / 4);

			for (x = 0; x < var.xres; x++)
				row[x] = (x >= bar && x < bar + 32) ? 0xffffffff : (0xff000000 | (y * 255 / var.yres) << 8 | 0x30);
		}
		var.yoffset = page * var.yres;
		var.xoffset = 0;
		if (ioctl(fd, FBIOPAN_DISPLAY, &var))
			errors++;
		uint32_t screen = 0;
		if (ioctl(fd, FBIO_WAITFORVSYNC, &screen))
			errors++;
		t = now_us();
		dt[i] = t - prev;
		prev = t;
	}
	/* The first interval includes start-up; use the rest. */
	for (i = 1; i < frames; i++) {
		sum += dt[i];
		if (dt[i] < min) min = dt[i];
		if (dt[i] > max) max = dt[i];
	}
	sum /= frames - 1;
	for (i = 1; i < frames; i++)
		if (dt[i] * 2 > sum * 3)
			over++;
	period = driver_period();
	printf("FBFLIP frames %u mean_us %llu min_us %llu max_us %llu over_1.5x %u pan_errors %u driver_period_us %u\n",
	       frames, (unsigned long long)sum, (unsigned long long)min, (unsigned long long)max, over, errors, period);
	munmap(map, len);
	close(fd);
	if (errors)
		printf("FBFLIP RESULT FAIL pan or vsync ioctl failed\n");
	else if (period ? (sum * 4 < period * 3 || sum * 4 > period * 5) : (sum < 10000 || sum > 40000))
		printf("FBFLIP RESULT FAIL frame time outside the expected range\n");
	else if (over)
		printf("FBFLIP RESULT FAIL %u late frames\n", over);
	else
		printf("FBFLIP RESULT PASS\n");
	return 0;
}
