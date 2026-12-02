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
 * lib.c, fdt.c and (L2) export.c with the QR encoder. */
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
#define CTL2_KEY         0x8000u
#define CTL2_CONFIG      0x1fffu       /* configuration bits: must not change between samples */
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
    u16 b0 = 0, a0 = 0, b3 = 0, a3 = 0, b1 = 0, a1 = 0, saddr = 0, ctl1 = 0, ctl0 = 0;
    const char *why = 0;
    if (!pmic_bus_ready())
        why = "I2C1 not ready (clock gate/enable/divider): no PMIC write was made";
    else if (pmic_read(0xff, &saddr) != ST_OK || saddr != 0x00ca)
        why = "PMIC identity not confirmed: no write was made";
    else if (pmic_read(0x01, &ctl1) != ST_OK || !(ctl1 & 1u))
        why = "SYS_CTL1.EN_S1 not read as 1: no write was made";
    else if (pmic_read(0x00, &ctl0) != ST_OK || !(ctl0 & (1u << 13)))
        why = "ONOFF_LONG wake not enabled: refusing (could not power on again)";
    if (!why) {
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
            if (tb_fault == TB_OK)
                tb_wait(3000);
            else
                spin_ms(3000);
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
    p = fmt_str(line, "SADDR ");
    p = fmt_hex(p, saddr, 4);
    p = fmt_str(p, "  CTL0 ");
    p = fmt_hex(p, ctl0, 4);
    p = fmt_str(p, "  CTL1 ");
    fmt_hex(p, ctl1, 4);
    con_line(4, line, C_WHITE);
    con_line(5, why_here, C_GREY);
    con_line(7, "The CPU is halted. No further PMIC command will be sent. Linux was NOT started.", C_WHITE);
    con_line(8, "Recovery: unplug USB power, photograph this screen, then follow the operator", C_YELLOW);
    con_line(9, "guide section 'Shutdown failed' (baremetal/recovery/README.md).", C_YELLOW);
    cpu_wfi_halt();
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
static u32 input_events[8];            /* counters shown on screen and recorded: held-at-entry, bounces, ... */
enum { EV_HELD_AT_START, EV_BOUNCE, EV_TOO_LONG, EV_INVALID, EV_PRESSES, EV_SAMPLES, EV_CONFIG_CHANGE, EV_LATE };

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
    p = fmt_str(line, "samples ");
    p = fmt_dec(p, input_events[EV_SAMPLES]);
    p = fmt_str(p, "  bounces ");
    p = fmt_dec(p, input_events[EV_BOUNCE]);
    p = fmt_str(p, "  too long ");
    p = fmt_dec(p, input_events[EV_TOO_LONG]);
    p = fmt_str(p, "  invalid ");
    fmt_dec(p, input_events[EV_INVALID]);
    con_line(24, line, C_GREY);
}

static int wait_for_confirmation(void)
{
    int state = IN_WAIT_RELEASE;
    u32 start = tb_ms, released_since = 0, press_start = 0, press_samples = 0, invalid_run = 0;
    bool released_known = false;
    u16 config = 0;
    bool have_config = false;
    u32 shown = 0xffffffffu;
    int last_state = -1;
    bool last_key = false;
    u32 max_iter = (RCV_TIMEOUT_MS / POLL_MS) * 8u + 1000u;
    if (!pmic_bus_ready() || !pmic_identified()) {          /* bus not ready or not the identified PMIC */
        input_events[EV_INVALID]++;
        return OUT_INPUT_FAILED;
    }
    for (u32 it = 0; it < max_iter; it++) {
        if (tb_sample() != TB_OK)
            return OUT_TIMER_FAILED;
        u32 t = tb_ms - start;
        if (t >= RCV_TIMEOUT_MS) {                /* the deadline wins over any input arriving at the same time */
            if (state == IN_PRESSING)
                input_events[EV_LATE]++;
            return OUT_TIMEOUT;
        }
        u16 v = 0;
        int st = read_ctl2(&v);
        input_events[EV_SAMPLES]++;
        bool valid = st == ST_OK;
        if (valid && have_config && (v & CTL2_CONFIG) != config) {
            valid = false;
            input_events[EV_CONFIG_CHANGE]++;
        }
        if (valid && !have_config) {
            config = v & CTL2_CONFIG;
            have_config = true;
        }
        bool key = valid && (v & CTL2_KEY);
        if (!valid) {
            input_events[EV_INVALID]++;
            if (++invalid_run >= INVALID_LIMIT)
                return OUT_INPUT_FAILED;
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
                }
                break;
            case IN_PRESSING:
                if (key) {
                    press_samples++;
                    if (t - press_start > PRESS_MAX_MS) {
                        input_events[EV_TOO_LONG]++;
                        state = IN_WAIT_RELEASE;  /* held: never a confirmation; a fresh release is required */
                        released_known = false;
                    }
                } else if (t - press_start >= PRESS_MIN_MS && press_samples >= PRESS_MIN_SAMPLES) {
                    input_events[EV_PRESSES]++;
                    return OUT_CONFIRMED;          /* a complete, bounded press-and-release before the deadline */
                } else {
                    input_events[EV_BOUNCE]++;     /* too short: contact bounce or glitch; stay armed */
                    state = IN_ARMED;
                }
                break;
            }
        }
        u32 remaining = (RCV_TIMEOUT_MS - t + 999u) / 1000u;
        if (remaining != shown || state != last_state || key != last_key) {
            draw_countdown(remaining, state, key);
            shown = remaining;
            last_state = state;
            last_key = key;
        }
        if (tb_wait(POLL_MS) != TB_OK)
            return OUT_TIMER_FAILED;
    }
    return OUT_TIMER_FAILED;                      /* iteration cap: the counter cannot be trusted */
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
    fmt_str(p, " s (fixed in this build)");
    con_line(14, line, C_GREY);
    checkpoint(CP_R1, CP_ST_REACHED, RCV_TIMEOUT_MS, 0);
    int out = wait_for_confirmation();
    if (out == OUT_TIMER_FAILED)
        power_down(tb_fault == TB_JUMP ? "Time base jumped abnormally during the countdown: Linux not started."
                                       : "Time base stopped during the countdown: Linux not started.");
    if (out == OUT_INPUT_FAILED)
        power_down("Power-key register unreadable or inconsistent (5 samples): Linux not started.");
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
