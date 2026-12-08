/* Compile Linux L0 /init and the pinned PMIC C object together against a host model. */
#include <assert.h>
#include <stdio.h>

#define ATM_BUILD_ID "host-trace"
#define ATM_PROFILE 0
#define ATM_L0_DIAG
#define main linux_init_main
#include "../../../linux/initramfs/part3/init.c"
#undef main

static u32 clock_ms;
static int frozen;

int msleep(unsigned ms)
{
	clock_ms += ms;
	return 0;
}

unsigned test_sleep(unsigned sec)
{
	/* Successful simulated termination runs forever on the guest. Export the RAM record in the test. */
	if (sec == 60) {
		assert(sim_powered_off && sim_writes == 3);
		assert(fwrite(l0_export, 1, l0_export_len, stderr) == l0_export_len);
		exit(0);
	}
	clock_ms += sec * 1000u;
	return 0;
}

long my_syscall2(long nr, long clock, void *p)
{
	(void)nr;
	(void)clock;
	long long ts[] = {clock_ms / 1000u, clock_ms % 1000u * 1000000u};

	memcpy(p, ts, sizeof(ts));
	if (!frozen)
		clock_ms++;
	return 0;
}

long my_syscall3(long nr, long action, void *p, long size)
{
	static const char message[] = "[0.0] Linux version 6.12.0 synthetic fixture\n";

	(void)nr;
	if (action == 9)
		return sizeof(message) - 1;
	assert(action == 3 && size >= (long)sizeof(message));
	memcpy(p, message, sizeof(message) - 1);
	return sizeof(message) - 1;
}

int main(int argc, char **argv)
{
	assert(argc == 3);
	int fault = atoi(argv[1]);

	frozen = fault == 101;
	sim = fault != 100;
	sim_init();
	sim_pmic[0] = 0xe0cb;
	sim_pmic[1] = 0x200f;
	sim_pmic[3] = (u16)strtoul(argv[2], NULL, 16);
	if (fault >= 0 && fault <= SIM_POWER_STAYS)
		sim_fault = (enum sim_fault)fault;
	if (fault == 101)
		sim_fault = SIM_LOST_CMD;
	if (fault == 102)
		sim_pmic[0xff] = 0x0000;
	if (fault == 103)
		sim_pmic[0x02] |= POWER_KEY_DOWN;
	if (fault == 104) {
		/* Saturation is outside normal CP11 bounds. It must never overwrite a prior record. */
		trace_count = TRACE_CAP;
		trace_xfers[TRACE_CAP - 1].phase = PH_IDENTITY;
		trace_begin(PH_IDENTITY);
		i2c_write32(I2C1, 0x80);
		assert(trace_count == TRACE_CAP && trace_dropped == 1);
		assert(trace_xfers[TRACE_CAP - 1].phase == PH_IDENTITY);
		trace_begin(0);
		return 0;
	}
	strcpy(kernel_build, "host-kernel");
	l0_capture_klog();
	termination();
	assert(!sim_powered_off);
	if (sim_fault == SIM_DELAY_CTL3 || sim_fault == SIM_STALE_RX)
		assert(sim_pmic[3] == ((u16)strtoul(argv[2], NULL, 16) & ~0xc000u));
	assert(fwrite(l0_export, 1, l0_export_len, stderr) == l0_export_len);
}
