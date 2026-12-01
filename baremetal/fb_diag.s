@ ATM7039S first independent bare-metal payload: framebuffer diagnostic pattern.
@
@ Entered by the original vendor U-Boot 2015.04 `bootm` exactly like the stock kernel:
@   pc = 0x8000, A32, SVC, IRQ/FIQ masked, MMU and caches off, r0 = 0, r1 = 0, r2 = 0x03800000
@   (PR #10 handoff, evidence/firmware/uboot-linux-handoff.json; emulated, not physically measured).
@
@ What it does, and nothing else:
@   1. masks IRQ, FIQ and asynchronous aborts (already masked by U-Boot; repeated defensively),
@   2. writes 640 x 480 32-bit pixels, row by row, to the U-Boot splash framebuffer
@      [0x0fc00000, 0x0fd2c000) -- exactly 0x12c000 bytes, nothing outside it,
@   3. waits for the stores to complete (DSB),
@   4. spins forever on one branch instruction.
@
@ No stack, no literal pool, no data section, no loads from memory, no MMIO, no cache/MMU/CP15 change,
@ no return to U-Boot. All constants are built with MOVW/MOVT or immediates. r0-r2 from U-Boot are ignored.
@
@ Pattern (x right, y down, origin top-left as U-Boot draws its splash):
@   * 8-pixel white border around the whole screen,
@   * white 48 x 48 orientation square at x,y in [16, 64),
@   * 192 x 192 black/white checkerboard of 32-pixel squares at x in [224, 416), y in [144, 336),
@   * otherwise three vertical bands: red x < 213, green 213 <= x < 428, blue x >= 428.
@ Colours assume the 32 bpp word layout 0xAARRGGBB with an opaque alpha byte.

        .syntax unified
        .arch   armv7-a
        .arm

        .equ    FB_BASE,  0x0fc00000    @ U-Boot active framebuffer (docs/boot-memory-layout.md)
        .equ    WIDTH,    640
        .equ    HEIGHT,   480
        .equ    STRIDE,   2560          @ bytes per row = WIDTH * 4

        .section .text.entry, "ax", %progbits
        .global _start
        .type   _start, %function
_start:
        cpsid   aif                     @ keep exceptions masked; no handlers exist

        movw    r4, #:lower16:FB_BASE   @ r4  = framebuffer base
        movt    r4, #:upper16:FB_BASE
        movw    r6, #0xffff             @ r6  = white  0xffffffff
        movt    r6, #0xffff
        movw    r7, #0x0000             @ r7  = black  0xff000000
        movt    r7, #0xff00
        movw    r8, #0x0000             @ r8  = red    0xffff0000
        movt    r8, #0xffff
        movw    r9, #0xff00             @ r9  = green  0xff00ff00
        movt    r9, #0xff00
        movw    r10, #0x00ff            @ r10 = blue   0xff0000ff
        movt    r10, #0xff00
        mov     r11, #STRIDE            @ r11 = row stride in bytes
        mov     r1, #0                  @ r1  = y

row:
        mla     r5, r1, r11, r4         @ r5 = FB_BASE + y * STRIDE (write pointer for this row)
        mov     r2, #0                  @ r2 = x

pixel:
        mov     r3, r6                  @ assume white
        cmp     r2, #8                  @ border: x < 8, x >= 632, y < 8, y >= 472
        blo     store
        cmp     r2, #632
        bhs     store
        cmp     r1, #8
        blo     store
        cmp     r1, #472
        bhs     store

        sub     r0, r2, #16             @ orientation square: 16 <= x < 64 and 16 <= y < 64
        cmp     r0, #48
        bhs     checker
        sub     r0, r1, #16
        cmp     r0, #48
        blo     store

checker:
        sub     r0, r2, #224            @ checkerboard: 224 <= x < 416 and 144 <= y < 336
        cmp     r0, #192
        bhs     bands
        sub     r12, r1, #144
        cmp     r12, #192
        bhs     bands
        eor     r0, r0, r12             @ square parity = bit 5 of (dx ^ dy)
        tst     r0, #32
        moveq   r3, r7                  @ even: black (odd keeps white)
        b       store

bands:
        mov     r3, r8                  @ red for x < 213
        cmp     r2, #213
        blo     store
        mov     r3, r9                  @ green for x < 428
        cmp     r2, #428
        movhs   r3, r10                 @ blue otherwise

store:
        str     r3, [r5], #4            @ the only memory access the program makes
        add     r2, r2, #1
        cmp     r2, #WIDTH
        blo     pixel
        add     r1, r1, #1
        cmp     r1, #HEIGHT
        blo     row

        dsb     sy                      @ all framebuffer stores complete before the terminal loop
halt:
        b       halt                    @ terminal state: no further memory or peripheral activity
        .size   _start, . - _start
