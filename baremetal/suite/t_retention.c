/* Test 5 "dram-retention" (two boots): does DRAM content survive a restart through the stock boot chain?
 * Region [RETENTION_BASE, +RETENTION_SIZE) (tests.json; access class R1: ordinary RAM, never MMIO). Layout:
 * u32 magic 'A7RT', u32 boot counter, u32 pattern words, u32 seed, then the pattern words.
 *
 * Each run first checks the pattern left by the previous run (if its header is intact), then writes a new pattern
 * with the next boot counter and reads it back. After a first run the runner offers a restart window: holding
 * POWER ~10 s (the PMIC long-press reset, physically shown to restart the device) boots the same card again and
 * this test reports what survived. A second boot that again finds no pattern means "not retained" for that
 * restart method. Answers whether pstore/ramoops can carry a Linux log across a reset. */
#include "suite.h"

#define MAGIC 0x54523741u                /* "A7RT" */

static u32 pattern(u32 seed, u32 i)
{
    u32 x = seed ^ (i * 0x9e3779b9u);
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return x;
}

static int popcount(u32 x)
{
    int n = 0;
    for (; x; x &= x - 1)
        n++;
    return n;
}

int test_dram_retention(const u32 *p)
{
    volatile u32 *hdr = (volatile u32 *)RETENTION_BASE;
    volatile u32 *data = hdr + 4;
    u32 words = p[0];
    u32 magic = hdr[0], count = hdr[1], old_words = hdr[2], old_seed = hdr[3];
    bool prior = magic == MAGIC && old_words >= 256u && old_words <= (RETENTION_SIZE - 16u) / 4u;
    u32 mism = 0, first_off = 0, first_val = 0, flipped = 0, zeros = 0;
    test_line(0, "checking the pattern left by the previous boot ...", C_YELLOW);
    for (u32 i = 0; i < (RETENTION_SIZE - 16u) / 4u; i++) {
        u32 v = data[i];
        if (!v)
            zeros++;
        if (prior && i < old_words) {
            u32 want = pattern(old_seed, i);
            if (v != want) {
                if (!mism) {
                    first_off = 16u + 4u * i;
                    first_val = v;
                }
                mism++;
                flipped += (u32)popcount(v ^ want);
            }
        }
    }
    rec(0x0, ST_OK, 0, prior);
    rec(0x1, ST_OK, 0, prior ? count : 0);
    rec(0x2, ST_OK, 0, prior ? old_words : 0);
    rec(0x3, ST_OK, 0, mism);
    rec(0x4, ST_OK, 0, first_off);
    rec(0x5, ST_OK, 0, first_val);
    rec(0x6, ST_OK, 0, flipped);
    rec(0x7, ST_OK, 0, zeros);
    rec(0x8, ST_OK, 0, magic);
    u32 next = prior ? count + 1u : 1u;
    u32 seed = next * 0x6b43a9b5u ^ 0x7039u;
    test_line(1, "writing a new pattern ...", C_YELLOW);
    hdr[0] = 0;                          /* header last: an interrupted write never looks complete */
    for (u32 i = 0; i < words; i++)
        data[i] = pattern(seed, i);
    hdr[1] = next;
    hdr[2] = words;
    hdr[3] = seed;
    hdr[0] = MAGIC;
    u32 bad = 0;
    for (u32 i = 0; i < words; i++)
        if (data[i] != pattern(seed, i))
            bad++;
    if (hdr[0] != MAGIC || hdr[1] != next || hdr[2] != words || hdr[3] != seed)
        bad++;
    rec(0x9, ST_OK, 0, next);
    rec(0xa, ST_OK, 0, bad);
    char *q;
    if (prior) {
        q = fmt_str(tline, "boot ");
        q = fmt_dec(q, count + 1u);
        q = fmt_str(q, ": ");
        q = fmt_dec(q, old_words - mism);
        *q++ = '/';
        q = fmt_dec(q, old_words);
        q = fmt_str(q, " words intact, ");
        q = fmt_dec(q, flipped);
        fmt_str(q, " bits flipped");
        fb_text(24, 28 + (TEST_ROW0 + 4) * 16, mism ? "PARTLY LOST" : "RETAINED", mism ? C_ORANGE : C_GREEN,
                C_BLACK, 5, 5);
    } else {
        q = fmt_str(tline, "no previous pattern (first boot, or not retained); ");
        q = fmt_dec(q, zeros);
        fmt_str(q, " zero words");
        fb_text(24, 28 + (TEST_ROW0 + 4) * 16, "NO PATTERN", C_ORANGE, C_BLACK, 5, 5);
        runner_offer_restart(60, "dram-retention: a new pattern was written. Restart now to check it on the next boot.");
    }
    test_line(3, tline, C_WHITE);
    test_summary(tline);
    if (bad) {
        test_line(4, "IMMEDIATE READ-BACK FAILED: the region does not hold what was written", C_RED);
        test_summary("immediate read-back FAILED");
    }
    delay_ms(4000);
    if (bad)
        return TR_FAIL;
    return prior && !mism ? TR_PASS : TR_INCONCLUSIVE;
}
