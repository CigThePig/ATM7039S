/* Test 4 "input-survey" (interactive): which GPIO data bits each button changes. Read-only: gpio.{a..e}_dat and
 * gpio.{a..e}_inen (diag-2 rows, GPIO clock gate checked). Never prompts for POWER (PMIC key; a ~8 s hold resets
 * the device). p[0] = hold time per button (ms), p[1] = button mask (registry.py BUTTONS order).
 *
 * For each prompt, samples taken every 20 ms from 1 s after the prompt appears (reaction time) to its end are
 * compared with the idle baseline; bits that changed while idle (noise) are ignored. A bit is a candidate when it
 * differs in at least 3/4 of the window's samples. Input-enable bits are recorded: a button on a pin whose input
 * buffer U-Boot left disabled cannot be seen by a read-only survey (reported as "none"). */
#include "suite.h"

#define SAMPLE_MS 20u

static const int DAT[5] = {M_GPIO_A_DAT, M_GPIO_B_DAT, M_GPIO_C_DAT, M_GPIO_D_DAT, M_GPIO_E_DAT};
static const int INEN[5] = {M_GPIO_A_INEN, M_GPIO_B_INEN, M_GPIO_C_INEN, M_GPIO_D_INEN, M_GPIO_E_INEN};
static u16 counts[5][32];
static char result[BUTTON_COUNT][16];
volatile u32 survey_prompt;         /* 1-based button being asked for, 0 otherwise (read by the emulator only) */

static bool sample(u32 v[5])
{
    for (int b = 0; b < 5; b++) {
        int st;
        v[b] = hw_read(DAT[b], &st);
        if (st != ST_OK)
            return false;
    }
    return true;
}

static int popcount(u32 x)
{
    int n = 0;
    for (; x; x &= x - 1)
        n++;
    return n;
}

static char *fmt_bit(char *q, int bank, int bit)
{
    *q++ = (char)('A' + bank);
    return fmt_dec(q, (u32)bit);
}

int test_input_survey(const u32 *p)
{
    u32 hold = p[0], mask = p[1];
    if (!meas_gate_open(M_GPIO_A_DAT)) {
        test_line(0, "GPIO clock gate is off: nothing can be read.", C_ORANGE);
        test_summary("GPIO gate off");
        delay_ms(2000);
        return TR_INCONCLUSIVE;
    }
    for (int b = 0; b < 5; b++) {
        int st;
        u32 v = hw_read(INEN[b], &st);
        rec(0x10u + (u32)b, st, 0, v);
    }
    u32 base[5], noise[5] = {0}, v[5];
    test_line(0, "RELEASE ALL BUTTONS. Do not touch POWER during this test.", C_YELLOW);
    fb_text(24, 28 + (TEST_ROW0 + 3) * 16, "HANDS OFF", C_WHITE, C_BLACK, 5, 5);
    delay_ms(1000);
    if (!sample(base)) {
        test_summary("GPIO data registers unreadable");
        return TR_INCONCLUSIVE;
    }
    for (u32 t = 0; t < 2000u / SAMPLE_MS; t++) {
        if (!sample(v))
            return TR_INCONCLUSIVE;
        for (int b = 0; b < 5; b++)
            noise[b] |= v[b] ^ base[b];
        delay_ms(SAMPLE_MS);
    }
    for (int b = 0; b < 5; b++) {
        rec(0x20u + (u32)b, ST_OK, 0, base[b]);
        rec(0x28u + (u32)b, ST_OK, 0, noise[b]);
    }
    int mapped = 0, ambiguous = 0, none = 0, asked = 0;
    for (int k = 0; k < BUTTON_COUNT; k++) {
        if (!(mask >> k & 1u))
            continue;
        asked++;
        u32 key = (u32)(k + 1) << 8;
        u32 any[5] = {0};
        memset(counts, 0, sizeof(counts));
        u32 n = 0;
        test_clear();
        char *q = fmt_str(tline, "button ");
        q = fmt_dec(q, (u32)asked);
        q = fmt_str(q, ": press and HOLD until the bar is full, then release");
        test_line(0, tline, C_YELLOW);
        q = fmt_str(tline, "HOLD ");
        fmt_str(q, BUTTON_NAME[k]);
        fb_text(24, 28 + (TEST_ROW0 + 3) * 16, tline, C_WHITE, C_BLACK, 5, 5);
        survey_prompt = (u32)k + 1u;
        u32 start = suite_ms(), elapsed = 0, iter = 0, max_iter = hold / SAMPLE_MS + 50u;
        while (iter++ < max_iter) {
            elapsed = timer_verified ? suite_ms() - start : iter * SAMPLE_MS;
            if (elapsed >= hold)
                break;
            fb_rect(24, 28 + (TEST_ROW0 + 10) * 16, (int)(560u * elapsed / hold), 12, C_CYAN);
            if (!sample(v))
                return TR_INCONCLUSIVE;
            if (elapsed >= 1000u) {
                n++;
                for (int b = 0; b < 5; b++) {
                    u32 d = (v[b] ^ base[b]) & ~noise[b];
                    any[b] |= d;
                    for (int bit = 0; bit < 32; bit++)
                        if (d >> bit & 1u)
                            counts[b][bit]++;
                }
            }
            delay_ms(SAMPLE_MS);
        }
        survey_prompt = 0;
        int found = 0, fb = 0, fbit = 0;
        for (int b = 0; b < 5; b++) {
            u32 stable = 0;
            for (int bit = 0; bit < 32; bit++)
                if (n && counts[b][bit] * 4u >= n * 3u)
                    stable |= 1u << bit;
            rec(key + (u32)b, ST_OK, 0, stable);
            rec(key + 8u + (u32)b, ST_OK, 0, any[b]);
            if (stable) {
                found += popcount(stable);
                fb = b;
                for (fbit = 0; !(stable >> fbit & 1u); fbit++)
                    ;
            }
        }
        rec(key + 0xfu, ST_OK, 0, n);
        q = fmt_str(result[k], BUTTON_NAME[k]);
        *q++ = '=';
        if (found == 1) {
            fmt_bit(q, fb, fbit);
            mapped++;
        } else if (found == 0) {
            fmt_str(q, "none");
            none++;
        } else {
            q = fmt_dec(q, (u32)found);
            fmt_str(q, "bits");
            ambiguous++;
        }
        test_line(12, result[k], found == 1 ? C_GREEN : C_ORANGE);
        test_line(13, "release the button", C_WHITE);
        delay_ms(1200);
    }
    test_clear();
    test_line(0, "BUTTON MAP (GPIO bank + bit; photograph this screen)", C_CYAN);
    int row = 1;
    for (int k = 0; k < BUTTON_COUNT; k++) {
        if (!(mask >> k & 1u))
            continue;
        test_line(row++, result[k], C_WHITE);
    }
    char *q = fmt_dec(tline, (u32)mapped);
    *q++ = '/';
    q = fmt_dec(q, (u32)asked);
    q = fmt_str(q, " mapped, ");
    q = fmt_dec(q, (u32)ambiguous);
    q = fmt_str(q, " ambiguous, ");
    q = fmt_dec(q, (u32)none);
    fmt_str(q, " none");
    test_summary(tline);
    test_line(row + 1, tline, mapped == asked ? C_GREEN : C_ORANGE);
    delay_ms(8000);
    return mapped == asked ? TR_PASS : TR_INCONCLUSIVE;
}
