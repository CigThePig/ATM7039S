/* Framebuffer console. Only the inherited U-Boot framebuffer [FB_BASE, FB_END) is written; every store is
 * bounds-checked here (the emulator checks again). Font: public-domain font8x8 (third_party/font8x8),
 * drawn at 1x2 for body text (80 x 30 cells at 8x16) and at 2x2 or larger for headings. */
#include "rt.h"
#include "third_party/font8x8/font8x8_basic.h"

#define STATUS_H 24
#define BODY_Y   (STATUS_H + 4)

static inline void put(int x, int y, u32 c)
{
    if ((unsigned)x < FB_W && (unsigned)y < FB_H)
        *(volatile u32 *)(FB_BASE + (u32)y * FB_STRIDE + (u32)x * 4u) = c;
}

void fb_rect(int x, int y, int w, int h, u32 colour)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > FB_W) w = FB_W - x;
    if (y + h > FB_H) h = FB_H - y;
    for (int j = 0; j < h; j++) {
        volatile u32 *row = (volatile u32 *)(FB_BASE + (u32)(y + j) * FB_STRIDE + (u32)x * 4u);
        for (int i = 0; i < w; i++)
            row[i] = colour;
    }
}

void fb_fill(u32 colour)
{
    fb_rect(0, 0, FB_W, FB_H, colour);
}

void fb_text(int x, int y, const char *s, u32 fg, u32 bg, int sx, int sy)
{
    for (; *s; s++, x += 8 * sx) {
        unsigned ch = (unsigned char)*s;
        const char *glyph = font8x8_basic[ch < 128 ? ch : '?'];
        for (int gy = 0; gy < 8; gy++) {
            u8 bits = (u8)glyph[gy];
            for (int gx = 0; gx < 8; gx++) {
                u32 c = (bits >> gx) & 1 ? fg : bg;     /* font8x8: bit 0 is the leftmost pixel */
                for (int yy = 0; yy < sy; yy++)
                    for (int xx = 0; xx < sx; xx++)
                        put(x + gx * sx + xx, y + gy * sy + yy, c);
            }
        }
    }
}

void con_status(const char *text, u32 colour)
{
    fb_rect(0, 0, FB_W, STATUS_H, colour);
    fb_text(8, 4, text, C_WHITE, colour, 1, 2);
}

void con_clear_body(void)
{
    fb_rect(0, STATUS_H, FB_W, FB_H - STATUS_H, C_BLACK);
}

void con_line(int row, const char *s, u32 fg)
{
    int y = BODY_Y + row * 16;
    if (y + 16 > FB_H)
        return;
    fb_rect(0, y, FB_W, 16, C_BLACK);
    fb_text(8, y, s, fg, C_BLACK, 1, 2);
}

void con_line2(int row, int col, const char *s, u32 fg)
{
    int y = BODY_Y + row * 16;
    if (y + 16 > FB_H)
        return;
    fb_text(8 + col * 8, y, s, fg, C_BLACK, 1, 2);
}
