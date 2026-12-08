/* ATM7039S recovery stage memory map (PR #12 part 3). build.py checks the ELF against these bounds.
 *
 *   [0x00008000, STAGE_END)    the stage as loaded by U-Boot at the composite uImage load address 0x8000:
 *                              .entry (stub, handoff, saved registers; RWX, MMU off), .desc (payload descriptor
 *                              patched by build.py), .text, .rodata, .data. STAGE_END <= 0x00048000.
 *   [STAGE_END ↑ 4 KiB, ...)   the embedded payload (unchanged zImage) appended by build.py; never written.
 *   [0x00800000, 0x00c00000)   stage-owned RAM: .bss and stacks (zeroed by the stub, never loaded). Linux owns this
 *                              memory after the jump: it lies inside the RAM the kernel frees to its allocator and
 *                              outside every region the decompressor or the early kernel uses (memory plan in
 *                              specifications/part3-profiles.json).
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
    ASSERT(. <= 0x00008400, "entry section larger than its window")
    . = 0x00008400;
    .desc : { __desc_start = .; KEEP(*(.desc)) __desc_end = .; } :image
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
    __image_end = .;
    ASSERT(__image_end <= 0x00048000, "stage larger than the reviewed 0x8000..0x48000 window")

    . = 0x00800000;
    .bss (NOLOAD) : ALIGN(8) {
        __bss_start = .;
        *(.bss .bss.* COMMON)
        . = ALIGN(4);
        __bss_end = .;
    } :ram
    ASSERT(__bss_end <= 0x00be0000, "bss overlaps the stacks")
    . = 0x00be0000;
    .stacks (NOLOAD) : {
        . += 0x4000; __und_stack_top = .;
        . += 0x4000; __abt_stack_top = .;
        . += 0x18000; __svc_stack_top = .;
    } :ram
    ASSERT(__svc_stack_top == 0x00c00000, "stack layout changed")

    /DISCARD/ : { *(.ARM.attributes) *(.comment) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
