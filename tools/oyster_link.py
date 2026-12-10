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
SNAPSHOT = (
    "/etc/openoyster-profile", "/proc/version", "/proc/cmdline", "/proc/cpuinfo", "/proc/meminfo",
    "/proc/interrupts", "/proc/iomem", "/proc/uptime", "/proc/mounts",
    "/sys/firmware/devicetree/base/model", "/sys/devices/system/cpu/online",
    "/sys/devices/system/cpu/possible", "/sys/kernel/atm7039s_smp/report",
    "/sys/bus/platform/devices/b040cd00.usb-glue/state", "/sys/class/udc/b0400000.usb/state",
    "/sys/class/udc/b0400000.usb/current_speed", "/sys/class/rtc/rtc0/name", "/sys/class/rtc/rtc0/date",
    "/sys/class/rtc/rtc0/time", "/sys/class/rtc/rtc0/since_epoch", "/run/oyster/scan.log",
    "/run/oyster/suite.json",
)


class LinkError(Exception):
    pass


# ------------------------------------------------------------------------------- serial ports
class PosixPort:
    def __init__(self, path):
        import termios
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(self.fd)
        attrs[0] = 0                                    # iflag: no translation
        attrs[1] = 0                                    # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0                                    # lflag: raw, no echo
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def write(self, data):
        import select
        while data:
            select.select([], [self.fd], [], 1.0)
            try:
                data = data[os.write(self.fd, data):]
            except BlockingIOError:
                continue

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
        self.k.CreateFileW.restype = wintypes.HANDLE
        path = name if name.startswith("\\\\.\\") else "\\\\.\\" + name
        self.handle = self.k.CreateFileW(path, 0xC0000000, 0, None, 3, 0, None)  # GENERIC_READ|WRITE, OPEN_EXISTING
        if self.handle in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), f"cannot open {name}")
        dcb = DCB()
        dcb.DCBlength = ctypes.sizeof(DCB)
        if not self.k.GetCommState(self.handle, ctypes.byref(dcb)):
            self.close()
            raise OSError(ctypes.get_last_error(), f"{name} is not a serial port")
        dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits = 115200, 8, 0, 0
        dcb.flags = 1 | (1 << 4) | (1 << 12)  # fBinary, DTR_CONTROL_ENABLE, RTS_CONTROL_ENABLE
        self.k.SetCommState(self.handle, ctypes.byref(dcb))
        self.timeouts = TIMEOUTS
        self._timeouts(100)
        self.k.PurgeComm(self.handle, 0x000F)

    def _timeouts(self, ms):
        t = self.timeouts(0xFFFFFFFF, 0xFFFFFFFF, max(1, int(ms)), 0, 5000)
        self.k.SetCommTimeouts(self.handle, self.ctypes.byref(t))

    def write(self, data):
        written = self.wintypes.DWORD()
        while data:
            if not self.k.WriteFile(self.handle, data, len(data), self.ctypes.byref(written), None):
                raise OSError(self.ctypes.get_last_error(), "write failed")
            data = data[written.value:]

    def read(self, timeout):
        self._timeouts(timeout * 1000)
        buf = self.ctypes.create_string_buffer(65536)
        got = self.wintypes.DWORD()
        if not self.k.ReadFile(self.handle, buf, len(buf), self.ctypes.byref(got), None):
            raise OSError(self.ctypes.get_last_error(), "read failed")
        return buf.raw[:got.value]

    def close(self):
        self.k.CloseHandle(self.handle)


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
        self.pending = b""

    def request(self, verb, argument=None, timeout=20.0):
        if argument is not None and ("\n" in argument or "\r" in argument):
            raise LinkError("argument contains a line break")
        ident = self.next_id
        self.next_id += 1
        line = f"{ident} {verb}" + ("" if argument is None else f" {argument}") + "\n"
        self.port.write(line.encode("utf-8"))
        deadline = time.monotonic() + timeout
        while True:
            while b"\n" in self.pending:
                raw, self.pending = self.pending.split(b"\n", 1)
                answer = parse_response(raw)
                if answer is not None and answer.get("id") == ident:
                    return check_response(answer, verb)
            left = deadline - time.monotonic()
            if left <= 0:
                raise LinkError(f"no answer to {verb!r} within {timeout:.0f} s")
            self.pending += self.port.read(min(left, 0.5))

    def hello(self, timeout=5.0):
        text = self.request("hello", timeout=timeout).decode("utf-8", "replace")
        fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        if fields.get("OYSTER_LINK_PROTOCOL") != PROTOCOL:
            raise LinkError(f"unsupported protocol {fields.get('OYSTER_LINK_PROTOCOL')!r}")
        return fields


def parse_response(raw):
    try:
        answer = json.loads(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return None  # noise, or a line cut off by a reconnect
    return answer if isinstance(answer, dict) else None


def check_response(answer, verb):
    if answer.get("verb") != verb:
        raise LinkError(f"answer for {answer.get('verb')!r}, asked {verb!r}")
    if "ok" not in answer:
        raise LinkError("incomplete answer")
    if answer["ok"] is not True:
        raise LinkError(answer.get("error", "device reported an error"))
    data = answer["data"].encode("latin-1")
    if len(data) != answer.get("bytes") or hashlib.sha256(data).hexdigest() != answer.get("sha256"):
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
        except LinkError as error:
            problems.append(f"{name}: {error}")
            port.close()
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
    items = {}

    def keep(name, data):
        (out / name).write_bytes(data)
        items[name] = dict(ok=True, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())

    raw = link.request("dmesg", timeout=60)
    keep("dmesg.raw", raw)
    keep("dmesg.txt", format_kmsg(raw).encode())
    for path in SNAPSHOT:
        name = path.strip("/").replace("/", "__")
        try:
            keep(name, link.request("read", path, timeout=60))
        except LinkError as error:
            items[name] = dict(ok=False, path=path, error=str(error))
    manifest = dict(schema=1, tool="oyster_link.py", protocol=PROTOCOL, device=hello,
                    taken_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), items=items)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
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
            print(f"{ok}/{len(manifest['items'])} items -> {args.out}")
    except LinkError as error:
        print(f"oyster_link: {error}", file=sys.stderr)
        return 1
    finally:
        link.port.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
