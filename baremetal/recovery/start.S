@ ATM7039S recovery stage (PR #12 part 3): entry stub, exception vectors, probe region and the Linux handoff.
@
@ Entry: the original U-Boot `bootm` jumps to 0x8000 (the composite uImage's load/entry address) with the Linux
@ entry state measured in PR #10/#11 (r0 = 0, r1 = 0, r2 = DTB, SVC, A/I/F masked, MMU and caches off).
@ This stub saves that state *before* changing anything, without using the inherited stack:
@   1. R0 is stored PC-relative into entry_save (inside the loaded .entry section: writable, the MMU is off);
@   2. R1..R12, SP, LR, CPSR, SPSR and the stub address are stored through R0;
@   3. the banked SP/LR/SPSR of ABT and UND mode are saved (the stage gives those modes its own stacks for its
@      fault handlers, and restores them before the jump).
@ Nothing else is changed here: no CP15 write, no cache or MMU operation. VBAR is replaced from C only after it
@ has been read, and restored by linux_handoff.
@
@ Probe region [__probe_start, __probe_end): every device-register access and every CP15 read is executed by an
@ instruction in this region (same rule and the same functions as diag-2 start.S). A data abort or undefined
@ instruction there is recorded and execution resumes; anywhere else it is fatal and shown on the screen.
@
@ linux_handoff (the only way out to Linux): restores the banked ABT/UND registers, the exact entry CPSR, VBAR and
@ every saved general-purpose register (r0..r12, SP, LR) and jumps to the embedded zImage with a PC-relative load.
@ The architectural state at the zImage's first instruction therefore equals the state U-Boot handed to the stage,
@ except PC (the zImage address) - which is what the firmware-backed comparison with the direct boot checks.

        .syntax unified
        .arch   armv7-a
        .arm

        .equ    MODE_SVC, 0x13
        .equ    MODE_ABT, 0x17
        .equ    MODE_UND, 0x1b
        .equ    MODE_SYS, 0x1f

        .section .entry, "awx", %progbits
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
        str     r3, [r0, #68]
        add     r4, r0, #72
        cpsid   aif
        cps     #MODE_ABT
        str     sp, [r4], #4                        @ +72 abt_sp, +76 abt_lr, +80 abt_spsr
        str     lr, [r4], #4
        mrs     r5, spsr
        str     r5, [r4], #4
        cps     #MODE_UND
        str     sp, [r4], #4                        @ +84 und_sp, +88 und_lr, +92 und_spsr
        str     lr, [r4], #4
        mrs     r5, spsr
        str     r5, [r4], #4
        ldr     sp, =__und_stack_top
        cps     #MODE_ABT
        ldr     sp, =__abt_stack_top
        cps     #MODE_SVC
        ldr     sp, =__svc_stack_top
        ldr     r4, =__bss_start
        ldr     r5, =__bss_end
        mov     r6, #0
1:      cmp     r4, r5
        strlo   r6, [r4], #4
        blo     1b
        adr     r0, entry_save
        bl      rcv_main
2:      wfe
        b       2b
        .ltorg
        .size   _start, . - _start

@ void linux_handoff(u32 zimage, u32 vbar) - never returns. Called by C with every check passed.
        .global linux_handoff
        .type   linux_handoff, %function
linux_handoff:
        cpsid   aif
        str     r0, handoff_target
        dsb     sy                                  @ every store of the stage (record, framebuffer) has completed
        mov     r0, r1
        bl      vbar_write                          @ inherited VBAR back (the only CP15 write; isb inside)
        adr     r0, entry_save
        cps     #MODE_ABT
        ldr     sp, [r0, #72]
        ldr     lr, [r0, #76]
        ldr     r1, [r0, #80]
        msr     spsr_fsxc, r1
        cps     #MODE_UND
        ldr     sp, [r0, #84]
        ldr     lr, [r0, #88]
        ldr     r1, [r0, #92]
        msr     spsr_fsxc, r1
        cps     #MODE_SVC
        ldr     r1, [r0, #64]
        msr     spsr_fsxc, r1                       @ SVC SPSR as inherited
        ldr     r1, [r0, #60]
        msr     cpsr_fsxc, r1                       @ exact entry CPSR (C checked: SVC, A/I/F masked, ARM state)
        isb
        ldr     sp, [r0, #52]
        ldr     lr, [r0, #56]
        ldmia   r0, {r0-r12}                        @ r0 = 0, r1, r2 = DTB, r3..r12 exactly as U-Boot left them
        ldr     pc, handoff_target                  @ PC-relative: no register is needed for the target
        .size   linux_handoff, . - linux_handoff

        .balign 4
        .global handoff_target
handoff_target:
        .word   0
        .global entry_save
entry_save:
        .space  24 * 4                              @ 18 entry words + ABT 3 + UND 3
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

vec_undef:
        push    {r0-r3, r12}
        sub     r0, lr, #4
        mov     r1, #1
        b       fault_common_lr

vec_dabort:
        push    {r0-r3, r12}
        sub     r0, lr, #8
        mov     r1, #2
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
        movs    pc, lr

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
        subs    pc, lr, #4

fault_fatal:
        mrs     r2, spsr
        bl      diag_fatal_exception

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
        ldr     sp, =__abt_stack_top
        bl      diag_fatal_exception
        .ltorg

@ ------------------------------------------------------------------------------------- probe region
        .section .text.probe, "ax", %progbits
        .balign 4
        .global __probe_start
__probe_start:

        .global probe_read32
        .type   probe_read32, %function
probe_read32:
        mov     r1, r0
        ldr     r0, [r1]
        dsb     sy
        bx      lr
        .size   probe_read32, . - probe_read32

        .global i2c_write32
        .type   i2c_write32, %function
i2c_write32:
        str     r1, [r0]
        dsb     sy
        bx      lr
        .size   i2c_write32, . - i2c_write32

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
