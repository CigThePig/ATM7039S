// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* Sample OpenOyster application loaded from the card: reports where it runs from and its ABI. */
#include <stdio.h>
#include <sys/utsname.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	char cwd[256];
	struct utsname u;
	volatile double x = 1.0;

	for (int i = 1; i <= 20; i++)
		x = x * 1.5 + 1.0 / i; /* hard-float (VFP) arithmetic */
	printf("Hello from an external OpenOyster application.\n");
	printf("binary   %s\n", argv[0]);
	printf("cwd      %s\n", getcwd(cwd, sizeof(cwd)) ? cwd : "?");
	if (!uname(&u))
		printf("kernel   %s %s %s\n", u.sysname, u.release, u.machine);
	printf("float    %.6f (expected 6978.336839)\n", x);
	printf("pid      %d, args %d\n", (int)getpid(), argc - 1);
	printf("HELLO-OYSTER OK\n");
	return 0;
}
