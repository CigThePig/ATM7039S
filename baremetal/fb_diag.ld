/* One executable section at the legacy kernel load/entry address used by the stock bootm path. */
OUTPUT_FORMAT("elf32-littlearm")
OUTPUT_ARCH(arm)
ENTRY(_start)

PHDRS
{
    text PT_LOAD FLAGS(5);              /* R+X; ELF and program headers are not loaded */
}

SECTIONS
{
    . = 0x00008000;
    .text : { KEEP(*(.text.entry)) } :text
    /DISCARD/ : { *(.ARM.attributes) *(.comment) *(.note*) *(.ARM.exidx*) *(.data*) *(.bss*) *(.rodata*) }
}
