// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* Run the ARM menu and SD result handling against a scripted misc device. */
#include "nolibc.h"

static int bench_open(const char *path, int flags, ...);
static int bench_close(int fd);
static ssize_t bench_read(int fd, void *buffer, size_t size);
static ssize_t bench_write(int fd, const void *buffer, size_t size);

#define main bench_main
#define open bench_open
#define close bench_close
#define read bench_read
#define write bench_write
#include "../init.c"
#undef main
#undef open
#undef close
#undef read
#undef write

#define CORRECT "0b74b6090bb166c54c903ee43bb162059f69ac7c0e657b212803c86834a39ee6"
#define DEC6 "ea1b18b9ee878c66303adbd15ed4d42ba525b4a23d56dca7f5a68621da06fbdd"
#define NEXT "0000000000000000000000000000000000000000000000000000000000000001"

static unsigned int pixels[SCREEN_WIDTH * SCREEN_HEIGHT];
static const char *reply;
static unsigned int requests, fail_at;

static int bench_open(const char *path, int flags, ...)
{
	if (strcmp(path, TF1_DEVICE) || (flags & O_ACCMODE) != O_RDWR)
		exit(1);
	return 7;
}

static int bench_close(int fd)
{
	return fd == 7 ? 0 : -1;
}

static ssize_t bench_read(int fd, void *buffer, size_t size)
{
	size_t bytes = strlen(reply);

	if (fd != 7 || size < bytes)
		exit(2);
	memcpy(buffer, reply, bytes);
	reply += bytes;
	return bytes;
}

static ssize_t bench_write(int fd, const void *buffer, size_t size)
{
	static const char *const replies[] = {
		("variant=N run=1\nread1 class=correct sha256=" CORRECT "\n"
		 "read2 class=correct sha256=" NEXT "\nresult=ok\n"),
		"variant=D run=2\nread1 class=dec6 sha256=" DEC6 "\nresult=ok\n",
		("variant=M run=3\nread1 class=correct sha256=" CORRECT "\n"
		 "read2 class=base-lba sha256=" CORRECT "\nresult=ok\n"),
	};

	if (fd == 1)
		return write(fd, buffer, size);
	if (fd != 7 || size != 1 || requests >= 3 || *(const char *)buffer != "NDM"[requests])
		exit(3);
	reply = replies[requests++];
	if (requests != fail_at)
		return 1;
	reply = "variant=D run=2\nresult=fail stage=SD2 data IRQ cmd=17 err=-110\ndisabled=1\n";
	errno = EIO;
	return -1;
}

static void choose(struct ui *ui, unsigned int item)
{
	struct raw_frame before = raw.current;

	*ui = (struct ui){ .page = P_TESTS, .selected = item };
	raw.current.key[INPUT_A].presses++;
	ui_press(ui, &before);
}

static int session(unsigned int fail)
{
	struct ui ui;
	char text[40];

	requests = 0;
	fail_at = fail;
	sd_disabled = 0;
	memset(sd, 0, sizeof(sd));
	choose(&ui, 4);
	if (ui.page != P_SD || ui.sd_index != 2 || requests || sd[2].status != SD_NOT_RUN)
		return 4;
	choose(&ui, 5);
	if (ui.page != P_RESULTS || requests != (fail ? 2 : 3) || sd[0].status != SD_DONE)
		return 5;
	choose(&ui, 2);
	if (ui.page != P_SD || strcmp(sd_verdict(&sd[0], text), "correct,correct"))
		return 6;
	choose(&ui, 5);
	if (fail && (requests != 2 || sd[1].status != SD_FAILED || sd[2].status != SD_SKIPPED ||
		     !starts_with(sd[1].text, "variant=D")))
		return 7;
	if (!fail && (requests != 3 || strcmp(sd_verdict(&sd[2], text), "correct,base-lba")))
		return 8;
	return 0;
}

int main(void)
{
	int ret;

	screen_pixels = pixels;
	ret = session(0);
	return ret ? ret : session(2);
}
