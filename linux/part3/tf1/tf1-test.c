// SPDX-License-Identifier: GPL-2.0-only
/*
 * One-shot native SD diagnostic for the original RG35XX only.
 * This driver never registers an MMC host, block device, or userspace API.
 */
#include <crypto/sha2.h>
#include <linux/completion.h>
#include <linux/delay.h>
#include <linux/dma-mapping.h>
#include <linux/interrupt.h>
#include <linux/io.h>
#include <linux/iopoll.h>
#include <linux/mmc/mmc.h>
#include <linux/of.h>
#include <linux/platform_device.h>

#include "tf1-oracle.h"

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
#define DMA_PAUSE              0x28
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
#define COMMAND_US             150000
#define DATA_MS                400

enum tf1_step {
	GO_IDLE, SEND_IF_COND, APP_CMD, SEND_OP_COND, SEND_CID, SEND_RCA,
	SEND_CSD, SELECT_CARD, SEND_STATUS, SEND_SCR, READ_SECTOR,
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
};

/* R1 error fields plus SWITCH_ERROR/AKE_SEQ_ERROR. */
#define SD_R1_ERRORS           (R1_STATUS(0xffffffff) | BIT(7) | BIT(3))
#define SD_OCR_ARG             (BIT(30) | 0x00ff8000)
#define SD_OCR_READY_CCS       (BIT(31) | BIT(30))
#define POISON_SCR             0xa5
#define POISON_SECTOR          0x5a

struct tf1 {
	void __iomem *sd, *dma, *clk, *gates;
	struct completion irq_done;
	struct device *dev;
	u8 *buffer;
	dma_addr_t bus;
	u32 clock_before, status;
	const char *stage;
	u8 opcode;
};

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

static int tf1_dma_arm(struct tf1 *t, unsigned int bytes, u8 poison)
{
	if (readl(t->dma + DMA_START) & 1)
		return -EBUSY;

	memset(t->buffer, poison, PAGE_SIZE);
	dma_wmb();
	writel(0, t->dma + DMA_INT_CTL);
	writel(0, t->dma + DMA_PAUSE);
	writel(0, t->dma + DMA_SRC_STRIDE);
	writel(0, t->dma + DMA_DST_STRIDE);
	writel(DMA_SD2_TO_DDR, t->dma + DMA_MODE);
	writel(SD2_FIFO, t->dma + DMA_SRC);
	writel(lower_32_bits(t->bus), t->dma + DMA_DST);
	/* Exact raw register order from the shipped U-Boot and OBS-003. */
	writel(1, t->dma + DMA_FRAME_LEN);
	writel(bytes, t->dma + DMA_FRAME_CNT);
	if (readl(t->dma + DMA_MODE) != DMA_SD2_TO_DDR ||
	    readl(t->dma + DMA_SRC) != SD2_FIFO ||
	    readl(t->dma + DMA_DST) != t->bus ||
	    readl(t->dma + DMA_FRAME_LEN) != 1 ||
	    readl(t->dma + DMA_FRAME_CNT) != bytes ||
	    readl(t->dma + DMA_INT_CTL) || readl(t->dma + DMA_PAUSE) ||
	    readl(t->dma + DMA_SRC_STRIDE) || readl(t->dma + DMA_DST_STRIDE))
		return -EIO;

	writel(1, t->dma + DMA_START);
	return (readl(t->dma + DMA_START) & 1) ? 0 : -EIO;
}

static int tf1_command(struct tf1 *t, enum tf1_step step, u32 arg, u32 *response)
{
	const struct tf1_cmd *cmd = &commands[step];
	unsigned int bytes = cmd->bytes;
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
		writel(1, t->sd + SD_BLK_NUM);
		writel(bytes, t->sd + SD_BLK_SIZE);
		writel(bytes, t->sd + SD_BUF_SIZE);
		ret = tf1_dma_arm(t, bytes, poison);
		if (ret)
			return ret;
		t->status = 0;
		writel(SD_TEIE, t->sd + SD_STATE);
		ctl |= SD_DATA_CTL;
	}

	t->stage = bytes ? "SD2 data IRQ" : "card command";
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
		if (step == SELECT_CARD &&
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

static int tf1_discover(struct tf1 *t)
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

	t->stage = "SCR";
	ret = tf1_app(t, rca, SEND_SCR, NULL);
	if (ret)
		return ret;
	t->stage = "SCR bytes";
	if ((t->buffer[0] >> 4) || !(t->buffer[1] & 1))
		return -EPROTO;
	dev_notice(t->dev, "TF1: SCR 8 bytes %*phN\n", SCR_BYTES, t->buffer);
	return 0;
}

static int tf1_preflight(struct tf1 *t, struct platform_device *pdev)
{
	void __iomem *pads, *power, *pll;
	u32 gates, reset, pg;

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

	t->stage = "inherited power/pads";
	gates = readl(t->gates);
	reset = readl(t->gates + 8);
	pg = readl(power);
	t->clock_before = readl(t->clk);
	dev_notice(t->dev, "TF1: gates=%08x reset=%08x pg=%08x clk=%08x\n",
		   gates, reset, pg, t->clock_before);
	if ((gates & (DMA_GATE | SD2_GATE)) != (DMA_GATE | SD2_GATE) ||
	    (reset & (DMA_RESET_N | SD2_RESET_N)) != (DMA_RESET_N | SD2_RESET_N) ||
	    (pg & DMA_POWERED) != DMA_POWERED ||
	    (readl(pll) & (BIT(12) | BIT(8) | 0x7f)) != 0x1164 ||
	    (t->clock_before & BIT(9)) ||
	    !(readl(pads) & BIT(3)) || !(readl(pads + 0x18) & BIT(25)) ||
	    !(readl(pads + 0x1c) & BIT(2)))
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

	/* A stuck SD transaction is isolated by holding only SD2 in reset. */
	if (readl(t->sd + SD_CTL) & SD_TS) {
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

static int tf1_probe(struct platform_device *pdev)
{
	struct tf1 t = { .dev = &pdev->dev };
	u32 divider, reset;
	u8 digest[SHA256_DIGEST_SIZE];
	int irq, ret, cleanup_ret;

	dev_notice(t.dev, "TF1: read-only SD2/DMA0 diagnostic starting\n");
	ret = tf1_preflight(&t, pdev);
	if (ret)
		goto report;
	t.stage = "IRQ setup";
	irq = platform_get_irq(pdev, 0);
	if (irq < 0) {
		ret = irq;
		goto report;
	}
	init_completion(&t.irq_done);
	ret = request_irq(irq, tf1_irq, IRQF_NO_AUTOEN, "tf1-test", &t);
	if (ret)
		goto report;
	t.stage = "coherent buffer";
	ret = dma_set_mask_and_coherent(t.dev, DMA_BIT_MASK(32));
	if (ret)
		goto free_irq;
	t.buffer = dma_alloc_coherent(t.dev, PAGE_SIZE, &t.bus, GFP_KERNEL);
	if (!t.buffer) {
		ret = -ENOMEM;
		goto free_irq;
	}
	/* The stock DMAC addresses the board's low physical DDR aperture. */
	if (!IS_ALIGNED(t.bus, PAGE_SIZE) || t.bus >= 0x0fb00000) {
		dma_free_coherent(t.dev, PAGE_SIZE, t.buffer, t.bus);
		ret = -ERANGE;
		goto free_irq;
	}
	/*
	 * Keep this page exclusively assigned to channel zero until reboot,
	 * including after a timeout whose delayed writes cannot be ruled out.
	 */
	t.stage = "SD2 reset/identification clock";
	reset = readl(t.gates + 8);
	writel(reset & ~SD2_RESET_N, t.gates + 8);
	if (readl(t.gates + 8) & SD2_RESET_N) {
		ret = -EIO;
		goto free_irq;
	}
	udelay(20);
	divider = (t.clock_before & ~SD2_CLK_MASK) | SD2_ID_DIVIDER;
	writel(divider, t.clk);
	writel(reset, t.gates + 8);
	if (readl(t.clk) != divider || readl(t.gates + 8) != reset) {
		ret = -EIO;
		goto cleanup;
	}
	usleep_range(1000, 2000);
	writel(SD_ENABLE, t.sd + SD_EN);
	writel(SD_TEI, t.sd + SD_STATE);
	enable_irq(irq);
	dev_notice(t.dev, "TF1: SD2 reset released, stock identification divider active\n");
	ret = tf1_discover(&t);
	if (ret)
		goto cleanup;

	dev_notice(t.dev, "TF1: CMD17 LBA %u starting\n", TF1_LBA);
	ret = tf1_command(&t, READ_SECTOR, TF1_LBA, NULL);
	if (ret)
		goto cleanup;
	t.stage = "sector SHA-256";
	sha256(t.buffer, TF1_SECTOR_BYTES, digest);
	/* Split digest to fit the inherited framebuffer console with timestamps. */
	pr_notice("TF1 SHA256 %16phN\n", digest);
	pr_notice("TF1 SHA256 %16phN\n", digest + 16);
	if (memcmp(digest, tf1_expected_sha256, sizeof(digest)))
		ret = -EBADMSG;

cleanup:
	if (ret)
		dev_err(t.dev, "TF1: CTL=%08x STATE=%08x DMA_START=%08x\n",
			readl(t.sd + SD_CTL), readl(t.sd + SD_STATE), readl(t.dma + DMA_START));
	cleanup_ret = tf1_cleanup(&t);
	if (!ret && cleanup_ret) {
		t.stage = "controller cleanup";
		ret = cleanup_ret;
	}
free_irq:
	free_irq(irq, &t);
report:
	if (ret)
		pr_err("TF1 RESULT FAIL %s CMD%u (%d)\n", t.stage, t.opcode, ret);
	else
		pr_notice("TF1 RESULT PASS SDHC SCR IRQ DMA LBA %u SHA256\n", TF1_LBA);

	/* A failed diagnostic must not be reprobed and rerun. */
	return 0;
}

static const struct of_device_id tf1_match[] = {
	{ .compatible = "anbernic,rg35xx-atm7039s-tf1-test" },
	{}
};

static struct platform_driver tf1_driver = {
	.driver = {
		.name = "atm7039s-tf1-test",
		.of_match_table = tf1_match,
		.suppress_bind_attrs = true,
	},
};
builtin_platform_driver_probe(tf1_driver, tf1_probe);
