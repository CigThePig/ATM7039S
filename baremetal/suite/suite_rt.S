@ ATM7039S bare-metal test suite: test isolation.
@
@ suite_setjmp saves the runner's callee-saved registers before a test starts. If the test raises an exception
@ outside the diag-2 probe region (where faults are recorded and execution resumes), start.S calls
@ diag_fatal_exception() in the exception mode; the runner records the crash and calls suite_resume(), which
@ resets the abort and undefined-mode stacks to their tops, returns to SVC with A/I/F still masked and continues
@ after the suite_setjmp call with a non-zero value. No coprocessor register is touched here.
@ A hung bus cannot be recovered this way: the runner shows which test is running so a hang is attributable.

        .syntax unified
        .arch   armv7-a
        .arm
        .text

        .global suite_setjmp
        .type   suite_setjmp, %function
suite_setjmp:                                   @ int suite_setjmp(u32 buf[10])
        stmia   r0, {r4-r11, sp, lr}
        mov     r0, #0
        bx      lr
        .size   suite_setjmp, . - suite_setjmp

        .global suite_resume
        .type   suite_resume, %function
suite_resume:                                   @ void suite_resume(u32 buf[10], int value): noreturn
        cpsid   aif
        cps     #0x17                           @ ABT: fresh stack (the abandoned handler frame is discarded)
        ldr     sp, =__abt_stack_top
        cps     #0x1b                           @ UND: fresh stack
        ldr     sp, =__und_stack_top
        cps     #0x13                           @ SVC, everything still masked
        ldmia   r0, {r4-r11, sp, lr}
        movs    r0, r1
        moveq   r0, #1
        bx      lr
        .ltorg
        .size   suite_resume, . - suite_resume

@ The plan slot: PLAN_SLOT_SIZE zero bytes, linked last in the loaded image (suite.ld). card.py writes a plan
@ (plan.py binary block) into exactly these bytes of a copy of the reviewed image; nothing else changes.
        .section .plan, "a", %progbits
        .balign 16
        .global plan_slot
plan_slot:
        .space  2048
        .size   plan_slot, . - plan_slot
