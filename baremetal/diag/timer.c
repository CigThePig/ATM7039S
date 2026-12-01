/* Time base. The SoC timer T0 (0xb0168010, VAL) is used only if its clock gate is on, its control word has EN
 * set and two reads separated by a busy loop differ. Its rate (24 MHz) is the firmware's own constant
 * (docs/predram-initialization.md CLK-007), not a measurement: the screen shows elapsed seconds so that the
 * operator's video can check it. Otherwise a bounded busy loop is used and every duration is "unverified".
 * Nothing here writes a timer register. */
#include "rt.h"
#include "measurements.h"

#define T0_HZ_PER_MS   24000u
#define LOOPS_PER_MS   20000u     /* fallback only: deliberately long (uncached code), never relied on */

bool timer_verified;
u32 timer_source;

static void spin(u32 n)
{
    for (volatile u32 i = 0; i < n; i++)
        ;
}

static bool gate_on(int reg, int bit)
{
    int st;
    u32 v = hw_read(reg ? M_CMU_DEVCLKEN1 : M_CMU_DEVCLKEN0, &st);
    return st == ST_OK && (v >> bit) & 1u;
}

void timer_init(void)
{
    int st1, st2, st3;
    timer_source = 0;
    timer_verified = false;
    if (!gate_on(1, 27))
        return;
    u32 ctl = hw_read(M_TIMER_T0_CTL, &st1);
    if (st1 != ST_OK || !(ctl & 4u))
        return;
    u32 a = hw_read(M_TIMER_T0_VAL, &st2);
    spin(20000);
    u32 b = hw_read(M_TIMER_T0_VAL, &st3);
    if (st2 == ST_OK && st3 == ST_OK && a != b) {
        timer_source = 1;
        timer_verified = true;
    }
}

u32 timer_now(void)
{
    int st;
    if (timer_source != 1)
        return 0;
    u32 v = hw_read(M_TIMER_T0_VAL, &st);
    return st == ST_OK ? v : 0;
}

u32 elapsed_ms(u32 since)
{
    if (timer_source != 1)
        return 0;
    return (timer_now() - since) / T0_HZ_PER_MS;
}

void delay_ms(u32 ms)
{
    if (timer_source == 1) {
        u32 start = timer_now();
        /* bounded: the loop also ends after a generous iteration cap even if the counter stops */
        for (u32 guard = 0; guard < ms * 200000u + 1000u; guard++) {
            if ((timer_now() - start) >= ms * T0_HZ_PER_MS)
                return;
        }
        timer_source = 0;          /* the counter stopped advancing: fall back for the rest of the run */
        return;
    }
    while (ms--)
        spin(LOOPS_PER_MS);
}
