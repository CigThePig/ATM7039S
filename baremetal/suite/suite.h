/* ATM7039S bare-metal test suite: runner <-> test interface. Freestanding; builds on the diag-2 runtime
 * (rt.h, measurements.h: the reviewed hardware inventory is still the only way to name a register). */
#ifndef SUITE_H
#define SUITE_H
#include "rt.h"
#include "measurements.h"
#include "suite_tests.h"

/* Test verdicts (result format A7S1, decoded by baremetal/suite/result_format.py). */
enum { TR_NOT_RUN = 0, TR_PASS = 1, TR_FAIL = 2, TR_INCONCLUSIVE = 3, TR_CRASHED = 4, TR_SKIPPED = 5,
       TR_RUNNING = 6 };

/* Body rows a test may use for its own output while it runs (the runner keeps rows 0..4). */
#define TEST_ROW0 5
#define TEST_ROWS 23

/* Result records of the running test. Keys are the test's own (tests.json "records"); the handoff and capture
 * tests use diag-2 measurement indices. capture_record() (used by the shared diag-2 pmic.c) maps to rec(). */
void rec(u32 key, int status, int sample, u32 value);
void rec_blob(u32 key, int status, u32 address, const u8 *data, u32 len);

/* Allowlisted MMIO read by measurement index, with the row's clock-gate prerequisite checked first
 * (ST_SKIP_GATE when closed). */
u32 meas_read(int index, int *status);
bool meas_gate_open(int index);

/* Time. suite_ms() is wrap-corrected (call it at least every 170 s); 0 when no verified time base. */
u32 suite_ms(void);
u32 suite_t0_ticks(void);     /* wrap-corrected T0 ticks since the runner started (low 32 bits) */

/* Screen helpers for tests. */
void test_line(int row, const char *s, u32 colour);   /* row 0 .. TEST_ROWS-1 of the test area */
void test_clear(void);
void test_summary(const char *s);                      /* one line for the results page (<= 71 characters) */
void runner_retention_followup(void);
void runner_offer_restart(u32 seconds, const char *why); /* after the export: a window to restart instead */
extern char tline[96];

/* Boot snapshot taken by the runner before its own vectors: diag-2 values by measurement index. */
extern u32 boot_value[M_COUNT];
extern u8 boot_status[M_COUNT];
extern bool cbar_ok;
extern volatile bool pmic_capture_active;
extern bool pmic_capture_interrupted;
extern u32 pmic_capture_faults;

/* Tests (one file each). p = the plan entry's parameters, in tests.json order. */
int test_handoff(const u32 *p);
int test_capture(const u32 *p);
int test_timer_rate(const u32 *p);
int test_input_survey(const u32 *p);
int test_dram_retention(const u32 *p);

/* suite_rt.S */
__attribute__((returns_twice)) int suite_setjmp(u32 *buf);
NORETURN void suite_resume(u32 *buf, int value);

#endif
