OpenOyster card files (optional)
================================

If the spare card's first (FAT32) partition has no "openoyster" folder, copy
this folder to that partition. Skip this step if an "openoyster" folder already
exists. The operator tool backs up and restores the boot files separately.
OpenOyster reads this folder without writing to the card.

  devfs.squashfs    The complete OpenOyster userspace (larger development tools:
                    stress-ng, fio, htop, e2fsprogs, util-linux). Mounted read-only
                    at /media/devfs; run its tools with "oyster-dev TOOL ...".
  apps/hello/       A sample external application. The launcher lists every
                    openoyster/apps/NAME/X.app it finds on the card.
The physical test boots the initramfs. Remove the optional folder after the
test only if you created it for this session. Keep any pre-existing folder.
