/* ATM7039S bare-metal test suite: the runner.
 *
 * Flow:
 *   entry stub (diag-2 start.S, unchanged) -> boot snapshot of entry/CP15 rows (VBAR first, as diag-2)
 *   -> own vectors -> time base -> plan from the image's plan slot (validated; empty slot = built-in default)
 *   -> tests, either in plan order (auto) or chosen one at a time from an on-screen menu driven by two GPIO keys
 *   -> each test runs isolated: its records go into its own result section; an unexpected exception outside the
 *      probe region marks that test CRASHED and the runner continues with the next one
 *   -> optional QR checkpoint after a test -> final summary pages and QR export -> optional restart window
 *      requested by a test -> end action (diag-2 PMIC power-down, or halt).
 *
 * Result container A7S1 (host parser: result_format.py):
 *   header 64:  0 'A7S1' 4 u16 schema(1) 6 u16 profile 8 build id[16] 24 u32 capture id 28 u32 sections
 *              32 u32 flags 36 u32 registry tag 40 u32 plan CRC 44 u32 T0 start 48 u32 T0 end 52 u32 elapsed ms
 *              56 u32 first section offset 60 u32 length L
 *   section:   64-byte header: 0 u16 test number (0 = runner) 2 u16 verdict 4 u16 plan entry 6 u16 flags
 *              8 u32 start ms 12 u32 end ms 16 u32 records 20 u32 blob bytes 24 u32 crash kind 28 u32 crash pc
 *              32 u32 crash spsr 36 u32 reserved 40 u32 params[6]
 *              then records (12 bytes: u16 key, u8 status, u8 sample, u32 value, u32 T0) and blobs
 *              (u16 key, u16 status, u32 address, u32 length, u32 CRC-32, data padded to 4)
 *   trailer:   SHA-256 of bytes [0, L)
 */
#include "suite.h"
#include "fdt.h"
#include "export.h"

/* The shared transport has room for 199 data frames of 640 bytes each, even without compression. */
#define CAPTURE_MAX   ((EXPORT_MAX_FRAMES - 1u) * 640u)
#define TEST_CAPTURE_MAX (CAPTURE_MAX - (PLAN_MAX_ENTRIES + 1u) * SEC_HDR - 10u * REC_SIZE)
#define HDR_SIZE      64u
#define SEC_HDR       64u
#define REC_SIZE      12u
#define BLOB_SCRATCH  (64u * 1024u)
#define QR_CYCLES     3
#define FRAME_MS      900u
#define PAGE_MS       7000u
#define CHECKPOINT_FINAL 0xffffu   /* optical checkpoint numbers: diag-2 uses 0 (A) and 1 (final) */
#define CHECKPOINT_TEST  0x100u    /* + plan entry (1-based): QR checkpoint after that test */
#define POLL_MS       10u

volatile struct probe_fault probe_fault;
u8 cap[CAPTURE_MAX];                /* global: the emulator reads it by symbol */
u32 cap_len;
char tline[96];
u32 boot_value[M_COUNT];
u8 boot_status[M_COUNT];
bool cbar_ok;

extern const u8 plan_slot[];        /* suite_rt.S: PLAN_SLOT_SIZE bytes at the end of the image */

/* Observable runner state (the emulator's simulated operator reads these by symbol; nothing else does). */
volatile u32 suite_state;           /* 0 starting, 1 menu, 2 test running, 3 finishing */
volatile u32 menu_cursor;

static char line[96];
static u32 capture_id, t_start, flags;
static u32 cap_used = HDR_SIZE, n_sections;
static u32 plan_crc;

/* ------------------------------------------------------------------------------------------- the plan */

struct entry { u16 number, flags; u32 params[MAX_PARAMS]; };
static struct {
    bool from_slot, menu, checkpoint_each, active_low;
    u8 end, next_bank, next_bit, sel_bank, sel_bit;
    u16 idle_s, count;
    char name[24], next_label[9], sel_label[9];
    struct entry e[PLAN_MAX_ENTRIES];
} plan;
static u8 verdict[PLAN_MAX_ENTRIES];
static char summary[PLAN_MAX_ENTRIES][72];
static u32 duration_ms[PLAN_MAX_ENTRIES];
static int current = -1;

enum { F_COMPLETE = 1, F_TIMER = 2, F_VECTORS = 4, F_PLAN_SLOT = 8, F_PLAN_INVALID = 16, F_MENU = 32,
       F_MENU_FALLBACK = 64, F_ASYNC_ABORT = 128, F_PMIC_OK = 256, F_TRUNCATED = 512 };

static bool plan_text(const u8 *p, u32 n)
{
    u32 len = 0;
    while (len < n && p[len] >= 32 && p[len] < 127)
        len++;
    if (!len || len == n)
        return false;
    for (; len < n; len++)
        if (p[len])
            return false;
    return true;
}

static const struct test_def *def_of(u32 number)
{
    for (int i = 0; i < SUITE_TEST_COUNT; i++)
        if (TEST_DEFS[i].number == number)
            return &TEST_DEFS[i];
    return 0;
}

static int (*const FN[SUITE_TEST_COUNT + 1])(const u32 *) = {
    0, test_handoff, test_capture, test_timer_rate, test_input_survey, test_dram_retention,
};

static u32 le32(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
static u32 le16(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8; }

static void default_plan(void)
{
    plan.count = 1;
    plan.e[0].number = 1;                                   /* handoff */
    plan.end = DIAG_PROFILE == PROFILE_FULL ? 2 : 1;
    memcpy(plan.name, "built-in default", 17);
}

/* Returns 0 for a valid plan, else a reason code (shown and recorded; no test runs from an invalid plan). */
static int load_plan(void)
{
    const u8 *b = plan_slot;
    bool empty = true;
    for (u32 i = 0; i < PLAN_SLOT_SIZE; i++)
        if (b[i]) { empty = false; break; }
    if (empty) {
        default_plan();
        return 0;
    }
    plan.from_slot = true;
    if (memcmp(b, "A7PL", 4) || le16(b + 4) != 1)
        return 1;
    u32 n = le16(b + 6);
    if (n < 1 || n > PLAN_MAX_ENTRIES)
        return 2;
    u32 len = 64 + 32 * n;
    plan_crc = crc32(0, b, len);
    if (plan_crc != le32(b + len))
        return 3;
    if (le32(b + 20) != SUITE_TESTS_TAG)
        return 4;
    u32 fl = le32(b + 8);
    if (fl & ~3u || !plan_text(b + 24, 24))
        return 11;
    for (u32 i = len + 4; i < PLAN_SLOT_SIZE; i++)
        if (b[i])
            return 11;
    plan.menu = fl & 1;
    plan.checkpoint_each = fl & 2;
    plan.end = b[12];
    if (plan.end != 1 && plan.end != 2)
        return 5;
    if (plan.end == 2 && DIAG_PROFILE != PROFILE_FULL)
        return 6;
    plan.next_bank = b[13]; plan.next_bit = b[14]; plan.sel_bank = b[15]; plan.sel_bit = b[16];
    plan.active_low = b[17];
    plan.idle_s = (u16)le16(b + 18);
    if (plan.menu) {
        if (plan.next_bank > 4 || plan.sel_bank > 4 || plan.next_bit > 31 || plan.sel_bit > 31 ||
            (plan.next_bank == plan.sel_bank && plan.next_bit == plan.sel_bit) || b[17] > 1 ||
            plan.idle_s < 30 || plan.idle_s > 1800 || !plan_text(b + 48, 8) || !plan_text(b + 56, 8))
            return 7;
    } else {
        if (plan.next_bank || plan.next_bit || plan.sel_bank || plan.sel_bit || b[17] != 1 || plan.idle_s)
            return 7;
        for (u32 i = 48; i < 64; i++)
            if (b[i])
                return 7;
    }
    memcpy(plan.name, b + 24, 23);
    memcpy(plan.next_label, b + 48, 8);
    memcpy(plan.sel_label, b + 56, 8);
    for (u32 i = 0; i < n; i++) {
        const u8 *e = b + 64 + 32 * i;
        const struct test_def *d = def_of(le16(e));
        if (!d)
            return 8;
        if ((le16(e + 2) & ~1u) || le32(e + 28))
            return 11;
        if ((FN[d->number] == test_dram_retention && (n != 1 || plan.menu || DIAG_PROFILE != PROFILE_FULL)) ||
            (FN[d->number] == test_capture && DIAG_PROFILE != PROFILE_FULL && (le32(e + 4) & (1u << SEC_PMIC))))
            return 12;
        plan.e[i].number = (u16)le16(e);
        plan.e[i].flags = (u16)le16(e + 2);
        for (int k = 0; k < MAX_PARAMS; k++) {
            u32 v = le32(e + 4 + 4 * k);
            if (k >= d->nparams) {
                if (v)
                    return 9;
                continue;
            }
            if (d->mask[k] ? (!v || (v & ~d->pmax[k])) : (v < d->pmin[k] || v > d->pmax[k]))
                return 10;
            plan.e[i].params[k] = v;
        }
    }
    plan.count = (u16)n;
    return 0;
}

/* ------------------------------------------------------------------------------------------ recording */

static struct {
    u32 off, n_records, blob_len, number;
    u16 entry, sflags;
    u32 start_ms, crash_kind, crash_pc, crash_spsr;
    u32 params[MAX_PARAMS];
    bool open;
} sec;
static u8 blob_scratch[BLOB_SCRATCH];

static void section_open(u32 number, u16 entry, const u32 *params)
{
    memset(&sec, 0, sizeof(sec));
    sec.off = cap_used;
    sec.number = number;
    sec.entry = entry;
    sec.start_ms = suite_ms();
    if (params)
        memcpy(sec.params, params, sizeof(sec.params));
    sec.open = true;
}

static void section_close(int v)
{
    if (!sec.open)
        return;
    u32 rec_end = sec.off + SEC_HDR + sec.n_records * REC_SIZE;
    u32 limit = sec.number ? TEST_CAPTURE_MAX : CAPTURE_MAX;
    if (rec_end + sec.blob_len + 32 > limit) {
        sec.blob_len = 0;
        sec.sflags |= 2;
    }
    if (rec_end + 32 > CAPTURE_MAX) {      /* rec() and the reserved headers keep this unreachable */
        sec.n_records = 0;
        rec_end = sec.off + SEC_HDR;
    }
    memcpy(cap + rec_end, blob_scratch, sec.blob_len);
    u8 *h = cap + sec.off;
    memset(h, 0, SEC_HDR);
    wr_le16(h, sec.number);
    wr_le16(h + 2, (u32)v);
    wr_le16(h + 4, sec.entry);
    wr_le16(h + 6, sec.sflags);
    wr_le32(h + 8, sec.start_ms);
    wr_le32(h + 12, suite_ms());
    wr_le32(h + 16, sec.n_records);
    wr_le32(h + 20, sec.blob_len);
    wr_le32(h + 24, sec.crash_kind);
    wr_le32(h + 28, sec.crash_pc);
    wr_le32(h + 32, sec.crash_spsr);
    for (int k = 0; k < MAX_PARAMS; k++)
        wr_le32(h + 40 + 4 * k, sec.params[k]);
    cap_used = rec_end + sec.blob_len;
    if (sec.sflags)
        flags |= F_TRUNCATED;
    n_sections++;
    sec.open = false;
}

void rec(u32 key, int status, int sample, u32 value)
{
    if (!sec.open)
        return;
    u32 at = sec.off + SEC_HDR + sec.n_records * REC_SIZE;
    if (at + REC_SIZE + sec.blob_len + 32 > (sec.number ? TEST_CAPTURE_MAX : CAPTURE_MAX)) {
        sec.sflags |= 1;
        return;
    }
    u8 *r = cap + at;
    wr_le16(r, key);
    r[2] = (u8)status;
    r[3] = (u8)sample;
    wr_le32(r + 4, value);
    wr_le32(r + 8, timer_now());
    sec.n_records++;
}

void rec_blob(u32 key, int status, u32 address, const u8 *data, u32 len)
{
    u32 need = 16 + ((len + 3u) & ~3u);
    if (sec.blob_len + need > BLOB_SCRATCH) {
        status = ST_TRUNCATED;
        len = 0;
        need = 16;
        sec.sflags |= 2;
    }
    if (sec.blob_len + need > BLOB_SCRATCH)
        return;
    u8 *b = blob_scratch + sec.blob_len;
    wr_le16(b, key);
    wr_le16(b + 2, (u32)status);
    wr_le32(b + 4, address);
    wr_le32(b + 8, len);
    wr_le32(b + 12, len ? crc32(0, data, len) : 0);
    if (len) {
        memcpy(b + 16, data, len);
        memset(b + 16 + len, 0, need - 16 - len);
    }
    sec.blob_len += need;
    rec(key, status, 0, len);
}

/* diag-2 pmic.c and timer.c call these two. A failed PMIC read during a capture (timeout, NACK, fault; not a
 * skip) is counted so the capture verdict cannot pass on a successful identity check alone. */
u32 pmic_capture_faults;

void capture_record(int index, int status, int sample, u32 value)
{
    if (pmic_capture_active && status != ST_OK && status != ST_SKIP_GATE && status != ST_SKIP_PROFILE &&
            status != ST_SKIP_DEPENDENCY)
        pmic_capture_faults++;
    rec((u32)index, status, sample, value);
}

u32 hw_read(int index, int *status)
{
    if (index < 0 || index >= M_COUNT || MEAS[index].kind != MK_MMIO) {
        *status = ST_INVALID;
        return 0;
    }
    probe_fault.kind = 0;
    u32 v = probe_read32(MEAS[index].address);
    *status = probe_fault.kind == 2 ? ST_DABORT : probe_fault.kind ? ST_UNDEF : ST_OK;
    return *status == ST_OK ? v : probe_fault.fsr;
}

bool meas_gate_open(int index)
{
    int g = MEAS[index].gate, st;
    if (g == G_NONE)
        return true;
    if (g == G_CBAR)
        return cbar_ok;
    u32 v = hw_read(GATE_REG[g] ? M_CMU_DEVCLKEN1 : M_CMU_DEVCLKEN0, &st);
    return st == ST_OK && (v >> GATE_BIT[g]) & 1u;
}

u32 meas_read(int index, int *status)
{
    if (!meas_gate_open(index)) {
        *status = ST_SKIP_GATE;
        return 0;
    }
    return hw_read(index, status);
}

/* --------------------------------------------------------------------------------------------- time */

static u32 last_raw, acc_ms, acc_rem;

u32 suite_ms(void)
{
    if (!timer_verified || timer_source != 1)
        return 0;
    u32 raw = timer_now();
    acc_rem += raw - last_raw;              /* modular difference: correct while sampled within ~178 s */
    last_raw = raw;
    acc_ms += acc_rem / 24000u;
    acc_rem %= 24000u;
    return acc_ms;
}

u32 suite_t0_ticks(void)
{
    u32 ms = suite_ms();
    return ms * 24000u + acc_rem;
}

/* ------------------------------------------------------------------------------------------- screens */

static const char *const VERDICT[] = {"--", "PASS", "FAIL", "INCONCL", "CRASHED", "SKIPPED", "RUNNING"};
static const u32 VCOLOUR[] = {C_GREY, C_GREEN, C_RED, C_ORANGE, C_RED, C_GREY, C_YELLOW};

void test_line(int row, const char *s, u32 colour)
{
    if (row >= 0 && row < TEST_ROWS)
        con_line(TEST_ROW0 + row, s, colour);
}

void test_clear(void)
{
    fb_rect(0, 28 + TEST_ROW0 * 16, FB_W, FB_H - (28 + TEST_ROW0 * 16), C_BLACK);
}

void test_summary(const char *s)
{
    if (current >= 0 && current < PLAN_MAX_ENTRIES) {
        size_t n = strlen(s);
        if (n > sizeof(summary[0]) - 1)
            n = sizeof(summary[0]) - 1;
        memcpy(summary[current], s, n);
        summary[current][n] = 0;
    }
}

static void header(void)
{
    char *p = fmt_str(line, "SUITE ");
    p = fmt_str(p, BUILD_ID);
    p = fmt_str(p, DIAG_PROFILE == PROFILE_FULL ? " FULL" : " READONLY");
    p = fmt_str(p, "  plan: ");
    fmt_str(p, plan.name);
    con_line(0, line, C_CYAN);
}

static void strip(void)
{
    /* one cell per entry: status letter, the running/selected one highlighted */
    char *p = line;
    for (int i = 0; i < plan.count && i < 40; i++) {
        static const char L[] = "-PFICS>";
        *p++ = L[verdict[i] < 7 ? verdict[i] : 0];
        *p++ = ' ';
    }
    *p = 0;
    con_line(2, line, C_WHITE);
}

static void test_header(int i)
{
    const struct test_def *d = def_of(plan.e[i].number);
    header();
    char *p = fmt_str(line, "test ");
    p = fmt_dec(p, (u32)i + 1);
    *p++ = '/';
    p = fmt_dec(p, plan.count);
    p = fmt_str(p, "  ");
    p = fmt_str(p, d->id);
    p = fmt_str(p, ": ");
    fmt_str(p, d->title);
    con_line(1, line, C_YELLOW);
    strip();
    con_line(3, "", C_WHITE);
    con_line(4, "", C_WHITE);
    test_clear();
}

/* ------------------------------------------------------------------------------------------ the runner */

static u32 jb[10];
static volatile bool in_test;
volatile bool pmic_capture_active;
bool pmic_capture_interrupted;
extern volatile u32 survey_prompt;
static u32 restart_window_s;
static const char *restart_reason;

static void run_entry(int i)
{
    const struct test_def *d = def_of(plan.e[i].number);
    current = i;
    verdict[i] = TR_RUNNING;
    summary[i][0] = 0;
    con_status("TEST RUNNING - keep filming", C_YELLOW);
    test_header(i);
    section_open(plan.e[i].number, (u16)i, plan.e[i].params);
    u32 t0 = suite_ms();
    int v;
    suite_state = 2;
    pmic_identity_ok = false;
    pmic_capture_faults = 0;
    probe_fault.kind = 0;
    if (suite_setjmp(jb) == 0) {
        in_test = true;
        v = FN[d->number](plan.e[i].params);
        in_test = false;
    } else {
        pmic_capture_interrupted |= pmic_capture_active;
        restart_window_s = 0;
        v = TR_CRASHED;
        char *p = fmt_str(line, "CRASHED: exception ");
        p = fmt_dec(p, sec.crash_kind);
        p = fmt_str(p, " at ");
        fmt_hex(p, sec.crash_pc, 8);
        test_summary(line);
    }
    pmic_capture_active = false;
    survey_prompt = 0;
    probe_fault.kind = 0;
    if (sec.sflags && v == TR_PASS)
        v = TR_INCONCLUSIVE;
    section_close(v);
    verdict[i] = (u8)v;
    duration_ms[i] = suite_ms() - t0;
    current = -1;
}

/* An exception outside the probe region (start.S fault_fatal / vec_fatal_common), or an assertion. */
NORETURN void diag_fatal(const char *what, u32 a, u32 b)
{
    if (in_test) {
        in_test = false;
        sec.crash_kind = 0x100;
        sec.crash_pc = a;
        sec.crash_spsr = b;
        suite_resume(jb, 1);
    }
    con_status("FAILED - runner stopped", C_RED);
    con_line(20, what, C_WHITE);
    char *p = fmt_hex(line, a, 8);
    *p++ = ' ';
    fmt_hex(p, b, 8);
    con_line(21, line, C_WHITE);
    cpu_wfi_halt();
}

NORETURN void diag_fatal_exception(u32 pc, u32 kind, u32 spsr)
{
    if (in_test) {
        in_test = false;
        sec.crash_kind = kind;
        sec.crash_pc = pc;
        sec.crash_spsr = spsr;
        suite_resume(jb, 1);
    }
    static const char *const names[] = {"reset", "undefined instruction", "data abort", "prefetch abort", "SVC",
                                        "reserved vector", "IRQ", "FIQ"};
    char *p = fmt_str(line, "unexpected exception in the runner: ");
    fmt_str(p, names[kind < 8 ? kind : 5]);
    diag_fatal(line, pc, spsr);
}

NORETURN void diag_assert_fail(const char *file, int line_no)
{
    diag_fatal(file, (u32)line_no, 0);
}

/* ------------------------------------------------------------------------------------------- export */

static u32 capture_finish(u8 sha[32])
{
    u32 total = cap_used;
    u8 *h = cap;
    memset(h, 0, HDR_SIZE);
    memcpy(h, "A7S1", 4);
    wr_le16(h + 4, 1);
    wr_le16(h + 6, DIAG_PROFILE);
    memcpy(h + 8, BUILD_ID, 16);
    wr_le32(h + 24, capture_id);
    wr_le32(h + 28, n_sections);
    wr_le32(h + 32, flags);
    wr_le32(h + 36, SUITE_TESTS_TAG);
    wr_le32(h + 40, plan_crc);
    wr_le32(h + 44, t_start);
    wr_le32(h + 48, timer_now());
    wr_le32(h + 52, suite_ms());
    wr_le32(h + 56, HDR_SIZE);
    wr_le32(h + 60, total);
    struct sha256 s;
    sha256_init(&s);
    sha256_update(&s, cap, total);
    sha256_final(&s, sha);
    memcpy(cap + total, sha, 32);
    cap_len = total + 32;
    return cap_len;
}

static void prep_progress(u32 done, u32 total)
{
    char *p = fmt_str(line, "preparing QR frames ");
    p = fmt_dec(p, done);
    *p++ = '/';
    fmt_dec(p, total);
    con_line(27, line, C_YELLOW);
    suite_ms();
}

static void summary_pages(void)
{
    for (int first = 0; first < plan.count; first += 11) {
        con_status("RESULTS - photograph this page", C_GREEN);
        con_clear_body();
        header();
        char *p = fmt_str(line, "capture ");
        p = fmt_hex(p, capture_id, 8);
        p = fmt_str(p, "  elapsed ");
        p = fmt_dec(p, suite_ms() / 1000u);
        p = fmt_str(p, " s  time base ");
        fmt_str(p, timer_verified ? "T0 (24 MHz constant)" : "UNVERIFIED");
        con_line(1, line, C_GREY);
        int row = 3;
        for (int i = first; i < plan.count && i < first + 11; i++) {
            const struct test_def *d = def_of(plan.e[i].number);
            p = fmt_dec(line, (u32)i + 1);
            p = fmt_str(p, ". ");
            p = fmt_str(p, d->id);
            while (p < line + 22)
                *p++ = ' ';
            p = fmt_str(p, VERDICT[verdict[i] < 7 ? verdict[i] : 0]);
            p = fmt_str(p, "  ");
            p = fmt_dec(p, duration_ms[i] / 1000u);
            fmt_str(p, " s");
            con_line(row++, line, VCOLOUR[verdict[i] < 7 ? verdict[i] : 0]);
            con_line(row++, summary[i][0] ? summary[i] : "", C_WHITE);
        }
        delay_ms(PAGE_MS);
    }
}

static bool run_export(u16 checkpoint, int cycles, bool pages)
{
    u8 sha[32];
    u32 len = capture_finish(sha);
    con_clear_body();
    u32 frames = export_prepare(cap, len, capture_id, sha, BUILD_ID, SUITE_TESTS_TAG, (u16)flags, checkpoint,
                                prep_progress);
    if (!frames) {
        con_status("EXPORT FAILED (results too large)", C_RED);
        delay_ms(5000);
        return false;
    }
    for (int c = 0; c < cycles; c++) {
        if (pages)
            summary_pages();
        con_status(checkpoint == CHECKPOINT_FINAL ? "EXPORT: FILM ALL QR FRAMES" : "CHECKPOINT: FILM THESE QR FRAMES",
                   C_BLUE);
        con_clear_body();
        int x = EXPORT_QR_RIGHT + 8;
        for (u32 f = 0; f < frames; f++) {
            export_draw(f);
            fb_rect(x, 40, FB_W - x, 200, C_BLACK);
            fb_text(x, 40, "FRAME", C_WHITE, C_BLACK, 2, 2);
            char *p = fmt_dec(line, f + 1);
            *p++ = '/';
            fmt_dec(p, frames);
            fb_text(x, 64, line, C_YELLOW, C_BLACK, 2, 3);
            p = fmt_str(line, "cycle ");
            p = fmt_dec(p, (u32)c + 1);
            *p++ = '/';
            fmt_dec(p, (u32)cycles);
            fb_text(x, 100, line, C_WHITE, C_BLACK, 1, 2);
            p = fmt_str(line, "id ");
            fmt_hex(p, capture_id, 8);
            fb_text(x, 120, line, C_WHITE, C_BLACK, 1, 2);
            if (checkpoint == CHECKPOINT_FINAL) {
                fb_text(x, 140, "final", C_GREY, C_BLACK, 1, 2);
            } else {
                p = fmt_str(line, "after test ");
                fmt_dec(p, checkpoint - CHECKPOINT_TEST);
                fb_text(x, 140, line, C_GREY, C_BLACK, 1, 2);
            }
            fb_rect(x, 170, (FB_W - x - 8) * (int)(f + 1) / (int)frames, 8, C_CYAN);
            delay_ms(FRAME_MS);
            suite_ms();
        }
    }
    return true;
}

static void after_test(int i)
{
    if (plan.checkpoint_each || (plan.e[i].flags & 1))
        run_export((u16)(CHECKPOINT_TEST + i + 1), 1, false);
}

/* ------------------------------------------------------------------------------------------- the menu */

static const int GPIO_DAT[5] = {M_GPIO_A_DAT, M_GPIO_B_DAT, M_GPIO_C_DAT, M_GPIO_D_DAT, M_GPIO_E_DAT};

static int key_level(u8 bank, u8 bit)      /* 1 pressed, 0 released, -1 unreadable */
{
    int st;
    u32 v = meas_read(GPIO_DAT[bank], &st);
    if (st != ST_OK)
        return -1;
    int level = (int)((v >> bit) & 1u);
    return plan.active_low ? !level : level;
}

struct key { u8 bank, bit, count; bool down; };

static int key_event(struct key *k)        /* 1 on a debounced press, -1 unreadable */
{
    int l = key_level(k->bank, k->bit);
    if (l < 0)
        return -1;
    if (l == (int)k->down) {
        k->count = 0;
        return 0;
    }
    if (++k->count < 3)
        return 0;
    k->count = 0;
    k->down = l;
    return l;
}

static void draw_menu(int cursor)
{
    suite_state = 1;
    menu_cursor = (u32)cursor;
    con_status("MENU - choose a test", C_BLUE);
    header();
    char *p = fmt_str(line, "NEXT: ");
    p = fmt_str(p, plan.next_label);
    p = fmt_str(p, "   RUN: ");
    p = fmt_str(p, plan.sel_label);
    fmt_str(p, "   (never hold POWER)");
    con_line(1, line, C_YELLOW);
    int rows = plan.count + 2, first = cursor > 20 ? cursor - 20 : 0;
    for (int r = 0; r < 22; r++) {
        int i = first + r;
        p = line;
        *p++ = i == cursor ? '>' : ' ';
        *p++ = ' ';
        u32 colour = C_WHITE;
        if (i < plan.count) {
            const struct test_def *d = def_of(plan.e[i].number);
            p = fmt_dec(p, (u32)i + 1);
            p = fmt_str(p, ". ");
            p = fmt_str(p, d->id);
            while (p < line + 24)
                *p++ = ' ';
            fmt_str(p, VERDICT[verdict[i] < 7 ? verdict[i] : 0]);
            colour = VCOLOUR[verdict[i] < 7 ? verdict[i] : 0];
        } else if (i == plan.count) {
            fmt_str(p, "RUN ALL NOT YET RUN");
        } else if (i < rows) {
            fmt_str(p, plan.end == 2 ? "FINISH: export results, power off" : "FINISH: export results, halt");
        } else {
            *p = 0;
        }
        if (i == cursor)
            colour = C_YELLOW;
        con_line(3 + r, line, colour);
    }
}

/* Returns false if the keys could not be read (the caller falls back to running the plan in order). */
static bool menu_loop(void)
{
    struct key next = {plan.next_bank, plan.next_bit, 0, true};   /* down=true: wait for a release first */
    struct key sel = {plan.sel_bank, plan.sel_bit, 0, true};
    int cursor = 0, items = plan.count + 2;
    u32 idle = 0, idle_limit = (u32)plan.idle_s * (1000u / POLL_MS);
    con_clear_body();
    draw_menu(cursor);
    for (;;) {
        int a = key_event(&next), b = key_event(&sel);
        if (a < 0 || b < 0)
            return false;
        if (a == 1) {
            cursor = (cursor + 1) % items;
            draw_menu(cursor);
            idle = 0;
        } else if (b == 1) {
            idle = 0;
            if (cursor < plan.count) {
                if (verdict[cursor] == TR_NOT_RUN) {
                    run_entry(cursor);
                    after_test(cursor);
                }
            } else if (cursor == plan.count) {
                for (int i = 0; i < plan.count; i++)
                    if (verdict[i] == TR_NOT_RUN) {
                        run_entry(i);
                        after_test(i);
                    }
            } else {
                return true;
            }
            next.down = sel.down = true;              /* a key still held after a test is not a new press */
            con_clear_body();
            draw_menu(cursor);
        } else if (++idle >= idle_limit) {
            return true;
        }
        delay_ms(POLL_MS);
        suite_ms();
    }
}

/* -------------------------------------------------------------------------------------- termination */

void runner_retention_followup(void)
{
    /* Distinguish the two boots even when the inherited timers repeat exactly. */
    capture_id ^= 0xa7d29c65u;
}

void runner_offer_restart(u32 seconds, const char *why)
{
    restart_window_s = seconds;
    restart_reason = why;
}

static u16 r_saddr, r_ctl0, r_ctl1;
static int s_saddr = ST_NOT_REACHED, s_ctl0 = ST_NOT_REACHED, s_ctl1 = ST_NOT_REACHED;

static void termination_preconditions(void)
{
    if (plan.end != 2 || DIAG_PROFILE != PROFILE_FULL)
        return;
    if (pmic_capture_interrupted || !pmic_bus_ready()) {
        s_saddr = s_ctl0 = s_ctl1 = ST_SKIP_GATE;
        return;
    }
    s_saddr = pmic_read(0xff, &r_saddr);
    pmic_identity_ok = s_saddr == ST_OK && r_saddr == 0x00ca;
    if (!pmic_identity_ok)
        return;
    s_ctl1 = pmic_read(0x01, &r_ctl1);
    s_ctl0 = pmic_read(0x00, &r_ctl0);
    if (pmic_identity_ok)
        flags |= F_PMIC_OK;
}

static NORETURN void halt_screen(void)
{
    con_status("RESULTS EXPORTED - HALTED (device is still ON)", C_CYAN);
    con_clear_body();
    con_line(2, "The CPU is halted. Nothing more will happen.", C_WHITE);
    con_line(3, "To restart: hold POWER about 10 s until the boot logo appears.", C_WHITE);
    con_line(4, "To stop instead: follow the operator guide (remove card, then hold POWER).", C_WHITE);
    cpu_wfi_halt();
}

static void restart_window(void)
{
    if (!restart_window_s)
        return;
    for (u32 s = restart_window_s; s > 0; s--) {
        con_status("OPTIONAL RESTART WINDOW", C_MAGENTA);
        con_clear_body();
        con_line(2, restart_reason ? restart_reason : "", C_WHITE);
        con_line(4, "To restart now: hold POWER about 10 s until the boot logo appears.", C_YELLOW);
        con_line(5, plan.end == 2 ? "If you do nothing, the device powers off when the count reaches 0." :
                                    "If you do nothing, the device halts when the count reaches 0.", C_WHITE);
        char *p = fmt_dec(line, s);
        fmt_str(p, " s");
        fb_text(40, 200, line, C_WHITE, C_BLACK, 4, 4);
        delay_ms(1000);
        suite_ms();
    }
}

static NORETURN void power_off(void)
{
    for (int s = 10; s > 0; s--) {
        con_status("EXPORT COMPLETE - POWERING OFF SOON", C_CYAN);
        con_clear_body();
        char *p = fmt_str(line, "Power-off in ");
        p = fmt_dec(p, (u32)s);
        fmt_str(p, " s");
        fb_text(40, 120, line, C_WHITE, C_BLACK, 4, 4);
        con_line(14, "Keep filming. The screen should go completely dark.", C_WHITE);
        con_line(15, "If this text is still visible after 30 s: SHUTDOWN FAILED.", C_WHITE);
        delay_ms(1000);
    }
    u16 b0 = 0, a0 = 0, b3 = 0, a3 = 0, b1 = 0, a1 = 0;
    const char *why = 0;
    if (pmic_capture_interrupted)
        why = "PMIC transfer was interrupted: no shutdown command sent";
    else if (!pmic_identity_ok)
        why = "PMIC identity not confirmed: no write was made";
    else if (s_ctl1 != ST_OK || !(r_ctl1 & 1u))
        why = "SYS_CTL1.EN_S1 not read as 1: no write was made";
    else if (s_ctl0 != ST_OK || !(r_ctl0 & (1u << 13)))
        why = "ONOFF_LONG wake not enabled: refusing (could not power on again)";
    if (!why) {
        con_status("SHUTDOWN INITIATED", C_MAGENTA);
        con_clear_body();
        fb_text(40, 120, "SHUTDOWN", C_WHITE, C_BLACK, 4, 4);
        con_line(14, "PMIC power-down requested (S4).", C_WHITE);
        int st = pmic_write_verified(TERM_REG[0], TERM_MASK[0], TERM_VALUE[0], &b0, &a0);
        if (st != ST_OK)
            why = "SYS_CTL0 write/verify failed: stopped before EN_S1";
        if (!why) {
            st = pmic_write_verified(TERM_REG[1], TERM_MASK[1], TERM_VALUE[1], &b3, &a3);
            if (st != ST_OK)
                why = "SYS_CTL3 write/verify failed: stopped before EN_S1";
        }
        if (!why) {
            st = pmic_write_verified(TERM_REG[2], TERM_MASK[2], TERM_VALUE[2], &b1, &a1);
            if (st != ST_OK)
                why = "SYS_CTL1 write failed";
        }
        if (!why) {
            delay_ms(3000);
            why = "still running 3 s after EN_S1 was cleared (charger connected?)";
        }
    }
    con_status("SHUTDOWN FAILED - NOT RETRIED", C_RED);
    con_clear_body();
    con_line(2, why, C_WHITE);
    char *p = fmt_str(line, "SYS_CTL0 ");
    p = fmt_hex(p, b0, 4); *p++ = '>'; p = fmt_hex(p, a0, 4);
    p = fmt_str(p, "  SYS_CTL3 ");
    p = fmt_hex(p, b3, 4); *p++ = '>'; p = fmt_hex(p, a3, 4);
    p = fmt_str(p, "  SYS_CTL1 ");
    p = fmt_hex(p, b1, 4); *p++ = '>'; fmt_hex(p, a1, 4);
    con_line(3, line, C_WHITE);
    con_line(5, "The CPU is halted. No further PMIC command will be sent.", C_WHITE);
    con_line(6, "Recovery: see the operator guide, section 'Shutdown failed'.", C_YELLOW);
    cpu_wfi_halt();
}

/* ---------------------------------------------------------------------------------------------- entry */

static void boot_snapshot(int phase)
{
    for (int i = 0; i < M_COUNT; i++) {
        const struct meas *m = &MEAS[i];
        if (m->kind == MK_ENTRY && phase == 0) {
            boot_value[i] = entry_save[m->aux];
            boot_status[i] = ST_OK;
        } else if (m->kind == MK_CP15 && i != M_CP15_ISR_AFTER && (phase == 0) == !m->probe) {
            probe_fault.kind = 0;
            u32 v = CP15_FN[m->aux]();
            int st = probe_fault.kind == 1 ? ST_UNDEF : probe_fault.kind ? ST_DABORT : ST_OK;
            boot_value[i] = st == ST_OK ? v : probe_fault.pc;
            boot_status[i] = (u8)st;
        } else if (phase == 0) {
            boot_status[i] = ST_NOT_REACHED;
        }
    }
}

static void plan_screen(int problem)
{
    con_clear_body();
    header();
    if (problem) {
        con_status("PLAN INVALID - no test will run", C_RED);
        char *p = fmt_str(line, "The plan in this image was rejected, reason code ");
        fmt_dec(p, (u32)problem);
        con_line(2, line, C_WHITE);
        con_line(3, "Prepare the card again with a valid plan (card.py checks plans first).", C_WHITE);
        delay_ms(15000);
        return;
    }
    con_status("SUITE READY - start filming", C_BLUE);
    fb_text(16, 60, "ATM7039S TEST SUITE", C_WHITE, C_BLACK, 3, 3);
    char *p = fmt_dec(line, plan.count);
    p = fmt_str(p, plan.count == 1 ? " test" : " tests");
    p = fmt_str(p, plan.menu ? ", chosen from a menu" : ", run in order");
    fmt_str(p, plan.end == 2 ? ", then power-off" : ", then halt");
    con_line(6, line, C_WHITE);
    for (int i = 0; i < plan.count && i < 16; i++) {
        const struct test_def *d = def_of(plan.e[i].number);
        p = fmt_dec(line, (u32)i + 1);
        p = fmt_str(p, ". ");
        p = fmt_str(p, d->id);
        p = fmt_str(p, " - ");
        fmt_str(p, d->title);
        con_line(8 + i, line, C_WHITE);
    }
    con_line(26, "Linux is not started. Keep the whole screen in view.", C_YELLOW);
    delay_ms(4000);
}

NORETURN void diag_main(u32 *save)
{
    (void)save;
    boot_snapshot(0);                                /* inherited vectors still in place, nothing touched */
    cbar_ok = boot_status[M_CP15_CBAR] == ST_OK && boot_value[M_CP15_CBAR] == 0xb0020000u;
    vbar_write((u32)vectors);
    flags |= F_VECTORS;
    boot_snapshot(1);                                /* fault-protected CP15 rows under the runtime's vectors */
    fb_fill(C_BLACK);
    con_status("INITIALISING - ATM7039S test suite", C_BLUE);
    timer_init();
    if (timer_verified)
        flags |= F_TIMER;
    t_start = last_raw = timer_now();
    {
        int st;
        u32 g = cbar_ok ? hw_read(M_GTIMER_CNT_LO, &st) : 0;
        capture_id = crc32(0, &t_start, 4) ^ g ^ 0x5017u;
    }
    int problem = load_plan();
    capture_id ^= plan_crc;
    if (plan.from_slot)
        flags |= F_PLAN_SLOT;
    if (problem) {
        flags |= F_PLAN_INVALID;
        plan.end = 1;                           /* rejected bytes must never select power-off */
        plan.menu = false;
    }
    plan_screen(problem);
    if (!problem) {
        bool menu_ok = false;
        if (plan.menu) {
            flags |= F_MENU;
            menu_ok = menu_loop();
            if (!menu_ok) {
                flags |= F_MENU_FALLBACK;
                con_status("MENU KEYS UNREADABLE - running the plan in order", C_ORANGE);
                delay_ms(3000);
            }
        }
        if (!plan.menu || !menu_ok)
            for (int i = 0; i < plan.count; i++)
                if (verdict[i] == TR_NOT_RUN) {
                    run_entry(i);
                    after_test(i);
                }
    }
    /* Runner section (test number 0): plan state, termination preconditions, pending asynchronous abort. */
    suite_state = 3;
    con_status("FINISHING", C_YELLOW);
    con_clear_body();
    section_open(0, 0xffff, 0);
    termination_preconditions();
    rec(0x0, ST_OK, 0, plan.from_slot);
    rec(0x1, ST_OK, 0, (u32)problem);
    rec(0x2, ST_OK, 0, timer_verified);
    rec(0x3, ST_OK, 0, plan.menu ? ((flags & F_MENU_FALLBACK) ? 2u : 1u) : 0u);
    rec(0x4, ST_OK, 0, plan.end);
    rec(0x5, ST_OK, 0, plan.count);
    rec(0x10, s_saddr, 0, r_saddr);
    rec(0x11, s_ctl1, 0, r_ctl1);
    rec(0x12, s_ctl0, 0, r_ctl0);
    {
        u32 isr = CP15_FN[MEAS[M_CP15_ISR_AFTER].aux]();
        rec(0x20, ST_OK, 0, isr);
        if (isr & 0x100u)
            flags |= F_ASYNC_ABORT;
    }
    section_close(problem ? TR_FAIL : TR_PASS);
    flags |= F_COMPLETE;
    if (!run_export(CHECKPOINT_FINAL, QR_CYCLES, true))
        diag_fatal("Final export failed; use a recorded checkpoint if available.", 0, 0);
    restart_window();
    if (plan.end == 2 && DIAG_PROFILE == PROFILE_FULL)
        power_off();
    halt_screen();
}
