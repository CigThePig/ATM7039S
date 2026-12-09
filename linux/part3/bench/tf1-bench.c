// SPDX-License-Identifier: GPL-2.0-only
/*
 * Read-only SD2 test bench for the original RG35XX only (L0-BENCH).
 * Probe performs no SD register I/O. Requests run N, D, then M once per boot:
 *   N  two CMD17 reads of adjacent sectors after discovery, without SCR
 *   D  ACMD51, CMD17 (the OBS-012 comparison)
 *   M  two sectors in one CMD18, then CMD12 and CMD13, without SCR
 * Each sector is verified against its own digest from the pinned image.
 * A transport failure disables further runs until reboot.
 * This driver never registers an MMC host or block device.
 */
#include <crypto/sha2.h>
#include <linux/completion.h>
#include <linux/delay.h>
#include <linux/fs.h>
#include <linux/dma-mapping.h>
#include <linux/interrupt.h>
#include <linux/io.h>
#include <linux/iopoll.h>
#include <linux/miscdevice.h>
#include <linux/mmc/mmc.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/sprintf.h>
#include <linux/stdarg.h>
#include <linux/uaccess.h>

#include "tf1-bench-oracle.h"

#define SD_EN                  0x00
#define SD_CTL                 0x04
#define SD_STATE               0x08
#define SD_CMD                 0x0c
#define SD_ARG                 0x10
#define SD_RSP0                0x14
#define SD_RSP1                0x18
#define SD_BLK_SIZE            0x2c
#define SD_BLK_NUM             0x30
#define SD_BUF_SIZE            0x34

#define SD_ENABLE              (BIT(10) | BIT(7)) /* Pull-up, enable, 1 bit */
#define SD_BSEL                BIT(6)
#define SD_TS                  BIT(7)
#define SD_TEIE                BIT(6)
#define SD_TEI                 BIT(5)
#define SD_DAT0                BIT(7)
#define SD_CLNR                BIT(4)
#define SD_CRC7                BIT(0)
#define SD_ERRORS              (BIT(15) | SD_CLNR | BIT(2) | BIT(1) | SD_CRC7)
#define SD_LOW_DELAYS          (0xff << 16)
#define SD_DATA_CTL            (BIT(31) | (0x64 << 24) | BIT(6))

#define DMA_MODE               0x00
#define DMA_SRC                0x04
#define DMA_DST                0x08
#define DMA_FRAME_LEN          0x0c
#define DMA_FRAME_CNT          0x10
#define DMA_SRC_STRIDE         0x1c
#define DMA_DST_STRIDE         0x20
#define DMA_START              0x24
/* Vendor sources call this ACP_ATTRIBUTE, upstream calls it PAUSE (PR #13). */
#define DMA_REG_28             0x28
#define DMA_INT_CTL            0x40
#define DMA_SD2_TO_DDR         0x00080804
#define SD2_FIFO               0xb0238028
#define SD2_GATE               BIT(7)
#define DMA_GATE               BIT(1)
#define SD2_RESET_N            BIT(9)
#define DMA_RESET_N            BIT(0)
#define DMA_POWERED            (BIT(12) | BIT(8))
/* Stock SD2 identification divider with DEVPLL 0x1164, nominal SDCLK 180 kHz. */
#define SD2_CLK_MASK           (BIT(9) | BIT(8) | GENMASK(4, 0))
#define SD2_ID_DIVIDER         0x10c
#define SCR_BYTES              8
#define MULTI_BLOCKS           2
#define COMMAND_US             150000
#define DATA_MS                400
#define TF1_RESULT_BYTES       768

enum tf1_step {
	GO_IDLE, SEND_IF_COND, APP_CMD, SEND_OP_COND, SEND_CID, SEND_RCA,
	SEND_CSD, SELECT_CARD, SEND_STATUS, SEND_SCR, READ_SECTOR, READ_MULTIPLE,
	STOP_TRANSMISSION,
};

struct tf1_cmd {
	u16 bytes;
	u8 opcode, mode;
	bool r1;
};

static const struct tf1_cmd commands[] = {
	[GO_IDLE]      = { .opcode =  0, .mode = 0 },
	[SEND_IF_COND] = { .opcode =  8, .mode = 1 },
	[APP_CMD]      = { .opcode = 55, .mode = 1, .r1 = true },
	[SEND_OP_COND] = { .opcode = 41, .mode = 1 },
	[SEND_CID]     = { .opcode =  2, .mode = 2 },
	[SEND_RCA]     = { .opcode =  3, .mode = 1 },
	[SEND_CSD]     = { .opcode =  9, .mode = 2 },
	[SELECT_CARD]  = { .opcode =  7, .mode = 1, .r1 = true },
	[SEND_STATUS]  = { .opcode = 13, .mode = 1, .r1 = true },
	[SEND_SCR]     = { .opcode = 51, .mode = 4, .r1 = true, .bytes = SCR_BYTES },
	[READ_SECTOR]  = { .opcode = 17, .mode = 4, .r1 = true, .bytes = TF1_SECTOR_BYTES },
	[READ_MULTIPLE] = { .opcode = 18, .mode = 4, .r1 = true, .bytes = TF1_SECTOR_BYTES },
	[STOP_TRANSMISSION] = { .opcode = 12, .mode = 3, .r1 = true },
};

/* R1 error fields plus SWITCH_ERROR/AKE_SEQ_ERROR. */
#define SD_R1_ERRORS           (R1_STATUS(0xffffffff) | BIT(7) | BIT(3))
#define SD_OCR_ARG             (BIT(30) | 0x00ff8000)
#define SD_OCR_READY_CCS       (BIT(31) | BIT(30))
#define POISON_SCR             0xa5
#define POISON_SECTOR          0x5a

struct tf1 {
	void __iomem *sd, *dma, *clk, *gates, *pll, *pads, *power;
	struct completion irq_done;
	struct device *dev;
	u8 *buffer;
	dma_addr_t bus;
	u32 clock_before, status;
	const char *stage;
	u8 opcode;
	/* Bench state: one instance, serialized by lock. */
	struct miscdevice misc;
	struct mutex lock;
	int irq;
	bool disabled;
	bool multi_open;
	unsigned int runs;
	size_t used;
	char result[TF1_RESULT_BYTES];
};

static struct tf1 bench;

static irqreturn_t tf1_irq(int irq, void *arg)
{
	struct tf1 *t = arg;
	u32 status = readl(t->sd + SD_STATE);

	if ((status & (SD_TEIE | SD_TEI)) != (SD_TEIE | SD_TEI))
		return IRQ_NONE;
	writel(SD_TEI, t->sd + SD_STATE); /* W1C, also masks the source */
	readl(t->sd + SD_STATE);
	t->status = status;
	complete(&t->irq_done);
	return IRQ_HANDLED;
}

static int tf1_dma_arm(struct tf1 *t, unsigned int blocks, unsigned int block_size, u8 poison)
{
	if (readl(t->dma + DMA_START) & 1)
		return -EBUSY;

	memset(t->buffer, poison, PAGE_SIZE);
	dma_wmb();
	writel(0, t->dma + DMA_INT_CTL);
	writel(0, t->dma + DMA_REG_28);
	writel(0, t->dma + DMA_SRC_STRIDE);
	writel(0, t->dma + DMA_DST_STRIDE);
	writel(DMA_SD2_TO_DDR, t->dma + DMA_MODE);
	writel(SD2_FIFO, t->dma + DMA_SRC);
	writel(lower_32_bits(t->bus), t->dma + DMA_DST);
	/* The shipped U-Boot's CMD17/CMD18 replay writes blocks then block size. */
	writel(blocks, t->dma + DMA_FRAME_LEN);
	writel(block_size, t->dma + DMA_FRAME_CNT);
	if (readl(t->dma + DMA_MODE) != DMA_SD2_TO_DDR ||
	    readl(t->dma + DMA_SRC) != SD2_FIFO ||
	    readl(t->dma + DMA_DST) != t->bus ||
	    readl(t->dma + DMA_FRAME_LEN) != blocks ||
	    readl(t->dma + DMA_FRAME_CNT) != block_size ||
	    readl(t->dma + DMA_INT_CTL) || readl(t->dma + DMA_REG_28) ||
	    readl(t->dma + DMA_SRC_STRIDE) || readl(t->dma + DMA_DST_STRIDE))
		return -EIO;

	writel(1, t->dma + DMA_START);
	return (readl(t->dma + DMA_START) & 1) ? 0 : -EIO;
}

static int tf1_command(struct tf1 *t, enum tf1_step step, u32 arg, u32 *response)
{
	const struct tf1_cmd *cmd = &commands[step];
	unsigned int blocks = step == READ_MULTIPLE ? MULTI_BLOCKS : 1;
	unsigned int bytes = cmd->bytes * blocks;
	u8 poison = step == SEND_SCR ? POISON_SCR : POISON_SECTOR;
	u32 flags = SD_ERRORS, ctl, rsp_hi, result;
	int ret;

	t->opcode = cmd->opcode;
	if (readl(t->sd + SD_CTL) & SD_TS)
		return -EBUSY;

	/* Never enables an SDIO interrupt or carries an inherited TEI forward. */
	writel(SD_TEI, t->sd + SD_STATE);
	if (readl(t->sd + SD_STATE) & (SD_TEI | SD_TEIE))
		return -EIO;
	writel(arg, t->sd + SD_ARG);
	writel(cmd->opcode, t->sd + SD_CMD);
	ctl = SD_LOW_DELAYS | SD_TS | cmd->mode;
	if (bytes) {
		t->stage = "DMA arm";
		reinit_completion(&t->irq_done);
		writel(SD_ENABLE | SD_BSEL, t->sd + SD_EN);
		writel(blocks, t->sd + SD_BLK_NUM);
		writel(cmd->bytes, t->sd + SD_BLK_SIZE);
		/* Owl MMC caps the buffer at one sector even for a larger transfer. */
		writel(min(bytes, TF1_SECTOR_BYTES), t->sd + SD_BUF_SIZE);
		ret = tf1_dma_arm(t, blocks, cmd->bytes, poison);
		if (ret)
			return ret;
		t->status = 0;
		writel(SD_TEIE, t->sd + SD_STATE);
		ctl |= SD_DATA_CTL;
	}

	t->stage = bytes ? "SD2 data IRQ" : "card command";
	if (step == READ_MULTIPLE)
		t->multi_open = true;
	writel(ctl, t->sd + SD_CTL);
	if (bytes && !wait_for_completion_timeout(&t->irq_done, msecs_to_jiffies(DATA_MS)))
		return -ETIMEDOUT;
	ret = readl_poll_timeout(t->sd + SD_CTL, result, !(result & SD_TS), 100, COMMAND_US);
	if (ret)
		return ret;
	t->status = readl(t->sd + SD_STATE) | (bytes ? t->status : 0);
	if (step == SEND_OP_COND)
		flags &= ~SD_CRC7; /* R3 has no response CRC */
	if (t->status & flags)
		return -EILSEQ;
	if (cmd->mode && cmd->mode != 2) {
		rsp_hi = readl(t->sd + SD_RSP1);
		result = (rsp_hi << 24) | (readl(t->sd + SD_RSP0) >> 8);
		if (step != SEND_OP_COND && ((rsp_hi >> 8) & 0x3f) != cmd->opcode)
			return -EPROTO;
		if (cmd->r1 && (result & SD_R1_ERRORS))
			return -EPROTO;
		if ((step == SELECT_CARD || step == STOP_TRANSMISSION) &&
		    readl_poll_timeout(t->sd + SD_STATE, ctl, ctl & SD_DAT0, 100, COMMAND_US))
			return -ETIMEDOUT;
		if (response)
			*response = result;
	}

	if (bytes) {
		t->stage = "DMA completion";
		ret = readl_poll_timeout(t->dma + DMA_START, result, !(result & 1), 100,
					 DATA_MS * 1000);
		if (ret)
			return ret;
		dma_rmb();
		if (!memchr_inv(t->buffer, poison, bytes) ||
		    memchr_inv(t->buffer + bytes, poison, PAGE_SIZE - bytes))
			return -EIO;
		dev_notice(t->dev, "TF1: CMD%u SD2 IRQ and DMA0 complete\n", cmd->opcode);
	}
	return 0;
}

static int tf1_app(struct tf1 *t, u32 rca, enum tf1_step step, u32 *response)
{
	u32 r1;
	int ret = tf1_command(t, APP_CMD, rca, &r1);

	if (ret)
		return ret;
	if (!(r1 & R1_APP_CMD))
		return -EPROTO;
	return tf1_command(t, step, step == SEND_OP_COND ? SD_OCR_ARG : 0, response);
}

static int tf1_discover(struct tf1 *t, u32 *rca_out)
{
	u32 result, rca, ocr;
	int ret, attempt;
	unsigned long deadline;

	t->stage = "initial clocks";
	/* TM8, TCN=5, 80 cycles at the identification divider. */
	writel(SD_LOW_DELAYS | SD_TS | (5 << 8) | 8, t->sd + SD_CTL);
	ret = readl_poll_timeout(t->sd + SD_CTL, result, !(result & SD_TS), 100, COMMAND_US);
	if (ret)
		return ret;

	ret = tf1_command(t, GO_IDLE, 0, NULL);
	if (ret)
		return ret;
	usleep_range(1000, 2000);
	ret = tf1_command(t, SEND_IF_COND, 0x1aa, &result);
	if (ret || (result & 0xfff) != 0x1aa)
		return ret ?: -EPROTO;

	deadline = jiffies + msecs_to_jiffies(1500);
	for (attempt = 0; ; attempt++) {
		ret = tf1_app(t, 0, SEND_OP_COND, &ocr);
		if (ret)
			return ret;
		if (ocr & BIT(31))
			break;
		if (attempt == 74 || time_after_eq(jiffies, deadline))
			return -ETIMEDOUT;
		msleep(20);
	}
	if ((ocr & SD_OCR_READY_CCS) != SD_OCR_READY_CCS || !(ocr & 0x00ff8000))
		return -EPROTO;

	ret = tf1_command(t, SEND_CID, 0, NULL);
	if (ret)
		return ret;
	ret = tf1_command(t, SEND_RCA, 0, &result);
	if (ret || !(result >> 16) || (result & 0xe000))
		return ret ?: -EPROTO;
	rca = result & 0xffff0000;
	ret = tf1_command(t, SEND_CSD, rca, NULL);
	if (ret)
		return ret;
	ret = tf1_command(t, SELECT_CARD, rca, NULL);
	if (ret)
		return ret;
	ret = tf1_command(t, SEND_STATUS, rca, &result);
	if (ret || !mmc_ready_for_data(result))
		return ret ?: -EPROTO;
	dev_notice(t->dev, "TF1: SDHC/SDXC selected, OCR=%08x RCA=%04x\n", ocr, rca >> 16);
	*rca_out = rca;
	return 0;
}

static void tf1_note(struct tf1 *t, const char *fmt, ...)
{
	va_list args;

	va_start(args, fmt);
	t->used += vscnprintf(t->result + t->used, sizeof(t->result) - t->used, fmt, args);
	va_end(args);
}

/* The STATE register around one data transfer, as PR #13 recommends. */
static int tf1_transfer(struct tf1 *t, u32 arg, enum tf1_step step, const char *label)
{
	u32 before = readl(t->sd + SD_STATE);
	int ret = step == SEND_SCR ? tf1_app(t, arg, SEND_SCR, NULL) :
		  tf1_command(t, step, arg, NULL);

	tf1_note(t, "%s state=%08x>%08x\n", label, before, readl(t->sd + SD_STATE));
	return ret;
}

static int tf1_scr(struct tf1 *t, u32 rca)
{
	int ret;

	t->stage = "SCR";
	ret = tf1_transfer(t, rca, SEND_SCR, "scr");
	if (ret)
		return ret;
	t->stage = "SCR bytes";
	tf1_note(t, "scr bytes=%*phN\n", SCR_BYTES, t->buffer);
	if ((t->buffer[0] >> 4) || !(t->buffer[1] & 1))
		return -EPROTO;
	dev_notice(t->dev, "TF1: SCR 8 bytes %*phN\n", SCR_BYTES, t->buffer);
	return 0;
}

static const char *tf1_class(const u8 *digest, unsigned int index)
{
	if (!memcmp(digest, tf1_classes[index].sha256, SHA256_DIGEST_SIZE))
		return "correct";
	for (unsigned int i = 0; i < ARRAY_SIZE(tf1_classes); i++)
		if (!memcmp(digest, tf1_classes[i].sha256, SHA256_DIGEST_SIZE))
			return tf1_classes[i].name;
	return "unmatched";
}

static void tf1_report_sector(struct tf1 *t, unsigned int index, const u8 *data)
{
	u8 digest[SHA256_DIGEST_SIZE];
	const char *classification;

	sha256(data, TF1_SECTOR_BYTES, digest);
	classification = tf1_class(digest, index);
	tf1_note(t, "read%u class=%s sha256=%32phN\n", index + 1, classification, digest);
	pr_notice("TF1 LBA %u %s %16phN\n", TF1_LBA + index, classification, digest);
}

static int tf1_read_multiple(struct tf1 *t, u32 rca)
{
	u32 status;
	int ret;

	ret = tf1_transfer(t, TF1_LBA, READ_MULTIPLE, "multi");
	if (ret)
		return ret;
	ret = tf1_command(t, STOP_TRANSMISSION, 0, NULL);
	if (ret)
		return ret;
	ret = tf1_command(t, SEND_STATUS, rca, &status);
	if (ret || !mmc_ready_for_data(status))
		return ret ?: -EPROTO;
	t->multi_open = false;
	tf1_note(t, "stop status=%08x\n", status);
	for (unsigned int i = 0; i < MULTI_BLOCKS; i++)
		tf1_report_sector(t, i, t->buffer + i * TF1_SECTOR_BYTES);
	return 0;
}

static int tf1_map_resources(struct tf1 *t, struct platform_device *pdev)
{
	void __iomem *pads, *power, *pll;

	t->stage = "mapping";
	t->sd = devm_platform_ioremap_resource_byname(pdev, "sd2");
	t->dma = devm_platform_ioremap_resource_byname(pdev, "dma0");
	t->clk = devm_platform_ioremap_resource_byname(pdev, "sd2clk");
	t->gates = devm_platform_ioremap_resource_byname(pdev, "gates-reset");
	pll = devm_platform_ioremap_resource_byname(pdev, "devpll");
	pads = devm_platform_ioremap_resource_byname(pdev, "pads");
	power = devm_platform_ioremap_resource_byname(pdev, "power-status");
	if (IS_ERR(t->sd) || IS_ERR(t->dma) || IS_ERR(t->clk) || IS_ERR(t->gates) ||
	    IS_ERR(pll) || IS_ERR(pads) || IS_ERR(power))
		return -ENODEV;

	t->pll = pll;
	t->pads = pads;
	t->power = power;
	return 0;
}

/* Checked before every run: the inherited state this path relies on. */
static int tf1_inherited(struct tf1 *t)
{
	u32 gates, reset, pg;

	t->stage = "inherited power/pads";
	gates = readl(t->gates);
	reset = readl(t->gates + 8);
	pg = readl(t->power);
	t->clock_before = readl(t->clk);
	dev_notice(t->dev, "TF1: gates=%08x reset=%08x pg=%08x clk=%08x\n",
		   gates, reset, pg, t->clock_before);
	if ((gates & (DMA_GATE | SD2_GATE)) != (DMA_GATE | SD2_GATE) ||
	    (reset & (DMA_RESET_N | SD2_RESET_N)) != (DMA_RESET_N | SD2_RESET_N) ||
	    (pg & DMA_POWERED) != DMA_POWERED ||
	    (readl(t->pll) & (BIT(12) | BIT(8) | 0x7f)) != 0x1164 ||
	    (t->clock_before & BIT(9)) ||
	    !(readl(t->pads) & BIT(3)) || !(readl(t->pads + 0x18) & BIT(25)) ||
	    !(readl(t->pads + 0x1c) & BIT(2)))
		return -ENODEV;

	t->stage = "inherited SD2/DMA0 idle";
	if ((readl(t->sd + SD_CTL) & SD_TS) || (readl(t->dma + DMA_START) & 1))
		return -EBUSY;
	return 0;
}

static int tf1_cleanup(struct tf1 *t)
{
	u32 result;
	int ret;

	writel(0, t->dma + DMA_START);
	writel(SD_TEI, t->sd + SD_STATE);
	ret = readl_poll_timeout(t->dma + DMA_START, result, !(result & 1), 100, COMMAND_US);
	if (ret)
		dev_err(t->dev, "TF1: DMA0 stop unconfirmed, buffer stays reserved\n");

	/* Isolate a stuck transfer or an unconfirmed CMD18 stop until reboot. */
	if (t->multi_open || (readl(t->sd + SD_CTL) & SD_TS)) {
		writel(readl(t->gates + 8) & ~SD2_RESET_N, t->gates + 8);
		if (readl(t->gates + 8) & SD2_RESET_N) {
			dev_err(t->dev, "TF1: SD2 reset unconfirmed, retaining identification divider\n");
			return -EIO;
		}
	}
	writel(t->clock_before, t->clk);
	if (readl(t->clk) != t->clock_before)
		return -EIO;
	return ret;
}

/* One variant from an SD2 reset. Called with bench.lock held. */
static noinline int tf1_run(struct tf1 *t, char variant)
{
	unsigned int reads = variant == 'N' ? 2 : 1;
	u32 divider, reset, rca = 0;
	int ret, cleanup_ret, i;
	bool touched = false;

	t->used = 0;
	t->opcode = 0;
	tf1_note(t, "variant=%c run=%u\n", variant, ++t->runs);
	dev_notice(t->dev, "TF1: bench variant %c run %u starting\n", variant, t->runs);
	ret = tf1_inherited(t);
	if (ret)
		goto report;

	t->stage = "SD2 reset/identification clock";
	touched = true;
	reset = readl(t->gates + 8);
	writel(reset & ~SD2_RESET_N, t->gates + 8);
	if (readl(t->gates + 8) & SD2_RESET_N) {
		ret = -EIO;
		goto cleanup;
	}
	udelay(20);
	divider = (t->clock_before & ~SD2_CLK_MASK) | SD2_ID_DIVIDER;
	writel(divider, t->clk);
	writel(reset, t->gates + 8);
	if (readl(t->clk) != divider || readl(t->gates + 8) != reset) {
		ret = -EIO;
		goto cleanup;
	}
	usleep_range(1000, 2000);
	writel(SD_ENABLE, t->sd + SD_EN);
	writel(SD_TEI, t->sd + SD_STATE);
	enable_irq(t->irq);
	ret = tf1_discover(t, &rca);
	if (!ret && variant == 'D')
		ret = tf1_scr(t, rca);
	if (!ret && variant == 'M')
		ret = tf1_read_multiple(t, rca);
	for (i = 0; !ret && variant != 'M' && i < reads; i++) {
		char label[8] = "read1";

		label[4] = '1' + i;
		t->stage = "CMD17";
		ret = tf1_transfer(t, TF1_LBA + i, READ_SECTOR, label);
		if (ret)
			break;
		tf1_report_sector(t, i, t->buffer);
	}
	disable_irq(t->irq);

cleanup:
	if (ret) {
		tf1_note(t, "regs ctl=%08x state=%08x dma=%08x\n", readl(t->sd + SD_CTL),
			 readl(t->sd + SD_STATE), readl(t->dma + DMA_START));
		dev_err(t->dev, "TF1: CTL=%08x STATE=%08x DMA_START=%08x\n",
			readl(t->sd + SD_CTL), readl(t->sd + SD_STATE), readl(t->dma + DMA_START));
	}
	cleanup_ret = touched ? tf1_cleanup(t) : 0;
	if (!ret && cleanup_ret) {
		t->stage = "controller cleanup";
		ret = cleanup_ret;
	}
report:
	if (ret) {
		/* Fail closed: a stalled or partial transfer is never retried in this boot. */
		t->disabled = true;
		tf1_note(t, "result=fail stage=%s cmd=%u err=%d\ndisabled=1\n", t->stage, t->opcode, ret);
		pr_err("TF1 RESULT FAIL %c %s CMD%u (%d)\n", variant, t->stage, t->opcode, ret);
	} else {
		tf1_note(t, "result=ok\n");
		pr_notice("TF1 RESULT OK %c\n", variant);
	}
	return ret;
}

static ssize_t tf1_write(struct file *file, const char __user *buf, size_t len, loff_t *ppos)
{
	static const char variants[] = "NDM";
	char variant;
	ssize_t ret = 1;

	if (len != 1)
		return -EINVAL;
	if (copy_from_user(&variant, buf, 1))
		return -EFAULT;
	if (variant != 'N' && variant != 'D' && variant != 'M')
		return -EINVAL;
	mutex_lock(&bench.lock);
	if (bench.disabled)
		ret = -EIO;
	else if (variant != variants[bench.runs])
		ret = -EINVAL;
	else if (tf1_run(&bench, variant))
		ret = -EIO;
	mutex_unlock(&bench.lock);
	return ret;
}

static ssize_t tf1_read(struct file *file, char __user *buf, size_t len, loff_t *ppos)
{
	ssize_t ret;

	mutex_lock(&bench.lock);
	ret = simple_read_from_buffer(buf, len, ppos, bench.result, bench.used);
	mutex_unlock(&bench.lock);
	return ret;
}

static const struct file_operations tf1_fops = {
	.owner = THIS_MODULE,
	.write = tf1_write,
	.read = tf1_read,
	.llseek = noop_llseek,
};

static int tf1_probe(struct platform_device *pdev)
{
	struct tf1 *t = &bench;
	int ret;

	t->dev = &pdev->dev;
	mutex_init(&t->lock);
	dev_notice(t->dev, "TF1: read-only SD2 bench probing (no SD access)\n");
	ret = tf1_map_resources(t, pdev);
	if (ret)
		goto report;
	t->stage = "IRQ setup";
	t->irq = platform_get_irq(pdev, 0);
	if (t->irq < 0) {
		ret = t->irq;
		goto report;
	}
	init_completion(&t->irq_done);
	ret = request_irq(t->irq, tf1_irq, IRQF_NO_AUTOEN, "tf1-bench", t);
	if (ret)
		goto report;
	t->stage = "coherent buffer";
	ret = dma_set_mask_and_coherent(t->dev, DMA_BIT_MASK(32));
	if (ret)
		goto free_irq;
	t->buffer = dma_alloc_coherent(t->dev, PAGE_SIZE, &t->bus, GFP_KERNEL);
	if (!t->buffer) {
		ret = -ENOMEM;
		goto free_irq;
	}
	/*
	 * The stock DMAC addresses the board's low physical DDR aperture. The page
	 * stays assigned to channel zero until reboot, also after a failed run.
	 */
	if (!IS_ALIGNED(t->bus, PAGE_SIZE) || t->bus >= 0x0fb00000) {
		dma_free_coherent(t->dev, PAGE_SIZE, t->buffer, t->bus);
		ret = -ERANGE;
		goto free_irq;
	}
	t->stage = "device node";
	t->misc.minor = MISC_DYNAMIC_MINOR;
	t->misc.name = "atm7039s-tf1";
	t->misc.fops = &tf1_fops;
	t->misc.mode = 0600;
	ret = misc_register(&t->misc);
	if (!ret) {
		pr_notice("TF1 BENCH READY\n");
		return 0;
	}
	dma_free_coherent(t->dev, PAGE_SIZE, t->buffer, t->bus);
free_irq:
	free_irq(t->irq, t);
report:
	pr_err("TF1 BENCH UNAVAILABLE %s (%d)\n", t->stage, ret);
	/* Never reprobed: the bench simply stays unavailable. */
	return 0;
}

static const struct of_device_id tf1_match[] = {
	{ .compatible = "anbernic,rg35xx-atm7039s-tf1-bench" },
	{}
};

static struct platform_driver tf1_driver = {
	.driver = {
		.name = "atm7039s-tf1-bench",
		.of_match_table = tf1_match,
		.suppress_bind_attrs = true,
	},
};
builtin_platform_driver_probe(tf1_driver, tf1_probe);
