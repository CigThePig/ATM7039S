// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
/*
 * oyster-link: the L0-USB diagnostics server on the USB serial gadget.
 *
 * A computer sends one request per line; the device answers each with
 * exactly one line of JSON. Read-only: it reads kernel and diagnostic files
 * and the kernel log, and changes nothing. There is no shell, no command
 * execution and no file transfer from the card: those come later, after
 * the link itself has physical evidence.
 *
 * Request:   <id> <verb> [argument]\n          (id: decimal, at most 9 digits)
 * Response:  {"id":<id>,"verb":"<verb>","data":"<bytes>","bytes":<n>,
 *             "sha256":"<hex of the bytes>","ok":true}\n
 *        or  {"id":<id>,"verb":"<verb>","data":"","bytes":0,"ok":false,"error":"<why>"}\n
 *
 * In "data", bytes 0x20-0x7e other than '"' and '\' are literal; every
 * other byte is \u00XX, so the computer recovers the exact bytes by
 * decoding the JSON string as Latin-1. "ok" comes last: a response cut off
 * by a cable pull has no "ok" and is rejected by the computer.
 *
 * Verbs:
 *   hello            protocol, profile and build (KEY=VALUE lines)
 *   ping             "pong"
 *   read <path>      a file under /proc, /sys, /run, /tmp or /etc (8 MiB at most)
 *   list <dir>       "<type> <name>" lines for a directory under the same roots
 *   dmesg            the kernel log records from /dev/kmsg
 *
 * Built freestanding with nolibc, like the suite. The tty argument defaults
 * to /dev/ttyGS0; the offline tests run the same ARM binary on a pty.
 */
#include "nolibc.h"
#include <asm/termbits.h>
#include <asm/ioctls.h>
#include <linux/types.h>
#include <linux/openat2.h>

#ifndef OYSTER_LINK_DEFAULT_TTY
#define OYSTER_LINK_DEFAULT_TTY "/dev/ttyGS0"
#endif
#define PROTOCOL "1"

enum { LINE_MAX_BYTES = 1024, READ_LIMIT = 8 << 20, OUT_BYTES = 4096 };

/* ---- Output: buffered, failure-latching writer to the tty ---- */

static int link_fd = -1, link_failed;
static unsigned char out_buf[OUT_BYTES];
static unsigned int out_len;

static int ready(int fd, short events, int timeout)
{
	struct pollfd p = { .fd = fd, .events = events };
	int n;

	do {
		n = poll(&p, 1, timeout);
	} while (n < 0 && errno == EINTR);
	return n > 0 && (p.revents & events) && !(p.revents & (POLLERR | POLLHUP | POLLNVAL));
}

static void flush_out(void)
{
	unsigned int done = 0;

	while (!link_failed && done < out_len) {
		ssize_t n = write(link_fd, out_buf + done, out_len - done);

		if (n < 0 && errno == EINTR)
			continue;
		if (n < 0 && errno == EAGAIN && ready(link_fd, POLLOUT, 5000))
			continue;
		if (n <= 0)
			link_failed = 1;
		else
			done += (unsigned int)n;
	}
	out_len = 0;
}

static void emit(const void *data, unsigned int len)
{
	const unsigned char *p = data;

	while (len-- && !link_failed) {
		if (out_len == sizeof(out_buf))
			flush_out();
		if (!link_failed)
			out_buf[out_len++] = *p++;
	}
}

static void emits(const char *s)
{
	emit(s, (unsigned int)strlen(s));
}

static void emitu(unsigned long value)
{
	char digits[21];

	utoa_r(value, digits);
	emits(digits);
}

/* ---- SHA-256 (FIPS 180-4) of the data bytes ---- */

struct sha256 {
	unsigned int h[8];
	unsigned char block[64];
	unsigned long long bytes;
	unsigned int fill;
};

static const unsigned int sha_k[64] = {
	0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
	0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
	0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
	0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
	0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
	0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
	0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
	0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

static unsigned int ror(unsigned int x, int n)
{
	return x >> n | x << (32 - n);
}

static void sha256_block(struct sha256 *s, const unsigned char *p)
{
	unsigned int w[64], v[8];

	for (int i = 0; i < 16; i++)
		w[i] = (unsigned int)p[4 * i] << 24 | (unsigned int)p[4 * i + 1] << 16 |
		       (unsigned int)p[4 * i + 2] << 8 | p[4 * i + 3];
	for (int i = 16; i < 64; i++)
		w[i] = w[i - 16] + (ror(w[i - 15], 7) ^ ror(w[i - 15], 18) ^ w[i - 15] >> 3) + w[i - 7] +
		       (ror(w[i - 2], 17) ^ ror(w[i - 2], 19) ^ w[i - 2] >> 10);
	memcpy(v, s->h, sizeof(v));
	for (int i = 0; i < 64; i++) {
		unsigned int t1 = v[7] + (ror(v[4], 6) ^ ror(v[4], 11) ^ ror(v[4], 25)) +
				  ((v[4] & v[5]) ^ (~v[4] & v[6])) + sha_k[i] + w[i];
		unsigned int t2 = (ror(v[0], 2) ^ ror(v[0], 13) ^ ror(v[0], 22)) +
				  ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));

		memmove(v + 1, v, 7 * sizeof(v[0]));
		v[4] += t1;
		v[0] = t1 + t2;
	}
	for (int i = 0; i < 8; i++)
		s->h[i] += v[i];
}

static void sha256_init(struct sha256 *s)
{
	static const unsigned int h0[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
					    0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };

	memcpy(s->h, h0, sizeof(h0));
	s->bytes = 0;
	s->fill = 0;
}

static void sha256_add(struct sha256 *s, const unsigned char *p, unsigned int n)
{
	s->bytes += n;
	while (n--) {
		s->block[s->fill++] = *p++;
		if (s->fill == 64) {
			sha256_block(s, s->block);
			s->fill = 0;
		}
	}
}

static void sha256_hex(struct sha256 *s, char out[65])
{
	static const char hex[] = "0123456789abcdef";
	unsigned long long bits = s->bytes * 8;
	unsigned char pad = 0x80, len[8];

	sha256_add(s, &pad, 1);
	pad = 0;
	while (s->fill != 56)
		sha256_add(s, &pad, 1);
	for (int i = 0; i < 8; i++)
		len[i] = (unsigned char)(bits >> (56 - 8 * i));
	sha256_add(s, len, 8);
	for (int i = 0; i < 32; i++) {
		out[2 * i] = hex[s->h[i / 4] >> (24 - 8 * (i % 4)) >> 4 & 15];
		out[2 * i + 1] = hex[s->h[i / 4] >> (24 - 8 * (i % 4)) & 15];
	}
	out[64] = '\0';
}

/* ---- One response ---- */

struct response {
	struct sha256 hash;
	unsigned long bytes;
};

/* Writes s as the body of a JSON string. */
static void json_text(const unsigned char *s, unsigned int n)
{
	static const char hex[] = "0123456789abcdef";

	for (unsigned int i = 0; i < n; i++) {
		unsigned char c = s[i];

		if (c >= 0x20 && c < 0x7f && c != '"' && c != '\\') {
			emit(&c, 1);
		} else {
			char esc[6] = { '\\', 'u', '0', '0', hex[c >> 4], hex[c & 15] };

			emit(esc, 6);
		}
	}
}

static void begin(struct response *r, const char *id, const char *verb)
{
	sha256_init(&r->hash);
	r->bytes = 0;
	emits("{\"id\":");
	emits(id);
	emits(",\"verb\":\"");
	json_text((const unsigned char *)verb, (unsigned int)strlen(verb));
	emits("\",\"data\":\"");
}

static void data(struct response *r, const void *p, unsigned int n)
{
	sha256_add(&r->hash, p, n);
	r->bytes += n;
	json_text(p, n);
}

static void finish(struct response *r, const char *error)
{
	char digest[65];

	emits("\",\"bytes\":");
	emitu(r->bytes);
	if (error) {
		emits(",\"ok\":false,\"error\":\"");
		json_text((const unsigned char *)error, (unsigned int)strlen(error));
		emits("\"}\n");
	} else {
		sha256_hex(&r->hash, digest);
		emits(",\"sha256\":\"");
		emits(digest);
		emits("\",\"ok\":true}\n");
	}
	flush_out();
}

static void fail(const char *id, const char *verb, const char *error)
{
	struct response r;

	begin(&r, id, verb);
	finish(&r, error);
}

static const char *errno_text(const char *what, int err)
{
	static char text[48];
	char digits[21];

	utoa_r((unsigned long)err, digits);
	if (strlen(what) + strlen(": errno ") + strlen(digits) >= sizeof(text))
		return "error";
	strcpy(text, what);
	strcpy(text + strlen(text), ": errno ");
	strcpy(text + strlen(text), digits);
	return text;
}

/* ---- Verbs ---- */

/*
 * Pin the root and the resolved inode before opening for I/O. Only /sys may
 * follow ordinary symlinks (e.g. class/rtc/rtc0); they must remain in that
 * sysfs mount. Never cross a subordinate mount or open a special file.
 */
static int diagnostic_open(const char *path, int directory)
{
	static const char *const roots[] = { "/proc", "/sys", "/run", "/tmp", "/etc" };
	static const char *const proc_files[] = {
		"version", "cmdline", "cpuinfo", "meminfo", "interrupts", "iomem", "uptime",
		"stat", "mounts", "partitions", "diskstats", "devices", "loadavg",
		"bus/input/devices", "asound/cards", "modules", "filesystems",
	};
	struct open_how how = {
		.flags = O_PATH | O_CLOEXEC,
		.resolve = RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV,
	};
	char mounts[32], pinned[40] = "/proc/self/fd/";
	const char *relative = NULL, *root = NULL;
	struct statx st;
	int base, resolved, fd, err;

	if (!path)
		goto denied;
	for (const char *at = path; *at; at++)
		if (at[0] == '/' && at[1] == '.' && at[2] == '.' && (at[3] == '/' || !at[3]))
			goto denied;
	for (unsigned int i = 0; i < sizeof(roots) / sizeof(roots[0]); i++) {
		size_t n = strlen(roots[i]);

		if (!strncmp(path, roots[i], n) && (!path[n] || path[n] == '/')) {
			root = roots[i];
			relative = path + n;
			while (*relative == '/')
				relative++;
			break;
		}
	}
	if (!root)
		goto denied;
	if (strcmp(root, "/sys"))
		how.resolve |= RESOLVE_NO_SYMLINKS;
	if (!strcmp(root, "/proc") && *relative) {
		unsigned int i;

		/* Process-specific files and procfs magic links are outside this interface. */
		for (i = 0; i < sizeof(proc_files) / sizeof(proc_files[0]); i++)
			if (!strcmp(relative, proc_files[i]))
				break;
		if (i == sizeof(proc_files) / sizeof(proc_files[0]))
			goto denied;
		if (!strcmp(relative, "mounts")) {
			/* /proc/mounts is a link through self. Resolve our own pid explicitly. */
			utoa_r((unsigned long)getpid(), mounts);
			strcpy(mounts + strlen(mounts), "/mounts");
			relative = mounts;
		}
	}
	if (!strcmp(root, "/etc") && *relative &&
	    strcmp(relative, "openoyster-profile") && strcmp(relative, "openoyster-release"))
		goto denied;

	base = open(root, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
	if (base < 0)
		return -1;
	resolved = my_syscall4(__NR_openat2, base, *relative ? relative : ".", &how, sizeof(how));
	close(base);
	if (resolved < 0) {
		errno = -resolved;
		return -1;
	}
	if (statx(resolved, "", AT_EMPTY_PATH, STATX_TYPE, &st) < 0) {
		fd = -1;
	} else if (directory ? !S_ISDIR(st.stx_mode) : !S_ISREG(st.stx_mode)) {
		errno = EACCES;
		fd = -1;
	} else {
		/* This link is generated from our still-open descriptor, never request text. */
		utoa_r((unsigned long)resolved, pinned + strlen(pinned));
		fd = open(pinned, O_RDONLY | O_NONBLOCK | O_CLOEXEC | (directory ? O_DIRECTORY : 0));
	}
	err = errno;
	close(resolved);
	errno = err;
	return fd;
denied:
	errno = EACCES;
	return -1;
}

static unsigned char io[16384] __attribute__((aligned(8)));

static const char *open_error(int err)
{
	if (err == EACCES || err == EXDEV || err == ELOOP)
		return "path not allowed (contained diagnostic files only)";
	return errno_text("open", err);
}

static void v_read(const char *id, const char *path)
{
	struct response r;
	int fd;

	fd = diagnostic_open(path, 0);
	if (fd < 0)
		return fail(id, "read", open_error(errno));
	begin(&r, id, "read");
	for (;;) {
		ssize_t n = read(fd, io, sizeof(io));

		if (n < 0 && errno == EINTR)
			continue;
		if (n < 0) {
			close(fd);
			return finish(&r, errno_text("read", errno));
		}
		if (n == 0)
			break;
		if (r.bytes + (unsigned long)n > READ_LIMIT) {
			close(fd);
			return finish(&r, "file exceeds the 8 MiB limit");
		}
		data(&r, io, (unsigned int)n);
		if (link_failed)
			break;
	}
	close(fd);
	finish(&r, NULL);
}

static void v_list(const char *id, const char *path)
{
	struct response r;
	int fd;

	fd = diagnostic_open(path, 1);
	if (fd < 0)
		return fail(id, "list", open_error(errno));
	begin(&r, id, "list");
	for (;;) {
		int n = getdents64(fd, (struct linux_dirent64 *)io, sizeof(io));

		if (n < 0 && errno == EINTR)
			continue;
		if (n < 0) {
			int err = errno;

			close(fd);
			return finish(&r, errno_text("getdents64", err));
		}
		if (n == 0)
			break;
		for (int at = 0; at < n;) {
			struct linux_dirent64 *e = (struct linux_dirent64 *)(io + at);
			const char *type = e->d_type == 4 ? "d " : e->d_type == 8 ? "f " : e->d_type == 10 ? "l " : "o ";

			at += e->d_reclen;
			if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, ".."))
				continue;
			size_t len = strlen(e->d_name);

			if (r.bytes + len + 3 > READ_LIMIT) {
				close(fd);
				return finish(&r, "listing exceeds the 8 MiB limit");
			}
			data(&r, type, 2);
			data(&r, e->d_name, (unsigned int)len);
			data(&r, "\n", 1);
			if (link_failed)
				break;
		}
		if (link_failed)
			break;
	}
	close(fd);
	finish(&r, NULL);
}

static void v_dmesg(const char *id)
{
	struct response r;
	int fd = open("/dev/kmsg", O_RDONLY | O_NONBLOCK | O_CLOEXEC);

	if (fd < 0)
		return fail(id, "dmesg", errno_text("open /dev/kmsg", errno));
	begin(&r, id, "dmesg");
	for (;;) {
		ssize_t n = read(fd, io, sizeof(io));

		if (n < 0 && errno == EINTR)
			continue;
		if (!n || (n < 0 && errno == EAGAIN))
			break;
		if (n < 0 || r.bytes + (unsigned long)n > READ_LIMIT) {
			const char *error = n < 0 ? errno_text("read /dev/kmsg", errno) : "log exceeds the 8 MiB limit";

			close(fd);
			return finish(&r, error);
		}
		data(&r, io, (unsigned int)n);
		if (link_failed)
			break;
	}
	close(fd);
	finish(&r, NULL);
}

static void v_hello(const char *id)
{
	static char profile[1024];
	struct response r;
	int fd = open("/etc/openoyster-profile", O_RDONLY | O_CLOEXEC);
	ssize_t n = fd >= 0 ? read(fd, profile, sizeof(profile)) : 0;

	if (fd >= 0)
		close(fd);
	begin(&r, id, "hello");
	data(&r, "OYSTER_LINK_PROTOCOL=" PROTOCOL "\nOYSTER_LINK_VERBS=hello ping read list dmesg\n",
	     sizeof("OYSTER_LINK_PROTOCOL=" PROTOCOL "\nOYSTER_LINK_VERBS=hello ping read list dmesg\n") - 1);
	if (n > 0)
		data(&r, profile, (unsigned int)n);
	finish(&r, NULL);
}

/* Parses "<id> <verb> [argument]" in place and answers it. */
static void handle(char *line)
{
	char *verb, *arg;
	unsigned int digits = 0;

	while (line[digits] >= '0' && line[digits] <= '9')
		digits++;
	if (!digits || digits > 9 || line[0] == '0' || line[digits] != ' ')
		return fail("0", "", "malformed request: <id> <verb> [argument]");
	line[digits] = '\0';
	verb = line + digits + 1;
	arg = strchr(verb, ' ');
	if (arg)
		*arg++ = '\0';
	if (!strcmp(verb, "hello") && !arg)
		v_hello(line);
	else if (!strcmp(verb, "ping") && !arg) {
		struct response r;

		begin(&r, line, "ping");
		data(&r, "pong", 4);
		finish(&r, NULL);
	} else if (!strcmp(verb, "read"))
		v_read(line, arg);
	else if (!strcmp(verb, "list"))
		v_list(line, arg);
	else if (!strcmp(verb, "dmesg") && !arg)
		v_dmesg(line);
	else
		fail(line, verb, "unknown verb or argument");
}

/* Raw 8-bit tty: no echo, no line editing, no CR/LF translation. */
static int raw_mode(int fd)
{
	struct termios t;

	if (ioctl(fd, TCGETS, &t))
		return -1;
	t.c_iflag = 0;
	t.c_oflag = 0;
	t.c_lflag = 0;
	t.c_cflag = (t.c_cflag & ~(CSIZE | PARENB)) | CS8 | CREAD | CLOCAL;
	t.c_cc[VMIN] = 1;
	t.c_cc[VTIME] = 0;
	return ioctl(fd, TCSETS, &t);
}

static void log_kernel(const char *text)
{
	int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);

	if (fd >= 0) {
		write(fd, text, strlen(text));
		close(fd);
	}
}

static void serve(const char *tty)
{
	static char line[LINE_MAX_BYTES + 1];
	unsigned int len = 0;
	int overlong = 0, malformed = 0;

	link_fd = open(tty, O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
	if (link_fd < 0)
		return;
	link_failed = 0;
	if (raw_mode(link_fd))
		goto done;
	while (!link_failed) {
		char c;
		ssize_t n = read(link_fd, &c, 1);

		if (n < 0 && errno == EINTR)
			continue;
		if (n < 0 && errno == EAGAIN && ready(link_fd, POLLIN, -1))
			continue;
		if (n <= 0)
			break;
		if (c != '\n') {
			if (c == '\0')
				malformed = 1;
			if (len < LINE_MAX_BYTES)
				line[len++] = c;
			else
				overlong = 1;
			continue;
		}
		if (len && line[len - 1] == '\r')
			len--;
		line[len] = '\0';
		if (overlong)
			fail("0", "", "request longer than 1024 bytes");
		else if (malformed)
			fail("0", "", "malformed request: NUL byte");
		else if (len)
			handle(line);
		len = 0;
		overlong = malformed = 0;
	}
done:
	close(link_fd);
	link_fd = -1;
}

int main(int argc, char **argv)
{
	const char *tty = argc > 1 ? argv[1] : OYSTER_LINK_DEFAULT_TTY;
	int once = argc > 2 && !strcmp(argv[2], "--once");

	log_kernel("<6>oyster-link: protocol " PROTOCOL ", read-only diagnostics\n");
	for (;;) {
		serve(tty);
		if (once)
			return 0;
		/* Cable unplugged or the gadget not ready yet: open again shortly. */
		struct timespec delay = { 1, 0 };

		my_syscall2(__NR_nanosleep, &delay, NULL);
	}
}
