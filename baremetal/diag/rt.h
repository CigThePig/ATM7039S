/* ATM7039S diag-2 runtime: shared declarations. Freestanding, no libc. */
#ifndef DIAG_RT_H
#define DIAG_RT_H
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define NORETURN __attribute__((noreturn))

/* Framebuffer inherited from U-Boot (physically demonstrated by the first payload on 2026-12-01). */
#define FB_BASE   0x0fc00000u
#define FB_W      640
#define FB_H      480
#define FB_STRIDE 2560u
#define FB_END    (FB_BASE + FB_H * FB_STRIDE)

/* Colours, word layout 0xAARRGGBB (physically confirmed for red/green/blue/white/black). */
#define C_BLACK   0xff000000u
#define C_WHITE   0xffffffffu
#define C_GREY    0xff808080u
#define C_RED     0xffd02020u
#define C_GREEN   0xff20a040u
#define C_BLUE    0xff2050d0u
#define C_YELLOW  0xffe0c000u
#define C_ORANGE  0xffe07000u
#define C_CYAN    0xff00a0b0u
#define C_MAGENTA 0xffb020b0u

/* Profiles. */
#define PROFILE_FULL     1   /* C1..C5: capture, PMIC reads, optical export, PMIC power-down */
#define PROFILE_READONLY 2   /* C1..C3: capture and optical export only; no I2C, no power-down */
#ifndef DIAG_PROFILE
#error "DIAG_PROFILE must be defined by build.py"
#endif

/* Record status codes (capture format v1; decoder in baremetal/diag/capture_format.py). */
enum {
    ST_OK = 0, ST_UNDEF = 1, ST_DABORT = 2, ST_SKIP_GATE = 3, ST_SKIP_PROFILE = 4, ST_TIMEOUT = 5, ST_NACK = 6,
    ST_INVALID = 7, ST_SKIP_DEPENDENCY = 8, ST_TRUNCATED = 9, ST_NOT_REACHED = 10,
};

/* Fault information written by the exception handlers in start.S (probe region only). */
struct probe_fault { volatile u32 kind, pc, fsr, far; };
extern volatile struct probe_fault probe_fault;

/* start.S */
extern u32 entry_save[];
extern char vectors[];
u32 probe_read32(u32 address);
void i2c_write32(u32 address, u32 value);
void vbar_write(u32 value);
NORETURN void cpu_wfi_halt(void);

/* lib.c */
void *memset(void *d, int c, size_t n);
void *memcpy(void *d, const void *s, size_t n);
void *memmove(void *d, const void *s, size_t n);
int memcmp(const void *a, const void *b, size_t n);
size_t strlen(const char *s);
u32 crc32(u32 crc, const void *data, size_t n);
struct sha256 { u32 h[8]; u8 buf[64]; u64 len; u32 used; };
void sha256_init(struct sha256 *s);
void sha256_update(struct sha256 *s, const void *data, size_t n);
void sha256_final(struct sha256 *s, u8 out[32]);
char *fmt_hex(char *p, u32 v, int digits);
char *fmt_dec(char *p, u32 v);
char *fmt_str(char *p, const char *s);
static inline u32 rd_be32(const u8 *p) { return (u32)p[0] << 24 | (u32)p[1] << 16 | (u32)p[2] << 8 | p[3]; }
static inline void wr_le16(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); }
static inline void wr_le32(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }

/* timer.c */
extern bool timer_verified;            /* the SoC T0 counter advanced between two reads */
extern u32 timer_source;               /* 0 loop, 1 SoC T0 (24 MHz firmware constant) */
void timer_init(void);
u32 timer_now(void);                   /* raw T0 value (0 when unavailable) */
void delay_ms(u32 ms);
u32 elapsed_ms(u32 since);

/* console.c */
void fb_fill(u32 colour);
void fb_rect(int x, int y, int w, int h, u32 colour);
void fb_text(int x, int y, const char *s, u32 fg, u32 bg, int sx, int sy);
void con_status(const char *text, u32 colour);
void con_clear_body(void);
void con_line(int row, const char *s, u32 fg);
void con_line2(int row, int col, const char *s, u32 fg);

/* capture.c / main.c */
struct meas;
u32 hw_read(int index, int *status);    /* allowlisted MMIO read by measurement index (gate not rechecked) */
void capture_record(int index, int status, int sample, u32 value);
NORETURN void diag_fatal(const char *what, u32 a, u32 b);
NORETURN void diag_fatal_exception(u32 pc, u32 kind, u32 spsr);

/* pmic.c */
bool pmic_bus_ready(void);
int pmic_read(u8 reg, u16 *value);     /* returns ST_* */
int pmic_write_verified(u8 reg, u16 mask, u16 value, u16 *before, u16 *after);
void pmic_capture(void);
extern bool pmic_identity_ok;

#endif
