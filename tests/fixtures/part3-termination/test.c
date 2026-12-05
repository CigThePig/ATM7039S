/* Execute the real profile-0 termination code on a host with fake bus/PMIC inputs. */
#include <assert.h>
#include <stdio.h>

#define ATM_BUILD_ID "host-test"
#define ATM_PROFILE 0
#define main linux_init_main
#include "../../../linux/initramfs/part3/init.c"
#undef main

static u32 i2c_page[1024], cmu_page[1024], clock_ms;
static int mode, samples, waits, last_sleep, read_count, write_count;
static u8 reads[110], writes[3];
enum failure {
	NONE, NO_GATE, BAD_ID_READ, WRONG_ID, HELD_THEN_RELEASED, HELD, KEY_READ_FAIL,
	KEY_READ_FAIL_LATER, GATE_FAIL_LATER, DEADLINE, NO_EN_S1, NO_WAKE,
	CTL0_WRITE_FAIL, CTL0_VERIFY_FAIL, CTL3_WRITE_FAIL, CTL3_VERIFY_FAIL, CTL1_WRITE_FAIL,
	GATE_FAIL_AFTER_CTL3, PENDING_RELEASED, FROZEN_CLOCK, MAPPING_FAIL,
};

int msleep(unsigned ms)
{
	assert(ms == POWER_SAMPLE_MS);
	waits++;
	if (mode != FROZEN_CLOCK)
		clock_ms += ms;
	return 0;
}

unsigned test_sleep(unsigned sec)
{
	last_sleep = sec;
	return 0;
}

long my_syscall2(long nr, long clock, void *p)
{
	(void)nr;
	(void)clock;
	long long ts[] = {clock_ms / 1000u, clock_ms % 1000u * 1000000u};

	memcpy(p, ts, sizeof(ts));
	return 0;
}

static int slot(u32 phys)
{
	for (int i = 0; i < LM_PAGES; i++)
		if (LM_PAGE[i] == phys)
			return i;
	abort();
}

static void gate(int available)
{
	cmu_page[(LMEAS[LM_CMU_DEVCLKEN1].address & 0xfff) / 4] = available ? 1u << 15 : 0;
}

int __real_pmic_read(u8 reg, u16 *value);
int __real_pmic_write_verified(u8 reg, u16 mask, u16 value, u16 *before, u16 *after);

int __wrap_pmic_read(u8 reg, u16 *value)
{
	if (sim)
		return __real_pmic_read(reg, value);
	assert(read_count < (int)sizeof(reads));
	reads[read_count++] = reg;
	switch (reg) {
	case 0xff:
		*value = mode == WRONG_ID ? 0 : 0x00ca;
		return mode == BAD_ID_READ ? ST_NACK : ST_OK;
	case 0x02:
		samples++;
		if (mode == KEY_READ_FAIL || (mode == KEY_READ_FAIL_LATER && samples == 2))
			return ST_DABORT;
		if (mode == GATE_FAIL_LATER)
			gate(0);
		if (mode == DEADLINE)
			clock_ms += POWER_RELEASE_MS;
		*value = 0x6004;  /* all pending, level released unless explicitly set */
		if (mode == HELD || mode == FROZEN_CLOCK || mode == GATE_FAIL_LATER ||
		    ((mode == HELD_THEN_RELEASED || mode == KEY_READ_FAIL_LATER) && samples == 1))
			*value |= POWER_KEY_DOWN;
		return ST_OK;
	case 0x01:
		*value = mode == NO_EN_S1 ? 0 : 1;
		return ST_OK;
	case 0x00:
		*value = mode == NO_WAKE ? 0 : 0x2000;
		return ST_OK;
	default:
		abort();
	}
}

int __wrap_pmic_write_verified(u8 reg, u16 mask, u16 value, u16 *before, u16 *after)
{
	assert(write_count < (int)sizeof(writes));
	writes[write_count++] = reg;
	if (sim)
		return __real_pmic_write_verified(reg, mask, value, before, after);
	assert(reg == 0 || reg == 3 || reg == 1);
	assert(mask == (reg == 0 ? TERM_MASK0 : reg == 3 ? TERM_MASK1 : TERM_MASK2));
	assert(value == (reg == 0 ? TERM_VALUE0 : reg == 3 ? TERM_VALUE1 : TERM_VALUE2));
	if (reg == 0 && mode == CTL0_WRITE_FAIL)
		return ST_NACK;
	if (reg == 0 && mode == CTL0_VERIFY_FAIL)
		return ST_INVALID;
	if (reg == 3 && mode == CTL3_WRITE_FAIL)
		return ST_NACK;
	if (reg == 3 && mode == CTL3_VERIFY_FAIL)
		return ST_INVALID;
	if (reg == 3 && mode == GATE_FAIL_AFTER_CTL3)
		gate(0);
	if (reg == 1 && mode == CTL1_WRITE_FAIL)
		return ST_TIMEOUT;
	return ST_OK;
}

static void fixture(void)
{
	int i2c = slot(I2C1);
	int cmu = slot(LMEAS[LM_CMU_DEVCLKEN1].address & ~0xfffu);

	page_state[i2c] = page_state[cmu] = 1;
	page_va[i2c] = i2c_page;
	page_va[cmu] = cmu_page;
	i2c_page[0] = 0x80;
	i2c_page[1] = 0x10;
	gate(1);
}

int main(int argc, char **argv)
{
	assert(argc == 2);
	mode = atoi(argv[1]);
	fixture();
	if (mode == MAPPING_FAIL) {
		u16 data = 0xffff;

		page_state[slot(I2C1)] = 0;
		probe_fault.kind = 0;
		i2c_write32(I2C1, 0x80);
		assert(probe_fault.kind != 0);
		assert(page_state[slot(I2C1)] == -1);
		assert(__real_pmic_read(0xff, &data) == ST_DABORT && data == 0xffff);
		assert(!termination_bus_ready());
		return 0;
	}
	if (mode == 100) {
		/* Exercise the real pinned transport through the in-process controller. */
		u16 before, after;

		sim = 1;
		sim_init();
		assert(termination_bus_ready());
		assert(__real_pmic_read(0xff, &before) == ST_OK && before == 0x00ca);
		sim_pmic[0] = (sim_pmic[0] & ~TERM_MASK0) | TERM_VALUE0;
		assert(__real_pmic_write_verified(TERM_REG0, TERM_MASK0, TERM_VALUE0, &before, &after) == ST_OK);
		assert(before == after && sim_writes == 0);
		return 0;
	}
	if (mode == 101) {
		const char valid[] = "anbernic,rg35xx-atm7039s\0actions,atm7039s";
		const char partial[] = "anbernic,rg35xx-atm7039s\0actions,atm7039s-unrelated";
		const char wrong_board[] = "anbernic,rg35xx-h700\0actions,atm7039s";

		assert(is_original_rg35xx(valid, sizeof(valid)));
		assert(!is_original_rg35xx(valid, sizeof(valid) - 1));
		assert(!is_original_rg35xx(valid, -1));
		assert(!is_original_rg35xx(partial, sizeof(partial)));
		assert(!is_original_rg35xx(wrong_board, sizeof(wrong_board)));
		assert(!allowlisted(LMEAS[LM_SCU_CTRL].address));
		return 0;
	}
	if (mode == NO_GATE)
		gate(0);
	termination();
	assert((mode == NO_GATE && read_count == 0) || reads[0] == 0xff);
	if (mode == BAD_ID_READ || mode == WRONG_ID)
		assert(read_count == 1);
	else if (mode != NO_GATE)
		assert(reads[1] == 0x02);
	if (mode == HELD || mode == FROZEN_CLOCK)
		assert(samples == 100 && waits == 99 && read_count == 101);
	if (mode == HELD_THEN_RELEASED || mode == KEY_READ_FAIL_LATER)
		assert(samples == 2 && waits == 1);
	if (mode == GATE_FAIL_LATER)
		assert(samples == 1 && waits == 1);
	if (mode == DEADLINE)
		assert(samples == 1 && waits == 0);
	if (mode == NONE || mode == HELD_THEN_RELEASED || mode == PENDING_RELEASED || mode == CTL1_WRITE_FAIL) {
		assert(write_count == 3 && writes[0] == 0 && writes[1] == 3 && writes[2] == 1);
		assert(last_sleep == (mode == CTL1_WRITE_FAIL ? 1 : 3));
	} else if (mode == CTL0_WRITE_FAIL || mode == CTL0_VERIFY_FAIL) {
		assert(write_count == 1 && writes[0] == 0);
	} else if (mode == CTL3_WRITE_FAIL || mode == CTL3_VERIFY_FAIL || mode == GATE_FAIL_AFTER_CTL3) {
		assert(write_count == 2 && writes[0] == 0 && writes[1] == 3);
	} else {
		assert(write_count == 0);
	}
	return 0;
}
