/* Test 1 "handoff": the Linux-entry state as inherited from U-Boot.
 * Entry/banked registers and CP15 come from the runner's boot snapshot (taken before the runtime's own vectors,
 * VBAR first), so this test reports the inherited values wherever it appears in a plan. Then the device tree from
 * the entry R2 (validated before any byte beyond its header is read), kinfo (only when /memory is the 256 MiB bank
 * its address was derived for) and the three SRAM loader structures, as diag-2 does. Keys = diag-2 indices. */
#include "suite.h"
#include "fdt.h"

static struct fdt_info fdt;

int test_handoff(const u32 *p)
{
    (void)p;
    for (int i = 0; i < M_COUNT; i++) {
        if ((MEAS[i].kind == MK_ENTRY || MEAS[i].kind == MK_CP15) && i != M_CP15_ISR_AFTER)
            rec((u32)i, boot_status[i], 0, boot_value[i]);
    }
    test_line(0, "entry registers and CP15 recorded (boot snapshot)", C_WHITE);
    u32 ptr = boot_value[M_ENTRY_R2];
    memset(&fdt, 0, sizeof(fdt));
    int problem = fdt_validate(ptr, &fdt);
    if (problem == FDT_OK) {
        fdt_summarise(&fdt);
        rec_blob(M_RAM_DTB, ST_OK, ptr, (const u8 *)ptr, fdt.totalsize);
    } else {
        rec_blob(M_RAM_DTB, ST_INVALID, ptr, 0, 0);
    }
    if (fdt.have_memory && fdt.mem_base == 0 && fdt.mem_size == 0x10000000u)
        rec_blob(M_RAM_KINFO, ST_OK, MEAS[M_RAM_KINFO].address, (const u8 *)MEAS[M_RAM_KINFO].address,
                 MEAS[M_RAM_KINFO].aux);
    else
        rec_blob(M_RAM_KINFO, ST_SKIP_DEPENDENCY, MEAS[M_RAM_KINFO].address, 0, 0);
    static const int sram[3] = {M_RAM_AFI, M_RAM_INI, M_RAM_BOOTCODE};
    for (int k = 0; k < 3; k++) {
        const struct meas *m = &MEAS[sram[k]];
        rec_blob((u32)sram[k], ST_OK, m->address, (const u8 *)m->address, m->aux);
    }
    char *q = fmt_str(tline, "R0 ");
    q = fmt_hex(q, boot_value[M_ENTRY_R0], 8);
    q = fmt_str(q, " R1 ");
    q = fmt_hex(q, boot_value[M_ENTRY_R1], 8);
    q = fmt_str(q, " R2 ");
    q = fmt_hex(q, ptr, 8);
    q = fmt_str(q, " CPSR ");
    q = fmt_hex(q, boot_value[M_ENTRY_CPSR], 8);
    q = fmt_str(q, " SCTLR ");
    fmt_hex(q, boot_value[M_CP15_SCTLR], 8);
    test_line(2, tline, C_WHITE);
    q = fmt_str(tline, "DTB ");
    if (fdt.valid) {
        q = fmt_str(q, "valid, ");
        q = fmt_dec(q, fdt.totalsize);
        q = fmt_str(q, " bytes, initrd ");
        fmt_hex(q, fdt.initrd_start, 8);
    } else {
        q = fmt_str(q, "INVALID, reason ");
        fmt_dec(q, (u32)problem);
    }
    test_line(3, tline, fdt.valid ? C_WHITE : C_RED);
    test_line(4, fdt.bootargs, C_GREY);
    /* summary for the results page */
    q = fmt_str(tline, "R2 ");
    q = fmt_hex(q, ptr, 8);
    q = fmt_str(q, " CPSR ");
    q = fmt_hex(q, boot_value[M_ENTRY_CPSR], 8);
    q = fmt_str(q, fdt.valid ? "  DTB ok " : "  DTB INVALID");
    if (fdt.valid)
        fmt_dec(q, fdt.totalsize);
    test_summary(tline);
    delay_ms(3000);
    return fdt.valid ? TR_PASS : TR_INCONCLUSIVE;
}
