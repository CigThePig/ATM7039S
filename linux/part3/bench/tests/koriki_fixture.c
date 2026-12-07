// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * Drive the bench's Koriki rule with pin levels from stdin, one frame per line.
 * "R" starts a new boot. Otherwise 22 characters, '0' or '1', give the level
 * of rows 0-21 (0 = asserted, active low). Each frame prints "F <choice>
 * <17 effective states>". Lines starting "BENCH" come from the rule itself.
 */
#define main bench_main
#include "../init.c"
#undef main

static int read_line(char *line, unsigned int size)
{
	unsigned int used = 0;
	char c;

	for (;;) {
		int n = read(0, &c, 1);

		if (n <= 0)
			return used ? (int)used : -1;
		if (c == '\n')
			break;
		if (used + 1 < size)
			line[used++] = c;
	}
	line[used] = 0;
	return used;
}

int main(void)
{
	char line[64], frame[22];

	for (;;) {
		int n = read_line(line, sizeof(line));

		if (n < 0)
			return 0;
		if (line[0] == 'R') {
			memset(&raw, 0, sizeof(raw));
			memset(&koriki, 0, sizeof(koriki));
			raw.known = 1;
			continue;
		}
		if (n != ROW_COUNT)
			return 2;
		for (unsigned int i = 0; i < ROW_COUNT; i++)
			raw.current.key[i].down = line[i] == '0';
		raw.frames++;
		koriki_apply(&koriki, &raw, 1);
		frame[0] = 'F';
		frame[1] = ' ';
		frame[2] = '0' + koriki.choice;
		frame[3] = ' ';
		write(1, frame, 4);
		for (unsigned int i = 0; i < INPUT_KEY_COUNT; i++)
			frame[i] = '0' + koriki.stream.current.key[i].down;
		frame[INPUT_KEY_COUNT] = '\n';
		write(1, frame, INPUT_KEY_COUNT + 1);
	}
}
