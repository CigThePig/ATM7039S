// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * Offline driver for single suite tests: the real suite.c code, with this
 * entry point instead of the interactive one. tests/test_suite_diagnostics.py
 * runs it under qemu-arm against a synthetic sysfs tree.
 *
 *   suite-selftest rtc|cpus|blocked|json|timer ROOT
 *
 * Every open() of a /sys/ path, /proc/timer_list or /proc/interrupts is
 * redirected to ROOT/..., so a file missing from the synthetic tree is
 * missing for the test (the host's files are never read). Prints
 * "STATUS <name>" and the result text.
 */
#include "nolibc.h"

static const char *selftest_root = "";

static int selftest_open(const char *path, int flags, ...)
{
	char moved[512];

	if ((strncmp(path, "/sys/", 5) && strcmp(path, "/proc/timer_list") && strcmp(path, "/proc/interrupts")) ||
	    strlen(selftest_root) + strlen(path) >= sizeof(moved))
		return open(path, flags, 0644);
	strcpy(moved, selftest_root);
	strcpy(moved + strlen(moved), path);
	return open(moved, flags, 0644);
}

#define open(...) selftest_open(__VA_ARGS__)
#define ATM_SUITE_SELFTEST 1
#include "../suite.c"

int main(int argc, char **argv)
{
	struct result r = { 0 };
	const char *which = argc > 2 ? argv[1] : "";

	if (argc > 2)
		selftest_root = argv[2];

	if (!strcmp(which, "rtc")) {
		t_rtc(&r);
	} else if (!strcmp(which, "cpus")) {
		t_cpus(&r);
	} else if (!strcmp(which, "blocked")) {
		if (needs_four_cpus(&r))
			verdict(&r, ST_PASS, "prerequisite met; the test would run");
	} else if (!strcmp(which, "json")) {
		/* Every byte value through the JSON writer, then a normal result. */
		struct test *t = &tests[2];

		for (unsigned int c = 1; c < 256; c++)
			t->result.text[c - 1] = (char)c;
		t->result.text[255] = '\n';
		strcpy(t->result.text + 256, "summary line\n");
		t->result.len = (unsigned int)strlen(t->result.text);
		t->result.status = ST_BLOCKED;
		t->runs = 3;
		json_test(1, t);
		out("\n");
		return 0;
	} else if (!strcmp(which, "timer")) {
		/* The local-timer test's parsers (PR #17): clock event rate, jiffies, IRQ columns. */
		struct timer_view v;
		struct irq_counts c;

		timer_view(&v);
		irq_snapshot(&c);
		add(&r, "rate_hz ");
		addu(&r, v.rate_hz);
		add(&r, "\njiffies ");
		addu(&r, v.jiffies);
		for (unsigned int i = 0; i < 4; i++) {
			add(&r, "\ncpu ");
			addu(&r, c.twd[i]);
			add(&r, " ");
			addu(&r, c.resched[i]);
			add(&r, " ");
			addu(&r, c.call[i]);
		}
		add(&r, "\n");
		verdict(&r, c.have_twd && c.have_resched ? ST_PASS : ST_INCONCLUSIVE, "parsed");
	} else {
		out("usage: suite-selftest rtc|cpus|blocked|json|timer ROOT\n");
		return 2;
	}
	out("STATUS ");
	out(status_names[r.status]);
	out("\n");
	out(r.text);
	return 0;
}
