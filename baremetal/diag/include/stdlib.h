/* Freestanding shim: only what the vendored QR encoder uses. */
#ifndef DIAG_STDLIB_H
#define DIAG_STDLIB_H
#include <stddef.h>
static inline int abs(int v) { return v < 0 ? -v : v; }
static inline long labs(long v) { return v < 0 ? -v : v; }
#endif
