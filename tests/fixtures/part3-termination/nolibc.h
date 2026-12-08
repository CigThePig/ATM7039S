/* Host equivalents for the Linux init functions used by this test. */
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <unistd.h>

#define __NR_mmap2 192
#define __NR_clock_gettime64 403
#define my_syscall6(...) (-1L) /* force physical mapping failures */
int msleep(unsigned ms);
unsigned test_sleep(unsigned sec);
long my_syscall2(long nr, long clock, void *ts);
#define sleep test_sleep

#define __NR_syslog 103
long my_syscall3(long nr, long action, void *p, long size);
