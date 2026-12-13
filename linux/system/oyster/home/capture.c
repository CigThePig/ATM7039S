// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
// Headless desktop backend. Write native BGRA frames for screenshots and FFmpeg.
#define _POSIX_C_SOURCE 200809L
#include "home.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/resource.h>
void set_light(int b) { ui.brightness = b; }
static void emit(void)
{
	if (fwrite(frame, 4, PIXELS, stdout) != PIXELS)
		exit(2);
}
static long long ns(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1000000000LL + t.tv_nsec;
}
static int compare(const void *a, const void *b)
{
	long long x = *(const long long *)a, y = *(const long long *)b;
	return (x > y) - (x < y);
}
static int bench(void)
{
	enum { COUNT = 11000 };
	static long long samples[COUNT];
	int late = 0;
	long long begin = ns();
	for (int n = 0; n < COUNT; n += 11) {
		long long at = ns();
		remember();
		int dir = input(RIGHT);
		draw();
		animate(dir, -1);
		samples[n] = ns() - at;
		for (int i = 1; i <= 10; i++) {
			at = ns();
			animate(dir, i * 1000 / 60);
			samples[n + i] = ns() - at;
		}
	}
	long long total = ns() - begin;
	qsort(samples, COUNT, sizeof *samples, compare);
	for (int n = 0; n < COUNT; n++)
		late += samples[n] > 16666667;
	struct rusage r;
	getrusage(RUSAGE_SELF, &r);
	printf("Desktop rendering only: %d frames, mean %lld us, p50 %lld us, p95 %lld us, p99 %lld us, worst "
	       "%lld us, %d > 16.67 ms; peak %ld KiB\n",
	       COUNT, total / COUNT / 1000, samples[COUNT / 2] / 1000, samples[COUNT * 95 / 100] / 1000,
	       samples[COUNT * 99 / 100] / 1000, samples[COUNT - 1] / 1000, late, r.ru_maxrss);
	return 0;
}
int main(int argc, char **argv)
{
	init(1);
	draw();
	if (argc > 1 && !strcmp(argv[1], "--bench"))
		return bench();
	int movie = argc > 2 && !strcmp(argv[2], "--movie");
	if (movie)
		for (int j = 0; j < 60; j++)
			emit();
	for (const char *s = argc > 1 ? argv[1] : ""; *s; s++) {
		const char *map = " udlrabxy[]sfmv", *p = strchr(map, *s);
		if (!p)
			return 1;
		if (movie)
			remember();
		int dir = input(p - map);
		draw();
		if (movie) {
			if (dir && !ui.still) {
				animate(dir, -1);
				emit();
				for (int i = 1; i <= 10; i++) {
					animate(dir, i * 1000 / 60);
					emit();
				}
			}
			for (int i = 0; i < (*s == ' ' ? 34 : 18); i++)
				emit();
		}
	}
	if (!movie)
		emit();
	return 0;
}
