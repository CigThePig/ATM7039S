// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * oyster-tone: write a short, quiet test tone as an ordinary WAV file (16-bit PCM, stereo).
 *
 *     oyster-tone OUT.wav [RATE [SECONDS [FREQ_HZ [LEVEL_DBFS]]]]
 *
 * Defaults: 48000 Hz, 2 s, 440 Hz, -30 dBFS (about 3 % of full scale). The tone starts and ends
 * with 20 ms linear fades so the file itself contains no step. The level is clamped to at most
 * -12 dBFS: these files are for checking that playback works, not for loudness.
 * The WAV is then played with the standard ALSA aplay, so the format conversion to the
 * card's S32_LE happens in alsa-lib's plug layer, as for any other application.
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static void le32(FILE *f, uint32_t v) { for (int i = 0; i < 4; i++) fputc(v >> (8 * i), f); }
static void le16(FILE *f, uint16_t v) { fputc(v, f); fputc(v >> 8, f); }

int main(int argc, char **argv)
{
	unsigned int rate = argc > 2 ? strtoul(argv[2], NULL, 0) : 48000;
	double seconds = argc > 3 ? atof(argv[3]) : 2.0;
	double freq = argc > 4 ? atof(argv[4]) : 440.0;
	double dbfs = argc > 5 ? atof(argv[5]) : -30.0;
	uint32_t frames, fade, i;
	double amp;
	FILE *f;

	if (argc < 2 || rate < 8000 || rate > 192000 || seconds <= 0 || seconds > 30 || freq < 20 ||
	    freq > rate / 2.0) {
		fprintf(stderr, "usage: oyster-tone OUT.wav [RATE [SECONDS [FREQ_HZ [LEVEL_DBFS]]]]\n");
		return 2;
	}
	if (dbfs > -12.0)
		dbfs = -12.0;
	amp = 32767.0 * pow(10.0, dbfs / 20.0);
	frames = (uint32_t)(rate * seconds);
	fade = rate / 50;
	f = fopen(argv[1], "wb");
	if (!f) {
		perror(argv[1]);
		return 1;
	}
	fputs("RIFF", f); le32(f, 36 + frames * 4); fputs("WAVEfmt ", f);
	le32(f, 16); le16(f, 1); le16(f, 2); le32(f, rate); le32(f, rate * 4); le16(f, 4); le16(f, 16);
	fputs("data", f); le32(f, frames * 4);
	for (i = 0; i < frames; i++) {
		double env = 1.0;
		int16_t s;

		if (i < fade)
			env = (double)i / fade;
		else if (frames - i < fade)
			env = (double)(frames - i) / fade;
		s = (int16_t)lrint(amp * env * sin(2.0 * M_PI * freq * i / rate));
		le16(f, s);
		le16(f, s);
	}
	if (fclose(f)) {
		perror(argv[1]);
		return 1;
	}
	printf("TONE %s rate %u frames %u freq %.0f level %.1f dBFS\n", argv[1], rate, frames, freq, dbfs);
	return 0;
}
