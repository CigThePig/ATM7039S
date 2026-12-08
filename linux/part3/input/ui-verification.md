# L0-UI: first interactive userspace

The December 6 candidate replaces only the ramdisk in the [physically tested graphical D-pad package](https://github.com/CigThePig/ATM7039S/actions/runs/47573738045/artifacts/15955556869). Stock loader, recovery, Linux kernel, DT and uEnv are unchanged. The smaller initrd fits inside the previously verified initrd memory region. No hardware-facing kernel code, power sequence, or storage path was added.

- Source: `ea1518c83f9f07adfa3abf59c83e303c7ba7555e`. Package: `p3-ui-2532601dd982a`; on-screen init: `ui-68bb707151e28`.
- [Exact archive and boot hashes](../../../baremetal/recovery/approval-request-l0-ui.json). The ZIP was delivered to the operator separately. [Short owner guide](../../../baremetal/recovery/L0-UI-PHYSICAL-TEST-GUIDE.md).
- [ARM guest result](../../../evidence/linux/part3-ui-guest.json): real polled GPIO/evdev driver and simple framebuffer backed by emulated memory. Actual rendered labels, highlight, Down pressed/released, and working Back after 62 seconds idle were checked. The same final archive passed simulated Windows preparation, target confirmation, and restoration. Neither is a physical observation.
- Rebuild `build_ui.py` with the exact baseline ZIP, pinned Linux 6.12 source, exported ARM Linux UAPI headers, and Clang/LLD 18. Run `tests/ui_guest.py` with the generic ARM guest kernel from the three config fragments used by the existing graphical test (`atm7039s-bringup.config`, `l0-input.config`, `tests/virt.config`). The saved guest result identifies the exact packaged init and guest kernel by SHA-256.

The first physical test is menu navigation on the inherited framebuffer and the established POWER recovery path. TF1 storage, configurable power behavior, and other buttons are out of scope.
