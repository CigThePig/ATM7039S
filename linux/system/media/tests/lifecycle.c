// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* Runs the selected driver functions with modeled MMIO, clocks and regmap. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint32_t u32;
#define BIT(n) (1U << (n))
#define GENMASK(h, l) ((~0U << (l)) & (~0U >> (31 - (h))))
#define FIELD_PREP(mask, v) (((v) << __builtin_ctz(mask)) & (mask))
#define ATC2603C_AUDIOINOUT_CTL 0x50
#define ATC2603C_CMU_DEVRST 0x24
#define ATC2603C_CMU_DEVRST_AUDIO BIT(4)
#define ATC2603C_PAD_EN 0x30
#define ATC2603C_PMU_BDG_CTL 0x31
#define cond_resched() ((void)0)
#define msleep(ms) ((void)(ms))
#define mdelay(ms) ((void)(ms))
#define work_busy(work) false
#define spin_lock_irqsave(lock, flags) ((void)(flags))
#define spin_unlock_irqrestore(lock, flags) ((void)(flags))
#define dev_err(...) ((void)0)
#define dev_err_ratelimited(...) ((void)0)
#define READ_ONCE(value) (value)
#define msecs_to_jiffies(ms) (ms)
#define schedule_delayed_work(work, ms) ((void)(ms))
#define readl_poll_timeout(addr, v, condition, delay, timeout) \
	((v) = readl(addr), (condition) ? 0 : -ETIMEDOUT)

struct clk { unsigned long rate; };
struct regmap { unsigned int attempts, fail_at; u32 regs[128]; };
struct atm7039s_audio {
	struct regmap *pmic;
	void *i2s, *gpio;
	struct clk *pll, *tx, *rx;
	unsigned int rate, antipop_words, starts, stops, amp_changes;
	bool prepared, running, spk_switch, headphone, amp_on, dead;
};
struct fb_state {
	struct { u32 yoffset; } var;
	struct { u32 line_length; } fix;
};
struct atm_disp {
	void *de;
	struct fb_state *fb;
	u32 pages_dma, fb_base, saved_ba0, last_latch_us;
	u32 fb_takeovers, fb_returns;
	bool flipped, fb_owns, fb_stuck;
	int layer;
};
struct snd_pcm_substream { int unused; };
struct component { struct atm7039s_audio *card; };
struct snd_soc_dai { struct component *component; };
enum {
	SNDRV_PCM_TRIGGER_START, SNDRV_PCM_TRIGGER_RESUME, SNDRV_PCM_TRIGGER_PAUSE_RELEASE,
	SNDRV_PCM_TRIGGER_STOP, SNDRV_PCM_TRIGGER_SUSPEND, SNDRV_PCM_TRIGGER_PAUSE_PUSH,
};

static unsigned int latches, failed_latches, canceled_work;
static bool inherited_valid;
static bool clock_fault;

static u32 readl(const void *p) { return *(const u32 *)p; }
static void writel(u32 value, void *p) { *(u32 *)p = value; }
static int clk_set_rate(struct clk *clock, unsigned long rate)
{
	if (clock_fault)
		return -EIO;
	clock->rate = rate;
	return 0;
}
static unsigned long clk_get_rate(struct clk *clock) { return clock->rate; }
static int regmap_update_bits(struct regmap *map, unsigned int reg, u32 mask, u32 value)
{
	if (++map->attempts == map->fail_at)
		return -EIO;
	assert(reg < sizeof(map->regs) / sizeof(map->regs[0]));
	map->regs[reg] = (map->regs[reg] & ~mask) | (value & mask);
	return 0;
}
static int regmap_write(struct regmap *map, unsigned int reg, u32 value)
{
	return regmap_update_bits(map, reg, ~0U, value);
}
static struct atm7039s_audio *card_priv(struct atm7039s_audio *a) { return a; }
#define cancel_delayed_work_sync(work) (++canceled_work)
static bool inherited_ok(struct atm_disp *d) { return inherited_valid; }
static int fcr_latch(struct atm_disp *d, u32 *duration)
{
	++latches;
	return failed_latches & BIT(latches) ? -ETIMEDOUT : 0;
}

#include "media-functions.h"

static void check_audio(void)
{
	struct clk pll = {0}, tx = {0}, rx = {0};
	struct regmap pmic = {0};
	u32 i2s[16] = {0}, gpio[32] = {0};
	struct atm7039s_audio a = { .pmic = &pmic, .i2s = i2s, .gpio = gpio,
				   .pll = &pll, .tx = &tx, .rx = &rx };
	struct component component = { .card = &a };
	struct snd_soc_dai dai = { .component = &component };
	unsigned int codec_writes;

	assert(codec_init(&a) == 0);
	assert(a.antipop_words > ANTIPOP_HIGH_WORDS);
	codec_writes = pmic.attempts;
	assert(codec_writes > 25);
	for (unsigned int fail = 1; fail <= codec_writes; ++fail) {
		memset(&pmic, 0, sizeof(pmic));
		memset(i2s, 0, sizeof(i2s));
		pmic.fail_at = fail;
		assert(codec_init(&a) == -EIO && pmic.attempts == fail);
		assert(playback_idle(&a, false) == 0);
		assert(!(i2s[0] & I2S_CTL_EN));
		assert(gpio[GPIO_BDAT / 4] & SPEAKER_BIT);
		assert(!(pmic.regs[DAC_ANALOG1] & DAC_ANALOG1_PLAY));
		assert(!(pmic.regs[AUDIOINOUT_CTL] & BIT(1)));
	}
	clock_fault = true;
	assert(pa_up(&a) == -EIO);
	clock_fault = false;
	i2s[I2S_FIFOCTL / 4] = I2S_FIFOCTL_TXFULL;
	assert(pa_up(&a) == -ETIMEDOUT);
	i2s[I2S_FIFOCTL / 4] = 0;

	a.spk_switch = true;
	for (unsigned int step = 1; step <= 4; ++step) {
		pmic.fail_at = pmic.attempts + step;
		assert(atm7039s_prepare(NULL, &dai) == -EIO);
		assert(atm7039s_trigger(NULL, SNDRV_PCM_TRIGGER_START, &dai) == -EIO);
		assert(!a.prepared && !a.running && !a.amp_on);
	}
	assert(atm7039s_prepare(NULL, &dai) == 0);
	assert(atm7039s_trigger(NULL, SNDRV_PCM_TRIGGER_START, &dai) == 0);
	assert(a.running && a.amp_on && !(gpio[GPIO_BDAT / 4] & SPEAKER_BIT));
	assert(atm7039s_trigger(NULL, SNDRV_PCM_TRIGGER_STOP, &dai) == 0);
	assert(!a.amp_on && a.starts == a.stops && !(i2s[0] & I2S_CTL_EN));
	gpio[GPIO_ADAT / 4] = EARPHONE_BIT;
	assert(atm7039s_trigger(NULL, SNDRV_PCM_TRIGGER_START, &dai) == 0);
	assert(a.running && !a.amp_on && (gpio[GPIO_BDAT / 4] & SPEAKER_BIT));
	pmic.fail_at = pmic.attempts + 1;
	assert(playback_idle(&a, true) == -EIO);
	assert(pmic.attempts == pmic.fail_at + 1); /* DAC disable after failed mute. */
	assert(a.dead && !a.running && !a.amp_on && canceled_work);
	assert(atm7039s_trigger(NULL, SNDRV_PCM_TRIGGER_START, &dai) == -EIO);
}

static void check_display(void)
{
	u32 regs[0x500 / sizeof(u32)] = {0};
	struct fb_state fb = { .var.yoffset = 480, .fix.line_length = 2560 };
	struct atm_disp d = { .de = regs, .fb = &fb, .pages_dma = 0x20000000, .fb_base = 0x10000000 };
	u32 *base = (u32 *)(d.de + DE_OVL_BA0(d.layer));

	*base = d.fb_base;
	assert(fb_take_locked(&d) == -ESTALE && latches == 0 && *base == d.fb_base);
	inherited_valid = true;
	assert(fb_take_locked(&d) == 0 && d.fb_owns);
	assert(*base == d.pages_dma + 480 * 2560);
	assert(fb_take_locked(&d) == -EBUSY);
	assert(fb_return_locked(&d) == 0 && !d.fb_owns && *base == d.fb_base);

	latches = 0;
	failed_latches = BIT(2);
	assert(fb_take_locked(&d) == -ETIMEDOUT);
	assert(!d.fb_owns && !d.fb_stuck && *base == d.fb_base);

	latches = 0;
	failed_latches = BIT(2) | BIT(3);
	assert(fb_take_locked(&d) == -ETIMEDOUT);
	assert(d.fb_owns && d.fb_stuck);
	assert(fb_take_locked(&d) == -EBUSY && latches == 3);
}

int main(void)
{
	check_audio();
	check_display();
	return 0;
}
