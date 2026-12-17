"""Single-writer adapter for the combined, bounded EC kernel module."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time

NAME = "gm5hg7a_backend"
DSDT_SHA = "75659965a20e6a70536afdf42d8f1d8d0d9b57a358d094908dc2b00136bce956"
CONFLICTS = ("gm5hg7a_controls", "gm5hg7a_readonly", "gm5hg7a_charge_platform",
             "gm5hg7a_charge_stored", "gm5hg7a_charge_diag", "yilong_fan_control",
             "uniwill_laptop", "uniwill_wmi", "tuxedo_io", "tuxedo_keyboard")


def trusted_file(path: Path):
    """Root code/modules must not be supplied through a user-writable ancestor."""
    path = path.absolute()
    for item in (path, *path.parents):
        s = item.lstat()
        if stat.S_ISLNK(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise RuntimeError(f"Untrusted privileged file or parent: {item}")
    if not path.is_file():
        raise RuntimeError(f"Not a regular file: {path}")


class ECController:
    def __init__(self, module_dir: Path):
        self.module_dir = Path(module_dir)
        self.node = Path("/sys/kernel/debug") / NAME

    def conflicts(self):
        found = [n for n in CONFLICTS if (Path("/sys/module") / n).exists()]
        if found:
            raise RuntimeError("Conflicting hardware owner: " + ", ".join(found))

    def validate_identity(self):
        expected = {"sys_vendor": "MECHREVO", "board_name": "GM5HG7A",
                    "product_name": "Yilong15Pro Series GM5HG7A", "bios_version": "N.1.09MRO19",
                    "ec_firmware_release": "1.15"}
        for key, value in expected.items():
            if (Path("/sys/class/dmi/id") / key).read_text().strip() != value:
                raise RuntimeError("Hardware/firmware mismatch: " + key)
        if hashlib.sha256(Path("/sys/firmware/acpi/tables/DSDT").read_bytes()).hexdigest() != DSDT_SHA:
            raise RuntimeError("DSDT mismatch; hardware writes disabled")
        manifest = self.module_dir / "module-build.json"
        trusted_file(manifest)
        build = json.loads(manifest.read_text())
        if build.get("returncode") != 0 or build.get("kernel") != os.uname().release:
            raise RuntimeError("Kernel/module build mismatch")
        ko = self.module_dir / (NAME + ".ko")
        trusted_file(ko)
        if hashlib.sha256(ko.read_bytes()).hexdigest() != build["sha256"].get(ko.name):
            raise RuntimeError("Module digest mismatch")

    def ensure_loaded(self):
        self.conflicts()
        self.validate_identity()
        if not (Path("/sys/module") / NAME).exists():
            subprocess.run(["/usr/sbin/insmod", str(self.module_dir / (NAME + ".ko"))],
                           check=True, timeout=15, capture_output=True)
        if not (self.node / "snapshot").exists():
            raise RuntimeError("Combined EC debugfs interface missing")
        disk_version = subprocess.run(["/usr/sbin/modinfo", "-F", "srcversion",
                            str(self.module_dir / (NAME + ".ko"))], check=True,
                            timeout=5, capture_output=True, text=True).stdout.strip()
        running_version = (Path("/sys/module") / NAME / "srcversion").read_text().strip()
        if not disk_version or running_version != disk_version:
            raise RuntimeError("Loaded module does not match the reviewed module")

    def snapshot(self):
        if not (Path("/sys/module") / NAME).exists():
            return {"loaded": False, "dirty": False, "domains": {}, "restore_error": 0}
        result = json.loads((self.node / "snapshot").read_text())
        result["loaded"] = True
        if result.get("errno"):
            raise RuntimeError("EC telemetry read failed")
        if (type(result.get("dirty")) is not bool or
                type(result.get("restore_error")) is not int or
                set(result.get("domains", {})) != ({"fan", "keyboard", "charge", "performance"}
                    if result.get('control_protocol', 1) >= 3 else {"fan", "keyboard", "charge"}) or
                any(type(v) is not bool for v in result["domains"].values())):
            raise RuntimeError("Incomplete EC telemetry schema")
        if result["domains"]["fan"]:
            table = json.loads((self.node / "fan_table").read_text())
            if table.get("errno") or len(table.get("current", [])) != 96:
                raise RuntimeError("Fan table read failed")
            result["fan_table"] = table["current"]
        return result

    def mode_snapshot(self):
        path = self.node / 'mode_status'
        if not path.exists():
            return {'supported': False}
        value = json.loads(path.read_text())
        if (value.get('supported') is not True or value.get('errno') != 0 or
                any(type(value.get(k)) is not int or value[k] < 0
                    for k in ('raw', 'epoch', 'keys', 'last_key_ns')) or value['raw'] > 255 or
                any(type(value.get(k)) is not bool for k in ('owned', 'dirty', 'bound'))):
            raise RuntimeError('Invalid firmware mode/event telemetry')
        return value

    def command(self, value):
        # Only callers' fixed commands reach this private method. No buffered
        # write/close retry: an error acknowledgement can follow a real write.
        fd = os.open(self.node / "command", os.O_WRONLY | os.O_CLOEXEC)
        data = (value + "\n").encode("ascii")
        try:
            if os.write(fd, data) != len(data):
                raise RuntimeError("Short EC command; not retrying")
        finally:
            os.close(fd)

    def apply(self, commands):
        self.conflicts()
        self.ensure_loaded()
        for value in commands:
            self.command(value)
        state = self.snapshot()
        if state.get("restore_error"):
            raise RuntimeError("EC recovery error")
        return state

    def renew(self, *, deadline=None, checked_state=None):
        self.conflicts()
        # The coordinator may supply the snapshot it just checked under its
        # writer lock. Standalone callers still obtain a fresh read here.
        state = self.snapshot() if checked_state is None else checked_state
        if state.get("dirty"):
            if state.get("restore_error"):
                raise RuntimeError("EC restoration pending")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Client lease expired while reading EC; refusing renewal")
            self.command("renew")

    def restore(self):
        if not (Path("/sys/module") / NAME).exists():
            return self.snapshot()
        self.command("restore")
        state = self.snapshot()
        if state.get("dirty") or state.get("restore_error"):
            raise RuntimeError("EC restoration incomplete; module retained")
        return state

    def unload(self):
        state = self.snapshot()
        if state.get("dirty") or state.get("restore_error"):
            raise RuntimeError("Cannot unload with recovery pending")
        if state.get("loaded"):
            subprocess.run(["/usr/sbin/rmmod", NAME], check=True, timeout=30, capture_output=True)
