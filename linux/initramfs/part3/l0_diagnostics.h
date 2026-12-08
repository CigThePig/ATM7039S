/* SPDX-License-Identifier: (GPL-2.0+ OR MIT) */
/* A7DX container and A7 optical frames, using the existing diag-2 encoder. */
#define L0_EXPERIMENT "PR12-P7-L0-shutdown-diagnostics"
#define L0_EXPORT_CAP 32768u
#define L0_EXPORT_FRAMES 54u
#define L0_EXPORT_CYCLES 2u
#define L0_FRAME_MS 850u

static u8 l0_export[L0_EXPORT_CAP];
static u32 l0_export_len, l0_sections;
static char l0_report[2048], l0_kend[2048];
static u32 l0_report_n;

static void l0_capture_hardware_report(void)
{
	static const struct { const char *label, *path; int cap; } files[] = {
		{ "kernel", "/proc/version", 512 }, { "CPU", "/proc/cpuinfo", 640 },
		{ "memory", "/proc/meminfo", 200 },
		{ "clocksource", "/sys/devices/system/clocksource/clocksource0/current_clocksource", 64 },
		{ "clockevent", "/sys/devices/system/clockevents/clockevent0/current_device", 64 },
		{ "framebuffer", "/sys/class/graphics/fb0/name", 64 },
	};

	for (unsigned i = 0; i < sizeof(files) / sizeof(files[0]); i++) {
		u32 len = strlen(files[i].label);
		char *dst = l0_report + l0_report_n;

		if (l0_report_n + len + files[i].cap + 16 > sizeof(l0_report))
			break;
		memcpy(dst, files[i].label, len);
		dst[len++] = ':';
		dst[len++] = ' ';
		int n = slurp(files[i].path, dst + len, files[i].cap);
		if (n < 0) {
			memcpy(dst + len, "unavailable", 11);
			n = 11;
		}
		l0_report_n += len + (u32)n;
		if (l0_report[l0_report_n - 1] != '\n')
			l0_report[l0_report_n++] = '\n';
	}
}

u32 export_prepare(const u8 *capture, u32 len, u32 capture_id, const u8 sha[32], const char build_id[16],
		   u32 inventory_tag, u16 flags, int checkpoint, void (*progress)(u32 done, u32 total));
void export_draw(u32 index);

static void l0_put32(u32 off, u32 v)
{
	for (unsigned i = 0; i < 4; i++)
		l0_export[off + i] = (u8)(v >> (8 * i));
}

static void l0_section(const char *type, const void *data, u32 n)
{
	u32 off = l0_export_len;
	u32 padded = (n + 3) & ~3u;

	memcpy(l0_export + off, type, 4);
	l0_put32(off + 4, n);
	l0_put32(off + 8, crc32(0, data, n));
	memcpy(l0_export + off + 12, data, n);
	l0_export_len += 12 + padded;
	l0_sections++;
}

static void l0_build_export(void)
{
	static char observations[512];
	char *p = observations;
	struct sha256 hash;
	u32 head[] = {
		1, trace_count, trace_dropped, trace_issued, l0_klog_state, sim,
		sizeof(struct trace_xfer), sizeof(struct trace_op), sizeof(struct trace_gate), PH_FINAL
	};

#define APPEND(s) do { const char *part = (s); size_t n = strlen(part); memcpy(p, part, n); p += n; } while (0)
	APPEND("experiment=" L0_EXPERIMENT "\nprofile=L0\nformat=l0-cp11-1\n");
	APPEND(sim ? "backend=SIMULATED\n" : "backend=atm7039s\n");
	APPEND("kernel.build="); APPEND(kernel_build); APPEND("\n");
	APPEND("reason="); APPEND(trace_reason); APPEND("\n");
	for (unsigned i = 0; i < 3; i++) {
		char number[24];
		APPEND("heartbeat."); p = u2s(p, i + 1, 10, 0);
		APPEND(".uptime_s="); APPEND(l0_up[i]); APPEND("\n");
		APPEND("heartbeat."); p = u2s(p, i + 1, 10, 0);
		APPEND(".timer_irqs=");
		if (l0_irq[i] < 0)
			APPEND("unavailable");
		else {
			u2s(number, (u32)l0_irq[i], 10, 0);
			APPEND(number);
		}
		APPEND("\n");
	}
#undef APPEND
	l0_export_len = 32;
	l0_sections = 0;
	memcpy(l0_export, "A7DX", 4);
	l0_put32(4, 1 | (32 << 16));
	memcpy(l0_export + 12, ATM_BUILD_ID, sizeof(ATM_BUILD_ID) - 1);
	l0_section("OBSV", observations, (u32)(p - observations));
	if (l0_klog_n)
		l0_section("KLOG", l0_klog, l0_klog_n);
	l0_section("CTHD", head, sizeof(head));
	l0_section("CTOP", trace_ops, sizeof(trace_ops));
	l0_section("CTXF", trace_xfers, trace_count * sizeof(struct trace_xfer));
	l0_section("CTGT", trace_gates + 1, PH_FINAL * sizeof(struct trace_gate));
	if (l0_report_n)
		l0_section("USRP", l0_report, l0_report_n);
	long n = my_syscall3(__NR_syslog, 3, l0_kend, sizeof(l0_kend));
	if (n > 0 && n <= (long)sizeof(l0_kend))
		l0_section("KEND", l0_kend, (u32)n);
	l0_put32(8, l0_export_len);
	l0_put32(28, l0_sections);
	sha256_init(&hash);
	sha256_update(&hash, l0_export, l0_export_len);
	sha256_final(&hash, l0_export + l0_export_len);
	l0_export_len += 32;

	_Static_assert(sizeof(struct trace_xfer) == 72 && sizeof(struct trace_op) == 40 &&
		       sizeof(struct trace_gate) == 24 && sizeof(ATM_BUILD_ID) <= 17, "L0 export layout");
	_Static_assert(sizeof(observations) + sizeof(l0_klog) + sizeof(trace_xfers) + sizeof(trace_ops) +
		       sizeof(trace_gates) + sizeof(l0_report) + sizeof(l0_kend) + 256 < L0_EXPORT_CAP, "L0 export must fit in RAM");
	_Static_assert((L0_EXPORT_CAP + 639) / 640 + 1 <= L0_EXPORT_FRAMES, "L0 QR duration cap");
}

static const char *l0_export_failure(void)
{
	char build[16] = ATM_BUILD_ID;
	u32 id = crc32(0, l0_export, l0_export_len - 32) ^ now_ms();
	u32 frames;

	if (!fb || fb_w != 640 || fb_h != 480 || fb_stride_px != 640)
		return "unavailable (framebuffer geometry)";
	frames = export_prepare(l0_export, l0_export_len, id, l0_export + l0_export_len - 32,
				build, LM_INVENTORY_TAG, 0, 4, NULL);
	if (!frames || frames > L0_EXPORT_FRAMES)
		return "unavailable (encoding or frame limit)";
	if (!graphics_mode(1))
		return "unavailable (console graphics mode)";
	fb_rect(0, 0, fb_w, fb_h, 0xff000000u);
	fb_rect(0, 0, fb_w, 24, 0xff2050d0u);
	fb_text(8, 4, "L0 SHUTDOWN EVIDENCE  -  KEEP FILMING", 0xffffffffu, 0xff2050d0u, 1, 2);
	for (u32 i = 0; i < frames * L0_EXPORT_CYCLES; i++) {
		u32 frame = i % frames;
		char line[32], *p = u2s(line, frame + 1, 10, 0);

		*p++ = '/';
		p = u2s(p, frames, 10, 0);
		*p++ = ' ';
		u2s(p, i / frames + 1, 10, 0);
		fb_rect(445, 38, 195, 78, 0xff000000u);
		fb_text(448, 42, "FRAME / TOTAL | PASS", 0xffffffffu, 0xff000000u, 1, 2);
		fb_text(448, 72, line, 0xffe0c000u, 0xff000000u, 2, 3);
		export_draw(frame);
		__sync_synchronize();
		msleep(L0_FRAME_MS);
	}
	graphics_mode(0);
	return "shown twice; decoder determines QR coverage";
}

static const char *const trace_classes[] = { "unattempted", "initial read failed", "write transfer failed",
	"read-back transfer failed", "unchanged read-back", "unexpected read-back", "preserved bits changed",
	"verified", "request reported complete", "already clear; no final write" };

static void l0_value(u32 value)
{
	if (value == TRACE_NA)
		out("--");
	else
		out_x(value, 4);
}

static void l0_report_failure(const char *why)
{
	static const char *const names[] = { "SYS_CTL0", "SYS_CTL3", "SYS_CTL1" };
	struct trace_xfer *last = trace_count ? &trace_xfers[trace_count - 1] : NULL;
	const char *export_result;

	trace_reason = why;
	l0_build_export();
	out("CP11 has ended. Keep filming for diagnostic QR frames.\n");
	export_result = l0_export_failure();
	out("\033[2J\033[H");
	out("SHUTDOWN FAILED - NOT RETRIED: "); out(why); out("\n");
	out("L0 " ATM_BUILD_ID " / l0-cp11-1 / ");
	out(sim ? "SIMULATED\n" : "atm7039s\n");
	out("Register     before / expected / observed\n");
	for (unsigned i = 0; i < TRACE_OPS; i++) {
		const struct trace_op *op = &trace_ops[i];

		out(names[i]); out(" ");
		if (op->classification) {
			l0_value(op->before); out(" / ");
			l0_value(op->expected); out(" / ");
			l0_value(op->observed); out("  ");
		}
		out(trace_classes[op->classification]); out("\n");
	}
	out(trace_issued ? "EN_S1 controller command issued.\n" : "EN_S1 controller command not issued.\n");
	if (last) {
		out("Last transfer: ");
		if (last->flags & TX_ACCESS_ERROR)
			out("MMIO access failed");
		else if (last->fifo_last & 2u)
			out("NACK");
		else if (!(last->fifo_last & 1u))
			out("timeout");
		else if ((last->flags & TX_DONE) && ((last->cmd_done & 0x8000u) || (last->stat_done & 0x40u)))
			out("completion with EXEC or BUSY still asserted");
		else
			out("controller completion reported");
		out(" / polls "); out_u(last->polls); out("\n");
	}
	out("QR: "); out(export_result); out("\n");
	out("No further PMIC command will be sent. Keep USB disconnected.\n");
	out("Photograph this screen and follow the Part 7 recovery procedure.\n");
}
