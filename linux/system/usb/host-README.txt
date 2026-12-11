OpenOyster L0-USB: the oyster-link diagnostics tool
====================================================

oyster_link.py talks to an RG35XX running L0-USB over its USB serial port, so
diagnostics can be copied to the computer instead of photographed. It needs
Python 3.8 or later and nothing else (no pyserial). It runs on Windows, Linux
and macOS.

1. Boot the handheld into L0-USB and wait for the launcher.
2. Connect the handheld's USB port to the computer with a data cable.
   Windows 10/11 installs its own USB serial driver (usbser) and shows a new
   COM port in Device Manager under "Ports (COM & LPT)".
3. In a terminal in this folder:

     python oyster_link.py hello            is the device there? (profile, build)
     python oyster_link.py snapshot diag    a set of diagnostics, with manifest.json
     python oyster_link.py dmesg            the kernel log
     python oyster_link.py read /proc/interrupts
     python oyster_link.py list /sys/class/udc

   Add --port COM5 (or /dev/ttyACM0) to choose the port; otherwise each
   candidate port is asked and the first OpenOyster device answers.

The device serves read-only diagnostic files and the kernel log. It
restricts procfs and /etc to diagnostic entries, and follows sysfs links
only within sysfs. Every answer is checked against its length and SHA-256.
Use a new output folder for each snapshot. The manifest records hashes and
any missing items. A required item missing gives the snapshot a nonzero
exit code. Optional items depend on the hardware and which tests have run.

After the hardware suite has run (launcher, Hardware suite, "Run all"), its
results are in /run/oyster/suite.json; "snapshot" includes them.

If no port appears: check the cable carries data, try another USB port, and
look at the suite's USB test (Tests, "USB device") on the handheld.
