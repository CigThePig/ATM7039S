OpenOyster card files (optional)
================================

Copy this "openoyster" folder to the root of the card's first (FAT32) partition.
OpenOyster never writes to the card; these files are only read.

  devfs.squashfs    The complete OpenOyster userspace (larger development tools:
                    stress-ng, fio, htop, e2fsprogs, util-linux). Mounted read-only
                    at /media/devfs; run its tools with "oyster-dev TOOL ...".
  apps/hello/       A sample external application. The launcher lists every
                    openoyster/apps/NAME/X.app it finds on the card.
  switch-root       (create an empty file with this name to try it) Boot into
                    devfs.squashfs as a read-only root filesystem instead of
                    staying in the initramfs. Remove the file to go back.

Remove the folder before returning the card to normal Koriki use if you like;
Koriki ignores it.
