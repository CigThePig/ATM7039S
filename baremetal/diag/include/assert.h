/* Freestanding shim: a failed assertion stops the runtime with a visible error (no libc abort()). */
#ifndef DIAG_ASSERT_H
#define DIAG_ASSERT_H
void diag_assert_fail(const char *file, int line) __attribute__((noreturn));
#define assert(x) ((x) ? (void)0 : diag_assert_fail(__FILE__, __LINE__))
#endif
