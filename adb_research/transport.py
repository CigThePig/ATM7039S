"""Bounded Windows-compatible ADB transport with a single qualified USB lease."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time

from . import parsers
from .policy import KORIKI, MAX_OPERATIONS, PROBES, SESSION_SECONDS, Denied

END = b"__ATM_RESULT__:"
BOOT_MISMATCH = b"__ATM_BOOT_MISMATCH__"


class TransportError(ValueError):
    def __init__(self, status, stage, cause=None):
        super().__init__(f"{stage}: {status}")
        self.status = status
        self.stage = stage
        self.cause = cause


@dataclass(frozen=True)
class Result:
    code: int
    stdout: bytes
    stderr: bytes


@dataclass(frozen=True)
class Candidate:
    serial: str
    transport: int


def discover_adb(explicit=None):
    name = "adb.exe" if os.name == "nt" else "adb"
    if explicit:
        choices = [Path(explicit)]
    else:
        choices = [Path.cwd() / name, Path(__file__).resolve().parents[2] / name]
        for key in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
            if os.environ.get(key):
                choices.append(Path(os.environ[key]) / "platform-tools" / name)
        found = shutil.which(name)
        if found:
            choices.append(Path(found))
    for path in choices:
        if path.name.lower() == name and path.is_file():
            return path.resolve()
    raise TransportError("unsupported", "ADB executable not found; configure --adb")


def child_environment():
    # Inherit DLL lookup and user-home paths; never inherit target, external server or trace settings.
    prefixes = ("ADB_", "ANDROID_ADB_", "ANDROID_SERIAL")
    env = {key: val for key, val in os.environ.items() if not key.upper().startswith(prefixes)}
    env["ADB_MDNS_AUTO_CONNECT"] = "0"
    return env


@contextmanager
def operator_lock():
    """Serialize this CLI's live sessions for the current host account."""
    path = Path(tempfile.gettempdir()) / "atm7039s-research-usb.lock"
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Denied("Another toolkit USB session is open for this host account.") from None
        yield


def run_process(adb, args, seconds, limit, heartbeat=lambda: None):
    """Drain two pipes concurrently within a shared byte cap. Kill only the local client."""
    process = subprocess.Popen([str(adb), *args], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=child_environment(), shell=False)
    buffers = [bytearray(), bytearray()]
    excess, broken = threading.Event(), threading.Event()
    lock = threading.Lock()

    def drain(pipe, index):
        try:
            with pipe:
                while chunk := pipe.read1(4096):
                    with lock:
                        remaining = limit - sum(map(len, buffers))
                        buffers[index].extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            excess.set()
                            return
        except OSError:
            broken.set()

    readers = [threading.Thread(target=drain, args=(pipe, i), daemon=True)
               for i, pipe in enumerate((process.stdout, process.stderr))]
    started = time.monotonic()
    next_note = started + 2
    try:
        for reader in readers:
            reader.start()
        while True:
            if excess.is_set():
                raise TransportError("truncated", "local output bound")
            if broken.is_set():
                raise TransportError("transport-failure", "local pipe read")
            if process.poll() is not None and not any(reader.is_alive() for reader in readers):
                return Result(process.returncode, bytes(buffers[0]), bytes(buffers[1]))
            now = time.monotonic()
            if now - started >= seconds:
                raise TransportError("timed-out", "local command deadline")
            if now >= next_note:
                heartbeat()
                next_note = now + 2
            time.sleep(0.025)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)
        for reader in readers:
            if reader.ident is not None:
                reader.join(timeout=0.1)


def candidate_from_listing(raw):
    try:
        lines = parsers.text(raw).splitlines()
    except ValueError:
        raise TransportError("invalid", "USB discovery") from None
    if not lines or lines[0] != "List of devices attached":
        raise TransportError("invalid", "USB discovery")
    candidates = [line.split() for line in lines[1:] if line.strip()]
    if not candidates:
        raise TransportError("absent", "USB discovery")
    if len(candidates) != 1:
        raise TransportError("denied-by-policy", "ambiguous ADB target")
    fields = candidates[0]
    if len(fields) < 3 or fields[1] != "device":
        status = "permission-denied" if len(fields) > 1 and fields[1] == "unauthorized" else "disconnected"
        raise TransportError(status, "ADB target is not online")
    serial = fields[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", serial) or serial.startswith("emulator-") or any(
        field.startswith(("local:", "tcp:")) for field in fields[2:]
    ):
        raise TransportError("denied-by-policy", "non-USB candidate")
    ids = [field for field in fields[2:] if field.startswith("transport_id:")]
    if len(ids) != 1 or not re.fullmatch(r"transport_id:[1-9][0-9]{0,18}", ids[0]):
        raise TransportError("unsupported", "ADB transport ID missing or ambiguous")
    return Candidate(serial, int(ids[0].partition(":")[2]))


class USBSession:
    """The caller supplies authorization, not shell text or a device selector."""

    def __init__(self, adb, *, owner_approved=False, runner=run_process, heartbeat=lambda: None):
        if owner_approved is not True:
            raise Denied("Explicit owner approval is required before ADB discovery.")
        self.adb = adb
        self._runner = runner
        self.heartbeat = heartbeat
        self.candidate = None
        self._boot = None
        self._opened = False
        self.active = False
        self.started = time.monotonic()
        self.operations = 0
        self.audit = []
        self.host_audit = []
        self.version = None

    def _run(self, args, seconds=5, limit=8192):
        remaining = SESSION_SECONDS - (time.monotonic() - self.started)
        if remaining <= 0:
            self.active = False
            raise TransportError("denied-by-policy", "session expired")
        try:
            return self._runner(self.adb, args, min(seconds, remaining), limit, self.heartbeat)
        except OSError:
            raise TransportError("transport-failure", "could not launch local ADB") from None

    def _host(self, *args):
        operation = ("usb-selector" if args[0] == "-d" else
                     "transport-selector" if args[0] == "-t" else args[0])
        event = {"operation": operation, "monotonic_ns": time.monotonic_ns()}
        self.host_audit.append(event)
        try:
            result = self._run(args)
        except (TransportError, KeyboardInterrupt) as exc:
            event["status"] = exc.status if isinstance(exc, TransportError) else "skipped"
            raise
        if result.code != 0 or result.stderr:
            event["status"] = "transport-failure"
            raise TransportError("transport-failure", "ADB host command")
        event["status"] = "success"
        return result.stdout

    def _usb_candidate(self):
        candidate = candidate_from_listing(self._host("devices", "-l"))
        try:
            serial = candidate.serial.encode("ascii")
            matches_usb = (self._host("-d", "get-state").strip() == b"device" and
                           self._host("-d", "get-serialno").strip() == serial and
                           self._host("-t", str(candidate.transport), "get-serialno").strip() == serial)
        except TransportError:
            raise TransportError("disconnected", "USB selection could not be confirmed") from None
        if not matches_usb or candidate_from_listing(self._host("devices", "-l")) != candidate:
            raise TransportError("denied-by-policy", "ADB USB selection mismatch")
        return candidate

    def _shell(self, key):
        probe = PROBES[key]
        command = probe.command
        if command is None:
            raise Denied("Measurement does not implement a device operation.")
        if self._boot is not None:
            # UUID is an already-parsed 128-bit value rendered by uuid.UUID, never the input string.
            # Check on the same remote invocation to prevent a stale or reused lease from collecting.
            command = (f'if [ "$(cat /proc/sys/kernel/random/boot_id)" != "{self._boot}" ]; then '
                       f"printf '%s\\n' '{BOOT_MISMATCH.decode()}'; exit 90; fi; {command}")
        command = f"{command}; atm_rc=$?; printf '\\n{END.decode()}%s\\n' \"$atm_rc\"; exit \"$atm_rc\""
        event = {"measurement": key, "operation": "fixed-registry-shell", "limit_bytes": probe.limit,
                 "deadline_seconds": probe.seconds, "monotonic_ns": time.monotonic_ns()}
        self.audit.append(event)
        try:
            result = self._run(("-t", str(self.candidate.transport), "shell", "-T", command),
                               probe.seconds, probe.limit)
        except KeyboardInterrupt:
            self.active = False
            event.update(status="remote-state-uncertain", cause="cancelled")
            raise TransportError("remote-state-uncertain", "remote command cancelled", "cancelled") from None
        except TransportError as exc:
            self.active = False
            event.update(status="remote-state-uncertain", cause=exc.status)
            raise TransportError("remote-state-uncertain", "remote completion unverified", exc.status) from None
        data = result.stdout.replace(b"\r\n", b"\n")
        if data.strip() == BOOT_MISMATCH:
            self.active = False
            event["status"] = "disconnected"
            raise TransportError("disconnected", "boot identity changed")
        match = re.search(rb"\n" + END + rb"([0-9]{1,3})\n\Z", data)
        if not match or data.count(END) != 1:
            self.active = False
            event.update(status="remote-state-uncertain", cause="remote-exit-unavailable")
            raise TransportError("remote-state-uncertain", "remote exit unavailable", "remote-exit-unavailable")
        remote_code = int(match[1])
        # Legacy shell may return local success even for a nonzero remote status.
        if not 0 <= remote_code <= 255 or result.code not in (0, remote_code):
            self.active = False
            event.update(status="remote-state-uncertain", cause="exit-status-mismatch")
            raise TransportError("remote-state-uncertain", "inconsistent shell exit status")
        if remote_code or result.stderr:
            private_errors = data[:match.start()] + result.stderr
            if b"Permission denied" in private_errors:
                status = "permission-denied"
            elif b"No such file or directory" in private_errors:
                status = "absent"
            elif remote_code == 127:
                status = "unsupported"
            else:
                status = "transport-failure"
            event["status"] = status
            raise TransportError(status, "approved remote read failed")
        event.update(status="success", output_bytes=match.start())
        return data[:match.start()]

    def open(self):
        if self._opened:
            raise Denied("Open a new authorized session after a failed or ended lease.")
        self._opened = True
        version = re.search(rb"(?m)^Android Debug Bridge version 1\.0\.([0-9]{1,3})\r?$",
                            self._host("version"))
        if not version or int(version[1]) < 41:
            raise TransportError("unsupported", "ADB 1.0.41 or later required")
        self.version = "1.0." + str(int(version[1]))
        self.candidate = self._usb_candidate()
        try:
            identity, self._boot = parsers.identity(self._shell("ID-01"))
            tree = parsers.device_tree(self._shell("ID-02"))
        except ValueError as exc:
            if isinstance(exc, TransportError):
                raise
            raise TransportError("denied-by-policy", "unrecognized Koriki identity") from None
        self._check_target()
        self.active = True
        return identity, tree

    def _check_target(self):
        try:
            if self._usb_candidate() == self.candidate:
                return
        except TransportError:
            pass
        self.active = False
        raise TransportError("disconnected", "USB lease changed or could not be confirmed")

    def measure(self, key, *, profile=KORIKI):
        if profile != KORIKI or key not in PROBES or key in ("ID-01", "ID-02"):
            raise Denied("Measurement is not admitted for this session.")
        if not self.active or self.operations >= MAX_OPERATIONS:
            self.active = False
            raise Denied("Session inactive or operation budget exhausted.")
        self._check_target()
        self.operations += 1
        if key == "USB-01":
            return {"transport": "usb", "host_state": "device"}
        data = self._shell(key)
        self._check_target()
        try:
            return parsers.PARSERS[key](data)
        except (ValueError, OverflowError):
            raise TransportError("parser-failure", "unrecognized measurement format") from None

    def close(self):
        self.active = False
