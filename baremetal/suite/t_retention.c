/* Test 5: two boots of the same prepared plan. The reviewed Koriki handoff reserves no
 * live data in this interval. Its contents say nothing about other ranges or reset paths. */
#include "suite.h"
#include "fdt.h"

#define MAGIC 0x54523741u

static bool handoff_ok(void)
{
    struct fdt_info fdt;
    u32 sctlr = boot_value[M_CP15_SCTLR];
    if (boot_status[M_CP15_SCTLR] != ST_OK || (sctlr & 5u) ||
        boot_value[M_ENTRY_R2] != 0x03800000u || fdt_validate(0x03800000u, &fdt))
        return false;
    fdt_summarise(&fdt);
    if (!fdt.walk_complete || !fdt.have_memory || fdt.mem_base || fdt.mem_size != 0x10000000u ||
        fdt.initrd_start != 0x02000000u || fdt.initrd_end <= fdt.initrd_start || fdt.initrd_end > 0x02400000u)
        return false;

    /* Reject a reservation intersecting the window, or a map that cannot be bounded. */
    u32 limit = fdt.off_struct < fdt.off_strings ? fdt.off_struct : fdt.off_strings;
    for (u32 off = fdt.off_rsvmap; off + 16u <= limit; off += 16u) {
        const u8 *r = (const u8 *)(fdt.ptr + off);
        u32 addr_hi = rd_be32(r), addr = rd_be32(r + 4);
        u32 size_hi = rd_be32(r + 8), size = rd_be32(r + 12);
        if (!(addr_hi | addr | size_hi | size))
            return true;
        if (!addr_hi && addr < RETENTION_BASE + RETENTION_SIZE &&
            (size_hi || (size && (addr >= RETENTION_BASE || size > RETENTION_BASE - addr))))
            return false;
    }
    return false;
}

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
    if (!handoff_ok()) {
        rec(0xb, ST_OK, 0, 0);
        test_summary("retention skipped: unexpected memory handoff");
        return TR_SKIPPED;
    }
    rec(0xb, ST_OK, 0, 1);
    volatile u32 *hdr = (volatile u32 *)RETENTION_BASE;
    volatile u32 *data = hdr + 4;
    u32 words = p[0], trial = p[1];
    u32 seed = trial ^ 0x6b43d98cu;
    bool prior = hdr[0] == MAGIC && hdr[1] == trial && hdr[2] == words && hdr[3] == seed;
    rec(0x0, ST_OK, 0, prior);
    hdr[0] = 0;
    __asm__ volatile ("dsb sy" ::: "memory");
    if (prior) {
        runner_retention_followup();
        u32 mism = 0, first_off = 0, flipped = 0;
        for (u32 i = 0; i < words; i++) {
            u32 diff = data[i] ^ pattern(seed, i);
            if (diff) {
                if (!mism)
                    first_off = 16u + 4u * i;
                mism++;
                flipped += (u32)popcount(diff);
            }
        }
        rec(0x1, ST_OK, 0, 1);
        rec(0x2, ST_OK, 0, words);
        rec(0x3, ST_OK, 0, mism);
        rec(0x4, ST_OK, 0, first_off);
        rec(0x6, ST_OK, 0, flipped);
        char *q = fmt_dec(tline, words - mism);
        *q++ = '/';
        q = fmt_dec(q, words);
        fmt_str(q, " words intact");
        test_summary(tline);
        fb_text(24, 28 + (TEST_ROW0 + 4) * 16, mism ? "PARTLY LOST" : "RETAINED",
                mism ? C_ORANGE : C_GREEN, C_BLACK, 5, 5);
        delay_ms(4000);
        return mism ? TR_INCONCLUSIVE : TR_PASS;
    }

    /* No current-trial header. Do not sample or export the prior contents of ordinary RAM. */
    test_line(0, "no current trial pattern; writing and verifying a fresh pattern", C_YELLOW);
    for (u32 i = 0; i < words; i++)
        data[i] = pattern(seed, i);
    hdr[1] = trial;
    hdr[2] = words;
    hdr[3] = seed;
    __asm__ volatile ("dsb sy" ::: "memory");
    u32 bad = 0;
    for (u32 i = 0; i < words; i++)
        if (data[i] != pattern(seed, i))
            bad++;
    if (hdr[1] != trial || hdr[2] != words || hdr[3] != seed)
        bad++;
    if (!bad) {
        hdr[0] = MAGIC;
        __asm__ volatile ("dsb sy" ::: "memory");
        if (hdr[0] != MAGIC)
            bad++;
    }
    rec(0xa, ST_OK, 0, bad);
    if (bad) {
        hdr[0] = 0;
        test_summary("immediate read-back FAILED");
        return TR_FAIL;
    }
    rec(0x9, ST_OK, 0, 1);
    test_summary("no current-trial pattern; fresh pattern verified");
    runner_offer_restart(60, "New pattern verified. Restart now to check it on the next boot.");
    delay_ms(4000);
    return TR_INCONCLUSIVE;
}
