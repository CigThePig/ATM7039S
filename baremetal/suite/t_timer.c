/* Test 3 "timer-rate": the Cortex-A9 global timer and private timer (TWD) counted against the SoC T0 timer over
 * p[0] T0 seconds, with a large stopwatch on screen. Read-only (diag-2 rows gtimer.*, twd.*, timer.t0_val,
 * cmu.corepll, cmu.busclk). T0's 24 MHz is the firmware constant: the operator's video timestamps against the
 * stopwatch measure it; the counter ratios then give the global-timer/TWD clock for the Linux device tree. */
#include "suite.h"

static int gt_read(u32 *lo, u32 *hi)        /* consistent 64-bit read: hi, lo, hi (ARM global timer TRM) */
{
    int s1, s2, s3;
    for (int k = 0; k < 4; k++) {
        u32 h1 = meas_read(M_GTIMER_CNT_HI, &s1);
        u32 l = meas_read(M_GTIMER_CNT_LO, &s2);
        u32 h2 = meas_read(M_GTIMER_CNT_HI, &s3);
        if (s1 != ST_OK || s2 != ST_OK || s3 != ST_OK)
            return s1 != ST_OK ? s1 : s2 != ST_OK ? s2 : s3;
        if (h1 == h2) {
            *lo = l;
            *hi = h1;
            return ST_OK;
        }
    }
    return ST_INVALID;
}

static char *fmt_tenths(char *q, u32 ms)
{
    q = fmt_dec(q, ms / 1000u);
    *q++ = '.';
    *q++ = (char)('0' + (ms / 100u) % 10u);
    *q = 0;
    return q;
}

int test_timer_rate(const u32 *p)
{
    u32 seconds = p[0];
    int st, sg0, sg1, sw0, sw1, st0, st1;
    u32 v;
    v = meas_read(M_GTIMER_CTRL, &st);  rec(0x6, st, 0, v);
    u32 gt_ctrl = st == ST_OK ? v : 0;
    v = meas_read(M_TWD_CTRL, &st);     rec(0x7, st, 0, v);
    u32 twd_ctrl = st == ST_OK ? v : 0;
    v = meas_read(M_TWD_LOAD, &st);     rec(0xa, st, 0, v);
    v = meas_read(M_CMU_COREPLL, &st);  rec(0xb, st, 0, v);
    v = meas_read(M_CMU_BUSCLK, &st);   rec(0xc, st, 0, v);
    if (!timer_verified) {
        test_line(0, "No verified T0 time base: nothing to compare against.", C_ORANGE);
        test_summary("no verified T0 time base");
        delay_ms(2000);
        return TR_INCONCLUSIVE;
    }
    u32 glo0 = 0, ghi0 = 0, glo1 = 0, ghi1 = 0;
    u32 ms0 = suite_ms(), tk0 = suite_t0_ticks();
    u32 t0a = meas_read(M_TIMER_T0_VAL, &st0);
    sg0 = gt_read(&glo0, &ghi0);
    u32 w0 = meas_read(M_TWD_COUNTER, &sw0);
    rec(0x0, st0, 0, t0a);
    rec(0x2, sg0, 0, glo0);
    rec(0x3, sg0, 0, ghi0);
    rec(0x8, sw0, 0, w0);
    test_line(0, "Film the stopwatch. Its seconds come from T0 at the assumed 24 MHz.", C_YELLOW);
    test_line(1, "Your video timestamps measure the real rate. Do not press anything.", C_WHITE);
    u32 updates = 0, target = seconds * 1000u, ms = 0;
    for (u32 guard = 0; guard < seconds * 40u + 100u; guard++) {
        ms = suite_ms() - ms0;
        char *q = fmt_str(tline, "T0 ");
        q = fmt_tenths(q, ms);
        fmt_str(q, " s   ");
        fb_text(24, 28 + (TEST_ROW0 + 4) * 16, tline, C_WHITE, C_BLACK, 6, 6);
        q = fmt_str(tline, "screen update ");
        q = fmt_dec(q, ++updates);
        q = fmt_str(q, "   of about ");
        fmt_dec(q, seconds * 10u);
        test_line(14, tline, C_GREY);
        if (ms >= target)
            break;
        delay_ms(100);
    }
    u32 tk1 = suite_t0_ticks();
    u32 t0b = meas_read(M_TIMER_T0_VAL, &st1);
    sg1 = gt_read(&glo1, &ghi1);
    u32 w1 = meas_read(M_TWD_COUNTER, &sw1);
    rec(0x1, st1, 0, t0b);
    rec(0x4, sg1, 0, glo1);
    rec(0x5, sg1, 0, ghi1);
    rec(0x9, sw1, 0, w1);
    u32 ticks = tk1 - tk0;
    rec(0xd, ST_OK, 0, ticks);
    rec(0xe, ST_OK, 0, updates);
    u64 g0 = (u64)ghi0 << 32 | glo0, g1 = (u64)ghi1 << 32 | glo1;
    bool gt_ok = sg0 == ST_OK && sg1 == ST_OK && g1 > g0 && (gt_ctrl & 1u);
    u32 elapsed_ms = ticks / 24000u;
    char *q = fmt_str(tline, "T0 ticks ");
    q = fmt_dec(q, ticks);
    q = fmt_str(q, " (");
    q = fmt_dec(q, elapsed_ms);
    fmt_str(q, " ms at 24 MHz)");
    test_line(16, tline, C_WHITE);
    q = tline;
    if (gt_ok && elapsed_ms) {
        u64 d = g1 - g0;
        u32 shift = 0;
        while ((d >> shift) > 0xffffffffull)
            shift++;
        u32 khz = ((u32)(d >> shift) / elapsed_ms) << shift;   /* approximate on screen; host recomputes */
        q = fmt_str(q, "global timer ~");
        q = fmt_dec(q, khz);
        q = fmt_str(q, " kHz (ctrl ");
        q = fmt_hex(q, gt_ctrl, 8);
        q = fmt_str(q, ")");
    } else {
        q = fmt_str(q, "global timer not counting or unreadable (ctrl ");
        q = fmt_hex(q, gt_ctrl, 8);
        q = fmt_str(q, ")");
    }
    test_line(17, tline, gt_ok ? C_GREEN : C_ORANGE);
    q = fmt_str(q, (twd_ctrl & 1u) ? "; TWD on" : "; TWD off");
    test_summary(tline);
    test_line(18, (twd_ctrl & 1u) ? "TWD private timer enabled: counts recorded" : "TWD private timer disabled",
              C_WHITE);
    delay_ms(3000);
    return gt_ok && st0 == ST_OK && st1 == ST_OK ? TR_PASS : TR_INCONCLUSIVE;
}
