/* ATM7039S recovery stage (PR #12 part 3): the first program after the original U-Boot on every experimental boot.
 *
 *   R0 entered (start.S saved the inherited state)          -> own vectors, time base, identity of the payload
 *   R1 recovery screen and power-key sampling initialised   -> countdown (RCV_TIMEOUT_MS, default power-off)
 *   R2 fresh, deliberate confirmation accepted              -> (L2: S1 snapshot, record finalised, QR export)
 *   R3 handoff conditions validated                         -> linux_handoff(): exact inherited state, jump
 *
 * Default action: PMIC power-down (the diag-2 sequence, pmic.c unchanged, once, never retried). Linux runs only
 * after a press-and-release of the power key that starts after the key was seen released for RELEASE_ARM_MS,
 * lasts PRESS_MIN_MS..PRESS_MAX_MS and ends before the deadline. A key held at entry, a key held too long, an
 * unreadable or inconsistent key register, a stopped or jumping timer, an invalid payload, DTB or entry state all
 * lead to the shutdown path, never to Linux. Nothing here survives a reset and nothing is written to storage, the
 * PMIC (other than the three termination writes) or any clock, pin or display register.
 *
 * Profiles (RCV_PROFILE): 1 R (no Linux; a confirmed press enters an explicitly identified INERT halt that stands
 * for an unsuccessful payload), 2 L0, 3 L1 (unchanged stage, different payload), 4 L2 (adds the S0/S1 record and
 * the pre-Linux optical export). Reused unchanged from diag-2: pmic.c, timer.c (gate/EN/advance check), console.c,
 * lib.c, fdt.c and (L2) export.c with the QR encoder.
 *
 * PR #12 part 4 correction (rcv-diag-1, after the physical experiment A failure on r3-072b7b9f1b82a): the SYS_CTL2
 * configuration mask no longer includes the documented key-down pending bit 2; every power-key sample is kept in a
 * RAM-only ring (RING_N entries) with its read status, raw value, configuration difference and state transition;
 * the live screen shows the last value, read status, reference, difference and separate read-error / configuration
 * counters; an input failure shows a diagnostic screen with the classified reason and the last 16 samples for
 * INPUT_FAIL_HOLD_MS (bounded, confirmation already disabled, no hardware access but T0 reads) before the same
 * single power-down. The deadline (default) power-down path is unchanged.
 *
 * PR #12 part 4 corrective phase 2 (rcv-diag-2, after the first no-input control run of r3-4fab1e8c876d1 stopped
 * with "SYS_CTL3 write/verify failed", 42A0>42A0): DIAGNOSTIC REVISION, no change to any power-down decision. The
 * same gates, the same three pmic_write_verified() calls in the same order, the same single attempt and the same
 * stop before EN_S1. Added: a RAM-only termination record (each step's original/intended/observed value, the
 * status of every transfer it made and whether it was attempted at all), a per-transfer controller observation
 * (pmic_obs.h wrappers: FIFOSTAT polls, CMD read-back, CMD/STAT right after completion, T0 times), a bounded
 * read-only re-read window after a failed SYS_CTL0/SYS_CTL3 step (8 reads over 200 ms, then SYS_CTL1/SYS_CTL0;
 * no write, no retry, the sequence has already stopped), a classified failure screen, and SYS_CTL0/1/3 read once
 * before the countdown and shown on screen. See reports/pr12-intermittent-pmic-shutdown-investigation.md. */
#include "rt.h"
#include "measurements.h"
#include "fdt.h"
#include "record.h"
#if RCV_PROFILE == 4
#include "export.h"
#endif

#ifndef RCV_PROFILE
#error "RCV_PROFILE must be defined by build.py"
#endif
#ifndef RCV_TIMEOUT_MS
#error "RCV_TIMEOUT_MS must be defined by build.py"
#endif

#define T0_PER_MS        24000u        /* nominal 24 MHz (firmware constant, not physically verified) */
#define POLL_MS          20u           /* power-key sampling period */
#define RELEASE_ARM_MS   1000u         /* key seen released continuously this long before a press can count */
#define PRESS_MIN_MS     80u           /* shorter presses are contact bounce / glitches */
#define PRESS_MIN_SAMPLES 3u
#define PRESS_MAX_MS     2000u         /* longer is "held", not a deliberate press: re-arm required */
#define INVALID_LIMIT    5u            /* consecutive unreadable/inconsistent samples -> input failed */
#define STALL_LIMIT      1000u         /* consecutive identical T0 samples -> timer stopped */
#define MAX_STEP_TICKS   (2000u * T0_PER_MS)  /* > 2 s between two samples ~20 ms apart -> abnormal timer */
#define RELEASE_WAIT_MS  10000u        /* before power-down: wait (bounded) for a held key to be released */
/* ATC2603C SYS_CTL2 (0x02). Field roles from two independent sources (mainline Linux v6.12 atc260x-onkey.c and
 * include/linux/mfd/atc260x/atc2603c.h; vendor s500_kernel drivers/input/keyboard/atc260x-onoff.c, which lists
 * bits 14, 13 and 2 as the write-1-to-clear set `pnd_reg_w1c_bm` for the ATC2603C):
 *   15 ONOFF_PRESS key level | 14 SHORT_PRESS pending | 13 LONG_PRESS pending | 12..3 configuration |
 *   2 ONOFF_PRESS_PD key-down pending | 1 ONOFF_PRESS_INT_EN | 0 PMU_A_EN.
 * Correction (rcv-diag-1): the tested build compared 0x1fff, which includes bit 2, a hardware-set latched status bit
 * (reports/pr12-physical-recovery-confirmation-investigation.md). The documented pending bits are excluded from the
 * comparison and only reported; every other non-key bit is still required to stay unchanged. The stage never
 * writes SYS_CTL2, so a pending bit that latches stays set for the rest of the run. */
#define CTL2_KEY         0x8000u
#define CTL2_PENDING     0x6004u       /* bits 14, 13, 2: documented W1C pending flags (status, not configuration) */
#define CTL2_CONFIG      0x1ffbu       /* configuration bits: must not change between samples */
#define CTL2_CONFIG_TESTED 0x1fffu     /* the physically tested r3-072b7b9f1b82a mask (reported for comparison) */
_Static_assert((CTL2_KEY | CTL2_PENDING | CTL2_CONFIG) == 0xffffu, "SYS_CTL2 roles must cover all 16 bits");
_Static_assert(!(CTL2_KEY & CTL2_PENDING) && !(CTL2_KEY & CTL2_CONFIG) && !(CTL2_PENDING & CTL2_CONFIG),
               "SYS_CTL2 roles must be disjoint");
#define DIAG_FORMAT      "rcv-diag-2"  /* version of the on-screen diagnostic layout, sample ring and termination record */
#define RING_N           256u          /* power-key sample history (~5 s at the polling period); power of two */
#define INPUT_FAIL_HOLD_MS 3000u       /* input-failure diagnostic screen kept visible before the power-down */
#define ZIMAGE_MAGIC     0x016f2818u
#define DTB_ADDRESS      0x03800000u
#define STAGE_RAM        0x00800000u

volatile struct probe_fault probe_fault;

/* ------------------------------------------------------------------------------------- payload descriptor */
struct rcv_desc {
    char magic[8];                 /* "A7RCVDSC" */
    u32 version, profile, payload_kind, payload_offset, payload_size, payload_crc32, timeout_ms, flags;
    u32 record_base, record_size;
    char linux_build[16];
    u8 payload_sha256[32];
    u32 desc_crc32;                /* CRC-32 of the preceding bytes, set by build.py */
};
/* Patched by build.py after linking (fixed size: code generation does not depend on the values). */
__attribute__((section(".desc"), used)) volatile const struct rcv_desc rcv_desc = {
    {'A', '7', 'R', 'C', 'V', 'D', 'S', 'C'}, 1, RCV_PROFILE, 0, 0, 0, 0, RCV_TIMEOUT_MS, 0, 0, 0, {0}, {0}, 0};

static const char *const PROFILE_NAME[] = {"?", "R", "L0", "L1", "L2"};

/* ------------------------------------------------------------------------------------------------ state */
static u32 last_value[M_COUNT];
static u8 last_status[M_COUNT];
static char line[96];
static u32 vbar_inherited;
static bool vectors_installed;
static struct fdt_info fdt;
static u32 crc_table[256];
static u32 t0_entry;
static const char *payload_problem;   /* non-null: Linux cannot be offered */

/* ----------------------------------------------------------------------------------- hardware reads */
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

static u32 cp15_read(int index, int *status)
{
    probe_fault.kind = 0;
    u32 v = CP15_FN[MEAS[index].aux]();
    *status = probe_fault.kind == 1 ? ST_UNDEF : probe_fault.kind ? ST_DABORT : ST_OK;
    return *status == ST_OK ? v : probe_fault.pc;
}

/* ------------------------------------------------------------------------------------------- record */
#if RCV_PROFILE == 4
static u8 *const REC = (u8 *)REC_BASE;
static u8 *msec;                       /* current measurement section */
static u32 msec_cap, msec_count, msec_t0;
static bool rec_ready;
#endif

static void crc_init(void)
{
    for (u32 i = 0; i < 256; i++) {
        u32 c = i;
        for (int k = 0; k < 8; k++)
            c = c & 1 ? 0xedb88320u ^ (c >> 1) : c >> 1;
        crc_table[i] = c;
    }
}

/* Table-driven CRC-32 (IEEE, = zlib.crc32): about 6x faster than lib.c's bitwise loop for the ~1 MiB payload. */
static u32 crc32_fast(u32 crc, const volatile u8 *p, u32 n)
{
    crc = ~crc;
    while (n--)
        crc = crc_table[(crc ^ *p++) & 0xffu] ^ (crc >> 8);
    return ~crc;
}

/* Called by pmic.c, timer.c and the stage itself for every measurement. */
void capture_record(int index, int status, int sample, u32 value)
{
    if (index >= 0 && index < M_COUNT) {
        last_value[index] = value;
        last_status[index] = (u8)status;
    }
#if RCV_PROFILE == 4
    if (!msec || 16u + (msec_count + 1u) * 12u > msec_cap)
        return;
    u8 *r = msec + 16 + msec_count * 12u;
    u32 now = timer_now();
    if (!msec_count)
        msec_t0 = now;
    wr_le16(r, (u32)index);
    r[2] = (u8)status;
    r[3] = (u8)sample;
    wr_le32(r + 4, value);
    wr_le32(r + 8, now);
    msec_count++;
#else
    (void)sample;
#endif
}

#if RCV_PROFILE == 4
static void rec_begin_section(u32 off, u32 cap)
{
    msec = REC + off;
    msec_cap = cap;
    msec_count = 0;
    memset(msec, 0, 16);              /* no 'MSEC' magic until the section is complete */
}

static void rec_end_section(void)
{
    u8 *h = msec;
    wr_le32(h + 4, msec_count);
    wr_le32(h + 8, msec_t0);
    wr_le32(h + 12, crc32_fast(0, h + 16, msec_count * 12u));
    memcpy(h, "MSEC", 4);              /* magic last: an interrupted section is visibly incomplete */
    msec = 0;
}

static void rec_header(u16 flags)
{
    static const u32 kind[REC_SECTIONS] = {0x534d3053u /* 'S0MS' */, 0x534d3153u /* 'S1MS' */,
                                           0x54504b43u /* 'CKPT' */, 0x44565352u /* 'RSVD' */};
    static const u32 off[REC_SECTIONS] = {REC_S0_OFF, REC_S1_OFF, REC_CP_OFF, REC_FREE_OFF};
    static const u32 cap[REC_SECTIONS] = {REC_S0_CAP, REC_S1_CAP, REC_CP_CAP, REC_SIZE - REC_FREE_OFF};
    static const u32 attr[REC_SECTIONS] = {0x0101u, 0x0101u, 0x0000u, 0x0000u};
    u8 *h = REC;
    memset(h, 0, REC_HDR);
    memcpy(h, "A7DR", 4);
    wr_le16(h + 4, REC_SCHEMA);
    wr_le16(h + 6, REC_HDR);
    wr_le32(h + 8, REC_SIZE);
    h[12] = 'L'; h[13] = '2'; h[14] = 0; h[15] = 0;
    memcpy(h + 16, BUILD_ID, 16);
    for (int i = 0; i < 16; i++)
        h[32 + i] = (u8)rcv_desc.linux_build[i];
    wr_le32(h + 48, INVENTORY_TAG);
    wr_le32(h + 52, REC_DIR_OFF);
    wr_le16(h + 56, REC_SECTIONS);
    wr_le16(h + 58, flags);
    for (u32 i = 0; i < REC_SECTIONS; i++) {
        u8 *d = REC + REC_DIR_OFF + i * 16u;
        wr_le32(d, kind[i]);
        wr_le32(d + 4, off[i]);
        wr_le32(d + 8, cap[i]);
        wr_le32(d + 12, attr[i]);
    }
    u32 c = crc32_fast(0, h, 60);
    c = crc32_fast(c, REC + REC_DIR_OFF, REC_SECTIONS * 16u);
    wr_le32(h + 60, c);
}
#endif

static void checkpoint(u32 code, u32 status, u32 aux0, u32 aux1)
{
#if RCV_PROFILE == 4
    if (!rec_ready)
        return;
    for (u32 i = 0; i < REC_CP_SLOTS; i++) {
        u8 *s = (u8 *)REC + REC_CP_OFF + i * REC_CP_SLOT;
        if (s[0] == CP_MARKER)
            continue;
        memset(s, 0, REC_CP_SLOT);
        s[1] = CP_WRITER_RCV;
        wr_le16(s + 2, code);
        wr_le32(s + 4, status);
        wr_le32(s + 8, CP_TIME_T0);
        wr_le32(s + 12, timer_now());
        wr_le32(s + 20, aux0);
        wr_le32(s + 24, aux1);
        s[0] = CP_MARKER;
        wr_le32(s + 28, crc32_fast(0, s, 28));
        return;
    }
#else
    (void)code; (void)status; (void)aux0; (void)aux1;
#endif
}

/* ---------------------------------------------------------------------------------- time base (bounded) */
enum { TB_OK = 0, TB_STOPPED = 1, TB_JUMP = 2, TB_UNAVAILABLE = 3 };
static u32 tb_last, tb_ms, tb_rem, tb_stall;
static int tb_fault;

static void tb_start(void)
{
    tb_last = timer_now();
    tb_ms = tb_rem = tb_stall = 0;
    tb_fault = timer_source == 1 ? TB_OK : TB_UNAVAILABLE;
}

/* One sample; elapsed time is the sum of 32-bit differences (wrap-safe for gaps < 2^32 ticks = ~179 s). */
static int tb_sample(void)
{
    if (tb_fault)
        return tb_fault;
    u32 now = timer_now();
    u32 d = now - tb_last;
    tb_last = now;
    if (d == 0) {
        if (++tb_stall >= STALL_LIMIT)
            return tb_fault = TB_STOPPED;
        return TB_OK;
    }
    tb_stall = 0;
    if (d > MAX_STEP_TICKS)
        return tb_fault = TB_JUMP;
    tb_rem += d % T0_PER_MS;
    tb_ms += d / T0_PER_MS + tb_rem / T0_PER_MS;
    tb_rem %= T0_PER_MS;
    return TB_OK;
}

/* Wait `ms` of T0 time; every iteration samples the counter, and the loop also ends after a fixed iteration cap
 * (a stopped counter is detected by tb_sample long before the cap). Returns the time-base state. */
static int tb_wait(u32 ms)
{
    u32 until = tb_ms + ms;
    for (u32 n = 0; n < (ms + 1u) * 200000u; n++) {
        int st = tb_sample();
        if (st)
            return st;
        if ((int)(tb_ms - until) >= 0)
            return TB_OK;
    }
    return tb_fault = TB_STOPPED;
}

static void spin_ms(u32 ms)               /* only when the time base is unavailable: deliberately long, unverified */
{
    for (u32 i = 0; i < ms; i++)
        for (volatile u32 k = 0; k < 20000u; k++)
            ;
}

/* -------------------------------------------------------------------------------------------- screens */
#define TILE_Y 0
static void tile(int slot, u32 colour, u32 word)
{
    fb_rect(16 * slot, TILE_Y, 16, 16, colour);
    for (int b = 0; b < 32; b++)
        fb_rect(16 * slot + b, 16, 1, 4, (word >> (31 - b)) & 1 ? C_WHITE : C_BLACK);
}

static void screen_base(const char *status, u32 colour)
{
    fb_fill(C_BLACK);
    con_status(status, colour);
    fb_text(16, 32, "ATM7039S RECOVERY", C_WHITE, C_BLACK, 3, 3);
    char *p = fmt_str(line, "profile ");
    p = fmt_str(p, PROFILE_NAME[RCV_PROFILE]);
    p = fmt_str(p, "   recovery build ");
    p = fmt_str(p, BUILD_ID);
    con_line(3, line, C_GREY);
    p = fmt_str(line, "Linux build ");
    for (int i = 0; i < 16 && rcv_desc.linux_build[i]; i++)
        *p++ = rcv_desc.linux_build[i];
    *p = 0;
    if (RCV_PROFILE == 1)
        fmt_str(line, "payload: NONE (profile R: recovery qualification, Linux is never started)");
    con_line(4, line, C_GREY);
    con_line(26, "EXPERIMENTAL - NOT APPROVED FOR PHYSICAL EXECUTION WITHOUT OWNER APPROVAL", C_ORANGE);
}

static NORETURN void halt_screen(const char *status, u32 colour, const char *l1, const char *l2, const char *l3)
{
    con_status(status, colour);
    con_clear_body();
    con_line(2, l1, C_WHITE);
    con_line(3, l2, C_WHITE);
    con_line(4, l3, C_WHITE);
    cpu_wfi_halt();
}

/* -------------------------------------------------------------------------------- fatal (start.S hooks) */
NORETURN void diag_fatal(const char *what, u32 a, u32 b)
{
    con_status("RECOVERY STAGE FAILED - halted (no Linux, no power-down)", C_RED);
    con_line(20, what, C_WHITE);
    char *p = fmt_hex(line, a, 8);
    *p++ = ' ';
    fmt_hex(p, b, 8);
    con_line(21, line, C_WHITE);
    con_line(22, "Recovery: hold POWER ~10 s (PMIC reset), release, let the countdown power off.", C_YELLOW);
    cpu_wfi_halt();
}

NORETURN void diag_fatal_exception(u32 pc, u32 kind, u32 spsr)
{
    static const char *const names[] = {"reset", "undefined instruction", "data abort", "prefetch abort", "SVC",
                                        "reserved vector", "IRQ", "FIQ"};
    char *p = fmt_str(line, "unexpected exception: ");
    fmt_str(p, names[kind < 8 ? kind : 5]);
    diag_fatal(line, pc, spsr);
}

NORETURN void diag_assert_fail(const char *file, int line_no)
{
    diag_fatal(file, (u32)line_no, 0);
}

/* --------------------------------------------------------------------------------------- shutdown path */
/* The power-key register is read only from the identified PMIC (the loader's own check, SADDR == 0x00ca), on
 * every path: confirmation sampling and the release wait before a power-down. */
static bool pmic_identified(void)
{
    static bool checked, identified;
    if (!checked && pmic_bus_ready()) {
        u16 saddr = 0;
        checked = true;
        identified = pmic_read(0xff, &saddr) == ST_OK && saddr == 0x00ca;
    }
    return identified;
}

static int read_ctl2(u16 *v)
{
    if (!pmic_bus_ready())
        return ST_SKIP_GATE;
    if (!pmic_identified())
        return ST_SKIP_DEPENDENCY;
    return pmic_read(0x02, v);
}

/* ---------------------------------------------------------------------------------- payload validation */
static u32 payload_address(void)
{
    return 0x8000u + rcv_desc.payload_offset;
}

static const char *check_descriptor(void)
{
    static const char want[8] = {'A', '7', 'R', 'C', 'V', 'D', 'S', 'C'};
    for (int i = 0; i < 8; i++)
        if (rcv_desc.magic[i] != want[i])
            return "payload descriptor magic invalid";
    if (rcv_desc.version != 1 || rcv_desc.profile != RCV_PROFILE || rcv_desc.timeout_ms != RCV_TIMEOUT_MS)
        return "payload descriptor version/profile/timeout mismatch";
    if (crc32_fast(0, (const volatile u8 *)&rcv_desc, (u32)((const volatile u8 *)&rcv_desc.desc_crc32 -
                                                            (const volatile u8 *)&rcv_desc)) != rcv_desc.desc_crc32)
        return "payload descriptor CRC mismatch";
    return 0;
}

extern char __image_end[];

/* Embedded zImage: placement, magic, self-described size and CRC-32. Reads only the stage's own image. */
static const char *check_payload(void)
{
    const char *d = check_descriptor();
    if (d)
        return d;
    if (RCV_PROFILE == 1)
        return rcv_desc.payload_kind == 0 ? 0 : "profile R must not carry a payload";
    if (rcv_desc.payload_kind != 1)
        return "no Linux payload in this image";
    u32 a = payload_address(), n = rcv_desc.payload_size;
    if (a & 0xfffu || a < (u32)__image_end || n < 0x1000u || n > 0x00600000u || a + n > STAGE_RAM)
        return "payload placement outside the reviewed memory plan";
    const volatile u32 *z = (const volatile u32 *)a;
    if (z[9] != ZIMAGE_MAGIC)
        return "embedded zImage magic (0x016f2818) not found";
    if (z[10] != 0 || z[11] != n)
        return "embedded zImage start/end fields differ from the descriptor";
    if (crc32_fast(0, (const volatile u8 *)a, n) != rcv_desc.payload_crc32)
        return "embedded zImage CRC-32 differs from the build manifest";
    return 0;
}

/* Architectural and memory conditions of the Linux entry contract, after the stage has run. */
static const char *check_handoff(void)
{
    u32 cpsr = entry_save[15];
    if ((cpsr & 0x1f) != 0x13 || (cpsr & 0x1c0) != 0x1c0 || (cpsr & 0x20))
        return "entry CPSR is not SVC/ARM with A, I and F masked";
    if (entry_save[0] != 0)
        return "entry r0 is not 0";
    int st;
    u32 sctlr = cp15_read(M_CP15_SCTLR, &st);
    if (st != ST_OK || (sctlr & 0x5u))
        return "SCTLR: MMU or D-cache enabled";
    if (sctlr != last_value[M_CP15_SCTLR])
        return "SCTLR changed while the stage ran";
    if (!fdt.valid || fdt.ptr != DTB_ADDRESS || entry_save[2] != DTB_ADDRESS)
        return "device tree at r2 invalid or not at 0x03800000";
    if (fdt.ptr < payload_address() + rcv_desc.payload_size && payload_address() < fdt.ptr + fdt.totalsize)
        return "device tree overlaps the payload";
    if (!fdt.initrd_start || fdt.initrd_start < payload_address() + rcv_desc.payload_size)
        return "initrd missing from /chosen or below the payload end";
    return 0;
}

/* --------------------------------------------------------------------------------------- confirmation */
enum { IN_WAIT_RELEASE, IN_ARMED, IN_PRESSING };
enum { OUT_TIMEOUT = 1, OUT_CONFIRMED, OUT_INPUT_FAILED, OUT_TIMER_FAILED };
static u32 input_events[16];           /* counters shown on screen and recorded: held-at-entry, bounces, ... */
enum { EV_HELD_AT_START, EV_BOUNCE, EV_TOO_LONG, EV_INVALID, EV_PRESSES, EV_SAMPLES, EV_CONFIG_CHANGE, EV_LATE,
       EV_READ_ERROR, EV_UNAVAILABLE };

/* Failure / event classification (rcv-diag-1). Per sample (ring entries) and for the whole confirmation window
 * (rcv_diag.final_class). Diagnostic only: the confirmation decisions below do not read any of it. */
enum { FC_NONE = 0, FC_BUS_UNAVAILABLE, FC_IDENTITY, FC_READ_FAILURE, FC_CONFIG_CHANGE, FC_TIMER_STOPPED,
       FC_TIMER_JUMP, FC_DEADLINE, FC_PRESS_SHORT, FC_PRESS_LONG, FC_ACCEPTED, FC_ITERATION_CAP, FC_COUNT };
static const char *const FC_NAME[FC_COUNT] = {
    "none", "PMIC bus (I2C1) unavailable", "PMIC identity not established", "PMIC read failure",
    "unexpected SYS_CTL2 configuration change", "timer stopped", "timer jumped", "confirmation deadline expired",
    "press rejected: too short", "press rejected: too long", "confirmation accepted",
    "iteration cap reached (time base not trusted)"};

static const char *const FC_SHORT[FC_COUNT] = {"ok", "BUS N/A", "NO PMIC ID", "READ FAIL", "CONFIG CHANGE",
                                               "TIMER STOP", "TIMER JUMP", "deadline", "too short", "too long",
                                               "ACCEPTED", "ITER CAP"};

static const char *fc_name(u32 c)
{
    return c < FC_COUNT ? FC_NAME[c] : "UNKNOWN (diagnostic state inconsistent)";
}

static const char *st_name(u32 st)
{
    static const char *const n[] = {"OK", "UNDEF", "DABORT", "SKIP_GATE", "SKIP_PROF", "TIMEOUT", "NACK",
                                    "INVALID", "SKIP_DEP", "TRUNC", "NOT_RCHD"};
    return st < sizeof(n) / sizeof(n[0]) ? n[st] : "?";
}

/* One power-key sample (28 bytes). RAM only (stage .bss), never written anywhere persistent. */
struct key_sample {
    u32 seq;            /* sample number since the start of the window */
    u32 t0;             /* raw T0 count after the read */
    u32 ms;             /* elapsed window time (ms) when the sample was processed */
    u16 raw;            /* SYS_CTL2 exactly as read (0 when the read failed) */
    u16 ref;            /* configuration reference (raw & CTL2_CONFIG of the first valid sample) */
    u16 cfg;            /* raw & CTL2_CONFIG */
    u16 diff;           /* cfg ^ ref when a reference exists and the read succeeded */
    u8 status;          /* ST_* of the PMIC read */
    u8 flags;           /* bit 0 read ok, 1 sample valid, 2 raw key bit set, 3 reference set, 4 key accepted */
    u8 state_before, state_after;
    u8 invalid_run;     /* consecutive invalid samples after this one */
    u8 klass;           /* FC_* (FC_NONE for an ordinary sample) */
    u16 pending;        /* raw & CTL2_PENDING (reported, never used for a decision) */
};
_Static_assert(sizeof(struct key_sample) == 28, "ring entry layout");
struct key_sample key_ring[RING_N];            /* global: the isolated emulator reads it by symbol */
u32 key_ring_count;                            /* total samples written; slot = count & (RING_N - 1) */
struct rcv_diag {
    u32 final_class, final_status, final_seq;  /* why the window ended */
    u32 last_status, have_raw, last_raw;       /* most recent read status, last successfully read value */
    u32 ref, have_ref, last_diff, diff_or;     /* reference, latest difference, union of every difference */
    u32 ref_tested;                            /* reference under the tested 0x1fff mask (comparison only) */
    u32 pending_initial, pending_rose;         /* pending bits at the first good read, bits seen rising 0 -> 1 */
    u32 legacy_mask_diffs;                     /* samples the tested 0x1fff mask would have rejected */
    u32 press_raw, release_raw, press_ms, press_samples;
};
struct rcv_diag rcv_diag;

static void ring_put(u32 seq, u32 t, int st, u16 raw, u16 ref, bool have_ref, bool read_ok, bool valid, bool key,
                     int before, int after, u32 run, u32 klass)
{
    struct key_sample *e = &key_ring[key_ring_count & (RING_N - 1u)];
    e->seq = seq;
    e->t0 = timer_now();
    e->ms = t;
    e->raw = read_ok ? raw : 0;
    e->ref = ref;
    e->cfg = read_ok ? raw & CTL2_CONFIG : 0;
    e->diff = read_ok && have_ref ? (u16)((raw & CTL2_CONFIG) ^ ref) : 0;
    e->status = (u8)st;
    e->flags = (u8)((read_ok ? 1 : 0) | (valid ? 2 : 0) | (read_ok && (raw & CTL2_KEY) ? 4 : 0) | (have_ref ? 8 : 0) |
                    (key ? 16 : 0));
    e->state_before = (u8)before;
    e->state_after = (u8)after;
    e->invalid_run = (u8)(run > 255 ? 255 : run);
    e->klass = (u8)klass;
    e->pending = read_ok ? raw & CTL2_PENDING : 0;
    key_ring_count++;
}

static void finish(u32 klass, u32 st, u32 seq)
{
    rcv_diag.final_class = klass;
    rcv_diag.final_status = st;
    rcv_diag.final_seq = seq;
}

static void draw_diag_lines(void)
{
    char *p = fmt_str(line, "samples ");
    p = fmt_dec(p, input_events[EV_SAMPLES]);
    p = fmt_str(p, "  bounces ");
    p = fmt_dec(p, input_events[EV_BOUNCE]);
    p = fmt_str(p, "  too long ");
    p = fmt_dec(p, input_events[EV_TOO_LONG]);
    p = fmt_str(p, "  invalid ");
    p = fmt_dec(p, input_events[EV_INVALID]);
    p = fmt_str(p, " = read err ");
    p = fmt_dec(p, input_events[EV_READ_ERROR] + input_events[EV_UNAVAILABLE]);
    p = fmt_str(p, " + cfg chg ");
    fmt_dec(p, input_events[EV_CONFIG_CHANGE]);
    con_line(24, line, C_GREY);
    p = fmt_str(line, "CTL2 ");
    p = rcv_diag.have_raw ? fmt_hex(p, rcv_diag.last_raw, 4) : fmt_str(p, "----");
    p = fmt_str(p, " read ");
    p = fmt_str(p, st_name(rcv_diag.last_status));
    p = fmt_str(p, " key ");
    p = fmt_str(p, rcv_diag.have_raw && (rcv_diag.last_raw & CTL2_KEY) ? "DOWN" : "up");
    p = fmt_str(p, "  ref ");
    p = rcv_diag.have_ref ? fmt_hex(p, rcv_diag.ref, 4) : fmt_str(p, "----");
    p = fmt_str(p, " diff ");
    p = fmt_hex(p, rcv_diag.last_diff, 4);
    p = fmt_str(p, "  pend ");
    p = fmt_hex(p, rcv_diag.have_raw ? rcv_diag.last_raw & CTL2_PENDING : 0, 4);
    p = fmt_str(p, "  run ");
    p = fmt_dec(p, key_ring_count ? key_ring[(key_ring_count - 1u) & (RING_N - 1u)].invalid_run : 0);
    fmt_str(p, "/5");
    con_line(25, line, rcv_diag.last_diff || rcv_diag.last_status ? C_ORANGE : C_GREY);
}

static void draw_countdown(u32 remaining_s, int state, bool key)
{
    char *p = fmt_dec(line, remaining_s);
    fmt_str(p, " s ");
    fb_rect(40, 300, 300, 64, C_BLACK);
    fb_text(40, 300, line, remaining_s <= 3 ? C_ORANGE : C_WHITE, C_BLACK, 8, 8);
    const char *s = state == IN_WAIT_RELEASE ? (key ? "POWER key HELD - release it first (not armed)"
                                                    : "POWER key released - arming...")
                  : state == IN_ARMED ? "ARMED: press POWER briefly once to confirm"
                  : "POWER key pressed - release it to confirm";
    con_line(23, s, state == IN_ARMED ? C_GREEN : C_YELLOW);
    draw_diag_lines();
}

/* Up to `rows` most recent ring entries as text rows starting at `row0` (oldest first). Indices are masked, so an
 * inconsistent count can only select wrong entries, never memory outside the ring. */
static void draw_ring(int row0, int rows)
{
    con_line(row0 - 1, " seq     ms read     CTL2 diff pend  key   st  run class", C_CYAN);
    u32 n = key_ring_count;
    u32 avail = n < RING_N ? n : RING_N;
    u32 show = avail < (u32)rows ? avail : (u32)rows;
    static const char st_c[] = "WAP";
    for (u32 i = 0; i < show; i++) {
        const struct key_sample *e = &key_ring[(n - show + i) & (RING_N - 1u)];
        char *p = line;
        u32 seq = e->seq % 10000u;
        for (u32 d = 1000; d > 1 && seq < d; d /= 10)
            *p++ = ' ';
        p = fmt_dec(p, seq);
        *p++ = ' ';
        u32 ms = e->ms % 1000000u;
        for (u32 d = 100000; d > 1 && ms < d; d /= 10)
            *p++ = ' ';
        p = fmt_dec(p, ms);
        *p++ = ' ';
        const char *sn = st_name(e->status);
        p = fmt_str(p, sn);
        u32 len = 0;
        while (sn[len]) len++;
        for (; len < 9; len++)
            *p++ = ' ';
        p = fmt_hex(p, e->raw, 4);
        *p++ = ' ';
        p = fmt_hex(p, e->diff, 4);
        *p++ = ' ';
        p = fmt_hex(p, e->pending, 4);
        p = fmt_str(p, e->flags & 4 ? "  DOWN " : "  up   ");
        *p++ = e->state_before < 3 ? st_c[e->state_before] : '?';
        *p++ = '>';
        *p++ = e->state_after < 3 ? st_c[e->state_after] : '?';
        p = fmt_str(p, "  ");
        p = fmt_dec(p, e->invalid_run);
        p = fmt_str(p, e->invalid_run < 10 ? "   " : "  ");
        const char *c = e->klass == FC_NONE ? (e->flags & 2 ? "ok" : "INVALID")
                      : e->klass < FC_COUNT ? FC_SHORT[e->klass] : "UNKNOWN";
        u32 room = (u32)(line + 79 - p);
        for (u32 k = 0; c[k] && k < room; k++)
            *p++ = c[k];
        *p = 0;
        con_line(row0 + (int)i, line, e->flags & 2 ? C_WHITE : C_ORANGE);
    }
}

/* Software-triggered failure of the confirmation window: confirmation is already over (the loop has returned),
 * nothing can re-arm it, and this function makes no hardware access other than T0 reads (tb_wait) and
 * framebuffer stores. The hold is bounded by tb_wait's own iteration cap and is skipped when the time base is
 * not trusted (timer failures go straight to the existing power-down). Never returns to the confirmation loop. */
static void failure_screen(u32 hold_ms)
{
    con_status("CONFIRMATION FAILED - INPUT DISABLED - Linux NOT started - power-off follows", C_RED);
    con_clear_body();
    fb_text(16, 32, "INPUT FAILURE", C_RED, C_BLACK, 3, 3);
    char *p = fmt_str(line, DIAG_FORMAT);
    p = fmt_str(p, "  recovery build ");
    p = fmt_str(p, BUILD_ID);
    p = fmt_str(p, "  profile ");
    fmt_str(p, PROFILE_NAME[RCV_PROFILE]);
    con_line(3, line, C_GREY);
    p = fmt_str(line, "REASON: ");
    fmt_str(p, fc_name(rcv_diag.final_class));
    con_line(4, line, C_YELLOW);
    p = fmt_str(line, "last read ");
    p = fmt_str(p, st_name(rcv_diag.final_status));
    p = fmt_str(p, " at sample ");
    p = fmt_dec(p, rcv_diag.final_seq);
    p = fmt_str(p, "  last good CTL2 ");
    p = rcv_diag.have_raw ? fmt_hex(p, rcv_diag.last_raw, 4) : fmt_str(p, "----");
    p = fmt_str(p, "  ref ");
    p = rcv_diag.have_ref ? fmt_hex(p, rcv_diag.ref, 4) : fmt_str(p, "----");
    p = fmt_str(p, "  diff ");
    p = fmt_hex(p, rcv_diag.last_diff, 4);
    p = fmt_str(p, " (all ");
    p = fmt_hex(p, rcv_diag.diff_or, 4);
    fmt_str(p, ")");
    con_line(5, line, C_WHITE);
    p = fmt_str(line, "samples ");
    p = fmt_dec(p, input_events[EV_SAMPLES]);
    p = fmt_str(p, "  read err ");
    p = fmt_dec(p, input_events[EV_READ_ERROR]);
    p = fmt_str(p, "  unavailable ");
    p = fmt_dec(p, input_events[EV_UNAVAILABLE]);
    p = fmt_str(p, "  cfg chg ");
    p = fmt_dec(p, input_events[EV_CONFIG_CHANGE]);
    p = fmt_str(p, "  pend start ");
    p = fmt_hex(p, rcv_diag.pending_initial, 4);
    p = fmt_str(p, " rose ");
    fmt_hex(p, rcv_diag.pending_rose, 4);
    con_line(6, line, C_WHITE);
    draw_ring(8, 16);
    con_line(25, "Photograph this screen. Then: no action needed - the stage powers off once.", C_YELLOW);
    con_line(26, "EXPERIMENTAL - NOT APPROVED FOR PHYSICAL EXECUTION WITHOUT OWNER APPROVAL", C_ORANGE);
    if (hold_ms && tb_fault == TB_OK)
        tb_wait(hold_ms);
}

static int wait_for_confirmation(void)
{
    int state = IN_WAIT_RELEASE;
    u32 start = tb_ms, released_since = 0, press_start = 0, press_samples = 0, invalid_run = 0;
    bool released_known = false;
    u16 config = 0;
    bool have_config = false;
    u32 shown = 0xffffffffu, shown_events = 0xffffffffu, shown_raw = 0xffffffffu, shown_status = 0xffffffffu;
    int last_state = -1;
    bool last_key = false;
    u32 max_iter = (RCV_TIMEOUT_MS / POLL_MS) * 8u + 1000u;
    if (!pmic_bus_ready() || !pmic_identified()) {          /* bus not ready or not the identified PMIC */
        input_events[EV_INVALID]++;
        input_events[EV_UNAVAILABLE]++;
        finish(pmic_bus_ready() ? FC_IDENTITY : FC_BUS_UNAVAILABLE, pmic_bus_ready() ? ST_SKIP_DEPENDENCY
                                                                                     : ST_SKIP_GATE, 0);
        return OUT_INPUT_FAILED;
    }
    for (u32 it = 0; it < max_iter; it++) {
        if (tb_sample() != TB_OK) {
            finish(tb_fault == TB_JUMP ? FC_TIMER_JUMP : FC_TIMER_STOPPED, ST_OK, it);
            return OUT_TIMER_FAILED;
        }
        u32 t = tb_ms - start;
        if (t >= RCV_TIMEOUT_MS) {                /* the deadline wins over any input arriving at the same time */
            if (state == IN_PRESSING)
                input_events[EV_LATE]++;
            finish(FC_DEADLINE, rcv_diag.last_status, it);
            return OUT_TIMEOUT;
        }
        int before = state;
        u32 klass = FC_NONE;
        u16 v = 0;
        int st = read_ctl2(&v);
        input_events[EV_SAMPLES]++;
        rcv_diag.last_status = (u32)st;
        bool read_ok = st == ST_OK;
        bool valid = read_ok;
        if (read_ok) {
            if (!rcv_diag.have_raw)
                rcv_diag.pending_initial = v & CTL2_PENDING;
            else
                rcv_diag.pending_rose |= (v & ~rcv_diag.last_raw) & CTL2_PENDING;
            rcv_diag.have_raw = 1;
            rcv_diag.last_raw = v;
        } else {
            klass = st == ST_SKIP_GATE ? FC_BUS_UNAVAILABLE : st == ST_SKIP_DEPENDENCY ? FC_IDENTITY : FC_READ_FAILURE;
            input_events[st == ST_SKIP_GATE || st == ST_SKIP_DEPENDENCY ? EV_UNAVAILABLE : EV_READ_ERROR]++;
        }
        if (valid && have_config) {
            u16 d = (u16)((v & CTL2_CONFIG) ^ config);
            rcv_diag.last_diff = d;
            rcv_diag.diff_or |= d;
            if (((v ^ rcv_diag.ref_tested) & CTL2_CONFIG_TESTED) != 0)
                rcv_diag.legacy_mask_diffs++;
            if (d) {
                valid = false;
                klass = FC_CONFIG_CHANGE;
                input_events[EV_CONFIG_CHANGE]++;
            }
        }
        if (valid && !have_config) {
            config = v & CTL2_CONFIG;
            have_config = true;
            rcv_diag.ref = config;
            rcv_diag.ref_tested = v & CTL2_CONFIG_TESTED;
            rcv_diag.have_ref = 1;
        }
        bool key = valid && (v & CTL2_KEY);
        if (!valid) {
            input_events[EV_INVALID]++;
            if (++invalid_run >= INVALID_LIMIT) {
                ring_put(it, t, st, v, config, have_config, read_ok, false, false, before, state, invalid_run, klass);
                finish(klass, (u32)st, it);
                return OUT_INPUT_FAILED;
            }
            state = IN_WAIT_RELEASE;              /* an unreadable sample breaks any arming or press in progress */
            released_known = false;
        } else {
            invalid_run = 0;
            if (it == 0 && key)
                input_events[EV_HELD_AT_START]++;
            switch (state) {
            case IN_WAIT_RELEASE:
                if (key) {
                    released_known = false;
                } else if (!released_known) {
                    released_known = true;
                    released_since = t;
                } else if (t - released_since >= RELEASE_ARM_MS) {
                    state = IN_ARMED;
                }
                break;
            case IN_ARMED:
                if (key) {
                    state = IN_PRESSING;
                    press_start = t;
                    press_samples = 1;
                    rcv_diag.press_raw = v;
                }
                break;
            case IN_PRESSING:
                if (key) {
                    press_samples++;
                    if (t - press_start > PRESS_MAX_MS) {
                        input_events[EV_TOO_LONG]++;
                        klass = FC_PRESS_LONG;
                        state = IN_WAIT_RELEASE;  /* held: never a confirmation; a fresh release is required */
                        released_known = false;
                    }
                } else if (t - press_start >= PRESS_MIN_MS && press_samples >= PRESS_MIN_SAMPLES) {
                    input_events[EV_PRESSES]++;
                    rcv_diag.release_raw = v;
                    rcv_diag.press_ms = t - press_start;
                    rcv_diag.press_samples = press_samples;
                    ring_put(it, t, st, v, config, have_config, read_ok, valid, key, before, state, invalid_run,
                             FC_ACCEPTED);
                    finish(FC_ACCEPTED, (u32)st, it);
                    return OUT_CONFIRMED;          /* a complete, bounded press-and-release before the deadline */
                } else {
                    input_events[EV_BOUNCE]++;     /* too short: contact bounce or glitch; stay armed */
                    klass = FC_PRESS_SHORT;
                    state = IN_ARMED;
                }
                break;
            }
        }
        ring_put(it, t, st, v, config, have_config, read_ok, valid, key, before, state, invalid_run, klass);
        u32 remaining = (RCV_TIMEOUT_MS - t + 999u) / 1000u;
        u32 events = input_events[EV_INVALID] + input_events[EV_BOUNCE] * 7u + input_events[EV_TOO_LONG] * 131u;
        u32 raw_now = rcv_diag.have_raw ? rcv_diag.last_raw : 0x10000u;
        if (remaining != shown || state != last_state || key != last_key) {
            draw_countdown(remaining, state, key);
            shown = remaining;
            last_state = state;
            last_key = key;
            shown_events = events;
            shown_raw = raw_now;
            shown_status = (u32)st;
        } else if (events != shown_events || raw_now != shown_raw || (u32)st != shown_status) {
            draw_diag_lines();                    /* two text rows only: the countdown and state are unchanged */
            shown_events = events;
            shown_raw = raw_now;
            shown_status = (u32)st;
        }
        if (tb_wait(POLL_MS) != TB_OK) {
            finish(tb_fault == TB_JUMP ? FC_TIMER_JUMP : FC_TIMER_STOPPED, ST_OK, it);
            return OUT_TIMER_FAILED;
        }
    }
    finish(FC_ITERATION_CAP, ST_OK, max_iter);
    return OUT_TIMER_FAILED;                      /* iteration cap: the counter cannot be trusted */
}

/* --------------------------------------------------------------- termination observation (rcv-diag-2) */
/* PR #12 part 4 corrective phase 2. After the first control run of r3-4fab1e8c876d1 stopped with "SYS_CTL3
 * write/verify failed" (42A0>42A0: the write reported success and the read-back returned the original value), the
 * termination path records, for every PMIC transfer it makes, what the controller reported. Observation never
 * changes a decision: power_down() below makes the same gated, ordered, single-attempt calls as before
 * (pmic_write_verified for SYS_CTL0, SYS_CTL3, SYS_CTL1) and stops before EN_S1 on any failure. RAM only. */
#define I2C1_CTL_A       0xb0174000u
#define I2C1_STAT_A      0xb0174008u
#define I2C1_TXDAT_A     0xb0174010u
#define I2C1_RXDAT_A     0xb0174014u
#define I2C1_CMD_A       0xb0174018u
#define I2C1_FIFOCTL_A   0xb017401cu
#define I2C1_FIFOSTAT_A  0xb0174020u
#define I2C_CMD_EXEC     0x8000u       /* self-clears when the command list has executed (OBS-003: CMD 0x0f35) */
#define I2C_STAT_BBB     0x0040u       /* bus busy (vendor kernel owl I2C header, mainline i2c-owl.c) */
#define XFER_N           40u
#define OBS_NONE         0xffffffffu   /* value never observed */
#define OBS_FAULT        0xfffffffeu   /* observation read faulted */
/* Shortest physically possible duration of a stock PMIC transfer, for SCL <= 1 MHz (I2C Fast-mode Plus, above any
 * divider U-Boot sets): write = START + 4 x 9 bits + STOP (>= 37 us), read = START + 2 x 9 + RESTART + 3 x 9 + STOP
 * (>= 47 us). A completion indication seen sooner cannot belong to this transfer. T0 nominal 24 MHz. */
#define MIN_WRITE_TICKS  (36u * 24u)
#define MIN_READ_TICKS   (46u * 24u)

enum { XO_OPEN = 0, XO_OK, XO_NACK, XO_ABORT, XO_TIMEOUT };
struct xfer {
    u8 kind;            /* 'R' or 'W' (from the command word), '?' otherwise */
    u8 reg;             /* register index (second byte queued) */
    u8 outcome;         /* XO_*: from the poll that ended the transfer (XO_TIMEOUT: none did) */
    u8 recovered;       /* the transport's error path ran (FIFOSTAT/FIFOCTL writes) */
    u16 data;           /* W: data queued; R: bytes read from RXDAT */
    u16 polls;          /* FIFOSTAT reads up to and including the deciding one */
    u32 cmd;            /* command word written */
    u32 fs_first;       /* first FIFOSTAT read after the command */
    u32 fs_last;        /* deciding (or last) FIFOSTAT read */
    u32 cmd_rb;         /* the transport's own CMD read-back after the command (write path only) */
    u32 cmd_done;       /* CMD read immediately after the deciding poll (EXEC still set = not finished) */
    u32 stat_done;      /* STAT read immediately after the deciding poll (BBB = bus still busy) */
    u32 t_cmd, t_done;  /* T0 after the command write / after the deciding poll */
    u8 tx_n, rx_n, pad[2];
};
_Static_assert(sizeof(struct xfer) == 44, "xfer layout");
struct xfer term_xfer[XFER_N];       /* global: the isolated emulator reads it by symbol */
u32 term_xfer_count, term_xfer_dropped;
static bool obs_on;
static struct xfer *obs_cur;
static u8 obs_tx[8];
static u32 obs_txn;

u32 rcv_obs_probe_read32(u32 address);
void rcv_obs_i2c_write32(u32 address, u32 value);

/* An observation read or timestamp must not disturb the fault state the transport is about to test. */
static u32 obs_time(void)
{
    struct probe_fault saved = {probe_fault.kind, probe_fault.pc, probe_fault.fsr, probe_fault.far};
    u32 t = timer_now();
    probe_fault.kind = saved.kind; probe_fault.pc = saved.pc; probe_fault.fsr = saved.fsr; probe_fault.far = saved.far;
    return t;
}

static u32 obs_read(u32 a)
{
    struct probe_fault saved = {probe_fault.kind, probe_fault.pc, probe_fault.fsr, probe_fault.far};
    probe_fault.kind = 0;
    u32 v = probe_read32(a);
    if (probe_fault.kind)
        v = OBS_FAULT;
    probe_fault.kind = saved.kind; probe_fault.pc = saved.pc; probe_fault.fsr = saved.fsr; probe_fault.far = saved.far;
    return v;
}

static void obs_close(void)
{
    if (obs_cur && obs_cur->outcome == XO_OPEN)
        obs_cur->outcome = XO_TIMEOUT;     /* no FIFOSTAT poll ended it (transport timeout or iteration cap) */
    obs_cur = 0;
}

void rcv_obs_i2c_write32(u32 address, u32 value)
{
    if (obs_on) {
        if (address == I2C1_CTL_A) {        /* every stock transfer starts with CTL = 0x80 */
            obs_close();
            obs_txn = 0;
        } else if (address == I2C1_TXDAT_A) {
            if (obs_txn < sizeof(obs_tx))
                obs_tx[obs_txn] = (u8)value;
            obs_txn++;
        } else if ((address == I2C1_FIFOSTAT_A || address == I2C1_FIFOCTL_A) && obs_cur) {
            obs_cur->recovered = 1;
        }
    }
    i2c_write32(address, value);
    if (obs_on && address == I2C1_CMD_A) {
        if (term_xfer_count >= XFER_N) {
            term_xfer_dropped++;
            obs_cur = 0;
            return;
        }
        struct xfer *x = &term_xfer[term_xfer_count++];
        memset(x, 0, sizeof(*x));
        x->cmd = value;
        x->kind = value == 0x8d05u ? 'W' : value == 0x8f35u ? 'R' : '?';
        x->reg = obs_txn > 1 ? obs_tx[1] : 0xff;
        x->tx_n = (u8)(obs_txn > 255 ? 255 : obs_txn);
        if (x->kind == 'W' && obs_txn >= 4)
            x->data = (u16)(obs_tx[2] << 8 | obs_tx[3]);
        x->fs_first = x->fs_last = x->cmd_rb = x->cmd_done = x->stat_done = OBS_NONE;
        x->t_cmd = obs_time();
        obs_cur = x;
    }
}

u32 rcv_obs_probe_read32(u32 address)
{
    u32 v = probe_read32(address);
    if (!obs_on || !obs_cur)
        return v;
    struct xfer *x = obs_cur;
    bool fault = probe_fault.kind != 0;
    if (address == I2C1_FIFOSTAT_A && x->outcome == XO_OPEN) {
        if (fault) {
            x->outcome = XO_ABORT;
            x->t_done = obs_time();
            return v;
        }
        if (!x->polls)
            x->fs_first = v;
        if (x->polls < 0xffffu)
            x->polls++;
        x->fs_last = v;
        if (v & 3u) {                       /* the transport tests RNB first, then CECB: the same decision */
            x->outcome = v & 2u ? XO_NACK : XO_OK;
            x->t_done = obs_time();
            x->cmd_done = obs_read(I2C1_CMD_A);
            x->stat_done = obs_read(I2C1_STAT_A);
        }
    } else if (address == I2C1_CMD_A && x->cmd_rb == OBS_NONE && x->outcome == XO_OPEN) {
        x->cmd_rb = fault ? OBS_FAULT : v;
    } else if (address == I2C1_RXDAT_A) {
        if (x->rx_n < 2)
            x->data = (u16)(x->data << 8 | (v & 0xffu));
        x->rx_n++;
    }
    return v;
}

/* Termination record: one entry per reviewed operation, the prerequisites, and the read-only window. */
enum { OPR_NOT_REACHED = 0, OPR_VERIFIED, OPR_ALREADY_SET, OPR_ISSUED, OPR_STILL_RUNNING, OPR_READ_FAIL,
       OPR_WRITE_FAIL, OPR_READBACK_FAIL, OPR_UNCHANGED, OPR_MASKED_WRONG, OPR_OTHER_BITS, OPR_INCONSISTENT,
       OPR_COUNT };
static const char *const OPR_NAME[OPR_COUNT] = {
    "NOT ATTEMPTED", "verified", "already set (no write)", "issued (no read-back)", "ISSUED, POWER STAYED ON",
    "INITIAL READ FAILED", "WRITE FAILED", "READ-BACK FAILED", "MISMATCH: UNCHANGED", "MISMATCH: MASKED BITS",
    "MISMATCH: OTHER BITS", "RECORD INCONSISTENT"};
enum { PRE_OK = 0, PRE_BUS, PRE_IDENTITY, PRE_EN_S1, PRE_WAKE };
enum { WIN_NONE = 0, WIN_PERSISTENT, WIN_BECAME_TARGET, WIN_TARGET_AT_FIRST, WIN_UNSTABLE, WIN_READ_ERRORS,
       WIN_TIMER, WIN_NO_TIMER, WIN_COUNT };
static const char *const WIN_NAME[WIN_COUNT] = {
    "not run", "UNCHANGED throughout (write not applied)", "BECAME TARGET LATER (delayed visibility)",
    "TARGET AT FIRST RE-READ (immediate read-back stale or late)", "VALUES CHANGED (unstable)",
    "READ ERRORS during window", "STOPPED: time base fault", "SKIPPED: no verified time base"};
#define WIN_N 8u
static const u16 WIN_MS[WIN_N] = {1, 2, 5, 10, 20, 50, 100, 200};

struct term_op {
    u8 reg, result, st, write_needed;
    u8 x_first, x_count, have_before, have_after;
    u16 mask, target, before, want, after, pad;
};
struct term_record {
    u32 started;                         /* 1 once power_down() began the PMIC sequence */
    u32 prereq;                          /* PRE_* */
    u16 saddr, ctl1, ctl0, pad0;
    u8 st_saddr, st_ctl1, st_ctl0, failed_op;   /* failed_op: 0 none, 1..3 */
    struct term_op op[3];
    u8 win_reg, win_n, win_class, win_read_errors;
    u16 win_val[WIN_N];
    u8 win_st[WIN_N];
    u16 win_ms[WIN_N];
    u16 post_ctl1, post_ctl0;
    u8 post_st1, post_st0, post_done, pad1;
    u32 t_start, t_end;
    /* starting state read once before the countdown (shown on the countdown screen) */
    u16 start_ctl0, start_ctl1, start_ctl3, pad2;
    u8 start_st0, start_st1, start_st3, start_done;
};
struct term_record term_rec;             /* global: the isolated emulator reads it by symbol */
_Static_assert(sizeof(struct term_op) == 20, "term_op layout (emulate.py TERM_OP)");
_Static_assert(sizeof(struct term_record) == 152, "term_record layout (emulate.py read_termination)");

/* Starting state (rcv-diag-2): SYS_CTL0/1/3 read once after the identity check, before the countdown. Reviewed
 * read-only registers that the power-down reads anyway; shown so that a run that powers off normally still leaves
 * its starting values on video. */
static void read_start_state(void)
{
    if (!pmic_bus_ready() || !pmic_identified())
        return;
    term_rec.start_st0 = (u8)pmic_read(0x00, &term_rec.start_ctl0);
    term_rec.start_st1 = (u8)pmic_read(0x01, &term_rec.start_ctl1);
    term_rec.start_st3 = (u8)pmic_read(0x03, &term_rec.start_ctl3);
    term_rec.start_done = 1;
}

static char *fmt_reg(char *p, u8 st, u16 v)
{
    return st == ST_OK ? fmt_hex(p, v, 4) : fmt_str(p, st == ST_NACK ? "NACK" : st == ST_TIMEOUT ? "TOUT" : "ERR ");
}

static void draw_start_state(int row)
{
    char *p = fmt_str(line, "PMIC at start: SYS_CTL0 ");
    if (!term_rec.start_done) {
        con_line(row, "PMIC at start: not read (bus or identity not available)", C_GREY);
        return;
    }
    p = fmt_reg(p, term_rec.start_st0, term_rec.start_ctl0);
    p = fmt_str(p, "  SYS_CTL1 ");
    p = fmt_reg(p, term_rec.start_st1, term_rec.start_ctl1);
    p = fmt_str(p, "  SYS_CTL3 ");
    p = fmt_reg(p, term_rec.start_st3, term_rec.start_ctl3);
    fmt_str(p, "  (read once)");
    con_line(row, line, C_GREY);
}

/* The transfers of one operation: initial read, write (if any), read-back (if any). */
struct op_x { const struct xfer *r0, *w, *rb; };
static struct op_x op_xfers(const struct term_op *o)
{
    struct op_x r = {0, 0, 0};
    for (u32 i = 0; i < o->x_count && o->x_first + i < term_xfer_count; i++) {
        const struct xfer *x = &term_xfer[o->x_first + i];
        if (x->reg != o->reg)
            continue;
        if (x->kind == 'W' && !r.w)
            r.w = x;
        else if (x->kind == 'R' && !r.r0 && !r.w)
            r.r0 = x;
        else if (x->kind == 'R' && !r.rb)
            r.rb = x;
    }
    return r;
}

/* Classify one operation from pmic_write_verified's status and the transfers it made. A value is marked present
 * only when a successful transfer returned it; nothing is inferred for a step that was not reached. */
static void classify_op(struct term_op *o, int st, u16 before, u16 after)
{
    struct op_x x = op_xfers(o);
    o->st = (u8)st;
    o->have_before = x.r0 && x.r0->outcome == XO_OK && st != ST_SKIP_GATE;
    o->before = o->have_before ? before : 0;
    o->want = (u16)((o->before & ~o->mask) | (o->target & o->mask));
    o->write_needed = o->have_before && o->want != o->before;
    o->have_after = (st == ST_OK && o->reg != 0x01) || st == ST_INVALID;
    o->after = o->have_after ? after : 0;
    if (st == ST_OK)
        o->result = o->reg == 0x01 ? OPR_ISSUED : x.w ? OPR_VERIFIED : OPR_ALREADY_SET;
    else if (!o->have_before)
        o->result = OPR_READ_FAIL;
    else if (x.w && x.w->outcome != XO_OK)
        o->result = OPR_WRITE_FAIL;
    else if (st != ST_INVALID)
        o->result = x.rb ? OPR_READBACK_FAIL : OPR_INCONSISTENT;
    else if ((o->after ^ o->want) & o->mask)
        o->result = o->after == o->before ? OPR_UNCHANGED : OPR_MASKED_WRONG;
    else
        o->result = OPR_OTHER_BITS;
}

static int run_op(int k, u8 reg, u16 mask, u16 target)
{
    struct term_op *o = &term_rec.op[k];
    u16 before = 0, after = 0;
    o->reg = reg;
    o->mask = mask;
    o->target = target;
    o->x_first = (u8)term_xfer_count;
    int st = pmic_write_verified(reg, mask, target, &before, &after);
    obs_close();
    o->x_count = (u8)(term_xfer_count - o->x_first);
    classify_op(o, st, before, after);
    return st;
}

/* Bounded, read-only observation after a failed SYS_CTL0/SYS_CTL3 operation: the same register re-read at fixed
 * offsets (1..200 ms), then SYS_CTL1 and SYS_CTL0 once. No write, no retry, no decision depends on it: the
 * sequence has already stopped before EN_S1. Needs the verified time base (no unverified spin timing). */
static void observe_after_failure(const struct term_op *o)
{
    term_rec.win_reg = o->reg;
    if (tb_fault != TB_OK) {
        term_rec.win_class = WIN_NO_TIMER;
        return;
    }
    u32 start = tb_ms;
    u32 n = 0, unchanged = 0, target = 0, errors = 0, first_target = 0;
    bool timer = false;
    for (; n < WIN_N; n++) {
        u32 now = tb_ms - start;
        if (now < WIN_MS[n] && tb_wait(WIN_MS[n] - now) != TB_OK) {
            timer = true;
            break;
        }
        u16 v = 0;
        int st = pmic_read(o->reg, &v);
        obs_close();
        term_rec.win_st[n] = (u8)st;
        term_rec.win_val[n] = st == ST_OK ? v : 0;
        term_rec.win_ms[n] = (u16)(tb_ms - start > 0xffffu ? 0xffffu : tb_ms - start);
        if (st != ST_OK) {
            errors++;
            continue;
        }
        if (o->have_before && v == o->before)
            unchanged++;
        if (v == o->want) {
            if (!target)
                first_target = n - errors;      /* index among the successful re-reads */
            target++;
        }
    }
    term_rec.win_n = (u8)n;
    term_rec.win_read_errors = (u8)errors;
    if (!timer) {
        term_rec.post_st1 = (u8)pmic_read(0x01, &term_rec.post_ctl1);
        term_rec.post_st0 = (u8)pmic_read(0x00, &term_rec.post_ctl0);
        obs_close();
        term_rec.post_done = 1;
    }
    u32 good = n - errors;
    /* BECAME_TARGET: every good sample before the first target value equals the original, every one from it on
     * equals the target. */
    bool became = target && first_target > 0 && unchanged == first_target && target == good - first_target;
    term_rec.win_class = timer ? WIN_TIMER
                       : errors ? WIN_READ_ERRORS
                       : !good ? WIN_READ_ERRORS
                       : unchanged == good ? WIN_PERSISTENT
                       : target == good ? WIN_TARGET_AT_FIRST
                       : became ? WIN_BECAME_TARGET
                       : WIN_UNSTABLE;
}

static const char *const OP_NAME[3] = {"CTL0", "CTL3", "CTL1"};
static const char *const XO_NAME[] = {"open", "OK", "NACK", "ABORT", "TIMEOUT"};

static char *pad_to(char *p, char *start, u32 col)
{
    while ((u32)(p - start) < col)
        *p++ = ' ';
    return p;
}

static const char *xo_name(const struct xfer *x)
{
    return !x ? "--" : x->outcome < 5 ? XO_NAME[x->outcome] : "?";
}

static void draw_op_row(int row, int k)
{
    const struct term_op *o = &term_rec.op[k];
    static const u16 reg[3] = {0x00, 0x03, 0x01};
    char *p = line;
    *p++ = (char)('1' + k);
    *p++ = ' ';
    p = fmt_str(p, OP_NAME[k]);
    p = fmt_str(p, " ");
    if (o->result == OPR_NOT_REACHED) {
        p = fmt_str(p, "reg ");
        p = fmt_hex(p, reg[k], 2);
        fmt_str(p, "  ---- NOT ATTEMPTED: no transfer was made ----");
        con_line(row, line, C_GREY);
        return;
    }
    p = fmt_hex(p, o->mask, 4); *p++ = ' ';
    p = fmt_hex(p, o->target, 4); *p++ = ' ';
    p = o->have_before ? fmt_hex(p, o->before, 4) : fmt_str(p, "----"); *p++ = ' ';
    p = o->have_before ? fmt_hex(p, o->want, 4) : fmt_str(p, "----"); *p++ = ' ';
    p = o->have_after ? fmt_hex(p, o->after, 4) : fmt_str(p, o->reg == 0x01 ? "n/a " : "----"); *p++ = ' ';
    struct op_x x = op_xfers(o);
    char *s = p;
    p = fmt_str(p, xo_name(x.r0));
    p = pad_to(p, s, 5);
    s = p;
    p = fmt_str(p, x.w ? xo_name(x.w) : o->have_before && !o->write_needed ? "skip" : "--");
    p = pad_to(p, s, 5);
    s = p;
    p = fmt_str(p, o->reg == 0x01 ? "none" : xo_name(x.rb));
    p = pad_to(p, s, 5);
    fmt_str(p, OPR_NAME[o->result < OPR_COUNT ? o->result : OPR_INCONSISTENT]);
    bool bad = o->result != OPR_VERIFIED && o->result != OPR_ALREADY_SET && o->result != OPR_ISSUED;
    con_line(row, line, bad ? C_YELLOW : C_WHITE);
}

static void draw_xfer_row(int row, const struct xfer *x)
{
    char *p = line;
    *p++ = (char)x->kind;
    *p++ = ' ';
    p = fmt_hex(p, x->reg, 2);
    *p++ = ' ';
    p = x->kind == 'W' || x->rx_n >= 2 ? fmt_hex(p, x->data, 4) : fmt_str(p, "----");
    *p++ = ' ';
    char *s = p;
    p = fmt_str(p, xo_name(x));
    p = pad_to(p, s, 8);
    s = p;
    p = fmt_dec(p, x->polls);
    p = pad_to(p, s, 5);
    p = x->fs_first == OBS_NONE ? fmt_str(p, "------") : fmt_hex(p, x->fs_first, 6);
    *p++ = '>';
    p = x->fs_last == OBS_NONE ? fmt_str(p, "------") : fmt_hex(p, x->fs_last, 6);
    *p++ = ' ';
    p = x->cmd_rb == OBS_NONE ? fmt_str(p, "----") : fmt_hex(p, x->cmd_rb, 4);
    *p++ = ' ';
    p = x->cmd_done == OBS_NONE ? fmt_str(p, "----") : fmt_hex(p, x->cmd_done, 4);
    *p++ = '/';
    p = x->stat_done == OBS_NONE ? fmt_str(p, "----") : fmt_hex(p, x->stat_done, 4);
    *p++ = ' ';
    u32 dt = x->t_done - x->t_cmd;
    bool timed = x->outcome != XO_OPEN && x->outcome != XO_TIMEOUT && timer_source == 1;
    s = p;
    if (timed)
        p = fmt_dec(p, dt / 24u);
    else
        p = fmt_str(p, "-");
    p = fmt_str(p, "us");
    p = pad_to(p, s, 8);
    if (x->recovered)
        p = fmt_str(p, " RCV");
    if (timed && x->outcome == XO_OK && dt < (x->kind == 'W' ? MIN_WRITE_TICKS : MIN_READ_TICKS))
        p = fmt_str(p, " EARLY");
    if (x->outcome == XO_OK && x->cmd_done != OBS_NONE && x->cmd_done != OBS_FAULT && (x->cmd_done & I2C_CMD_EXEC))
        p = fmt_str(p, " EXEC");
    if (x->outcome == XO_OK && x->stat_done != OBS_NONE && x->stat_done != OBS_FAULT &&
        (x->stat_done & I2C_STAT_BBB))
        p = fmt_str(p, " BUSY");
    if (x->polls == 1 && x->outcome == XO_OK)
        p = fmt_str(p, " P1");
    *p = 0;
    con_line(row, line, C_WHITE);
}

static bool xfer_anomaly(const struct xfer *x)
{
    if (!x || x->outcome != XO_OK)
        return false;
    u32 dt = x->t_done - x->t_cmd;
    return (timer_source == 1 && dt < (x->kind == 'W' ? MIN_WRITE_TICKS : MIN_READ_TICKS)) ||
           (x->cmd_done != OBS_NONE && x->cmd_done != OBS_FAULT && (x->cmd_done & I2C_CMD_EXEC)) ||
           (x->stat_done != OBS_NONE && x->stat_done != OBS_FAULT && (x->stat_done & I2C_STAT_BBB));
}

static const char *const REG_NAME[3] = {"SYS_CTL0", "SYS_CTL3", "SYS_CTL1"};

/* The failure category shown first (rcv-diag-2). */
static void draw_headline(void)
{
    char *p = line;
    u32 f = term_rec.failed_op;
    if (!term_rec.started) {
        fmt_str(p, "FAILURE: power-down not started");
    } else if (term_rec.prereq) {
        u8 st = term_rec.prereq == PRE_IDENTITY ? term_rec.st_saddr : term_rec.prereq == PRE_EN_S1 ? term_rec.st_ctl1
              : term_rec.prereq == PRE_WAKE ? term_rec.st_ctl0 : ST_OK;
        p = fmt_str(p, term_rec.prereq == PRE_BUS ? "FAILURE: PREREQUISITE - I2C1 controller not ready"
                       : st != ST_OK ? "FAILURE: INITIAL READ FAILED (prerequisite) - "
                                     : "FAILURE: INVALID PREREQUISITE - ");
        if (term_rec.prereq != PRE_BUS && st != ST_OK)
            fmt_str(p, st_name(st));
        else if (term_rec.prereq != PRE_BUS)
            fmt_str(p, term_rec.prereq == PRE_IDENTITY ? "PMIC identity" : term_rec.prereq == PRE_EN_S1
                       ? "EN_S1 not set" : "ONOFF_LONG wake off");
    } else if (f >= 1 && f <= 3) {
        const struct term_op *o = &term_rec.op[f - 1];
        p = fmt_str(p, "FAILURE: step ");
        *p++ = (char)('0' + f);
        *p++ = ' ';
        p = fmt_str(p, REG_NAME[f - 1]);
        p = fmt_str(p, " - ");
        p = fmt_str(p, OPR_NAME[o->result < OPR_COUNT ? o->result : OPR_INCONSISTENT]);
        struct op_x x = op_xfers(o);
        if (xfer_anomaly(x.r0) || xfer_anomaly(x.w) || xfer_anomaly(x.rb))
            fmt_str(p, " + CONTROLLER ANOMALY");
    } else {
        fmt_str(p, "FAILURE: unclassified (record inconsistent)");
    }
    con_line(2, line, C_YELLOW);
}

static NORETURN void shutdown_failed_screen(const char *why, const char *why_here)
{
    con_status("SHUTDOWN FAILED - NOT RETRIED", C_RED);
    con_clear_body();
    draw_headline();
    con_line(3, why, C_WHITE);
    con_line(4, why_here, C_GREY);
    char *p = fmt_str(line, DIAG_FORMAT);
    p = fmt_str(p, " ");
    p = fmt_str(p, BUILD_ID);
    p = fmt_str(p, "  start: CTL0 ");
    p = term_rec.start_done ? fmt_reg(p, term_rec.start_st0, term_rec.start_ctl0) : fmt_str(p, "----");
    p = fmt_str(p, " CTL1 ");
    p = term_rec.start_done ? fmt_reg(p, term_rec.start_st1, term_rec.start_ctl1) : fmt_str(p, "----");
    p = fmt_str(p, " CTL3 ");
    term_rec.start_done ? fmt_reg(p, term_rec.start_st3, term_rec.start_ctl3) : fmt_str(p, "----");
    con_line(5, line, C_GREY);
    p = fmt_str(line, "prereq: SADDR ");
    p = term_rec.prereq == PRE_BUS ? fmt_str(p, "----") : fmt_reg(p, term_rec.st_saddr, term_rec.saddr);
    p = fmt_str(p, "  SYS_CTL1 ");
    p = term_rec.prereq == PRE_BUS || term_rec.prereq == PRE_IDENTITY ? fmt_str(p, "----")
                                                                     : fmt_reg(p, term_rec.st_ctl1, term_rec.ctl1);
    p = fmt_str(p, "  SYS_CTL0 ");
    p = term_rec.prereq && term_rec.prereq != PRE_WAKE ? fmt_str(p, "----")
                                                       : fmt_reg(p, term_rec.st_ctl0, term_rec.ctl0);
    p = fmt_str(p, "  transfers ");
    p = fmt_dec(p, term_xfer_count);
    if (term_xfer_dropped) {
        p = fmt_str(p, " (+");
        p = fmt_dec(p, term_xfer_dropped);
        p = fmt_str(p, " unrecorded)");
    }
    *p = 0;
    con_line(6, line, C_WHITE);
    con_line(8, "step   mask targ before want after read write rbck result", C_CYAN);
    for (int k = 0; k < 3; k++)
        draw_op_row(9 + k, k);
    /* transfers of the failed operation (or, for a prerequisite failure, the last ones made) */
    con_line(13, "xfer   data result  polls FIFOSTAT      CMDrb CMD/STAT  time   flags", C_CYAN);
    u32 first = 0, count = 0;
    if (term_rec.failed_op >= 1 && term_rec.failed_op <= 3) {
        first = term_rec.op[term_rec.failed_op - 1].x_first;
        count = term_rec.op[term_rec.failed_op - 1].x_count;
    } else {
        count = term_xfer_count < 3 ? term_xfer_count : 3;
        first = term_xfer_count - count;
    }
    if (!count)
        con_line(14, "(no transfer recorded for this step)", C_GREY);
    for (u32 i = 0; i < count && i < 4 && first + i < XFER_N; i++)
        draw_xfer_row(14 + (int)i, &term_xfer[first + i]);
    if (term_rec.win_class != WIN_NONE) {
        p = fmt_str(line, "re-read ");
        p = fmt_str(p, term_rec.win_reg == 0x00 ? "SYS_CTL0" : "SYS_CTL3");
        p = fmt_str(p, " (ms:value):");
        for (u32 i = 0; i < term_rec.win_n && i < 4; i++) {
            *p++ = ' ';
            p = fmt_dec(p, term_rec.win_ms[i]);
            *p++ = ':';
            p = fmt_reg(p, term_rec.win_st[i], term_rec.win_val[i]);
        }
        *p = 0;
        con_line(18, line, C_WHITE);
        p = line;
        for (u32 i = 4; i < term_rec.win_n && i < WIN_N; i++) {
            if (i > 4)
                *p++ = ' ';
            p = fmt_dec(p, term_rec.win_ms[i]);
            *p++ = ':';
            p = fmt_reg(p, term_rec.win_st[i], term_rec.win_val[i]);
        }
        *p = 0;
        if (term_rec.win_n > 4) {
            char tmp[96];
            char *q = fmt_str(tmp, "                    ");
            fmt_str(q, line);
            con_line(19, tmp, C_WHITE);
        }
        p = fmt_str(line, "window: ");
        fmt_str(p, WIN_NAME[term_rec.win_class < WIN_COUNT ? term_rec.win_class : WIN_UNSTABLE]);
        con_line(20, line, term_rec.win_class == WIN_PERSISTENT || term_rec.win_class == WIN_BECAME_TARGET ||
                           term_rec.win_class == WIN_TARGET_AT_FIRST ? C_YELLOW : C_ORANGE);
        p = fmt_str(line, "then: SYS_CTL1 ");
        p = term_rec.post_done ? fmt_reg(p, term_rec.post_st1, term_rec.post_ctl1) : fmt_str(p, "----");
        p = fmt_str(p, "  SYS_CTL0 ");
        p = term_rec.post_done ? fmt_reg(p, term_rec.post_st0, term_rec.post_ctl0) : fmt_str(p, "----");
        fmt_str(p, "   (read-only; no write after the failure)");
        con_line(21, line, C_WHITE);
    }
    p = fmt_str(line, "keys: samples ");
    p = fmt_dec(p, input_events[EV_SAMPLES]);
    p = fmt_str(p, "  invalid ");
    p = fmt_dec(p, input_events[EV_INVALID]);
    p = fmt_str(p, "  read err ");
    p = fmt_dec(p, input_events[EV_READ_ERROR] + input_events[EV_UNAVAILABLE]);
    p = fmt_str(p, "  cfg chg ");
    p = fmt_dec(p, input_events[EV_CONFIG_CHANGE]);
    p = fmt_str(p, "  last CTL2 ");
    rcv_diag.have_raw ? fmt_hex(p, rcv_diag.last_raw, 4) : fmt_str(p, "----");
    con_line(22, line, C_GREY);
    con_line(23, "The CPU is halted. No further PMIC command will be sent. Linux was NOT started.", C_WHITE);
    con_line(24, "Photograph this whole screen. Unplug USB power if connected. Then follow the", C_YELLOW);
    con_line(25, "section 'If the shutdown fails' of baremetal/recovery/PHYSICAL-TEST-GUIDE.md", C_YELLOW);
    con_line(26, "EXPERIMENTAL - NOT APPROVED FOR PHYSICAL EXECUTION WITHOUT OWNER APPROVAL", C_ORANGE);
    cpu_wfi_halt();
}

/* The diag-2 termination (main.c terminate()) with the same gates, writes, order and single attempt; the screen
 * text names the recovery stage. `why_here` explains why the power-down was chosen. Never returns. */
static NORETURN void power_down(const char *why_here)
{
    checkpoint(0x0110u, CP_ST_INFO, 0, 0);
    /* A key still held would wake the PMIC again (ONOFF_LONG wake): wait, bounded, for its release. */
    u16 v = 0;
    bool timed = tb_fault == TB_OK;
    for (u32 waited = 0; waited < RELEASE_WAIT_MS; waited += 100) {
        if (read_ctl2(&v) != ST_OK || !(v & CTL2_KEY))
            break;
        con_status("POWER-OFF PENDING - RELEASE THE POWER BUTTON", C_MAGENTA);
        if (timed && tb_wait(100) == TB_OK)
            continue;
        timed = false;
        spin_ms(100);
    }
    con_status("POWERING OFF (recovery default action)", C_MAGENTA);
    con_clear_body();
    fb_text(40, 100, "POWER OFF", C_WHITE, C_BLACK, 4, 4);
    con_line(10, why_here, C_WHITE);
    con_line(12, "The screen should go completely dark within about 1 s and stay dark.", C_WHITE);
    con_line(13, "If this text is still visible after 30 s: SHUTDOWN FAILED.", C_WHITE);
    draw_start_state(15);
    const char *why = 0;
    term_rec.started = 1;
    term_rec.t_start = timer_now();
    obs_on = true;                          /* observation only from here; no decision reads it */
    if (!pmic_bus_ready()) {
        why = "I2C1 not ready (clock gate/enable/divider): no PMIC write was made";
        term_rec.prereq = PRE_BUS;
    } else if ((term_rec.st_saddr = (u8)pmic_read(0xff, &term_rec.saddr)) != ST_OK || term_rec.saddr != 0x00ca) {
        why = "PMIC identity not confirmed: no write was made";
        term_rec.prereq = PRE_IDENTITY;
    } else if ((term_rec.st_ctl1 = (u8)pmic_read(0x01, &term_rec.ctl1)) != ST_OK || !(term_rec.ctl1 & 1u)) {
        why = "SYS_CTL1.EN_S1 not read as 1: no write was made";
        term_rec.prereq = PRE_EN_S1;
    } else if ((term_rec.st_ctl0 = (u8)pmic_read(0x00, &term_rec.ctl0)) != ST_OK || !(term_rec.ctl0 & (1u << 13))) {
        why = "ONOFF_LONG wake not enabled: refusing (could not power on again)";
        term_rec.prereq = PRE_WAKE;
    }
    obs_close();
    if (!why) {
        if (run_op(0, TERM_REG[0], TERM_MASK[0], TERM_VALUE[0]) != ST_OK) {
            why = "SYS_CTL0 write/verify failed: stopped before EN_S1";
            term_rec.failed_op = 1;
        }
        if (!why && run_op(1, TERM_REG[1], TERM_MASK[1], TERM_VALUE[1]) != ST_OK) {
            why = "SYS_CTL3 write/verify failed: stopped before EN_S1";
            term_rec.failed_op = 2;
        }
        if (!why && run_op(2, TERM_REG[2], TERM_MASK[2], TERM_VALUE[2]) != ST_OK) {
            why = "SYS_CTL1 write failed";
            term_rec.failed_op = 3;
        }
        if (!why) {
            if (tb_fault == TB_OK)
                tb_wait(3000);
            else
                spin_ms(3000);
            why = "still running 3 s after EN_S1 was cleared (charger connected?)";
            term_rec.op[2].result = OPR_STILL_RUNNING;
            term_rec.failed_op = 3;
        }
        if (term_rec.failed_op == 1 || term_rec.failed_op == 2)
            observe_after_failure(&term_rec.op[term_rec.failed_op - 1]);
    }
    obs_close();
    obs_on = false;
    term_rec.t_end = timer_now();
    shutdown_failed_screen(why, why_here);
}

/* ------------------------------------------------------------------------------------- L2 measurements */
#if RCV_PROFILE == 4
static void measure_stage(const char *role_flag)
{
    /* role_flag: "s0" or "s1". MMIO rows honour the diag-2 clock-gate prerequisite; PMIC rows need the identity. */
    bool s1 = role_flag[1] == '1';
    bool pmic_ok = false;
    for (int i = 0; i < M_COUNT; i++) {
        const struct meas *m = &MEAS[i];
        if (!(s1 ? m->s1 : m->s0))
            continue;
        if (m->kind == MK_ENTRY) {
            capture_record(i, ST_OK, 0, entry_save[m->aux]);
        } else if (m->kind == MK_CP15) {
            int st;
            u32 v = cp15_read(i, &st);
            capture_record(i, st, 0, v);
        } else if (m->kind == MK_MMIO) {
            bool open = true;
            if (m->gate == G_CBAR)
                open = last_status[M_CP15_CBAR] == ST_OK && last_value[M_CP15_CBAR] == 0xb0020000u;
            else if (m->gate != G_NONE) {
                int st;
                u32 g = hw_read(GATE_REG[m->gate] ? M_CMU_DEVCLKEN1 : M_CMU_DEVCLKEN0, &st);
                open = st == ST_OK && (g >> GATE_BIT[m->gate]) & 1u;
            }
            if (!open) {
                capture_record(i, ST_SKIP_GATE, 0, 0);
                continue;
            }
            int st;
            u32 v = hw_read(i, &st);
            capture_record(i, st, 0, v);
        } else if (m->kind == MK_PMIC) {
            if (!pmic_bus_ready()) {
                capture_record(i, ST_SKIP_GATE, 0, 0);
                continue;
            }
            if (m->aux != 0xff && !pmic_ok) {
                capture_record(i, ST_SKIP_DEPENDENCY, 0, 0);
                continue;
            }
            u16 v = 0;
            int st = pmic_read((u8)m->aux, &v);
            capture_record(i, st, 0, v);
            if (m->aux == 0xff)
                pmic_ok = st == ST_OK && v == 0x00ca;
        }
    }
}

static void export_progress(u32 done, u32 total)
{
    char *p = fmt_str(line, "preparing pre-Linux record QR frames ");
    p = fmt_dec(p, done);
    *p++ = '/';
    fmt_dec(p, total);
    con_line(27, line, C_YELLOW);
}

/* One optical export cycle of the finalised record (frame protocol v1, diag-2 export.c unchanged), so the
 * pre-Linux evidence survives a Linux hang. Bounded: frames x FRAME_MS. */
static void export_record(void)
{
    static u8 copy[REC_FREE_OFF + 32];
    u32 len = REC_FREE_OFF;
    memcpy(copy, REC, len);
    struct sha256 s;
    u8 sha[32];
    sha256_init(&s);
    sha256_update(&s, copy, len);
    sha256_final(&s, sha);
    memcpy(copy + len, sha, 32);
    u32 id = crc32_fast(0, copy, 64) ^ t0_entry;
    con_status("L2: PRE-LINUX RECORD EXPORT - FILM THE QR FRAMES", C_BLUE);
    con_clear_body();
    u32 frames = export_prepare(copy, len + 32, id, sha, BUILD_ID, INVENTORY_TAG, 0, 2, export_progress);
    if (!frames)
        return;
    int x = EXPORT_QR_RIGHT + 8;
    for (u32 f = 0; f < frames; f++) {
        export_draw(f);
        fb_rect(x, 40, FB_W - x, 200, C_BLACK);
        fb_text(x, 40, "FRAME", C_WHITE, C_BLACK, 2, 2);
        char *p = fmt_dec(line, f + 1);
        *p++ = '/';
        fmt_dec(p, frames);
        fb_text(x, 64, line, C_YELLOW, C_BLACK, 2, 3);
        fb_text(x, 100, "cycle 1/1", C_WHITE, C_BLACK, 1, 2);
        p = fmt_str(line, "id ");
        fmt_hex(p, id, 8);
        fb_text(x, 120, line, C_WHITE, C_BLACK, 1, 2);
        fb_text(x, 140, "pre-Linux record", C_GREY, C_BLACK, 1, 2);
        fb_rect(x, 170, (FB_W - x - 8) * (int)(f + 1) / (int)frames, 8, C_CYAN);
        if (tb_wait(900) != TB_OK)
            spin_ms(900);
    }
}
#endif

/* ---------------------------------------------------------------------------------------------- main */
static void read_control(void)
{
    for (int i = 0; i < M_COUNT; i++) {
        const struct meas *m = &MEAS[i];
        if (!m->control)
            continue;
        if (m->kind == MK_ENTRY) {
            last_value[i] = entry_save[m->aux];
            last_status[i] = ST_OK;
        } else if (m->kind == MK_CP15) {
            int st;
            last_value[i] = cp15_read(i, &st);
            last_status[i] = (u8)st;
        }
    }
}

static NORETURN void launch(void)
{
    const char *bad = check_payload();
    if (!bad)
        bad = check_handoff();
#if RCV_PROFILE == 4
    if (!bad && !rec_ready)
        bad = "diagnostic record not finalised";
#endif
    if (bad) {
        checkpoint(CP_R3, CP_ST_FAILED, 0, 0);
        screen_base("LINUX LAUNCH REFUSED - handoff check failed", C_RED);
        con_line(8, bad, C_WHITE);
        con_line(9, "Linux was NOT started. Powering off.", C_WHITE);
        if (tb_wait(5000) != TB_OK)
            spin_ms(5000);
        power_down("Linux launch refused by the handoff check (see above).");
    }
    checkpoint(CP_R3, CP_ST_REACHED, payload_address(), rcv_desc.payload_size);
    /* R3: the screen the operator sees while Linux starts (replaced when fbcon takes over). */
    fb_fill(C_BLACK);
    tile(12, 0xff2050d0u, 0x41520000u);       /* R0 */
    tile(13, 0xff2050d0u, 0x41520001u);       /* R1 */
    tile(14, 0xff20a040u, 0x41520002u);       /* R2 */
    tile(15, 0xff00c0c0u, 0x41520003u);       /* R3 */
    fb_text(16, 60, "R3: STARTING LINUX", C_CYAN, C_BLACK, 3, 3);
    char *p = fmt_str(line, "profile ");
    p = fmt_str(p, PROFILE_NAME[RCV_PROFILE]);
    p = fmt_str(p, "  Linux ");
    for (int i = 0; i < 16 && rcv_desc.linux_build[i]; i++)
        *p++ = rcv_desc.linux_build[i];
    p = fmt_str(p, "  zImage at ");
    fmt_hex(p, payload_address(), 8);
    con_line(6, line, C_WHITE);
    con_line(8, "Linux owns the CPU from now on; the recovery stage is gone.", C_WHITE);
    con_line(9, "Kernel text replaces this screen when the framebuffer console starts.", C_WHITE);
    con_line(11, "If this screen stays unchanged for 2 minutes the boot has stalled:", C_YELLOW);
    con_line(12, "photograph it, then hold POWER about 10 s (PMIC reset). The recovery", C_YELLOW);
    con_line(13, "stage starts again; release the button and let it power off.", C_YELLOW);
    linux_handoff(payload_address(), vbar_inherited);
}

NORETURN void rcv_main(u32 *save)
{
    (void)save;
    crc_init();
    /* R0: CP15 state read while the inherited vectors are in place (non-faulting rows only). */
    read_control();
    vbar_inherited = last_value[M_CP15_VBAR];
    vbar_write((u32)vectors);
    vectors_installed = true;
    timer_init();
    t0_entry = timer_now();
    tb_start();
#if RCV_PROFILE == 4
    /* S0: the snapshot at the U-Boot handoff. Only the control reads above precede it (and no screen write). */
    memset((void *)REC_BASE, 0, REC_FREE_OFF);
    rec_begin_section(REC_S0_OFF, REC_S0_CAP);
    measure_stage("s0");
    rec_end_section();
#endif
    screen_base("RECOVERY STAGE - Linux NOT started - default: POWER OFF", C_BLUE);
    con_line(6, "checking the embedded payload ...", C_YELLOW);
    payload_problem = check_payload();
    if (!payload_problem && RCV_PROFILE != 1) {
        int st;
        u32 sctlr = cp15_read(M_CP15_SCTLR, &st);
        if (st != ST_OK || (sctlr & 5u))
            payload_problem = "SCTLR: MMU or D-cache enabled at entry";
    }
    if (!payload_problem) {
        fdt_validate(entry_save[2], &fdt);
        if (RCV_PROFILE != 1 && !fdt.valid)
            payload_problem = "device tree at r2 is invalid";
        else if (fdt.valid)
            fdt_summarise(&fdt);
    }
#if RCV_PROFILE == 4
    rec_ready = true;           /* slots can be written; the header is (re)written when the record is final */
    rec_header(timer_verified ? REC_FLAG_S0 | REC_FLAG_TIMER : REC_FLAG_S0);
    checkpoint(CP_R0, CP_ST_LATE, t0_entry, 0);
#endif
    char *p;
    if (RCV_PROFILE == 1) {
        con_line(6, "Profile R: no Linux payload (by design). A confirmed press shows the INERT", C_WHITE);
        con_line(7, "payload: a deliberate halt that stands for an unsuccessful boot.", C_WHITE);
    } else if (payload_problem) {
        con_line(6, "LINUX CANNOT BE STARTED:", C_RED);
        con_line(7, payload_problem, C_RED);
    } else {
        p = fmt_str(line, "payload: zImage ");
        p = fmt_dec(p, rcv_desc.payload_size);
        p = fmt_str(p, " bytes at ");
        p = fmt_hex(p, payload_address(), 8);
        fmt_str(p, ", CRC-32 verified");
        con_line(6, line, C_GREEN);
        p = fmt_str(line, "DTB ");
        p = fmt_hex(p, fdt.ptr, 8);
        p = fmt_str(p, " size ");
        p = fmt_dec(p, fdt.totalsize);
        p = fmt_str(p, "  initrd ");
        fmt_hex(p, fdt.initrd_start, 8);
        con_line(7, line, C_WHITE);
    }
    p = fmt_str(line, "time base: ");
    fmt_str(p, timer_verified ? "SoC T0 advancing (24 MHz nominal)" : "UNAVAILABLE - Linux launch disabled");
    con_line(8, line, timer_verified ? C_WHITE : C_RED);
    if (!timer_verified) {
        con_line(10, "No verified time base: the countdown cannot be trusted. Powering off.", C_ORANGE);
        spin_ms(5000);
        power_down("No verified time base (T0 gate, enable or advance check failed).");
    }
    con_line(10, RCV_PROFILE == 1 ? "TO TEST CONFIRMATION: release POWER, then press it ONCE briefly."
                                  : "TO START LINUX: release POWER, then press it ONCE briefly (0.1-2 s).", C_WHITE);
    con_line(11, "TO POWER OFF: do nothing. The device powers off when the countdown ends.", C_WHITE);
    con_line(12, "A button held at start-up or for more than 2 s is ignored (never a start).", C_GREY);
    p = fmt_str(line, "confirmation window ");
    p = fmt_dec(p, RCV_TIMEOUT_MS / 1000u);
    p = fmt_str(p, " s (fixed in this build)   diagnostics ");
    fmt_str(p, DIAG_FORMAT);
    con_line(14, line, C_GREY);
    read_start_state();                          /* rcv-diag-2: SYS_CTL0/1/3 once, shown for the whole countdown */
    draw_start_state(15);
    checkpoint(CP_R1, CP_ST_REACHED, RCV_TIMEOUT_MS, 0);
    int out = wait_for_confirmation();
    if (out == OUT_TIMER_FAILED) {
        failure_screen(0);                       /* no hold: the time base is the failed component */
        power_down(tb_fault == TB_JUMP ? "Time base jumped abnormally during the countdown: Linux not started."
                                       : "Time base stopped during the countdown: Linux not started.");
    }
    if (out == OUT_INPUT_FAILED) {
        failure_screen(INPUT_FAIL_HOLD_MS);      /* confirmation is over; bounded hold so the reason is filmed */
        power_down(rcv_diag.final_class == FC_CONFIG_CHANGE
                       ? "Power-key register configuration changed (5 consecutive samples): Linux not started."
                   : rcv_diag.final_class == FC_READ_FAILURE
                       ? "Power-key register read failed (5 consecutive samples): Linux not started."
                       : "Power-key register unavailable (PMIC bus or identity): Linux not started.");
    }
    if (out == OUT_TIMEOUT)
        power_down("No confirmation before the deadline (default action).");
    checkpoint(CP_R2, CP_ST_REACHED, input_events[EV_SAMPLES], input_events[EV_BOUNCE]);
    if (RCV_PROFILE == 1) {
        screen_base("PROFILE R: CONFIRMATION ACCEPTED - INERT PAYLOAD (halted)", C_ORANGE);
        fb_text(40, 120, "INERT HALT", C_ORANGE, C_BLACK, 4, 4);
        con_line(12, "This stands for an unsuccessful Linux boot. Nothing else runs: the CPU", C_WHITE);
        con_line(13, "is halted with interrupts masked. No memory or hardware fault is induced.", C_WHITE);
        con_line(15, "Qualification step: hold POWER about 10 s (PMIC reset). The recovery", C_YELLOW);
        con_line(16, "stage must start again; release the button and let it power off.", C_YELLOW);
        char *q = fmt_str(line, "evidence ");
        q = fmt_str(q, DIAG_FORMAT);
        q = fmt_str(q, ": press ");
        q = fmt_dec(q, rcv_diag.press_ms);
        q = fmt_str(q, " ms/");
        q = fmt_dec(q, rcv_diag.press_samples);
        q = fmt_str(q, " samples  CTL2 at press ");
        q = fmt_hex(q, rcv_diag.press_raw, 4);
        q = fmt_str(q, " release ");
        fmt_hex(q, rcv_diag.release_raw, 4);
        con_line(18, line, C_CYAN);
        q = fmt_str(line, "pending at start ");
        q = fmt_hex(q, rcv_diag.pending_initial, 4);
        q = fmt_str(q, " rose ");
        q = fmt_hex(q, rcv_diag.pending_rose, 4);
        q = fmt_str(q, "  read err ");
        q = fmt_dec(q, input_events[EV_READ_ERROR]);
        q = fmt_str(q, " cfg chg ");
        q = fmt_dec(q, input_events[EV_CONFIG_CHANGE]);
        q = fmt_str(q, "  old-mask rejects ");
        fmt_dec(q, rcv_diag.legacy_mask_diffs);
        con_line(19, line, C_CYAN);
        draw_ring(21, 5);
        cpu_wfi_halt();
    }
    if (payload_problem)
        power_down(payload_problem);
    screen_base("CONFIRMED - preparing the Linux handoff", C_GREEN);
#if RCV_PROFILE == 4
    con_line(6, "L2: recording the S1 snapshot ...", C_YELLOW);
    rec_begin_section(REC_S1_OFF, REC_S1_CAP);
    measure_stage("s1");
    rec_end_section();
    rec_header(REC_FLAG_S0 | REC_FLAG_S1 | REC_FLAG_EXPORT | (timer_verified ? REC_FLAG_TIMER : 0));
    export_record();
#endif
    launch();
}
