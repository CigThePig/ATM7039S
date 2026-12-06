// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/* PID 1 keeps the framebuffer console and test result on screen. */
#include <nolibc.h>

int main(void)
{
	static const char message[] =
		"ATM7039S-USERSPACE-OK | L0-TF1 " ATM_BUILD_ID "\n"
		"Photograph the TF1 RESULT above. Hold POWER to recover.\n";

	write(1, message, sizeof(message) - 1);
	for (;;)
		poll(NULL, 0, -1);
}
