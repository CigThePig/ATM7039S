/* ATM7039S test-suite memory map (diag-2 layout plus the plan slot). Every address the runtime writes is inside a region defined here, or is the
 * U-Boot framebuffer [0x0fc00000, 0x0fd2c000). build.py checks the ELF against these bounds.
 *
 *   [0x00008000, IMAGE_END)    loaded image: .entry (stub + saved registers, RWX), .text, .rodata, .data
 *                              (IMAGE_END < 0x00080000; the stock kernel occupied [0x8000, 0x55a000) here)
 *   [0x00100000, 0x00300000)   runtime-owned RAM: .bss (capture, frames, QR, work buffers) and the stacks
 *                              (zeroed by the entry stub; never loaded from the card)
 *
 * Both ranges are below U-Boot's LMB reservation [0x0debd4b8, 0x10000000) and outside the DTB (0x03800000),
 * the initrd (0x01ffffc0..), kinfo (0x0fb00000) and the framebuffer: memory the stock kernel itself owns.
 */
OUTPUT_FORMAT("elf32-littlearm")
OUTPUT_ARCH(arm)
ENTRY(_start)

PHDRS
{
    image PT_LOAD FLAGS(7);
    ram   PT_LOAD FLAGS(6);
}

SECTIONS
{
    . = 0x00008000;
    __image_start = .;
    .entry : { KEEP(*(.entry)) } :image
    . = ALIGN(32);
    .text : {
        __text_start = .;
        KEEP(*(.text.vectors))
        __probe_start_check = .;
        KEEP(*(.text.probe))
        KEEP(*(.text.cp15))
        __probe_end = .;
        *(.text .text.*)
        __text_end = .;
    } :image
    .rodata : ALIGN(8) { *(.rodata .rodata.*) } :image
    .data : ALIGN(8) { *(.data .data.*) } :image
    .plan : ALIGN(16) { __plan_start = .; KEEP(*(.plan)) __plan_end = .; } :image
    ASSERT(__plan_end - __plan_start == 2048, "plan slot size changed")
    __image_end = .;
    ASSERT(__image_end <= 0x00080000, "image larger than the reviewed 0x8000..0x80000 window")

    . = 0x00100000;
    .bss (NOLOAD) : ALIGN(8) {
        __bss_start = .;
        *(.bss .bss.* COMMON)
        . = ALIGN(4);
        __bss_end = .;
    } :ram
    ASSERT(__bss_end <= 0x002e0000, "bss overlaps the stacks")
    . = 0x002e0000;
    .stacks (NOLOAD) : {
        . += 0x8000; __und_stack_top = .;
        . += 0x8000; __abt_stack_top = .;
        . += 0x10000; __svc_stack_top = .;
    } :ram
    ASSERT(__svc_stack_top == 0x00300000, "stack layout changed")

    /DISCARD/ : { *(.ARM.attributes) *(.comment) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
