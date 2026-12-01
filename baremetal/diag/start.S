@ ATM7039S diag-2: entry stub, exception vectors and the only instructions that touch hardware registers.
@
@ Entry contract (PR #10 emulated handoff, not assumed): U-Boot bootm jumps to 0x8000. This stub saves the
@ inherited state *before* changing anything and without using the inherited stack:
@   1. R0 is stored PC-relative into entry_save, inside the loaded .entry section (writable RAM: MMU is off);
@   2. R1..R12, SP, LR, CPSR and (when the mode has one) SPSR are stored through R0;
@   3. the banked SP/LR/SPSR of FIQ/IRQ/ABT/UND (and R8-R12 of FIQ) are read after CPS mode switches with every
@      exception masked; the original mode is then restored;
@ Only then are exceptions masked (cpsid aif), the runtime's own stacks set, .bss cleared and C entered.
@ VBAR is *not* changed here; diag_main() captures VBAR first and then calls install_vectors().
@
@ Probe region (.text.probe): every load or store to a device register and every CP15 read of the capture is
@ executed by an instruction inside [__probe_start, __probe_end). The abort/undefined handlers resume execution
@ only for faults raised inside that region (recording the fault); a fault anywhere else is fatal and shown.

        .syntax unified
        .arch   armv7-a
        .arm

        .equ    MODE_FIQ, 0x11
        .equ    MODE_IRQ, 0x12
        .equ    MODE_SVC, 0x13
        .equ    MODE_ABT, 0x17
        .equ    MODE_UND, 0x1b
        .equ    MODE_SYS, 0x1f
        .equ    MASK_AIF, 0x1c0

        .section .entry, "awx", %progbits       @ the 0x8000 stub and its save area: one RWX region (MMU off)
        .global _start
        .type   _start, %function
_start:
        str     r0, [pc, #(entry_save - . - 8)]     @ R0 first; flags, mode and every other register untouched
        adr     r0, entry_save
        stmib   r0, {r1-r12}                        @ R1..R12 at +4..+48
        str     sp, [r0, #52]
        str     lr, [r0, #56]
        mrs     r1, cpsr
        str     r1, [r0, #60]
        and     r2, r1, #0x1f
        mov     r3, #0
        cmp     r2, #0x10                           @ User and System modes have no SPSR
        cmpne   r2, #MODE_SYS
        mrsne   r3, spsr
        str     r3, [r0, #64]
        adr     r3, _start
        str     r3, [r0, #68]                       @ the address this instruction stream really started at
        @ Banked registers. R1 = entry CPSR. Each switch keeps A/I/F masked; nothing can be taken meanwhile.
        add     r4, r0, #72
        cpsid   aif
        cps     #MODE_FIQ
        stmia   r4!, {r8-r12}
        str     sp, [r4], #4
        str     lr, [r4], #4
        mrs     r5, spsr
        str     r5, [r4], #4
        cps     #MODE_IRQ
        str     sp, [r4], #4
        str     lr, [r4], #4
        mrs     r5, spsr
        str     r5, [r4], #4
        cps     #MODE_ABT
        str     sp, [r4], #4
        str     lr, [r4], #4
        mrs     r5, spsr
        str     r5, [r4], #4
        cps     #MODE_UND
        str     sp, [r4], #4
        str     lr, [r4], #4
        mrs     r5, spsr
        str     r5, [r4], #4
        @ Own stacks for the exception modes, then back to SVC with everything masked.
        ldr     sp, =__und_stack_top
        cps     #MODE_ABT
        ldr     sp, =__abt_stack_top
        cps     #MODE_SVC
        ldr     sp, =__svc_stack_top
        @ Clear .bss (runtime-owned RAM only; bounds from the linker script).
        ldr     r4, =__bss_start
        ldr     r5, =__bss_end
        mov     r6, #0
1:      cmp     r4, r5
        strlo   r6, [r4], #4
        blo     1b
        adr     r0, entry_save
        bl      diag_main
2:      wfe                                         @ diag_main never returns; stay put if it does
        b       2b
        .ltorg
        .size   _start, . - _start

        .balign 4
        .global entry_save
entry_save:
        .space  (18 + 8 + 3 * 4) * 4                @ 18 entry words + FIQ 8 + IRQ/ABT/UND 3 each = 38 words
        .size   entry_save, . - entry_save

@ ------------------------------------------------------------------------------------------------ vectors
        .section .text.vectors, "ax", %progbits
        .balign 32
        .global vectors
vectors:
        b       vec_fatal_reset
        b       vec_undef
        b       vec_fatal_swi
        b       vec_pabort
        b       vec_dabort
        b       vec_fatal_unused
        b       vec_fatal_irq
        b       vec_fatal_fiq

@ Undefined instruction: LR_und = faulting instruction + 4 (A32).
vec_undef:
        push    {r0-r3, r12}
        sub     r0, lr, #4
        mov     r1, #1                              @ fault kind 1 = undefined
        b       fault_common_lr

@ Data abort: LR_abt = faulting instruction + 8.
vec_dabort:
        push    {r0-r3, r12}
        sub     r0, lr, #8
        mov     r1, #2                              @ fault kind 2 = data abort
        b       fault_common_dab

vec_pabort:
        push    {r0-r3, r12}
        sub     r0, lr, #4
        mov     r1, #3
        b       fault_fatal

fault_common_lr:
        ldr     r2, =__probe_start
        cmp     r0, r2
        blo     fault_fatal
        ldr     r2, =__probe_end
        cmp     r0, r2
        bhs     fault_fatal
        ldr     r2, =probe_fault
        str     r1, [r2]
        str     r0, [r2, #4]
        mrc     p15, 0, r3, c5, c0, 0
        str     r3, [r2, #8]
        pop     {r0-r3, r12}
        movs    pc, lr                              @ resume after the undefined instruction

fault_common_dab:
        ldr     r2, =__probe_start
        cmp     r0, r2
        blo     fault_fatal
        ldr     r2, =__probe_end
        cmp     r0, r2
        bhs     fault_fatal
        ldr     r2, =probe_fault
        str     r1, [r2]
        str     r0, [r2, #4]
        mrc     p15, 0, r3, c5, c0, 0               @ DFSR
        str     r3, [r2, #8]
        mrc     p15, 0, r3, c6, c0, 0               @ DFAR
        str     r3, [r2, #12]
        pop     {r0-r3, r12}
        subs    pc, lr, #4                          @ resume after the aborted access

fault_fatal:
        @ r0 = faulting address, r1 = kind. Stay in the exception mode (own stack) and show the failure.
        mrs     r2, spsr
        bl      diag_fatal_exception                @ noreturn

vec_fatal_reset:
        mov     r1, #0
        b       vec_fatal_common
vec_fatal_swi:
        mov     r1, #4
        b       vec_fatal_common
vec_fatal_unused:
        mov     r1, #5
        b       vec_fatal_common
vec_fatal_irq:
        mov     r1, #6
        b       vec_fatal_common
vec_fatal_fiq:
        mov     r1, #7
vec_fatal_common:
        mov     r0, lr
        mrs     r2, spsr
        ldr     sp, =__abt_stack_top                @ IRQ/FIQ/SVC entries have no runtime stack of their own
        bl      diag_fatal_exception
        .ltorg

@ ------------------------------------------------------------------------------------- probe region
        .section .text.probe, "ax", %progbits
        .balign 4
        .global __probe_start
__probe_start:

@ uint32_t probe_read32(uint32_t address): the only device-register load of the capture.
        .global probe_read32
        .type   probe_read32, %function
probe_read32:
        mov     r1, r0
        ldr     r0, [r1]
        dsb     sy
        bx      lr
        .size   probe_read32, . - probe_read32

@ void i2c_write32(uint32_t address, uint32_t value): the only device-register store (I2C1 controller only;
@ the C caller and the emulator both check the address against the allowlist).
        .global i2c_write32
        .type   i2c_write32, %function
i2c_write32:
        str     r1, [r0]
        dsb     sy
        bx      lr
        .size   i2c_write32, . - i2c_write32

@ void vbar_write(uint32_t): the only CP15 write.
        .global vbar_write
        .type   vbar_write, %function
vbar_write:
        mcr     p15, 0, r0, c12, c0, 0
        isb
        bx      lr
        .size   vbar_write, . - vbar_write

        .global cpu_wfi_halt
        .type   cpu_wfi_halt, %function
cpu_wfi_halt:
        cpsid   aif
1:      wfi
        b       1b
        .size   cpu_wfi_halt, . - cpu_wfi_halt

@ The generated CP15 read stubs (out/cp15_stubs.S) are assembled into this same section and linked between
@ __probe_start and __probe_end (see diag.ld).
