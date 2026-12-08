/* Test 2 "capture": the selected diag-2 inventory sections, read with the diag-2 rules (clock gate first and a
 * gated block skipped; probe-region faults recorded and the capture continues; repeats with 2 ms spacing; PMIC
 * identity before any other PMIC read, full profile only). p[0] = section mask (bit = SEC_* number), read in the
 * diag-2 stage order (registry.py CAPTURE_ORDER). Keys = diag-2 measurement indices. */
#include "suite.h"

int test_capture(const u32 *p)
{
    u32 mask = p[0];
    u32 n = 0, ok = 0, fault = 0, skip = 0;
    for (u32 k = 0; k < CAPTURE_ORDER_N; k++) {
        int section = CAPTURE_ORDER[k];
        if (!(mask >> section & 1u))
            continue;
        char *q = fmt_str(tline, "reading section ");
        q = fmt_str(q, SECTION_NAME[section]);
        q = fmt_str(q, "   records so far ");
        fmt_dec(q, n);
        test_line(0, tline, C_YELLOW);
        if (section == SEC_PMIC) {
            if (!pmic_capture_interrupted) {
                pmic_capture_active = true;
                pmic_capture();
                pmic_capture_active = false;
            }
            continue;
        }
        for (int i = 0; i < M_COUNT; i++) {
            const struct meas *m = &MEAS[i];
            if (m->section != section || m->kind != MK_MMIO)
                continue;
            if (!meas_gate_open(i)) {
                rec((u32)i, ST_SKIP_GATE, 0, 0);
                skip++;
                continue;
            }
            for (int s = 0; s < m->repeat; s++) {
                int st;
                u32 v = hw_read(i, &st);
                rec((u32)i, st, s, v);
                n++;
                if (st == ST_OK)
                    ok++;
                else
                    fault++;
                if (s + 1 < m->repeat)
                    delay_ms(2);
            }
        }
    }
    char *q = fmt_str(tline, "reads ");
    q = fmt_dec(q, n);
    q = fmt_str(q, "  ok ");
    q = fmt_dec(q, ok);
    q = fmt_str(q, "  faults ");
    q = fmt_dec(q, fault);
    q = fmt_str(q, "  gate-off ");
    fmt_dec(q, skip);
    test_line(1, tline, fault ? C_ORANGE : C_GREEN);
    if (mask >> SEC_PMIC & 1u) {
        q = fmt_str(tline, DIAG_PROFILE == PROFILE_FULL ? "PMIC: " : "PMIC: not in the readonly profile");
        if (DIAG_PROFILE == PROFILE_FULL)
            if (!pmic_identity_ok) {
                fmt_str(q, "NOT read (identity)");
            } else if (pmic_capture_faults) {
                q = fmt_str(q, "identity 0x00ca confirmed, failed register reads ");
                fmt_dec(q, pmic_capture_faults);
            } else {
                fmt_str(q, "identity 0x00ca confirmed, registers read");
            }
        test_line(2, tline, C_WHITE);
        q = tline + strlen(tline);
        q = fmt_str(q, "; ");
    } else {
        q = tline;
    }
    q = fmt_str(q, "MMIO ok ");
    q = fmt_dec(q, ok);
    q = fmt_str(q, " fault ");
    q = fmt_dec(q, fault);
    q = fmt_str(q, " gate-off ");
    fmt_dec(q, skip);
    test_summary(tline);
    delay_ms(2000);
    return fault || pmic_capture_faults || ((mask >> SEC_PMIC & 1u) && !pmic_identity_ok) ||
           (!ok && !pmic_identity_ok) ? TR_INCONCLUSIVE : TR_PASS;
}
