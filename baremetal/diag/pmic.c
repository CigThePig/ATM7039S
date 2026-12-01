/* ATC2603C access over I2C1, copying the stock U-Boot i2c_transfer() register sequence exactly
 * (rg35xx-cfw/u-boot_s500 drivers/i2c/owl_i2c.c) with every wait bounded, plus the reviewed power-down.
 *
 * Profile "full" only. Nothing here enables a clock, changes pin multiplexing or changes the I2C clock divider:
 * if U-Boot did not leave I2C1 clocked and enabled, the PMIC is not touched at all (SKIP_GATE).
 * The only PMIC writes are the three termination rows of measurements.json (pmic_power_down). */
#include "rt.h"
#include "measurements.h"

#define I2C1          0xb0174000u
#define I2C_CTL       (I2C1 + 0x00)
#define I2C_TXDAT     (I2C1 + 0x10)
#define I2C_RXDAT     (I2C1 + 0x14)
#define I2C_CMD       (I2C1 + 0x18)
#define I2C_FIFOCTL   (I2C1 + 0x1c)
#define I2C_FIFOSTAT  (I2C1 + 0x20)
#define I2C_DATCNT    (I2C1 + 0x24)
#define FIFOSTAT_CECB 0x1u
#define FIFOSTAT_RNB  0x2u
#define CMD_READ      0x8f35u    /* EXEC|MSS|SE|DE|SBE | RBE | NS | SAS(1) | AS(2): stock read command */
#define CMD_WRITE     0x8d05u    /* EXEC|MSS|SE|DE|SBE | AS(2): stock write command */
#define PMIC_ADDR     0x65u
#define POLL_MS       500u       /* stock timeout per transfer */
#define POLL_CAP      4000000u   /* iteration cap if the time base is unavailable */

bool pmic_identity_ok;

#if DIAG_PROFILE == PROFILE_FULL
static bool bus_checked, bus_ok;

/* Raw controller access: only the RXDAT/FIFOSTAT/FIFOCTL/CMD reads below and the writes listed in
 * measurements.json allowed_writes. The emulator rejects anything else. */
static u32 rd(u32 a)
{
    u32 v = probe_read32(a);
    if (probe_fault.kind)
        return 0xffffffffu;
    return v;
}

static int wait_complete(void)
{
    u32 start = timer_now();
    for (u32 n = 0; n < POLL_CAP; n++) {
        u32 st = rd(I2C_FIFOSTAT);
        if (probe_fault.kind)
            return ST_DABORT;
        if (st & FIFOSTAT_RNB)
            return ST_NACK;
        if (st & FIFOSTAT_CECB)
            return ST_OK;
        if (timer_source == 1 && elapsed_ms(start) > POLL_MS)
            return ST_TIMEOUT;
    }
    return ST_TIMEOUT;
}

static void recover(void)
{
    /* stock error path: clear RNB, reset both FIFOs, wait for the self-clearing bits (bounded here) */
    i2c_write32(I2C_FIFOSTAT, FIFOSTAT_RNB);
    i2c_write32(I2C_FIFOCTL, 0x06);
    for (u32 n = 0; n < 100000u; n++)
        if (!(rd(I2C_FIFOCTL) & 0x06u))
            break;
}

bool pmic_bus_ready(void)
{
    if (bus_checked)
        return bus_ok;
    bus_checked = true;
    int s0, s1, s2;
    u32 en1 = hw_read(M_CMU_DEVCLKEN1, &s0);
    /* A disabled or unverified peripheral bus can hang rather than raise an abort.
     * Never probe controller registers until the clock gate has been verified open. */
    if (s0 != ST_OK || !(en1 & (1u << 15)))
        return false;
    u32 ctl = hw_read(M_I2C1_CTL, &s1);
    if (s1 != ST_OK || !(ctl & 0x80u))
        return false;
    u32 div = hw_read(M_I2C1_CLKDIV, &s2);
    bus_ok = s2 == ST_OK && div != 0;
    return bus_ok;
}

int pmic_read(u8 reg, u16 *value)
{
    probe_fault.kind = 0;
    i2c_write32(I2C_CTL, 0x80);
    i2c_write32(I2C_DATCNT, 2);
    i2c_write32(I2C_TXDAT, PMIC_ADDR << 1);
    i2c_write32(I2C_TXDAT, reg);
    i2c_write32(I2C_TXDAT, (PMIC_ADDR << 1) | 1u);
    i2c_write32(I2C_CMD, CMD_READ);
    int st = wait_complete();
    if (st != ST_OK) {
        recover();
        return st;
    }
    u32 hi = rd(I2C_RXDAT), lo = rd(I2C_RXDAT);
    if (probe_fault.kind)
        return ST_DABORT;
    *value = (u16)((hi & 0xffu) << 8 | (lo & 0xffu));
    return ST_OK;
}

static int pmic_write(u8 reg, u16 value)
{
    probe_fault.kind = 0;
    i2c_write32(I2C_CTL, 0x80);
    i2c_write32(I2C_DATCNT, 2);
    i2c_write32(I2C_TXDAT, PMIC_ADDR << 1);
    i2c_write32(I2C_TXDAT, reg);
    i2c_write32(I2C_TXDAT, value >> 8);
    i2c_write32(I2C_TXDAT, value & 0xffu);
    i2c_write32(I2C_CMD, CMD_WRITE);
    (void)rd(I2C_CMD);                      /* the stock driver reads CMD back after issuing it */
    int st = wait_complete();
    if (st != ST_OK)
        recover();
    return st;
}

/* Read-modify-write of exactly the bits in `mask`, then read back. Only the termination rows call this. */
int pmic_write_verified(u8 reg, u16 mask, u16 value, u16 *before, u16 *after)
{
    int st = pmic_read(reg, before);
    if (st != ST_OK)
        return st;
    u16 want = (u16)((*before & ~mask) | (value & mask));
    if (want != *before) {
        st = pmic_write(reg, want);
        if (st != ST_OK)
            return st;
    }
    if (reg == 0x01) {                      /* SYS_CTL1: power is removed; no read-back */
        *after = want;
        return ST_OK;
    }
    st = pmic_read(reg, after);
    if (st != ST_OK)
        return st;
    return *after == want ? ST_OK : ST_INVALID;
}

#else
/* Readonly profile: no I2C controller access is compiled in at all (build.py checks there is no call to
 * i2c_write32 in this image). */
bool pmic_bus_ready(void) { return false; }
int pmic_read(u8 reg, u16 *value) { (void)reg; *value = 0; return ST_SKIP_PROFILE; }
int pmic_write_verified(u8 reg, u16 mask, u16 value, u16 *before, u16 *after)
{
    (void)reg; (void)mask; (void)value; *before = *after = 0;
    return ST_SKIP_PROFILE;
}
#endif

/* Capture every C4 row. SADDR (0xff) is read first; the loader requires 0x00ca and so do we, before any other
 * register is read. A failed identity check skips the rest with SKIP_DEPENDENCY. */
void pmic_capture(void)
{
    pmic_identity_ok = false;
    for (int i = 0; i < M_COUNT; i++) {
        if (MEAS[i].kind != MK_PMIC)
            continue;
        if (DIAG_PROFILE != PROFILE_FULL) {
            capture_record(i, ST_SKIP_PROFILE, 0, 0);
            continue;
        }
        if (!pmic_bus_ready()) {
            capture_record(i, ST_SKIP_GATE, 0, 0);
            continue;
        }
        u8 reg = (u8)MEAS[i].aux;
        if (reg != 0xff && !pmic_identity_ok) {
            capture_record(i, ST_SKIP_DEPENDENCY, 0, 0);
            continue;
        }
        u16 v = 0;
        int st = pmic_read(reg, &v);
        capture_record(i, st, 0, v);
        if (reg == 0xff)
            pmic_identity_ok = st == ST_OK && v == 0x00ca;
    }
}
