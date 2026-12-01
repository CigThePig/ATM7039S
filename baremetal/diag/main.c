/* ATM7039S diag-2: capture flow, on-screen pages, export cycles and the termination step.
 *
 * Flow (reports/bare-metal-diagnostic-runtime.md §3):
 *   entry stub (start.S) -> capture CP15 (VBAR first) -> install own vectors -> startup screen
 *   stage A: entry/banked registers, CP15, DTB/kinfo/SRAM blobs, MPCore/GIC/timers/watchdog, CMU, SPS, SoC
 *            timer, GPIO, pinmux  -> checkpoint A export (one QR cycle)
 *   stage B: DRAM controller, display, SD2/DMA, UART3, I2C1, PL310, PMIC (full profile)
 *   final export (summary pages + QR cycles) -> termination (full: reviewed PMIC power-down; readonly: halt)
 * A failure inside one measurement is recorded and the run continues; an unrecoverable exception outside the
 * probe region stops with a red screen that names the address. */
#include "rt.h"
#include "measurements.h"
#include "fdt.h"
#include "export.h"

#define CAPTURE_MAX  (160u * 1024u)
#define REC_SIZE     12u
#define HDR_SIZE     64u
#define QR_CYCLES_A  1
#define QR_CYCLES    3
#define FRAME_MS     900u
#define PAGE_MS      7000u

volatile struct probe_fault probe_fault;

u8 cap[CAPTURE_MAX];             /* global: the emulator reads it by symbol */
u32 cap_len;
static u32 n_records, n_blobs, n_ok, n_fault, n_skip;
static u32 blob_area[(CAPTURE_MAX / 2) / 4];
static u32 blob_len;
static u32 capture_id, t_start;
static u32 flags;
static bool cbar_ok;
static struct fdt_info fdt;
static u32 last_value[M_COUNT];
static u8 last_status[M_COUNT];
static char line[96];

enum { F_COMPLETE = 1, F_TIMER = 2, F_PMIC_TRIED = 4, F_PMIC_OK = 8, F_VECTORS = 16, F_ASYNC_ABORT = 32,
       F_FDT_VALID = 64, F_CHECKPOINT_A = 128 };

/* ------------------------------------------------------------------------------------------ recording */

void capture_record(int index, int status, int sample, u32 value)
{
    if (index >= 0 && index < M_COUNT) {
        last_value[index] = value;
        last_status[index] = (u8)status;
    }
    if (HDR_SIZE + (n_records + 1) * REC_SIZE > CAPTURE_MAX / 2)
        return;
    u8 *r = cap + HDR_SIZE + n_records * REC_SIZE;
    wr_le16(r, (u32)index);
    r[2] = (u8)status;
    r[3] = (u8)sample;
    wr_le32(r + 4, value);
    wr_le32(r + 8, timer_now());
    n_records++;
    if (status == ST_OK)
        n_ok++;
    else if (status == ST_UNDEF || status == ST_DABORT || status == ST_TIMEOUT || status == ST_NACK ||
             status == ST_INVALID)
        n_fault++;
    else
        n_skip++;
}

static void blob_add(int index, int status, u32 address, const u8 *data, u32 len)
{
    u8 *b = (u8 *)blob_area + blob_len;
    u32 need = 16 + ((len + 3u) & ~3u);
    if (blob_len + need > sizeof(blob_area)) {
        status = ST_TRUNCATED;
        len = 0;
        need = 16;
    }
    wr_le16(b, (u32)index);
    wr_le16(b + 2, (u32)status);
    wr_le32(b + 4, address);
    wr_le32(b + 8, len);
    wr_le32(b + 12, len ? crc32(0, data, len) : 0);
    if (len)
        memcpy(b + 16, data, len);
    blob_len += need;
    n_blobs++;
    capture_record(index, status, 0, len);
}

static u32 inventory_tag(void)
{
    return INVENTORY_TAG;
}

/* Assemble header + records + blobs + SHA-256 into cap[]. Records live at the front of cap already. */
static u32 capture_finish(u8 sha[32])
{
    u32 rec_end = HDR_SIZE + n_records * REC_SIZE;
    if (rec_end + blob_len + 32 > CAPTURE_MAX)
        blob_len = 0;
    memcpy(cap + rec_end, blob_area, blob_len);
    u32 total = rec_end + blob_len;
    u8 *h = cap;
    memset(h, 0, HDR_SIZE);
    memcpy(h, "A7CP", 4);
    wr_le16(h + 4, 1);
    wr_le16(h + 6, DIAG_PROFILE);
    memcpy(h + 8, BUILD_ID, 16);
    wr_le32(h + 24, capture_id);
    wr_le32(h + 28, n_records);
    wr_le32(h + 32, n_blobs);
    wr_le32(h + 36, flags);
    wr_le32(h + 40, inventory_tag());
    wr_le32(h + 44, t_start);
    wr_le32(h + 48, timer_now());
    wr_le32(h + 52, HDR_SIZE);
    wr_le32(h + 56, rec_end);
    wr_le32(h + 60, total);
    struct sha256 s;
    sha256_init(&s);
    sha256_update(&s, cap, total);
    sha256_final(&s, sha);
    memcpy(cap + total, sha, 32);
    cap_len = total + 32;
    return cap_len;
}

/* -------------------------------------------------------------------------------------- hardware reads */

static bool gate_open(int g)
{
    int st;
    if (g == G_NONE)
        return true;
    if (g == G_CBAR)
        return cbar_ok;
    u32 v = hw_read(GATE_REG[g] ? M_CMU_DEVCLKEN1 : M_CMU_DEVCLKEN0, &st);
    return st == ST_OK && (v >> GATE_BIT[g]) & 1u;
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

static u32 cp15_read(int index, int *status)
{
    probe_fault.kind = 0;
    u32 v = CP15_FN[MEAS[index].aux]();
    *status = probe_fault.kind == 1 ? ST_UNDEF : probe_fault.kind ? ST_DABORT : ST_OK;
    return *status == ST_OK ? v : probe_fault.pc;
}

static void progress(const char *section, u32 done)
{
    char *p = fmt_str(line, "capturing: ");
    p = fmt_str(p, section);
    p = fmt_str(p, "   records ");
    fmt_dec(p, done);
    con_line(27, line, C_YELLOW); /* last complete body row (y=460..475) */
}

static void capture_section(int section)
{
    progress(SECTION_NAME[section], n_records);
    for (int i = 0; i < M_COUNT; i++) {
        const struct meas *m = &MEAS[i];
        if (m->section != section || m->kind != MK_MMIO)
            continue;
        if (!gate_open(m->gate)) {
            capture_record(i, ST_SKIP_GATE, 0, 0);
            continue;
        }
        for (int s = 0; s < m->repeat; s++) {
            int st;
            u32 v = hw_read(i, &st);
            capture_record(i, st, s, v);
            if (s + 1 < m->repeat)
                delay_ms(2);
        }
    }
    progress(SECTION_NAME[section], n_records);
}

static void capture_cpu(int phase)
{
    for (int i = 0; i < M_COUNT; i++) {
        const struct meas *m = &MEAS[i];
        if (m->kind == MK_ENTRY && phase == 0) {
            capture_record(i, ST_OK, 0, entry_save[m->aux]);
        } else if (m->kind == MK_CP15 && phase == 0 && !m->probe && i != M_CP15_ISR_AFTER) {
            int st;
            u32 v = cp15_read(i, &st);
            capture_record(i, st, 0, v);
        } else if (m->kind == MK_CP15 && phase == 1 && m->probe) {
            int st;
            u32 v = cp15_read(i, &st);      /* may be UNDEFINED: the runtime's own vectors are installed */
            capture_record(i, st, 0, v);
        }
    }
}

static void capture_blobs(void)
{
    /* Device tree: pointer from the entry R2, validated before any byte beyond the header is read. */
    u32 ptr = entry_save[2];
    int problem = fdt_validate(ptr, &fdt);
    if (problem == FDT_OK) {
        flags |= F_FDT_VALID;
        fdt_summarise(&fdt);
        blob_add(M_RAM_DTB, ST_OK, ptr, (const u8 *)ptr, fdt.totalsize);
    } else {
        blob_add(M_RAM_DTB, ST_INVALID, ptr, 0, 0);
        last_value[M_RAM_DTB] = (u32)problem;
    }
    /* kinfo: only if the validated tree describes exactly the 256 MiB bank the address was derived for. */
    if (fdt.have_memory && fdt.mem_base == 0 && fdt.mem_size == 0x10000000u)
        blob_add(M_RAM_KINFO, ST_OK, MEAS[M_RAM_KINFO].address, (const u8 *)MEAS[M_RAM_KINFO].address,
                 MEAS[M_RAM_KINFO].aux);
    else
        blob_add(M_RAM_KINFO, ST_SKIP_DEPENDENCY, MEAS[M_RAM_KINFO].address, 0, 0);
    static const int sram[3] = {M_RAM_AFI, M_RAM_INI, M_RAM_BOOTCODE};
    for (int k = 0; k < 3; k++) {
        const struct meas *m = &MEAS[sram[k]];
        blob_add(sram[k], ST_OK, m->address, (const u8 *)m->address, m->aux);
    }
}

/* ------------------------------------------------------------------------------------------- screens */

static void kv(int row, int col, const char *label, int index)
{
    char *p = fmt_str(line, label);
    *p++ = ' ';
    if (index < 0)
        p = fmt_str(p, "--");
    else if (last_status[index] == ST_OK)
        p = fmt_hex(p, last_value[index], MEAS[index].kind == MK_PMIC ? 4 : 8);
    else {
        static const char *const why[] = {"ok", "UNDEF", "ABORT", "gate-off", "profile", "TIMEOUT", "NACK",
                                          "INVALID", "skipped", "TRUNC", "n/a"};
        p = fmt_str(p, why[last_status[index] < 11 ? last_status[index] : 10]);
    }
    con_line2(row, col, line, last_status[index] == ST_OK || index < 0 ? C_WHITE : C_ORANGE);
}

static void header_lines(const char *title)
{
    con_clear_body();
    fb_text(8, 30, title, C_CYAN, C_BLACK, 2, 2);
    char *p = fmt_str(line, "build ");
    p = fmt_str(p, BUILD_ID);
    p = fmt_str(p, "  capture ");
    p = fmt_hex(p, capture_id, 8);
    p = fmt_str(p, DIAG_PROFILE == PROFILE_FULL ? "  profile FULL" : "  profile READONLY");
    con_line(3, line, C_GREY);
}

static void page_summary(void)
{
    header_lines("1/3 SUMMARY");
    char *p = fmt_str(line, "records ");
    p = fmt_dec(p, n_records);
    p = fmt_str(p, "  ok ");
    p = fmt_dec(p, n_ok);
    p = fmt_str(p, "  fault ");
    p = fmt_dec(p, n_fault);
    p = fmt_str(p, "  skipped ");
    p = fmt_dec(p, n_skip);
    p = fmt_str(p, "  blobs ");
    fmt_dec(p, n_blobs);
    con_line(4, line, n_fault ? C_ORANGE : C_GREEN);
    kv(5, 0, "MIDR", M_CP15_MIDR); kv(5, 26, "MPIDR", M_CP15_MPIDR); kv(5, 52, "CBAR", M_CP15_CBAR);
    kv(6, 0, "CPSR", M_ENTRY_CPSR); kv(6, 26, "SCTLR", M_CP15_SCTLR); kv(6, 52, "ACTLR", M_CP15_ACTLR);
    kv(7, 0, "R0", M_ENTRY_R0); kv(7, 26, "R1", M_ENTRY_R1); kv(7, 52, "R2", M_ENTRY_R2);
    kv(8, 0, "SP", M_ENTRY_SP); kv(8, 26, "LR", M_ENTRY_LR); kv(8, 52, "VBAR", M_CP15_VBAR);
    kv(9, 0, "SCR", M_CP15_SCR); kv(9, 26, "NSACR", M_CP15_NSACR); kv(9, 52, "TTBR0", M_CP15_TTBR0);
    p = fmt_str(line, "DTB ");
    if (fdt.valid) {
        p = fmt_hex(p, fdt.ptr, 8);
        p = fmt_str(p, " size ");
        p = fmt_hex(p, fdt.totalsize, 5);
        p = fmt_str(p, " nodes ");
        p = fmt_dec(p, fdt.nodes);
        p = fmt_str(p, " mem ");
        p = fmt_hex(p, fdt.mem_base, 8);
        *p++ = '+';
        p = fmt_hex(p, fdt.mem_size, 8);
        p = fmt_str(p, " initrd ");
        p = fmt_hex(p, fdt.initrd_start, 8);
    } else {
        p = fmt_str(p, "INVALID, reason ");
        fmt_dec(p, (u32)fdt.problem);
    }
    con_line(10, line, fdt.valid ? C_WHITE : C_RED);
    p = fmt_str(line, "bootargs: ");
    memcpy(p, fdt.bootargs, 68);
    p[68] = 0;
    con_line(11, line, C_WHITE);
    con_line(12, fdt.bootargs[68] ? fdt.bootargs + 68 : "", C_WHITE);
    kv(13, 0, "WDT_CTL", M_WDT_CTRL); kv(13, 26, "WDT_RSR", M_WDT_RSR); kv(13, 52, "GTIM_CTL", M_GTIMER_CTRL);
    kv(14, 0, "T0_CTL", M_TIMER_T0_CTL); kv(14, 26, "T0_VAL", M_TIMER_T0_VAL); kv(14, 52, "GICD_CTL", M_GICD_CTLR);
    kv(15, 0, "SCU_CFG", M_SCU_CONFIG); kv(15, 26, "SCU_PWR", M_SCU_POWER); kv(15, 52, "L2_CTRL", M_L2C_CTRL);
    kv(16, 0, "PMIC SADDR", M_PMIC_SADDR); kv(16, 26, "CTL0", M_PMIC_SYS_CTL0); kv(16, 52, "CTL1", M_PMIC_SYS_CTL1);
    kv(17, 0, "PMIC CTL2", M_PMIC_SYS_CTL2); kv(17, 26, "CTL3", M_PMIC_SYS_CTL3); kv(17, 52, "BATV", M_PMIC_BATVADC);
    p = fmt_str(line, "time base: ");
    p = fmt_str(p, timer_verified ? "SoC T0 advancing (24 MHz = firmware constant)" : "busy loop (UNVERIFIED)");
    con_line(18, line, timer_verified ? C_WHITE : C_ORANGE);
    p = fmt_str(line, "elapsed since entry: ");
    p = fmt_dec(p, elapsed_ms(t_start) / 1000u);
    fmt_str(p, " s (compare with your video)");
    con_line(19, line, C_WHITE);
}

static void page_clocks(void)
{
    header_lines("2/3 CLOCKS + DRAM");
    kv(4, 0, "COREPLL", M_CMU_COREPLL); kv(4, 26, "DEVPLL", M_CMU_DEVPLL); kv(4, 52, "DDRPLL", M_CMU_DDRPLL);
    kv(5, 0, "DISPPLL", M_CMU_DISPLAYPLL); kv(5, 26, "BUSCLK", M_CMU_BUSCLK); kv(5, 52, "BUSCLK1", M_CMU_BUSCLK1);
    kv(6, 0, "LCDCLK", M_CMU_LCDCLK); kv(6, 26, "DECLK", M_CMU_DECLK); kv(6, 52, "SD2CLK", M_CMU_SD2CLK);
    kv(7, 0, "CLKEN0", M_CMU_DEVCLKEN0); kv(7, 26, "CLKEN1", M_CMU_DEVCLKEN1); kv(7, 52, "ETHPLL", M_CMU_ETHERNETPLL);
    kv(8, 0, "DEVRST0", M_CMU_DEVRST0); kv(8, 26, "DEVRST1", M_CMU_DEVRST1); kv(8, 52, "UART3CLK", M_CMU_UART3CLK);
    kv(9, 0, "SPS_PG", M_SPS_PG_CTL); kv(9, 26, "SPS_PG1", M_SPS_PG_CTL1); kv(9, 52, "SPS_LDO", M_SPS_LDO_CTL);
    kv(10, 0, "uPCTL STAT", M_DDR_UPCTL_008); kv(10, 26, "MCFG", M_DDR_UPCTL_080); kv(10, 52, "PGSR", M_DDR_PUBL_00C);
    kv(11, 0, "DX0DQSTR", M_DDR_PUBL_1D4); kv(11, 26, "DX1DQSTR", M_DDR_PUBL_214); kv(11, 52, "DX2DQSTR", M_DDR_PUBL_254);
    kv(12, 0, "DX3DQSTR", M_DDR_PUBL_294); kv(12, 26, "DX0GSR0", M_DDR_PUBL_1C4); kv(12, 52, "ZQ0SR0", M_DDR_PUBL_188);
    kv(13, 0, "DMM+00", M_DDR_DMM_00); kv(13, 26, "DMM+04", M_DDR_DMM_04); kv(13, 52, "DMM+80", M_DDR_DMM_80);
    kv(14, 0, "MFP_CTL0", M_GPIO_MFP_CTL0); kv(14, 26, "MFP_CTL1", M_GPIO_MFP_CTL1); kv(14, 52, "MFP_CTL2", M_GPIO_MFP_CTL2);
    kv(15, 0, "MFP_CTL3", M_GPIO_MFP_CTL3); kv(15, 26, "CHIP_REV", M_GPIO_CHIP_REV); kv(15, 52, "PMIC VER", M_PMIC_CHIP_VER);
    kv(16, 0, "DC1_CTL0", M_PMIC_DC1_CTL0); kv(16, 26, "DC2_CTL0", M_PMIC_DC2_CTL0); kv(16, 52, "DC3_CTL0", M_PMIC_DC3_CTL0);
    kv(17, 0, "WALLV", M_PMIC_WALLVADC); kv(17, 26, "VBUSV", M_PMIC_VBUSVADC); kv(17, 52, "PMIC TEMP", M_PMIC_ICTEMPADC);
}

static void page_devices(void)
{
    header_lines("3/3 DISPLAY + STORAGE");
    kv(4, 0, "DE+0400", M_DE_R0400); kv(4, 26, "DE+0404", M_DE_R0404); kv(4, 52, "FB ADDR", M_DE_R0430);
    kv(5, 0, "DE+0448", M_DE_R0448); kv(5, 26, "DE+0100", M_DE_R0100); kv(5, 52, "DE+1000", M_DE_R1000);
    kv(6, 0, "LCD+000", M_LCD_R000); kv(6, 26, "LCD+004", M_LCD_R004); kv(6, 52, "LCD+010", M_LCD_R010);
    kv(7, 0, "SD2 EN", M_SD2_SD_EN); kv(7, 26, "SD2 CTL", M_SD2_SD_CTL); kv(7, 52, "SD2 STATE", M_SD2_SD_STATE);
    kv(8, 0, "DMA0 START", M_DMA_CH0_START); kv(8, 26, "DMA1 START", M_DMA_CH1_START); kv(8, 52, "DMA2 START", M_DMA_CH2_START);
    kv(9, 0, "DMA3 START", M_DMA_CH3_START); kv(9, 26, "DMA0 MODE", M_DMA_CH0_MODE); kv(9, 52, "DMA0 INT", M_DMA_CH0_INT_STATUS);
    kv(10, 0, "UART3 CTL", M_UART3_CTL); kv(10, 26, "UART3 STAT", M_UART3_STAT); kv(10, 52, "I2C1 CTL", M_I2C1_CTL);
    kv(11, 0, "GICD TYPER", M_GICD_TYPER); kv(11, 26, "ISENABLER0", M_GICD_ISENABLER0); kv(11, 52, "ISPENDR1", M_GICD_ISPENDR1);
    kv(12, 0, "GICC CTLR", M_GICC_CTLR); kv(12, 26, "GICC HPPIR", M_GICC_HPPIR); kv(12, 52, "L2 AUX", M_L2C_AUX_CTRL);
    kv(13, 0, "ISR entry", M_CP15_ISR); kv(13, 26, "ISR after", M_CP15_ISR_AFTER); kv(13, 52, "DFSR", M_CP15_DFSR);
}

/* ------------------------------------------------------------------------------------- export cycles */

static void prep_progress(u32 done, u32 total)
{
    char *p = fmt_str(line, "preparing QR frames ");
    p = fmt_dec(p, done);
    *p++ = '/';
    fmt_dec(p, total);
    con_line(27, line, C_YELLOW); /* last complete body row (y=460..475) */
}

static bool run_export(int checkpoint, int cycles, bool with_pages)
{
    u8 sha[32];
    u32 len = capture_finish(sha);
    u16 fl = (u16)flags;
    con_clear_body();
    u32 frames = export_prepare(cap, len, capture_id, sha, BUILD_ID, inventory_tag(), fl, checkpoint, prep_progress);
    if (!frames) {
        con_status("EXPORT FAILED (capture too large)", C_RED);
        return false;
    }
    for (int c = 0; c < cycles; c++) {
        if (with_pages) {
            con_status(n_fault ? "CAPTURE COMPLETE (with faults) - summary" : "CAPTURE COMPLETE - summary",
                       n_fault ? C_ORANGE : C_GREEN);
            page_summary();
            delay_ms(PAGE_MS);
            page_clocks();
            delay_ms(PAGE_MS);
            page_devices();
            delay_ms(PAGE_MS);
        }
        con_status(checkpoint ? "EXPORT: FILM ALL QR FRAMES" : "CHECKPOINT A: FILM THESE QR FRAMES", C_BLUE);
        con_clear_body();
        int x = EXPORT_QR_RIGHT + 8;
        for (u32 f = 0; f < frames; f++) {
            export_draw(f);
            fb_rect(x, 40, FB_W - x, 200, C_BLACK);
            char *p = fmt_str(line, "FRAME");
            fb_text(x, 40, line, C_WHITE, C_BLACK, 2, 2);
            p = fmt_dec(line, f + 1);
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
            fb_text(x, 140, checkpoint ? "final" : "checkpoint A", C_GREY, C_BLACK, 1, 2);
            fb_rect(x, 170, (FB_W - x - 8) * (int)(f + 1) / (int)frames, 8, C_CYAN);
            delay_ms(FRAME_MS);
        }
    }
    return true;
}

/* ------------------------------------------------------------------------------------------ termination */

static NORETURN void halt_with(const char *status, u32 colour, const char *l1, const char *l2, const char *l3)
{
    con_status(status, colour);
    con_clear_body();
    con_line(2, l1, C_WHITE);
    con_line(3, l2, C_WHITE);
    con_line(4, l3, C_WHITE);
    cpu_wfi_halt();
}

static NORETURN void terminate(void)
{
    if (DIAG_PROFILE != PROFILE_FULL)
        halt_with("EXPORT COMPLETE - HALTED (readonly profile: no power-down)", C_CYAN,
                  "The CPU is halted (WFI). The device is still ON.",
                  "Follow the operator guide: readonly profile recovery.", "");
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
    if (!pmic_identity_ok)
        why = "PMIC identity not confirmed: no write was made";
    else if (last_status[M_PMIC_SYS_CTL1] != ST_OK || !(last_value[M_PMIC_SYS_CTL1] & 1u))
        why = "SYS_CTL1.EN_S1 not read as 1: no write was made";
    else if (last_status[M_PMIC_SYS_CTL0] != ST_OK || !(last_value[M_PMIC_SYS_CTL0] & (1u << 13)))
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
            delay_ms(3000);       /* power should be gone long before this returns */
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

NORETURN void diag_fatal(const char *what, u32 a, u32 b)
{
    con_status("FAILED - runtime stopped", C_RED);
    con_line(20, what, C_WHITE);
    char *p = fmt_hex(line, a, 8);
    *p++ = ' ';
    fmt_hex(p, b, 8);
    con_line(21, line, C_WHITE);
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

static void startup_screen(void)
{
    fb_fill(C_BLACK);
    con_status("INITIALISING - ATM7039S diag-2", C_BLUE);
    fb_text(16, 48, "ATM7039S DIAG-2", C_WHITE, C_BLACK, 3, 3);
    char *p = fmt_str(line, "build ");
    p = fmt_str(p, BUILD_ID);
    p = fmt_str(p, DIAG_PROFILE == PROFILE_FULL ? "   profile FULL" : "   profile READONLY");
    con_line(5, line, C_WHITE);
    con_line(7, "Independent bare-metal diagnostic. Linux is not started.", C_WHITE);
    con_line(8, "Capture takes about 1 minute, then QR frames are shown.", C_WHITE);
    con_line(9, "Start filming now and keep the whole screen in view.", C_YELLOW);
}

NORETURN void diag_main(u32 *save)
{
    (void)save;
    /* 1. Architectural capture while the inherited vectors are still in place (no probe-class reads yet). */
    capture_cpu(0);
    cbar_ok = last_status[M_CP15_CBAR] == ST_OK && last_value[M_CP15_CBAR] == 0xb0020000u;
    /* 2. Own vectors: needed before anything that can fault. VBAR was captured above. */
    vbar_write((u32)vectors);
    flags |= F_VECTORS;
    startup_screen();
    con_status("CAPTURE IN PROGRESS - stage A", C_YELLOW);
    capture_cpu(1);
    /* 3. Time base and capture id (from timer values: not a device identifier). */
    timer_init();
    if (timer_verified)
        flags |= F_TIMER;
    t_start = timer_now();
    {
        int st;
        u32 g = cbar_ok ? hw_read(M_GTIMER_CNT_LO, &st) : 0;
        capture_id = crc32(0, &t_start, 4) ^ g ^ 0x7039u;
    }
    capture_blobs();
    static const int stage_a[] = {SEC_MPCORE, SEC_GIC, SEC_TIMERS, SEC_WATCHDOG, SEC_CMU, SEC_SPS, SEC_GPIO,
                                  SEC_PINMUX};
    for (unsigned k = 0; k < sizeof(stage_a) / sizeof(stage_a[0]); k++)
        capture_section(stage_a[k]);
    flags |= F_CHECKPOINT_A;
    run_export(0, QR_CYCLES_A, false);
    con_status("CAPTURE IN PROGRESS - stage B", C_YELLOW);
    con_clear_body();
    static const int stage_b[] = {SEC_DRAM, SEC_DISPLAY, SEC_STORAGE, SEC_UART, SEC_I2C, SEC_L2C};
    for (unsigned k = 0; k < sizeof(stage_b) / sizeof(stage_b[0]); k++)
        capture_section(stage_b[k]);
    if (DIAG_PROFILE == PROFILE_FULL)
        flags |= F_PMIC_TRIED;
    progress("pmic", n_records);
    pmic_capture();
    if (pmic_identity_ok)
        flags |= F_PMIC_OK;
    {
        int st;
        u32 v = CP15_FN[MEAS[M_CP15_ISR_AFTER].aux]();
        st = ST_OK;
        capture_record(M_CP15_ISR_AFTER, st, 0, v);
        if (v & 0x100u)
            flags |= F_ASYNC_ABORT;
    }
    flags |= F_COMPLETE;
    run_export(1, QR_CYCLES, true);
    con_status("EXPORT COMPLETE", C_CYAN);
    terminate();
}
