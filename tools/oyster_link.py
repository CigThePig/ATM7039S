#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Talk to an RG35XX running the OpenOyster L0-USB profile over its USB serial port.

Standard library only; runs on Windows (COM ports through kernel32), Linux and macOS.
Connect the handheld's USB port to the computer after L0-USB has started.

    python oyster_link.py ports                 candidate serial ports
    python oyster_link.py hello                 protocol, profile and build
    python oyster_link.py dmesg                 the kernel log, formatted
    python oyster_link.py read /proc/interrupts [-o FILE]
    python oyster_link.py list /sys/class/udc
    python oyster_link.py snapshot OUTDIR       a fixed set of diagnostics, with a manifest

--port COM5 (Windows) or --port /dev/ttyACM0 picks the port; without it, every candidate
port is asked "hello" and the first OpenOyster device answers. The device is read-only:
it serves files under /proc, /sys, /run, /tmp and /etc and the kernel log, nothing else.

Protocol 1 (linux/system/usb/oyster-link.c): "<id> <verb> [argument]\\n" in, one JSON line
out. Each answer is checked: matching id, "ok" present (a cut-off line has none), byte
count and SHA-256 of the data.
"""
import argparse
import glob
import hashlib
import json
import os
from pathlib import Path
import sys
import time

PROTOCOL = "1"
READ_LIMIT = 8 << 20
RESPONSE_LIMIT = 6 * READ_LIMIT + 1024
REQUEST_LIMIT = 1024
WRITE_TIMEOUT = 5.0
SNAPSHOT = (
    "/etc/openoyster-profile", "/proc/version", "/proc/cmdline", "/proc/cpuinfo", "/proc/meminfo",
    "/proc/interrupts", "/proc/iomem", "/proc/uptime", "/proc/mounts",
    "/sys/firmware/devicetree/base/model", "/sys/devices/system/cpu/online",
    "/sys/devices/system/cpu/possible", "/sys/kernel/atm7039s_smp/report",
    "/sys/bus/platform/devices/b040cd00.usb-glue/state", "/sys/class/udc/b0400000.usb/state",
    "/sys/class/udc/b0400000.usb/current_speed", "/sys/class/rtc/rtc0/name", "/sys/class/rtc/rtc0/date",
    "/sys/class/rtc/rtc0/time", "/sys/class/rtc/rtc0/since_epoch", "/run/oyster/scan.log",
    "/run/oyster/suite.json",
    # PR #17 (L0-MEDIA, OBS-019): console and framebuffer order, display and audio driver state (OPTIONAL).
    "/sys/class/graphics/fb0/name", "/sys/class/graphics/fb1/name", "/sys/class/vtconsole/vtcon1/name",
    "/sys/class/vtconsole/vtcon1/bind", "/sys/bus/platform/devices/b02e0000.display/state",
    "/sys/bus/platform/devices/b0100000.audio/state", "/proc/asound/cards", "/run/oyster/home.json",
)
# Present only in some profiles (L0-MEDIA): a refusal from the device is recorded as absent, not as a failure.
OPTIONAL = frozenset(SNAPSHOT[SNAPSHOT.index("/sys/class/graphics/fb0/name"):])


def incomplete(items):
    return [name for name, row in items.items() if not row["ok"] and not row.get("optional")]


class LinkError(Exception):
    pass


# ------------------------------------------------------------------------------- serial ports
class PosixPort:
    def __init__(self, path):
        import termios
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            attrs = termios.tcgetattr(self.fd)
            attrs[0] = attrs[1] = attrs[3] = 0  # raw, no echo
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[4] = attrs[5] = termios.B115200
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            termios.tcflush(self.fd, termios.TCIOFLUSH)
        except BaseException:
            self.close()
            raise

    def write(self, data):
        import select
        deadline = time.monotonic() + WRITE_TIMEOUT
        while data:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([], [self.fd], [], left)[1]:
                raise OSError("serial write timed out")
            try:
                count = os.write(self.fd, data)
            except BlockingIOError:
                continue
            if not count:
                raise OSError("serial port accepted no bytes")
            data = data[count:]

    def read(self, timeout):
        import select
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return b""
        try:
            return os.read(self.fd, 65536)
        except BlockingIOError:
            return b""

    def close(self):
        os.close(self.fd)


class WindowsPort:
    """A COM port through kernel32: 8N1, DTR and RTS on, reads that return what has arrived."""

    def __init__(self, name):
        import ctypes
        from ctypes import wintypes
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.ctypes, self.wintypes = ctypes, wintypes

        class DCB(ctypes.Structure):
            _fields_ = [("DCBlength", wintypes.DWORD), ("BaudRate", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("wReserved", wintypes.WORD), ("XonLim", wintypes.WORD), ("XoffLim", wintypes.WORD),
                        ("ByteSize", ctypes.c_ubyte), ("Parity", ctypes.c_ubyte), ("StopBits", ctypes.c_ubyte),
                        ("XonChar", ctypes.c_char), ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char),
                        ("EofChar", ctypes.c_char), ("EvtChar", ctypes.c_char), ("wReserved1", wintypes.WORD)]

        class TIMEOUTS(ctypes.Structure):
            _fields_ = [(n, wintypes.DWORD) for n in ("ReadIntervalTimeout", "ReadTotalTimeoutMultiplier",
                                                      "ReadTotalTimeoutConstant", "WriteTotalTimeoutMultiplier",
                                                      "WriteTotalTimeoutConstant")]
        handle, dword, boolean, pointer = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, ctypes.c_void_p
        signatures = {
            "CreateFileW": (handle, wintypes.LPCWSTR, dword, dword, pointer, dword, dword, handle),
            "GetCommState": (boolean, handle, ctypes.POINTER(DCB)),
            "SetCommState": (boolean, handle, ctypes.POINTER(DCB)),
            "SetCommTimeouts": (boolean, handle, ctypes.POINTER(TIMEOUTS)),
            "PurgeComm": (boolean, handle, dword),
            "WriteFile": (boolean, handle, pointer, dword, ctypes.POINTER(dword), pointer),
            "ReadFile": (boolean, handle, pointer, dword, ctypes.POINTER(dword), pointer),
            "CloseHandle": (boolean, handle),
        }
        for function, (result, *arguments) in signatures.items():
            api = getattr(self.k, function)
            api.restype = result
            api.argtypes = arguments

        path = name if name.startswith("\\\\.\\") else "\\\\.\\" + name
        self.handle = self.k.CreateFileW(path, 0xC0000000, 0, None, 3, 0, None)
        if self.handle in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), f"cannot open {name}")
        self.timeouts = TIMEOUTS
        try:
            dcb = DCB()
            dcb.DCBlength = ctypes.sizeof(DCB)
            self._check("GetCommState", ctypes.byref(dcb))
            dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits = 115200, 8, 0, 0
            dcb.flags = 1 | (1 << 4) | (1 << 12)  # fBinary, DTR and RTS enabled, no flow control
            self._check("SetCommState", ctypes.byref(dcb))
            self._timeouts(100)
            self._check("PurgeComm", 0x000F)
        except BaseException:
            try:
                self.close()
            except OSError:
                pass  # preserve the error that prevented initialization
            raise

    def _check(self, function, *args):
        if not getattr(self.k, function)(self.handle, *args):
            raise OSError(self.ctypes.get_last_error(), f"{function} failed")

    def _timeouts(self, read_ms, write_ms=5000):
        t = self.timeouts(0xFFFFFFFF, 0xFFFFFFFF, max(1, int(read_ms)), 0, max(1, int(write_ms)))
        self._check("SetCommTimeouts", self.ctypes.byref(t))

    def write(self, data):
        deadline = time.monotonic() + WRITE_TIMEOUT
        while data:
            left = deadline - time.monotonic()
            if left <= 0:
                raise OSError("serial write timed out")
            self._timeouts(100, left * 1000)
            written = self.wintypes.DWORD()
            self._check("WriteFile", self.ctypes.c_char_p(data), len(data), self.ctypes.byref(written), None)
            if not 0 < written.value <= len(data):
                raise OSError("serial write made no valid progress")
            data = data[written.value:]

    def read(self, timeout):
        self._timeouts(timeout * 1000)
        buf = self.ctypes.create_string_buffer(65536)
        got = self.wintypes.DWORD()
        self._check("ReadFile", buf, len(buf), self.ctypes.byref(got), None)
        return buf.raw[:got.value]

    def close(self):
        if self.handle is not None:
            self._check("CloseHandle")
            self.handle = None


def open_port(name):
    return WindowsPort(name) if os.name == "nt" else PosixPort(name)


def candidate_ports():
    if os.name == "nt":
        import winreg
        found = []
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    device, port, _ = winreg.EnumValue(key, i)
                    # USB CDC ACM ports (usbser) first; the gadget is one of them.
                    found.append((0 if "USBSER" in device.upper() else 1, port))
        except OSError:
            pass
        return [p for _, p in sorted(found)]
    return sorted(glob.glob("/dev/ttyACM*")) + sorted(glob.glob("/dev/cu.usbmodem*"))


# ------------------------------------------------------------------------------- protocol
class Link:
    def __init__(self, port):
        self.port = port
        self.next_id = 1
        self.pending = bytearray()

    def request(self, verb, argument=None, timeout=20.0, activity=None):
        if argument is not None and ("\n" in argument or "\r" in argument):
            raise LinkError("argument contains a line break")
        if argument is not None and "\0" in argument:
            raise LinkError("argument contains a NUL byte")
        ident = self.next_id
        self.next_id = 1 if ident == 999999999 else ident + 1
        line = (f"{ident} {verb}" + ("" if argument is None else f" {argument}")).encode("utf-8")
        if len(line) > REQUEST_LIMIT:
            raise LinkError("request exceeds 1024 bytes")
        self.port.write(line + b"\n")
        scanned = 0
        started = time.monotonic()
        deadline = started + timeout
        next_activity = started + 5.0
        received = 0
        while True:
            while (end := self.pending.find(b"\n", scanned)) >= 0:
                if end > RESPONSE_LIMIT:
                    raise LinkError("response exceeds protocol limit")
                raw = self.pending[:end]
                del self.pending[:end + 1]
                scanned = 0
                answer = parse_response(raw)
                if answer is not None and type(answer.get("id")) is int and answer["id"] == ident:
                    return check_response(answer, verb)
            scanned = len(self.pending)
            if scanned > RESPONSE_LIMIT:
                raise LinkError("response exceeds protocol limit")
            now = time.monotonic()
            left = deadline - now
            if left <= 0:
                raise LinkError(f"no answer to {verb!r} within {timeout:.0f} s")
            if activity is not None and now >= next_activity:
                activity(now - started, received)
                next_activity = now + 5.0
            chunk = self.port.read(min(left, 0.5))
            self.pending += chunk
            received += len(chunk)

    def hello(self, timeout=5.0):
        text = self.request("hello", timeout=timeout).decode("utf-8", "replace")
        fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        if fields.get("OYSTER_LINK_PROTOCOL") != PROTOCOL:
            raise LinkError(f"unsupported protocol {fields.get('OYSTER_LINK_PROTOCOL')!r}")
        return fields


def parse_response(raw):
    try:
        answer = json.loads(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None  # noise, or a line cut off by a reconnect
    return answer if isinstance(answer, dict) else None


def check_response(answer, verb):
    if answer.get("verb") != verb:
        raise LinkError(f"answer for {answer.get('verb')!r}, asked {verb!r}")
    if "ok" not in answer:
        raise LinkError("incomplete answer")
    if answer["ok"] is not True:
        raise LinkError(answer.get("error", "device reported an error"))
    encoded = answer.get("data")
    count = answer.get("bytes")
    if not isinstance(encoded, str) or type(count) is not int or not 0 <= count <= READ_LIMIT:
        raise LinkError("invalid response data or byte count")
    try:
        data = encoded.encode("latin-1")
    except UnicodeEncodeError as error:
        raise LinkError("invalid response byte encoding") from error
    if len(data) != count or hashlib.sha256(data).hexdigest() != answer.get("sha256"):
        raise LinkError("answer failed its length or SHA-256 check")
    return data


def connect(port_name=None, timeout=3.0):
    names = [port_name] if port_name else candidate_ports()
    if not names:
        raise LinkError("no USB serial port found; connect the handheld and start L0-USB")
    problems = []
    for name in names:
        try:
            port = open_port(name)
        except OSError as error:
            problems.append(f"{name}: {error}")
            continue
        link = Link(port)
        try:
            return name, link, link.hello(timeout)
        except (OSError, LinkError) as error:
            problems.append(f"{name}: {error}")
            try:
                port.close()
            except OSError as close_error:
                problems.append(f"{name}: {close_error}")
    raise LinkError("no OpenOyster device answered: " + "; ".join(problems))


# ------------------------------------------------------------------------------- presentation
LEVELS = "EMERG ALERT CRIT ERR WARN NOTICE INFO DEBUG".split()


def format_kmsg(data):
    """/dev/kmsg records ("prio,seq,usec,flags;text", continuation lines start with a space)."""
    lines = []
    for record in data.decode("utf-8", "replace").splitlines():
        if not record or record.startswith(" ") or ";" not in record:
            continue
        head, text = record.split(";", 1)
        fields = head.split(",")
        try:
            level, usec = int(fields[0]) & 7, int(fields[2])
        except (IndexError, ValueError):
            lines.append(record)
            continue
        lines.append(f"[{usec // 1000000:5d}.{usec % 1000000:06d}] {LEVELS[level]:<6} {text}")
    return "\n".join(lines) + "\n"


def snapshot(link, out, hello):
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise LinkError("snapshot directory must be empty")
    items = {}
    started = time.monotonic()
    total = 1 + len(SNAPSHOT)
    completed = 0

    def progress(stage, detail=""):
        elapsed = time.monotonic() - started
        print(f"[snapshot {completed}/{total} ({100 * completed / total:.0f}%), "
              f"{elapsed:.1f}s elapsed] {stage}{detail}", file=sys.stderr, flush=True)

    def collect(verb, path=None):
        stage = path or "kernel log"
        progress(stage, " — requesting")
        return link.request(verb, path, timeout=60,
                            activity=lambda elapsed, received: progress(
                                stage, f" — waiting {elapsed:.0f}s, {received} response bytes"))

    def keep(name, data):
        (out / name).write_bytes(data)
        items[name] = dict(ok=True, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())

    disconnected = None
    try:
        raw = collect("dmesg")
        keep("dmesg.raw", raw)
        keep("dmesg.txt", format_kmsg(raw).encode())
    except (OSError, LinkError) as error:
        items["dmesg.raw"] = dict(ok=False, error=str(error))
        if isinstance(error, OSError):
            disconnected = str(error)
    completed += 1
    progress("kernel log", " — PASS" if items["dmesg.raw"]["ok"] else " — FAILED")
    for path in SNAPSHOT:
        name = path.strip("/").replace("/", "__")
        if disconnected:
            items[name] = dict(ok=False, path=path, error=disconnected)
        else:
            try:
                data = collect("read", path)
                if path == "/run/oyster/suite.json":
                    try:
                        document = json.loads(data)
                        if not isinstance(document, dict) or document.get("schema") != 1 or not isinstance(document.get("tests"), list):
                            raise ValueError("invalid suite document structure")
                    except (ValueError, UnicodeError, RecursionError) as error:
                        raise LinkError(f"invalid suite JSON: {error}") from error
                keep(name, data)
            except (OSError, LinkError) as error:
                items[name] = dict(ok=False, path=path, error=str(error))
                if isinstance(error, OSError):
                    disconnected = str(error)
                elif path in OPTIONAL:
                    items[name]["optional"] = True
        completed += 1
        progress(path, " — PASS" if items[name]["ok"] else
                 f" — {'SKIPPED (disconnected)' if disconnected else 'ABSENT (optional)' if items[name].get('optional') else 'FAILED'}: {items[name]['error']}")
    required = {"/etc/openoyster-profile", "/proc/version", "/proc/interrupts",
                "/sys/bus/platform/devices/b040cd00.usb-glue/state", "/sys/class/udc/b0400000.usb/state"}
    missing = [path for path in sorted(required) if not items[path.strip("/").replace("/", "__")]["ok"]]
    if not items["dmesg.raw"]["ok"]:
        missing.append("dmesg.raw")
    manifest = dict(schema=1, tool="oyster_link.py", protocol=PROTOCOL, device=hello, missing_required=missing,
                    taken_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), items=items)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    progress("manifest written", " — PARTIAL" if incomplete(items) else " — PASS")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", help="COM5, /dev/ttyACM0, ... (default: ask every candidate)")
    parser.add_argument("--timeout", type=float, default=20.0)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ports")
    sub.add_parser("hello")
    sub.add_parser("ping")
    dm = sub.add_parser("dmesg")
    dm.add_argument("--raw", action="store_true")
    rd = sub.add_parser("read")
    rd.add_argument("path")
    rd.add_argument("-o", "--output", type=Path)
    ls = sub.add_parser("list")
    ls.add_argument("path")
    sn = sub.add_parser("snapshot")
    sn.add_argument("out", type=Path)
    args = parser.parse_args(argv)

    if args.command == "ports":
        for name in candidate_ports():
            print(name)
        return 0
    try:
        name, link, hello = connect(args.port)
    except LinkError as error:
        print(f"oyster_link: {error}", file=sys.stderr)
        return 2
    try:
        print(f"# {name}: {hello.get('OPENOYSTER_PROFILE', '?')} build {hello.get('OPENOYSTER_BUILD', '?')}",
              file=sys.stderr)
        if args.command == "hello":
            print(json.dumps(hello, indent=2, sort_keys=True))
        elif args.command == "ping":
            print(link.request("ping", timeout=args.timeout).decode())
        elif args.command == "dmesg":
            data = link.request("dmesg", timeout=max(args.timeout, 60))
            sys.stdout.write(data.decode("utf-8", "replace") if args.raw else format_kmsg(data))
        elif args.command == "read":
            data = link.request("read", args.path, timeout=max(args.timeout, 60))
            if args.output:
                args.output.write_bytes(data)
                print(f"{len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()} -> {args.output}")
            else:
                sys.stdout.buffer.write(data)
        elif args.command == "list":
            sys.stdout.write(link.request("list", args.path, timeout=args.timeout).decode("utf-8", "replace"))
        elif args.command == "snapshot":
            manifest = snapshot(link, args.out, hello)
            ok = sum(1 for v in manifest["items"].values() if v["ok"])
            absent = sum(1 for v in manifest["items"].values() if v.get("optional"))
            label = "PARTIAL" if incomplete(manifest["items"]) else "PASS"
            print(f"{label}: {ok}/{len(manifest['items'])} items ({absent} optional absent) -> {args.out}")
            if manifest["missing_required"]:
                print("Missing required diagnostics: " + ", ".join(manifest["missing_required"]), file=sys.stderr)
                return 1
    except (OSError, LinkError) as error:
        print(f"oyster_link: {error}", file=sys.stderr)
        return 1
    finally:
        try:
            link.port.close()
        except OSError as error:
            print(f"oyster_link: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
