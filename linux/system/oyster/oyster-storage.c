// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * oyster-storage: read-only storage discovery, mounting and checks for OpenOyster.
 *
 *   scan              mount every recognised card partition read-only under /media/<name>,
 *                     then the Koriki root image (boot/batocera) and the OpenOyster
 *                     development image (openoyster/devfs.squashfs) through read-only loops
 *   status            block devices, read-only flags, filesystems, mounts and sizes
 *   verify [FILE...]  SHA-256 and size of reference files (default: the built-in manifest
 *                     plus every openoyster/X.sha256 on mounted media)
 *   rotest            negative controls: write open, file creation and rw remount must fail
 *   bench DEVICE      O_DIRECT sequential and 4 KiB random read throughput
 *   drivers           bound platform drivers
 *
 * Nothing here writes to a block device. Filesystems are always mounted with MS_RDONLY,
 * ext4 additionally with "noload" so a journal is never replayed, and a writable block
 * device (generic test machines; the native TF1 host is read-only in its driver) is set
 * read-only in the block layer (BLKROSET, no I/O) before it is mounted.
 *
 * Manifest lines: "<sha256> <size> <mount>/<path>", where <mount> names a directory under
 * /media (mmcblk0p1, koriki-rootfs, ...). '#' starts a comment.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fs.h>
#include <linux/loop.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>

#define MEDIA "/media"
#define MANIFEST "/usr/share/oyster/reference.sha256"

/* ------------------------------------------------------------------ SHA-256 */
struct sha256 { uint32_t h[8]; uint64_t length; uint8_t block[64]; unsigned int used; };

static const uint32_t K[64] = {
	0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
	0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
	0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
	0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
	0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
	0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
	0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
	0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2 };

#define ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void sha_block(struct sha256 *s, const uint8_t *p)
{
	uint32_t w[64], a, b, c, d, e, f, g, h;

	for (int i = 0; i < 16; i++)
		w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
	for (int i = 16; i < 64; i++)
		w[i] = w[i - 16] + (ROR(w[i - 15], 7) ^ ROR(w[i - 15], 18) ^ (w[i - 15] >> 3)) + w[i - 7] +
		       (ROR(w[i - 2], 17) ^ ROR(w[i - 2], 19) ^ (w[i - 2] >> 10));
	a = s->h[0]; b = s->h[1]; c = s->h[2]; d = s->h[3]; e = s->h[4]; f = s->h[5]; g = s->h[6]; h = s->h[7];
	for (int i = 0; i < 64; i++) {
		uint32_t t1 = h + (ROR(e, 6) ^ ROR(e, 11) ^ ROR(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
		uint32_t t2 = (ROR(a, 2) ^ ROR(a, 13) ^ ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));

		h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
	}
	s->h[0] += a; s->h[1] += b; s->h[2] += c; s->h[3] += d; s->h[4] += e; s->h[5] += f; s->h[6] += g; s->h[7] += h;
}

static void sha_init(struct sha256 *s)
{
	static const uint32_t iv[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
					0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };

	memcpy(s->h, iv, sizeof(iv));
	s->length = 0;
	s->used = 0;
}

static void sha_add(struct sha256 *s, const uint8_t *p, size_t n)
{
	s->length += n;
	while (n) {
		size_t take = 64 - s->used < n ? 64 - s->used : n;

		if (!s->used && n >= 64) {
			sha_block(s, p);
			p += 64;
			n -= 64;
			continue;
		}
		memcpy(s->block + s->used, p, take);
		s->used += take;
		p += take;
		n -= take;
		if (s->used == 64) {
			sha_block(s, s->block);
			s->used = 0;
		}
	}
}

static void sha_hex(struct sha256 *s, char out[65])
{
	uint64_t bits = s->length * 8;
	uint8_t pad = 0x80, zero = 0, len[8];

	sha_add(s, &pad, 1);
	while (s->used != 56)
		sha_add(s, &zero, 1);
	for (int i = 0; i < 8; i++)
		len[i] = (uint8_t)(bits >> (56 - 8 * i));
	sha_add(s, len, 8);
	for (int i = 0; i < 8; i++)
		sprintf(out + 8 * i, "%08x", s->h[i]);
}

/* ---------------------------------------------------------------- helpers */
static double now(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec / 1e9;
}

static int read_text(const char *path, char *buf, size_t size)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	ssize_t n;

	if (fd < 0)
		return -1;
	n = read(fd, buf, size - 1);
	close(fd);
	if (n < 0)
		return -1;
	buf[n] = 0;
	while (n && (buf[n - 1] == '\n' || buf[n - 1] == ' '))
		buf[--n] = 0;
	return (int)n;
}

static long sys_long(const char *name, const char *attr)
{
	char path[128], buf[32];

	snprintf(path, sizeof(path), "/sys/class/block/%s/%s", name, attr);
	return read_text(path, buf, sizeof(buf)) > 0 ? strtol(buf, NULL, 10) : -1;
}

static const char *size_text(unsigned long long bytes)
{
	static char rotate[4][24];
	static int next;
	const char *unit[] = { "B", "KiB", "MiB", "GiB", "TiB" };
	char *out = rotate[next++ % 4];
	double v = (double)bytes;
	int u = 0;

	while (v >= 1024 && u < 4) {
		v /= 1024;
		u++;
	}
	snprintf(out, 24, u ? "%.1f %s" : "%.0f %s", v, unit[u]);
	return out;
}

/* Mount point of a device or path from /proc/mounts (source match), with options. */
static int mount_of(const char *source, char *target, size_t tsize, char *opts, size_t osize)
{
	FILE *f = fopen("/proc/mounts", "re");
	char dev[256], dir[256], type[32], options[256];

	if (!f)
		return -1;
	while (fscanf(f, "%255s %255s %31s %255s %*d %*d", dev, dir, type, options) == 4) {
		if (!strcmp(dev, source)) {
			snprintf(target, tsize, "%s", dir);
			if (opts)
				snprintf(opts, osize, "%s %s", type, options);
			fclose(f);
			return 0;
		}
	}
	fclose(f);
	return -1;
}

static int mounted_at(const char *dir)
{
	FILE *f = fopen("/proc/mounts", "re");
	char dev[256], target[256];
	int found = 0;

	if (!f)
		return 0;
	while (fscanf(f, "%255s %255s %*s %*s %*d %*d", dev, target) == 2)
		found |= !strcmp(target, dir);
	fclose(f);
	return found;
}

/* Filesystem type from on-disk signatures: read-only reads of the first 2 KiB. */
static const char *probe(const char *device)
{
	uint8_t b[2048];
	int fd = open(device, O_RDONLY | O_CLOEXEC);
	ssize_t n;

	if (fd < 0)
		return NULL;
	n = pread(fd, b, sizeof(b), 0);
	close(fd);
	if (n < (ssize_t)sizeof(b))
		return NULL;
	if (!memcmp(b, "hsqs", 4))
		return "squashfs";
	if (b[1024 + 56] == 0x53 && b[1024 + 57] == 0xef)
		return "ext4";
	if (b[510] == 0x55 && b[511] == 0xaa &&
	    (!memcmp(b + 82, "FAT32   ", 8) || !memcmp(b + 54, "FAT16   ", 8) || !memcmp(b + 54, "FAT12   ", 8)))
		return "vfat";
	return NULL;
}

static int set_block_ro(const char *device)
{
	int fd = open(device, O_RDONLY | O_CLOEXEC), on = 1, ro = 0, rc;

	if (fd < 0)
		return -1;
	if (ioctl(fd, BLKROGET, &ro) == 0 && ro) {
		close(fd);
		return 0;
	}
	rc = ioctl(fd, BLKROSET, &on);
	close(fd);
	return rc;
}

static int mount_ro(const char *device, const char *type, const char *target)
{
	const char *data = NULL;
	unsigned long flags = MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOATIME;

	if (!strcmp(type, "ext4"))
		data = "noload";
	else if (!strcmp(type, "vfat"))
		data = "fmask=0022,dmask=0022,shortname=mixed";
	mkdir(MEDIA, 0755);
	mkdir(target, 0755);
	return mount(device, target, type, flags, data);
}

static int block_ro(const char *device)
{
	int fd = open(device, O_RDONLY | O_CLOEXEC), ro = -1;

	if (fd >= 0) {
		if (ioctl(fd, BLKROGET, &ro) < 0)
			ro = -1;
		close(fd);
	}
	return ro;
}

/*
 * Read-only loop device over a file on a read-only mount. Returns the open loop
 * device: with LO_FLAGS_AUTOCLEAR the binding is dropped on the last close, so the
 * caller keeps it open until the filesystem holds the device (and detaches with it).
 */
static int loop_ro(const char *file, char *device, size_t size)
{
	struct loop_config config = { 0 };
	int ctl, n, fd, dev;

	fd = open(file, O_RDONLY | O_CLOEXEC);
	if (fd < 0)
		return -1;
	ctl = open("/dev/loop-control", O_RDWR | O_CLOEXEC);
	n = ctl >= 0 ? ioctl(ctl, LOOP_CTL_GET_FREE) : -1;
	if (ctl >= 0)
		close(ctl);
	if (n < 0) {
		close(fd);
		return -1;
	}
	snprintf(device, size, "/dev/loop%d", n);
	dev = open(device, O_RDONLY | O_CLOEXEC);
	if (dev < 0) {
		close(fd);
		return -1;
	}
	config.fd = fd;
	config.info.lo_flags = LO_FLAGS_READ_ONLY | LO_FLAGS_AUTOCLEAR;
	snprintf((char *)config.info.lo_file_name, LO_NAME_SIZE, "%s", file);
	n = ioctl(dev, LOOP_CONFIGURE, &config);
	close(fd);
	if (n < 0) {
		close(dev);
		return -1;
	}
	return dev;
}

/* Case-insensitive lookup on vfat is done by the filesystem; only existence is checked here. */
static int mount_image(const char *file, const char *name, const char *type_hint)
{
	char device[32], target[128], existing[256];
	const char *type;
	int hold;

	snprintf(target, sizeof(target), MEDIA "/%s", name);
	if (access(file, R_OK) || mounted_at(target))
		return 1;
	hold = loop_ro(file, device, sizeof(device));
	if (hold < 0) {
		printf("  %-14s loop setup failed for %s: %s\n", name, file, strerror(errno));
		return -1;
	}
	type = probe(device);
	if (!type || (type_hint && strcmp(type, type_hint))) {
		printf("  %-14s %s: unexpected filesystem\n", name, file);
		close(hold);
		return -1;
	}
	if (mount_ro(device, type, target)) {
		printf("  %-14s mount %s failed: %s\n", name, type, strerror(errno));
		close(hold);
		return -1;
	}
	close(hold);
	mount_of(device, existing, sizeof(existing), NULL, 0);
	printf("  %-14s %s (%s over %s, loop ro %d) at %s\n", name, type, device, file, block_ro(device), target);
	return 0;
}

/* ------------------------------------------------------------------- scan */
static int is_card(const char *name)
{
	return !strncmp(name, "mmcblk", 6) && !strstr(name, "boot") && !strstr(name, "rpmb");
}

static int cmd_scan(void)
{
	DIR *d = opendir("/sys/class/block");
	struct dirent *e;
	int mounted = 0, failed = 0, n;

	printf("Read-only storage scan\n");
	if (!d) {
		printf("  no block devices (profile without a block layer)\n");
		return 1;
	}
	while ((e = readdir(d))) {
		char device[64], target[128], existing[256], partitions[96];
		const char *type;
		int has_parts = 0;

		if (!is_card(e->d_name))
			continue;
		snprintf(partitions, sizeof(partitions), "/sys/class/block/%s/partition", e->d_name);
		if (access(partitions, F_OK)) {
			/* Whole disk: read-only in the block layer covers every partition. */
			snprintf(device, sizeof(device), "/dev/%s", e->d_name);
			if (block_ro(device) != 1) {
				printf("  %-14s block device writable: setting the disk read-only (BLKROSET, no I/O)\n",
				       e->d_name);
				if (set_block_ro(device) || block_ro(device) != 1) {
					printf("  %-14s could not set the disk read-only\n", e->d_name);
					failed++;
				}
			}
			/* A whole disk is mounted only if it has no partitions (superfloppy). */
			DIR *sub;
			struct dirent *s;

			snprintf(partitions, sizeof(partitions), "/sys/class/block/%s", e->d_name);
			sub = opendir(partitions);
			while (sub && (s = readdir(sub)))
				has_parts |= !strncmp(s->d_name, e->d_name, strlen(e->d_name));
			if (sub)
				closedir(sub);
			if (has_parts)
				continue;
		}
		snprintf(device, sizeof(device), "/dev/%s", e->d_name);
		snprintf(target, sizeof(target), MEDIA "/%s", e->d_name);
		if (!mount_of(device, existing, sizeof(existing), NULL, 0)) {
			struct statvfs v;

			if (block_ro(device) == 1 && !statvfs(existing, &v) && (v.f_flag & ST_RDONLY)) {
				printf("  %-14s already mounted read-only at %s\n", e->d_name, existing);
				mounted++;
			} else {
				printf("  %-14s unqualified existing mount at %s\n", e->d_name, existing);
				failed++;
			}
			continue;
		}
		type = probe(device);
		if (!type) {
			printf("  %-14s no supported filesystem\n", e->d_name);
			continue;
		}
		if (block_ro(device) != 1) {
			printf("  %-14s block device writable: setting read-only in the block layer\n", e->d_name);
			if (set_block_ro(device) || block_ro(device) != 1) {
				printf("  %-14s cannot make it read-only; not mounted\n", e->d_name);
				failed++;
				continue;
			}
		}
		if (mount_ro(device, type, target)) {
			printf("  %-14s %s mount failed: %s\n", e->d_name, type, strerror(errno));
			failed++;
			continue;
		}
		printf("  %-14s %s read-only at %s%s\n", e->d_name, type, target,
		       strcmp(type, "ext4") ? "" : " (noload: journal not replayed)");
		mounted++;
	}
	closedir(d);
	/* Image files on the mounted partitions. */
	d = opendir(MEDIA);
	while (d && (e = readdir(d))) {
		char file[256];

		if (e->d_name[0] == '.' || strncmp(e->d_name, "mmcblk", 6))
			continue;
		snprintf(file, sizeof(file), MEDIA "/%s/boot/batocera", e->d_name);
		n = mount_image(file, "koriki-rootfs", "ext4");
		mounted += n == 0;
		failed += n < 0;
		snprintf(file, sizeof(file), MEDIA "/%s/openoyster/devfs.squashfs", e->d_name);
		n = mount_image(file, "devfs", "squashfs");
		mounted += n == 0;
		failed += n < 0;
	}
	if (d)
		closedir(d);
	printf("SCAN %s mounted=%d failed=%d\n", failed ? "PARTIAL" : "OK", mounted, failed);
	return failed ? 2 : 0;
}

/* ----------------------------------------------------------------- status */
static int cmd_status(void)
{
	DIR *d = opendir("/sys/class/block");
	struct dirent *e;
	char *names[64];
	int n = 0;

	printf("%-12s %10s %3s %-9s %s\n", "DEVICE", "SIZE", "RO", "FS", "MOUNT");
	while (d && (e = readdir(d)) && n < 64)
		if (e->d_name[0] != '.')
			names[n++] = strdup(e->d_name);
	if (d)
		closedir(d);
	qsort(names, n, sizeof(names[0]), (int (*)(const void *, const void *))strcmp);
	for (int i = 0; i < n; i++) {
		char device[64], target[256] = "-", opts[256] = "";
		long sectors = sys_long(names[i], "size");
		const char *type;

		if (sectors <= 0) {
			free(names[i]);
			continue;
		}
		snprintf(device, sizeof(device), "/dev/%s", names[i]);
		type = probe(device);
		mount_of(device, target, sizeof(target), opts, sizeof(opts));
		printf("%-12s %10s %3ld %-9s %s\n", names[i], size_text((unsigned long long)sectors * 512),
		       sys_long(names[i], "ro"), type ? type : "-", target);
		if (opts[0])
			printf("%-12s options: %s\n", "", opts);
		if (strcmp(target, "-")) {
			struct statvfs v;

			if (!statvfs(target, &v))
				printf("%-12s used %s of %s, %s\n", "", size_text((unsigned long long)(v.f_blocks - v.f_bfree) * v.f_frsize),
				       size_text((unsigned long long)v.f_blocks * v.f_frsize), v.f_flag & ST_RDONLY ? "read-only" : "WRITABLE");
		}
		free(names[i]);
	}
	{
		char text[64];

		if (read_text("/sys/class/block/mmcblk0/device/type", text, sizeof(text)) > 0)
			printf("\nCard type %s", text);
		if (read_text("/sys/class/block/mmcblk0/device/name", text, sizeof(text)) > 0)
			printf(", name %s", text);
		if (read_text("/sys/class/block/mmcblk0/device/oemid", text, sizeof(text)) > 0)
			printf(", OEM %s", text);
		printf("\n");
	}
	return 0;
}

/* ----------------------------------------------------------------- verify */
struct tally { int ok, bad, missing; double bytes, seconds; };

static int verify_line(char *line, struct tally *t)
{
	char hash[80], where[512], path[600], got[65];
	unsigned long long size;
	static uint8_t buffer[256 * 1024];
	struct sha256 s;
	struct stat st;
	double start;
	ssize_t n;
	int fd;

	if (line[0] == '#' || sscanf(line, "%79s %llu %511s", hash, &size, where) != 3)
		return 0;
	snprintf(path, sizeof(path), MEDIA "/%s", where);
	fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0 || fstat(fd, &st)) {
		printf("MISSING  %s\n", where);
		t->missing++;
		if (fd >= 0)
			close(fd);
		return 0;
	}
	if ((unsigned long long)st.st_size != size) {
		printf("SIZE     %s (%lld, expected %llu)\n", where, (long long)st.st_size, size);
		t->bad++;
		close(fd);
		return 0;
	}
	sha_init(&s);
	start = now();
	while ((n = read(fd, buffer, sizeof(buffer))) > 0)
		sha_add(&s, buffer, n);
	close(fd);
	if (n < 0) {
		printf("ERROR    %s: %s\n", where, strerror(errno));
		t->bad++;
		return 0;
	}
	t->seconds += now() - start;
	t->bytes += size;
	sha_hex(&s, got);
	if (strcasecmp(got, hash)) {
		printf("MISMATCH %s\n         got %.16s... expected %.16s...\n", where, got, hash);
		t->bad++;
	} else {
		printf("OK       %s %s %.12s\n", where, size_text(size), got);
		t->ok++;
	}
	return 0;
}

static void verify_file(const char *manifest, struct tally *t)
{
	char line[700];
	FILE *f = fopen(manifest, "re");

	if (!f)
		return;
	printf("-- %s\n", manifest);
	while (fgets(line, sizeof(line), f))
		verify_line(line, t);
	fclose(f);
}

static int cmd_verify(int argc, char **argv)
{
	struct tally t = { 0 };

	if (argc > 0) {
		for (int i = 0; i < argc; i++)
			verify_file(argv[i], &t);
	} else {
		DIR *d = opendir(MEDIA);
		struct dirent *e;

		verify_file(MANIFEST, &t);
		while (d && (e = readdir(d))) {
			char dir[256];
			DIR *sub;
			struct dirent *s;

			if (e->d_name[0] == '.')
				continue;
			snprintf(dir, sizeof(dir), MEDIA "/%s/openoyster", e->d_name);
			sub = opendir(dir);
			while (sub && (s = readdir(sub))) {
				size_t len = strlen(s->d_name);
				char file[512];

				if (len > 7 && !strcmp(s->d_name + len - 7, ".sha256")) {
					snprintf(file, sizeof(file), "%s/%s", dir, s->d_name);
					verify_file(file, &t);
				}
			}
			if (sub)
				closedir(sub);
		}
		if (d)
			closedir(d);
	}
	printf("\nmatched %d, failed %d, absent %d", t.ok, t.bad, t.missing);
	if (t.seconds > 0)
		printf("; %s hashed at %.2f MiB/s", size_text((unsigned long long)t.bytes), t.bytes / t.seconds / 1048576.0);
	printf("\nVERIFY %s ok=%d bad=%d missing=%d\n", t.bad ? "FAIL" : t.ok && !t.missing ? "PASS" : t.ok ? "PARTIAL" : "NONE",
	       t.ok, t.bad, t.missing);
	return t.bad ? 1 : 0;
}

/* ----------------------------------------------------------------- rotest */
static int checks, failures;

static void check(int ok, const char *what, const char *detail)
{
	checks++;
	failures += !ok;
	printf("%s %s%s%s\n", ok ? "PASS" : "FAIL", what, detail ? ": " : "", detail ? detail : "");
}

static int cmd_rotest(void)
{
	DIR *d = opendir("/sys/class/block");
	struct dirent *e;
	FILE *f;
	char dev[256], dir[256], type[32], options[256];

	while (d && (e = readdir(d))) {
		char device[64], what[96];
		int ro, fd;

		if (!is_card(e->d_name) && strncmp(e->d_name, "loop", 4))
			continue;
		if (!strncmp(e->d_name, "loop", 4) && sys_long(e->d_name, "size") <= 0)
			continue;
		snprintf(device, sizeof(device), "/dev/%s", e->d_name);
		ro = block_ro(device);
		snprintf(what, sizeof(what), "%s read-only in the block layer", e->d_name);
		check(ro == 1, what, ro == 1 ? NULL : "ro flag 0");
		/*
		 * A mounted device refuses a write open (BLK_DEV_WRITE_MOUNTED=n). An unmounted
		 * read-only device may be opened, but blkdev_write_iter() returns EPERM before it
		 * looks at the length. The probe is a zero-length write, issued only after the
		 * read-only flag was confirmed: it carries no data either way.
		 */
		fd = open(device, O_WRONLY | O_CLOEXEC);
		if (fd < 0) {
			snprintf(what, sizeof(what), "%s write open refused", e->d_name);
			check(1, what, strerror(errno));
		} else if (ro == 1) {
			ssize_t n = write(fd, "", 0);

			snprintf(what, sizeof(what), "%s write refused (zero-length probe)", e->d_name);
			check(n < 0 && errno == EPERM, what, n < 0 ? strerror(errno) : "ACCEPTED (no data)");
			close(fd);
		} else {
			snprintf(what, sizeof(what), "%s write open refused", e->d_name);
			check(0, what, "ALLOWED on a writable device (closed, nothing written)");
			close(fd);
		}
	}
	if (d)
		closedir(d);
	f = fopen("/proc/mounts", "re");
	while (f && fscanf(f, "%255s %255s %31s %255s %*d %*d", dev, dir, type, options) == 4) {
		char what[320], probe_file[300];
		struct statvfs v;
		int fd, ro;

		if (strncmp(dir, MEDIA "/", strlen(MEDIA) + 1))
			continue;
		snprintf(what, sizeof(what), "%s mounted read-only (%s)", dir, type);
		check(!statvfs(dir, &v) && (v.f_flag & ST_RDONLY), what, NULL);
		if (!strcmp(type, "ext4")) {
			snprintf(what, sizeof(what), "%s mounted with noload", dir);
			check(strstr(options, "norecovery") || strstr(options, "noload"), what, options);
		}
		/* Never attempt creation on a mount the read-only checks did not qualify. */
		ro = block_ro(dev);
		snprintf(what, sizeof(what), "%s file creation refused", dir);
		if (ro == 1 && !statvfs(dir, &v) && (v.f_flag & ST_RDONLY)) {
			snprintf(probe_file, sizeof(probe_file), "%s/.oyster-write-probe", dir);
			fd = open(probe_file, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
			check(fd < 0 && errno == EROFS, what, fd < 0 ? strerror(errno) : "CREATED");
			if (fd >= 0) {
				close(fd);
				unlink(probe_file);
			}
		} else {
			check(0, what, "skipped: mount or block device did not report read-only");
		}
		/* A rw remount is attempted only over a read-only block device, which refuses it. */
		snprintf(what, sizeof(what), "%s read-write remount refused", dir);
		if (ro == 1) {
			int rc = mount(NULL, dir, NULL, MS_REMOUNT | MS_NOSUID | MS_NODEV | MS_NOATIME, NULL);

			check(rc < 0, what, rc < 0 ? strerror(errno) : "REMOUNTED rw; restored ro");
			if (!rc)
				mount(NULL, dir, NULL, MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOATIME, NULL);
		} else {
			check(0, what, "not attempted: block device is writable");
		}
	}
	if (f)
		fclose(f);
	if (!checks)
		printf("No card devices or mounts to check.\n");
	printf("ROTEST %s checks=%d failures=%d\n", !checks ? "NONE" : failures ? "FAIL" : "PASS", checks, failures);
	return failures || !checks ? 1 : 0;
}

/* ------------------------------------------------------------------ bench */
static int cmd_bench(const char *device)
{
	static const unsigned int sizes[] = { 4096, 65536, 524288 };
	const unsigned long long span = 16ull << 20;
	unsigned long long bytes = 0;
	void *buffer;
	int fd = open(device, O_RDONLY | O_DIRECT | O_CLOEXEC);
	double start, elapsed;

	if (fd < 0) {
		printf("cannot open %s: %s\n", device, strerror(errno));
		return 1;
	}
	if (ioctl(fd, BLKGETSIZE64, &bytes) < 0 || bytes < span || posix_memalign(&buffer, 4096, 524288)) {
		printf("%s: size unavailable or below 16 MiB\n", device);
		close(fd);
		return 1;
	}
	printf("%s: %s, read-only %d, O_DIRECT reads (no page cache)\n", device, size_text(bytes), block_ro(device));
	for (unsigned int i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
		unsigned long long done = 0;

		start = now();
		for (unsigned long long off = 0; off < span; off += sizes[i]) {
			ssize_t n = pread(fd, buffer, sizes[i], (off_t)off);

			if (n != (ssize_t)sizes[i]) {
				printf("read error at %llu: %s\n", off, n < 0 ? strerror(errno) : "short");
				close(fd);
				return 1;
			}
			done += n;
		}
		elapsed = now() - start;
		printf("sequential %4u KiB blocks: %s in %.2f s = %.2f MiB/s\n", sizes[i] / 1024, size_text(done), elapsed,
		       done / elapsed / 1048576.0);
	}
	{
		unsigned long long limit = bytes < (1ull << 30) ? bytes : (1ull << 30);
		uint32_t x = 0x2545f491;
		const int count = 256;

		start = now();
		for (int i = 0; i < count; i++) {
			x ^= x << 13;
			x ^= x >> 17;
			x ^= x << 5;
			if (pread(fd, buffer, 4096, (off_t)((x % (limit / 4096)) * 4096)) != 4096) {
				printf("random read error: %s\n", strerror(errno));
				close(fd);
				return 1;
			}
		}
		elapsed = now() - start;
		printf("random 4 KiB reads in the first %s: %d in %.2f s = %.0f IOPS, %.2f ms each\n", size_text(limit), count,
		       elapsed, count / elapsed, elapsed * 1000 / count);
	}
	close(fd);
	printf("BENCH OK\n");
	return 0;
}

/* ---------------------------------------------------------------- drivers */
static int cmd_drivers(void)
{
	DIR *d = opendir("/sys/bus/platform/devices");
	struct dirent *e;

	while (d && (e = readdir(d))) {
		char link[256], target[256];
		ssize_t n;

		if (e->d_name[0] == '.')
			continue;
		snprintf(link, sizeof(link), "/sys/bus/platform/devices/%s/driver", e->d_name);
		n = readlink(link, target, sizeof(target) - 1);
		target[n > 0 ? n : 0] = 0;
		printf("%-34s %s\n", e->d_name, n > 0 ? strrchr(target, '/') + 1 : "(no driver)");
	}
	if (d)
		closedir(d);
	return 0;
}

int main(int argc, char **argv)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	if (argc >= 2 && !strcmp(argv[1], "scan"))
		return cmd_scan();
	if (argc >= 2 && !strcmp(argv[1], "status"))
		return cmd_status();
	if (argc >= 2 && !strcmp(argv[1], "verify"))
		return cmd_verify(argc - 2, argv + 2);
	if (argc >= 2 && !strcmp(argv[1], "rotest"))
		return cmd_rotest();
	if (argc >= 3 && !strcmp(argv[1], "bench"))
		return cmd_bench(argv[2]);
	if (argc >= 2 && !strcmp(argv[1], "drivers"))
		return cmd_drivers();
	fprintf(stderr, "usage: oyster-storage scan|status|verify [MANIFEST...]|rotest|bench DEVICE|drivers\n");
	return 2;
}
