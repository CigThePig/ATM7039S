#!/bin/sh
# Buildroot post-build: record the userspace identity (computed by build_userspace.py).
set -e
TARGET=$1
VERSION=$(sed -n "s/^# Buildroot \(.*\) Configuration$/\1/p" "$BR2_CONFIG")
cat > "$TARGET/etc/openoyster-release" <<EOT
OPENOYSTER_USERSPACE=${OYSTER_BUILD_ID:-unversioned}
OPENOYSTER_BUILDROOT=${VERSION:-unknown}
EOT

# Read-only policy: drop programs whose purpose is to write, format, repair, discard or
# repartition block devices, or to enable swap. Read-only devices refuse them anyway;
# this keeps the dev filesystem free of one-step destructive tools.
for p in sbin/mke2fs sbin/mkfs sbin/mkfs.ext2 sbin/mkfs.ext3 sbin/mkfs.ext4 sbin/mkswap \
	sbin/swapon sbin/swapoff sbin/swaplabel sbin/fdisk sbin/sfdisk sbin/cfdisk sbin/blkdiscard \
	sbin/fstrim sbin/wipefs sbin/tune2fs sbin/e2fsck sbin/fsck.ext2 sbin/fsck.ext3 sbin/fsck.ext4 \
	sbin/e2label sbin/e2undo sbin/e4crypt sbin/resize2fs sbin/badblocks sbin/hdparm sbin/fsfreeze \
	sbin/blkzone sbin/blkpr sbin/mklost+found sbin/blockdev usr/sbin/fdformat usr/sbin/fsfreeze \
	usr/sbin/mkfs.fat usr/sbin/mkfs.vfat sbin/mkfs.fat sbin/mkfs.vfat sbin/mkdosfs sbin/fatlabel \
	usr/bin/fallocate usr/bin/eject sbin/hwclock usr/sbin/rtcwake; do
	rm -f "$TARGET/$p"
done
