#!/usr/bin/env python3
"""Core engine for MechrevoFanGUI (MECHREVO Yilong 15 Pro / GM5HG7A).

All fan writes go through the OEM GCUService local MQTT service, exactly like
the OEM Control Center and fan_ctl.py. Nothing here touches EC registers
directly, so EC ownership stays with GCUService.

Features
  * work setting ("hold N%"): remembered across restarts and re-applied by
    the running program after a Type-C round-trip, a reconnect or a program
    restart
  * "only on Type-C power": outside Type-C the program pauses its overrides
    and restores the original curve/boost; it re-applies on Type-C
  * yields to the Control Center if it edits the curve or toggles boost
    (unless the explicit "auto reapply" option is on)

Conflict-avoidance rules
  * never writes while the firmware fan-safety protection is active
  * snapshots the current fan table before flattening it and restores that
    snapshot (not just the OEM default) when asked to revert
  * follows profile/table switches and external curve edits; by default it
    yields to the Control Center and ends its own override
  * the optional "auto reapply" switch is opt-in (off by default)
  * the optional "restore on exit" puts back the curves (and boost state) that
    this program changed
"""

from __future__ import annotations

import copy
import ctypes
import datetime as _dt
import json
import os
import queue
import threading
import time
from ctypes import wintypes
from pathlib import Path

import fan_ctl as fc
from gpu_temp import read_gpu_temperatures

APP_NAME = "MechrevoFanGUI"
APP_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_NAME
STATE_PATH = APP_DIR / "state.json"
LOG_PATH = APP_DIR / "actions.log"

MIN_DUTY = 20
MAX_DUTY = 100
CURVE_POINTS = 16
POLL_INTERVAL = 2.0
TABLE_POLL_INTERVAL = 10.0

POWER_LABELS = {
    "type_c": "Type-C 供电",
    "ac": "圆口交流电",
    "battery": "电池供电",
    "unknown": "供电状态未知",
}


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sbool(v) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    return str(v).strip().lower() in ("1", "true", "on", "yes")


def _to_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _clean_duties(arr):
    if not isinstance(arr, list) or len(arr) != CURVE_POINTS:
        return None
    try:
        return [max(0, min(100, int(x))) for x in arr]
    except (TypeError, ValueError):
        return None


def _curve_duties(table):
    """Return {'CPU': [..16..], 'GPU': [..16..]} from a Fan/Table payload."""
    if not isinstance(table, dict):
        return None
    out = {}
    for key in ("CPU", "GPU"):
        pts = table.get(key)
        if not isinstance(pts, list) or len(pts) != CURVE_POINTS:
            return None
        try:
            out[key] = [int(p.get("Duty")) for p in pts]
        except (AttributeError, TypeError, ValueError):
            return None
    return out


def _duties_from_dict(d):
    if not isinstance(d, dict):
        return None
    cpu = _clean_duties(d.get("CPU"))
    gpu = _clean_duties(d.get("GPU"))
    if cpu is None or gpu is None:
        return None
    return {"CPU": cpu, "GPU": gpu}


def _target_curve(cpu_pct: int, gpu_pct=None):
    cpu_pct = int(cpu_pct)
    gpu_pct = cpu_pct if gpu_pct is None else int(gpu_pct)
    return {"CPU": [cpu_pct] * CURVE_POINTS, "GPU": [gpu_pct] * CURVE_POINTS}


def _flat_curve(pct: int):
    return _target_curve(pct, pct)


def _rec_gpu_manual(rec):
    """Return the saved GPU duty for a manual table (legacy = CPU duty)."""
    if not isinstance(rec, dict) or not isinstance(rec.get("manual"), int):
        return None
    gpu = rec.get("manual_gpu")
    return int(gpu) if isinstance(gpu, int) else int(rec["manual"])


def _same_curve(a, b) -> bool:
    return (
        isinstance(a, dict)
        and isinstance(b, dict)
        and a.get("CPU") == b.get("CPU")
        and a.get("GPU") == b.get("GPU")
    )


def _partially_flat_curve(curve, pct: int, gpu_pct=None) -> bool:
    """True when only one fan table matches target (interrupted own write)."""
    if not isinstance(curve, dict) or curve.get("CPU") is None or curve.get("GPU") is None:
        return False
    target = _target_curve(pct, gpu_pct)
    cpu_flat = curve.get("CPU") == target["CPU"]
    gpu_flat = curve.get("GPU") == target["GPU"]
    return cpu_flat != gpu_flat


def _make_backup(curve, respective=None) -> dict:
    out = {
        "CPU": list(curve["CPU"]),
        "GPU": list(curve["GPU"]),
        "saved_at": _now_iso(),
    }
    if isinstance(respective, bool):
        out["FanControlRespective"] = respective
    return out


def _backup_curve(rec):
    bak = (rec or {}).get("backup")
    if not isinstance(bak, dict):
        return None
    cpu = _clean_duties(bak.get("CPU"))
    gpu = _clean_duties(bak.get("GPU"))
    if cpu is None or gpu is None:
        return None
    return {"CPU": cpu, "GPU": gpu}


def _backup_respective(rec) -> bool:
    """Original FanControlRespective (EC 0x7C5 bit7 / split tables) of a backup."""
    bak = (rec or {}).get("backup")
    if isinstance(bak, dict) and isinstance(bak.get("FanControlRespective"), bool):
        return bak["FanControlRespective"]
    return False


# --------------------------------------------------------------- Windows power

class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def windows_ac_online():
    """True/False from Windows, None if unknown or not Windows."""
    try:
        s = _SystemPowerStatus()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
            if s.ACLineStatus == 1:
                return True
            if s.ACLineStatus == 0:
                return False
    except Exception:
        pass
    return None


def classify_power(st):
    """Best-effort, non-admin power-source classification.

    OEM PowerMode: "1" = round-jack AC, "0" = DC branch (battery or Type-C PD).
    Windows tells whether any external power is online, so:
        1                          -> ac (round jack)
        0 + Windows AC online      -> type_c (OEM's DC branch while externally powered)
        0 + Windows AC offline     -> battery
    Note: if the round jack and Type-C are both plugged in, the OEM software
    also reports the DC branch ("0"); this heuristic then reports type_c.
    """
    pm = str((st or {}).get("PowerMode", "")).strip()
    if pm == "1":
        return "ac"
    if pm == "0":
        ac = windows_ac_online()
        if ac is True:
            return "type_c"
        if ac is False:
            return "battery"
    return "unknown"


# --------------------------------------------------------------------------
# persistent state
# --------------------------------------------------------------------------

def _default_desired() -> dict:
    return {"manual_pct": 80, "gpu_pct": None, "table": None, "boost": None}


def _default_state() -> dict:
    return {
        "version": 2,
        "settings": {
            "restore_on_exit": True,
            "auto_reapply": False,
            "last_percent": 80,
            "last_gpu_percent": 80,
            "only_type_c": True,
            "minimize_to_tray": True,
            "autostart": False,
        },
        "desired": _default_desired(),
        "tables": {},
    }


def decode_text_bytes(data: bytes) -> tuple[str, str]:
    """Decode text as UTF-8 (with optional BOM) or GBK/GB18030."""
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def read_text_compat(path) -> tuple[str, str]:
    return decode_text_bytes(Path(path).read_bytes())


def load_state(path=None) -> dict:
    path = Path(path or STATE_PATH)
    raw = None
    try:
        text, _encoding = read_text_compat(path)
        raw = json.loads(text)
    except (OSError, ValueError):
        raw = None
    st = _default_state()
    if not isinstance(raw, dict):
        return st
    settings = raw.get("settings")
    if isinstance(settings, dict):
        for key in ("restore_on_exit", "auto_reapply", "only_type_c", "minimize_to_tray", "autostart"):
            if isinstance(settings.get(key), bool):
                st["settings"][key] = settings[key]
        lp = settings.get("last_percent")
        if isinstance(lp, int) and MIN_DUTY <= lp <= MAX_DUTY:
            st["settings"]["last_percent"] = lp
        lg = settings.get("last_gpu_percent")
        if isinstance(lg, int) and MIN_DUTY <= lg <= MAX_DUTY:
            st["settings"]["last_gpu_percent"] = lg
    tables = raw.get("tables")
    if isinstance(tables, dict):
        for name, rec in tables.items():
            if not isinstance(rec, dict):
                continue
            clean = {}
            bak = _backup_curve(rec)
            if bak is not None:
                clean["backup"] = {
                    "CPU": bak["CPU"],
                    "GPU": bak["GPU"],
                    "saved_at": str((rec.get("backup") or {}).get("saved_at") or ""),
                }
                resp = (rec.get("backup") or {}).get("FanControlRespective")
                if isinstance(resp, bool):
                    clean["backup"]["FanControlRespective"] = resp
            man = rec.get("manual")
            if isinstance(man, int) and 0 <= man <= 100:
                clean["manual"] = man
                mg = rec.get("manual_gpu")
                if isinstance(mg, int) and 0 <= mg <= 100:
                    clean["manual_gpu"] = mg
            if clean:
                st["tables"][str(name)] = clean

    raw_des = raw.get("desired")
    if isinstance(raw_des, dict):
        mp = raw_des.get("manual_pct")
        if mp is None:
            st["desired"]["manual_pct"] = None
        elif isinstance(mp, int) and MIN_DUTY <= mp <= MAX_DUTY:
            st["desired"]["manual_pct"] = mp
        gp = raw_des.get("gpu_pct")
        if gp is None:
            st["desired"]["gpu_pct"] = None
        elif isinstance(gp, int) and MIN_DUTY <= gp <= MAX_DUTY:
            st["desired"]["gpu_pct"] = gp
        tb = raw_des.get("table")
        if tb is None:
            st["desired"]["table"] = None
        elif isinstance(tb, str) and tb:
            st["desired"]["table"] = tb
        b = raw_des.get("boost")
        if b is None or isinstance(b, bool):
            st["desired"]["boost"] = b
    else:
        # Migrate from the previous version: an applied manual curve becomes
        # the remembered work setting.
        for name, rec in st["tables"].items():
            if rec.get("manual") is not None:
                cpu = int(rec["manual"])
                gpu = _rec_gpu_manual(rec)
                st["desired"]["manual_pct"] = cpu
                st["desired"]["gpu_pct"] = gpu if gpu != cpu else None
                st["desired"]["table"] = name
                break

    return st


def save_state(state, path=None) -> bool:
    path = Path(path or STATE_PATH)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


class ActionLog:
    """Tiny append-only log file (kept small by truncating at startup)."""

    LIMIT = 256 * 1024

    def __init__(self, path=LOG_PATH):
        self.path = Path(path)
        self._normalize_file()

    def _normalize_file(self):
        """Convert an existing UTF-8-BOM or GBK log to plain UTF-8 once."""
        try:
            if not self.path.exists():
                return
            raw = self.path.read_bytes()
            text, encoding = decode_text_bytes(raw)
            lines = text.splitlines()
            trim = len(raw) > self.LIMIT or len(lines) > 400
            if trim:
                lines = lines[-400:]
            if trim or encoding != "utf-8":
                body = "\n".join(lines) + ("\n" if lines else "")
                self.path.write_text(body, encoding="utf-8")
        except OSError:
            pass

    def write(self, text: str, level: str = "info"):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.LIMIT:
                old, _encoding = read_text_compat(self.path)
                old_lines = old.splitlines()
                self.path.write_text("\n".join(old_lines[-400:]) + "\n", encoding="utf-8")
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(f"{_now_iso()} [{level}] {text}\n")
        except OSError:
            pass


# --------------------------------------------------------------------------
# engine
# --------------------------------------------------------------------------

class FanEngine(threading.Thread):
    """Background worker owning the MQTT connection and all fan writes.

    UI commands are queued as tuples on ``cmds``:
        ("set_manual", pct)            remember + apply the work speed
        ("boost", bool)                remembered boost intent (True/False)
        ("restore_original",)          restore the pre-change curve backup
        ("restore_oem",)               OEM default curve for this table
        ("set_setting", key, value)    settings (only_type_c, minimize_to_tray, ...)
        ("quit",)                      exit (optional restore-on-exit)
    Messages emitted to ``emit``:
        {"type": "state", "data": {...}}
        {"type": "log", "text": str, "level": str, "time": "HH:MM:SS"}
        {"type": "closed"}
    """

    def __init__(self, emit, state_path=None, poll_interval=POLL_INTERVAL):
        super().__init__(name="fan-engine", daemon=True)
        self.emit = emit
        self.state_path = Path(state_path or STATE_PATH)
        self.state = load_state(self.state_path)
        self.poll_interval = poll_interval

        self.cmds: "queue.Queue[tuple]" = queue.Queue()
        self._stop_evt = threading.Event()
        self._alog = ActionLog(self.state_path.parent / "actions.log")

        self.c = None
        self.connected = False
        self._conn_error = None
        self._last_poll = 0.0
        self._last_table_poll = 0.0
        self._busy = ""

        self._status = None
        self._table = None
        self._last_table = None
        self._last_boost = None
        self._boost_prev = None
        self._safety = False
        self._active_manual_pct = None
        self._seen_curves = {}
        self._power_kind = "unknown"
        self._gate_allowed = None

        self._orig_monitor_on = None
        self._monitor_changed = False
        self._last_monitor_poke = 0.0
        self._gpu_temps = (0, 0)
        self._last_gpu_temp_poll = 0.0

    # ------------------------------------------------------------------ emit

    def _emit(self, msg):
        try:
            self.emit(msg)
        except Exception:
            pass

    def _log(self, text: str, level: str = "info"):
        self._alog.write(text, level)
        self._emit({
            "type": "log",
            "text": text,
            "level": level,
            "time": time.strftime("%H:%M:%S"),
        })

    def _topic(self, topic: str):
        try:
            return fc.jget(topic, self.c.cache) if self.c is not None else None
        except Exception:
            return None

    def _curve_current(self, name=None):
        if self._table is None:
            return None
        if name is not None and self._table.get("Name") != name:
            return None
        return _curve_duties(self._table)

    def _refresh_gpu_temps(self):
        now = time.time()
        if now - self._last_gpu_temp_poll >= 2.0:
            try:
                self._gpu_temps = read_gpu_temperatures()
            except Exception:
                self._gpu_temps = (0, 0)
            self._last_gpu_temp_poll = now
        return self._gpu_temps

    def snapshot(self) -> dict:
        gpu0_temp, gpu1_temp = self._refresh_gpu_temps()
        st = self._status or {}
        info = self._topic("System/FanInfo") or {}
        cpu = self._topic("System/CpuInfo") or {}
        name = st.get("FAN_TableName")
        rec = self.state["tables"].get(name, {}) if name else {}
        curve = self._curve_current(name) if name else None
        safety = self._safety or _sbool(st.get("FAN_SafetyProtect"))
        boost = _sbool(st.get("FanBoostEnable"))
        manual = rec.get("manual")
        manual_gpu = _rec_gpu_manual(rec) if isinstance(manual, int) else None
        des = self.state["desired"]
        settings = self.state["settings"]
        gate_on = bool(settings.get("only_type_c"))
        power_kind = self._power_kind if self.connected else "unknown"
        allowed = (not gate_on) or power_kind == "type_c"
        desired_pending = gate_on and not allowed and (
            des.get("manual_pct") is not None or des.get("boost") is not None
        )
        if not self.connected:
            mode = "offline"
        elif safety:
            mode = "protection"
        elif boost:
            mode = "boost"
        elif desired_pending:
            mode = "paused"
        elif (
            isinstance(manual, int)
            and curve is not None
            and _same_curve(curve, _target_curve(manual, manual_gpu))
        ):
            mode = "manual"
        else:
            mode = "auto"
        return {
            "connected": self.connected,
            "error": self._conn_error,
            "busy": self._busy,
            "mode": mode,
            "manual_pct": manual if isinstance(manual, int) else None,
            "manual_gpu_pct": manual_gpu,
            "has_backup": bool(rec.get("backup")),
            "backup_saved_at": str((rec.get("backup") or {}).get("saved_at") or ""),
            "status": {
                "OperatingMode": st.get("OperatingMode"),
                "ProfileName": st.get("ProfileName"),
                "FAN_TableName": st.get("FAN_TableName"),
                "FanBoostEnable": st.get("FanBoostEnable"),
                "PowerMode": st.get("PowerMode"),
                "FAN_SafetyProtect": st.get("FAN_SafetyProtect"),
                "FAN_FanSwitchSpeedEnabled": st.get("FAN_FanSwitchSpeedEnabled"),
            },
            "curve": copy.deepcopy(curve),
            "duty": _to_int(info.get("CpuFanDuty")),
            "rpm": _to_int(info.get("CpuFanRpm")),
            "gpu_rpm": _to_int(info.get("GpuFanRpm")),
            "cpu_temp": _to_int(cpu.get("CpuTemperature")),
            "gpu0_temp": int(gpu0_temp),
            "gpu1_temp": int(gpu1_temp),
            "cpu_usage": _to_int(cpu.get("CpuUsage")),
            "settings": dict(settings),
            "desired": copy.deepcopy(des),
            "power_kind": power_kind,
            "power_label": POWER_LABELS.get(power_kind, power_kind),
            "gate_on": gate_on,
            "gate_allows": allowed,
            "windows_ac_online": windows_ac_online(),
            "manual_tables": {
                n: r.get("manual")
                for n, r in self.state["tables"].items()
                if r.get("manual") is not None
            },
        }

    def _emit_state(self):
        self._emit({"type": "state", "data": self.snapshot()})

    # ------------------------------------------------------------- protocol

    def _pump_until(self, pred, timeout: float) -> bool:
        c = self.c
        if c is None:
            return False
        end = time.time() + timeout
        while time.time() < end:
            if pred():
                return True
            pkt = fc.read_packet(c.sock, max(0.02, min(0.2, end - time.time())))
            if pkt is not None:
                c._handle(pkt)
        return pred()

    def _request_fresh(self, timeout: float = 2.5, with_table: bool = True):
        c = self.c
        if c is None:
            raise RuntimeError("尚未连接到 GCUService")
        t0 = time.time()
        c.publish(fc.FAN_CONTROL, {"Action": "GETSTATUS"})
        if with_table:
            c.publish(fc.FAN_CONTROL, {"Action": "GET_FAN_SPEED_CURVE_SETTING"})
        fresh = self._pump_until(
            lambda: c.arrival.get("Fan/Status", 0.0) > t0
            and (not with_table or c.arrival.get("Fan/Table", 0.0) > t0),
            timeout,
        )
        st = fc.jget("Fan/Status", c.cache)
        tb = fc.jget("Fan/Table", c.cache) if with_table else None
        if st:
            self._status = st
        if tb:
            self._table = tb
        return st, tb, fresh

    def _read_table(self, name: str, timeout: float = 2.5):
        c = self.c
        if c is None:
            return None
        t0 = time.time()
        c.publish(fc.FAN_CONTROL, {"Action": "GET_FAN_SPEED_CURVE_SETTING"})
        self._pump_until(lambda: c.arrival.get("Fan/Table", 0.0) > t0, timeout)
        tb = fc.jget("Fan/Table", c.cache)
        if tb is not None:
            self._table = tb
        return tb

    def _write_curve_only(self, name: str, curve: dict):
        """SET_FAN_SPEED_CURVE_SETTING for CPU and GPU (duties only)."""
        c = self.c
        if c is None:
            raise RuntimeError("尚未连接到 GCUService")
        for fan_type in ("CPU", "GPU"):
            payload = {
                "Action": "SET_FAN_SPEED_CURVE_SETTING",
                "Name": name,
                "Type": fan_type,
            }
            for i, v in enumerate(curve[fan_type]):
                payload[f"T{i}"] = int(v)
            c.publish(fc.FAN_CONTROL, payload)
            time.sleep(0.15)

    def _write_curve_verified(self, name: str, curve: dict) -> bool:
        self._write_curve_only(name, curve)
        tb = self._read_table(name, 2.5)
        cur = _curve_duties(tb) if tb and tb.get("Name") == name else None
        if _same_curve(cur, curve):
            return True
        self._write_curve_only(name, curve)
        tb = self._read_table(name, 3.0)
        cur = _curve_duties(tb) if tb and tb.get("Name") == name else None
        return _same_curve(cur, curve)

    def _set_respective(self, name: str, flag: bool, delay: float = 0.18):
        """Ask the OEM service to switch its table mode (FanControlRespective).

        On this EC the universal fan table (0x0F00..) is only honoured once
        EC 0x7C5 bit7 is set, which the service does through this action.
        """
        c = self.c
        if c is None:
            raise RuntimeError("尚未连接到 GCUService")
        c.publish(fc.FAN_CONTROL, {
            "Action": "SET_FAN_CONTROL_RESPECTIVE",
            "Name": name,
            "FanControlRespective": bool(flag),
        })
        time.sleep(delay)

    def _set_boost_raw(self, want: bool, timeout: float = 3.5) -> bool:
        c = self.c
        if c is None:
            raise RuntimeError("尚未连接到 GCUService")
        t0 = time.time()
        c.publish(fc.FAN_CONTROL, {"Action": "FAN_BOOST_ON" if want else "FAN_BOOST_OFF"})
        ok = self._pump_until(
            lambda: c.arrival.get("Fan/Status", 0.0) > t0
            and _sbool((fc.jget("Fan/Status", c.cache) or {}).get("FanBoostEnable")) == bool(want),
            timeout,
        )
        st = fc.jget("Fan/Status", c.cache)
        if st:
            self._status = st
        return ok

    # ------------------------------------------------------------ lifecycle

    def request_quit(self):
        self._stop_evt.set()
        self.cmds.put(("quit",))

    def _connect(self):
        c = fc.GcuClient()

        # Probe whether the OEM telemetry stream was already running, so we
        # know whether to turn it off again on exit.
        probe_t = time.time()
        got_telemetry = False
        deadline = probe_t + 2.4
        while time.time() < deadline:
            pkt = fc.read_packet(c.sock, min(0.3, max(0.05, deadline - time.time())))
            if pkt is not None:
                c._handle(pkt)
                if c.arrival.get("System/FanInfo", 0.0) > probe_t:
                    got_telemetry = True
                    break
        if self._orig_monitor_on is None:
            self._orig_monitor_on = got_telemetry
        if not got_telemetry:
            c.publish(fc.SYSTEM_CONTROL, {"Action": "SYSTEM_ON"})
            if not self._orig_monitor_on and not self._monitor_changed:
                self._monitor_changed = True
            self._last_monitor_poke = time.time()

        self.c = c
        self.connected = True
        self._conn_error = None
        self._last_table = None
        self._last_boost = None
        self._active_manual_pct = None
        self._safety = False
        self._gate_allowed = None
        self._power_kind = "unknown"
        self._seen_curves.clear()

        self._request_fresh(2.0)
        self._last_table_poll = time.time()
        self._evaluate(first=True)
        self._adopt_desired()
        self._log("已连接 OEM 服务（GCUService，127.0.0.1:13688）。")
        self._emit_state()
        try:
            self._apply_desired("connect")
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"应用已保存的工作设定失败：{exc}", "warn")

    def _disconnect(self, msg: str):
        first = msg != self._conn_error
        self._conn_error = msg
        self.connected = False
        if self.c is not None:
            try:
                self.c.close()
            except Exception:
                pass
        self.c = None
        if first:
            self._log(msg, "warn")
        self._emit_state()

    def _ensure_monitor_stream(self):
        if self.c is None:
            return
        arr = self.c.arrival.get("System/FanInfo", 0.0)
        now = time.time()
        if now - arr > 5.0 and now - self._last_monitor_poke > 5.0:
            self._last_monitor_poke = now
            try:
                self.c.publish(fc.SYSTEM_CONTROL, {"Action": "SYSTEM_ON"})
            except OSError:
                pass

    def run(self):
        try:
            while not self._stop_evt.is_set():
                if self.c is None:
                    try:
                        self._connect()
                        self._last_poll = 0.0
                    except (OSError, RuntimeError, ValueError) as exc:
                        self.connected = False
                        self.c = None
                        msg = f"连接 GCUService 失败：{exc}"
                        if msg != self._conn_error:
                            self._conn_error = msg
                            self._log(msg, "warn")
                        self._emit_state()
                        self._stop_evt.wait(1.5)
                        continue
                if self._stop_evt.is_set():
                    break
                try:
                    if self._drain_commands():
                        break
                    if self._stop_evt.is_set():
                        break
                    now = time.time()
                    if now - self._last_poll >= self.poll_interval:
                        self._poll()
                        self._last_poll = time.time()
                    else:
                        self.c.pump(0.2)
                except (OSError, RuntimeError, ValueError) as exc:
                    self._disconnect(f"与 GCUService 的连接中断：{exc}")
        finally:
            try:
                self._shutdown_session()
                save_state(self.state, self.state_path)
            finally:
                self.connected = False
                self.c = None
                self._emit({"type": "closed"})

    # --------------------------------------------------------------- commands

    def _drain_commands(self) -> bool:
        while True:
            try:
                item = self.cmds.get_nowait()
            except queue.Empty:
                return False
            if not item:
                continue
            kind = item[0]
            if kind == "quit":
                self._stop_evt.set()
                return True
            if kind == "set_setting":
                key = item[1]
                value = item[2]
                if key == "only_type_c":
                    if self.c is None:
                        self._log("尚未连接到 GCUService，供电限制设置已忽略。", "warn")
                        continue
                    self._run("正在切换供电限制…", self._set_only_type_c, bool(value))
                else:
                    try:
                        self._set_setting(key, value)
                    except Exception as exc:
                        self._log(f"保存设置失败：{exc}", "error")
                continue
            if self.c is None:
                self._log("尚未连接到 GCUService，操作已忽略。", "warn")
                self._emit_state()
                continue
            if kind == "set_manual":
                gpu = int(item[2]) if len(item) > 2 and item[2] is not None else None
                self._run("正在应用工作转速…", self._command_set_manual, int(item[1]), gpu)
            elif kind == "boost":
                self._run("正在切换强冷…", self._command_boost, bool(item[1]))
            elif kind == "restore_original":
                self._run("正在恢复原曲线…", self._restore_original)
            elif kind == "restore_oem":
                self._run("正在恢复 OEM 默认曲线…", self._restore_oem)
            elif kind == "_auto_manual":
                gpu = int(item[2]) if len(item) > 2 and item[2] is not None else None
                self._run("正在自动重新固定…", self._apply_manual, int(item[1]), "auto", gpu)
            elif kind == "_apply_desired":
                self._run("正在应用工作设定…", self._apply_desired,
                          item[1] if len(item) > 1 else "auto")
            elif kind == "_pause":
                self._run("正在切换供电策略…", self._pause_overrides, "power")
            if self._stop_evt.is_set():
                return True

    def _run(self, label: str, fn, *args):
        self._busy = label
        self._emit_state()
        try:
            fn(*args)
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"{label.rstrip('…')}失败：{exc}", "error")
            if self.c is not None:
                self._disconnect(f"与 GCUService 的连接中断：{exc}")
        finally:
            self._busy = ""
            if self.c is not None:
                try:
                    self._poll(emit=False)
                except Exception:
                    pass
            self._emit_state()

    def _set_setting(self, key: str, value):
        if key not in ("auto_reapply", "restore_on_exit", "minimize_to_tray", "autostart"):
            return
        value = bool(value)
        self.state["settings"][key] = value
        save_state(self.state, self.state_path)
        label = {
            "auto_reapply": "切换性能模式后自动在新风扇表上重新固定",
            "restore_on_exit": "退出时还原本次改动",
            "minimize_to_tray": "关闭主窗口时最小化到托盘",
            "autostart": "登录后静默启动",
        }[key]
        self._log(f"设置：{label} → {'开' if value else '关'}")

    def _set_only_type_c(self, value) -> bool:
        value = bool(value)
        st, tb, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        self.state["settings"]["only_type_c"] = value
        self._adopt_desired()
        save_state(self.state, self.state_path)
        self._log(f"设置：仅在 Type-C 供电时生效 → {'开' if value else '关'}")
        ok = self._apply_desired("gate-on" if value else "gate-off")
        if value:
            self._log_pending_note()
        return ok

    def _poll(self, emit: bool = True):
        now = time.time()
        with_table = (now - self._last_table_poll) >= TABLE_POLL_INTERVAL
        st, tb, _ = self._request_fresh(2.0, with_table=with_table)
        if with_table:
            self._last_table_poll = now
        self._ensure_monitor_stream()
        self._evaluate()
        if emit:
            self._emit_state()

    # ------------------------------------------------------------- helpers

    def _clear_desired(self):
        self.state["desired"] = {"manual_pct": None, "gpu_pct": None, "table": None, "boost": None}

    def _adopt_desired(self):
        des = self.state["desired"]
        st = self._status or {}
        name = st.get("FAN_TableName")
        if not name:
            return
        rec = self.state["tables"].get(name) or {}
        changed = False
        if des.get("manual_pct") is None and isinstance(rec.get("manual"), int):
            cpu = int(rec["manual"])
            gpu = _rec_gpu_manual(rec)
            des["manual_pct"] = cpu
            des["gpu_pct"] = gpu if gpu != cpu else None
            des["table"] = name
            changed = True
        if des.get("manual_pct") is not None and not des.get("table"):
            des["table"] = name
            changed = True
        if changed:
            save_state(self.state, self.state_path)

    def _log_pending_note(self):
        if self.state["settings"].get("only_type_c") and not self._gate_allowed:
            des = self.state["desired"]
            bits = []
            if des.get("manual_pct") is not None:
                gp = des.get("gpu_pct")
                if gp is None:
                    bits.append(f"工作转速 {des['manual_pct']}%（GPU 同步）")
                else:
                    bits.append(f"CPU {des['manual_pct']}% / GPU {gp}%")
            if des.get("boost") is not None:
                bits.append("强冷" + ("开启" if des["boost"] else "关闭"))
            if bits:
                self._log(
                    f"“仅在 Type-C 供电时生效”已开启：当前为"
                    f"{POWER_LABELS.get(self._power_kind, '供电状态未知')}，已记录 {'、'.join(bits)}，"
                    "接入 Type-C 后自动应用。",
                    "warn",
                )

    # ------------------------------------------------------------- operations

    def _boost_change(self, want: bool) -> bool:
        want = bool(want)
        st, _, _ = self._request_fresh(2.0)
        cur = _sbool((st or self._status or {}).get("FanBoostEnable"))
        if cur == want:
            self._last_boost = cur
            return True
        if self._boost_prev is None:
            self._boost_prev = cur
        self._set_boost_raw(want)
        self._request_fresh(1.5)
        actual = _sbool((self._status or {}).get("FanBoostEnable"))
        self._last_boost = actual
        if actual == want:
            self._log("强冷已开启（风扇 100%）。" if want else "强冷已关闭，按当前风扇曲线运行。")
            return True
        self._log("未能确认强冷状态切换，请查看当前状态。", "warn")
        return False

    def _apply_manual(self, pct: int, source: str = "UI", gpu_pct=None) -> bool:
        cpu_pct = int(pct)
        gpu_pct = cpu_pct if gpu_pct is None else int(gpu_pct)
        if not (MIN_DUTY <= cpu_pct <= MAX_DUTY) or not (MIN_DUTY <= gpu_pct <= MAX_DUTY):
            self._log(f"CPU/GPU 工作转速必须在 {MIN_DUTY}–{MAX_DUTY}% 之间。", "warn")
            return False
        st, tb, _ = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if _sbool(st.get("FAN_SafetyProtect")):
            self._log("固件风扇保护生效中，已取消手动固定。", "warn")
            return False
        name = st.get("FAN_TableName")
        curve = _curve_duties(tb) if tb and tb.get("Name") == name else None
        if not name or curve is None:
            raise RuntimeError("未取到当前风扇曲线")

        rec = self.state["tables"].setdefault(name, {})
        man_old = rec.get("manual")
        gpu_old = _rec_gpu_manual(rec) if man_old is not None else None
        cur_resp = bool(tb.get("FanControlRespective")) if isinstance(tb, dict) else False
        if not (
            rec.get("backup")
            and man_old is not None
            and (
                _same_curve(curve, _target_curve(man_old, gpu_old))
                or _partially_flat_curve(curve, man_old, gpu_old)
            )
        ):
            # First time for this table, or somebody else changed the curve
            # since our last override: that current curve is the new baseline.
            # A half-written own override after a forced reboot keeps the old backup.
            rec["backup"] = _make_backup(curve, cur_resp)

        if _sbool(st.get("FanBoostEnable")):
            self._boost_change(False)

        # The EC only follows the universal fan table when split tables are
        # enabled (0x7C5 bit7). The OEM action also persists the flag in the
        # table JSON so a profile re-init by the Control Center keeps it.
        try:
            self._set_respective(name, True)
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"启用分表曲线失败（{exc}）；EC 可能不会跟随写入的曲线。", "warn")

        target = _target_curve(cpu_pct, gpu_pct)
        label = (
            f"整表固定占空比 {cpu_pct}%"
            if cpu_pct == gpu_pct
            else f"CPU {cpu_pct}% / GPU {gpu_pct}%"
        )
        if not self._write_curve_verified(name, target):
            save_state(self.state, self.state_path)
            self._log(
                f"警告：{name} 回读的曲线与目标（{label}）不一致，可能被其他程序改写；曲线备份已保留。",
                "error",
            )
            return False

        rec["manual"] = cpu_pct
        rec["manual_gpu"] = gpu_pct
        rec["manual_at"] = _now_iso()
        rec.pop("released_at", None)
        self.state["settings"]["last_percent"] = cpu_pct
        self.state["settings"]["last_gpu_percent"] = gpu_pct
        self._active_manual_pct = cpu_pct
        self._seen_curves[name] = target
        save_state(self.state, self.state_path)
        self._log(
            f"{name} 已保存{label}（CPU/GPU 各 16 个温度点）。"
            "EC 会平滑过渡，RPM 变化需要一些时间。"
        )
        return True

    def _command_set_manual(self, pct: int, gpu_pct=None) -> bool:
        cpu_pct = int(pct)
        gpu_value = cpu_pct if gpu_pct is None else int(gpu_pct)
        if not (MIN_DUTY <= cpu_pct <= MAX_DUTY) or not (MIN_DUTY <= gpu_value <= MAX_DUTY):
            self._log(f"CPU/GPU 工作转速必须在 {MIN_DUTY}–{MAX_DUTY}% 之间。", "warn")
            return False
        st, tb, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        name = st.get("FAN_TableName")
        if not name:
            raise RuntimeError("未取到当前风扇表名")
        des = self.state["desired"]
        des["manual_pct"] = cpu_pct
        # gpu_pct=None means sync-to-CPU; an explicit integer stays independent.
        des["gpu_pct"] = None if gpu_pct is None else gpu_value
        des["table"] = name
        des["boost"] = False
        self.state["settings"]["last_percent"] = cpu_pct
        self.state["settings"]["last_gpu_percent"] = gpu_value
        save_state(self.state, self.state_path)
        ok = self._apply_desired("user")
        self._log_pending_note()
        return ok

    def _command_boost(self, want) -> bool:
        want = bool(want)
        st, _, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        self.state["desired"]["boost"] = want
        save_state(self.state, self.state_path)
        ok = self._apply_desired("user")
        self._log_pending_note()
        return ok

    def _apply_desired(self, source: str = "user") -> bool:
        st, tb, _ = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if _sbool(st.get("FAN_SafetyProtect")):
            self._safety = True
            self._log("固件风扇保护生效中，未应用工作设定。", "warn")
            return False
        name = st.get("FAN_TableName")
        if not name:
            raise RuntimeError("未取到当前风扇表名")
        kind = classify_power(st)
        self._power_kind = kind
        gate_on = bool(self.state["settings"].get("only_type_c"))
        allowed = (not gate_on) or kind == "type_c"
        self._gate_allowed = allowed
        if not allowed:
            self._pause_overrides("gate")
            return False

        des = self.state["desired"]
        pct = des.get("manual_pct")
        gpu_pct = des.get("gpu_pct")
        # With the Type-C gate enabled, the last fixed speed is a power-mode
        # setting rather than a property of one table. After a reboot or when
        # Type-C returns, re-apply it to whichever table is active now.
        if (
            pct is not None
            and gate_on
            and kind == "type_c"
            and source in ("connect", "power", "gate-on")
        ):
            old_table = des.get("table")
            if old_table != name:
                des["table"] = name
                save_state(self.state, self.state_path)
                if old_table:
                    self._log(
                        f"恢复上次固定转速 {pct}%：风扇表由 {old_table} 切换为当前 {name}。"
                    )
        curve = _curve_duties(tb) if tb and tb.get("Name") == name else None
        rec = self.state["tables"].get(name) or {}
        if pct is not None and des.get("table") == name:
            target = _target_curve(int(pct), gpu_pct)
            rec_gpu = _rec_gpu_manual(rec) if rec.get("manual") is not None else None
            target_gpu = int(pct) if gpu_pct is None else int(gpu_pct)
            already = (
                rec.get("manual") == int(pct)
                and rec_gpu == target_gpu
                and curve is not None
                and _same_curve(curve, target)
            )
            if not already:
                if not self._apply_manual(int(pct), source, gpu_pct):
                    return False
        if des.get("boost") is not None:
            cur = _sbool((self._status or {}).get("FanBoostEnable"))
            if cur != bool(des.get("boost")):
                self._boost_change(bool(des.get("boost")))
        save_state(self.state, self.state_path)
        return True

    def _restore_original(self) -> bool:
        st, tb, _ = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if _sbool(st.get("FAN_SafetyProtect")):
            self._log("固件风扇保护生效中，已取消还原。", "warn")
            return False
        name = st.get("FAN_TableName")
        curve = _curve_duties(tb) if tb and tb.get("Name") == name else None
        if not name or curve is None:
            raise RuntimeError("未取到当前风扇曲线")
        rec = self.state["tables"].get(name)
        target = _backup_curve(rec)
        if target is None:
            self._log(f"{name} 没有原曲线备份，未做修改。", "warn")
            return False

        if _sbool(st.get("FanBoostEnable")):
            self._boost_change(False)

        if not self._write_curve_verified(name, target):
            self._log(f"{name} 恢复原曲线后回读不一致，请检查 GCUService 状态。", "error")
            return False

        try:
            self._set_respective(name, _backup_respective(rec))
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"恢复分表开关失败（{exc}）。", "warn")

        saved_at = rec.get("backup", {}).get("saved_at") or "未知时间"
        self.state["tables"].pop(name, None)
        self._active_manual_pct = None
        self._seen_curves[name] = target
        self._boost_prev = None  # an explicit restore ends session boost tracking
        self._clear_desired()
        save_state(self.state, self.state_path)
        self._log(f"{name} 已恢复为改动前的原曲线（备份于 {saved_at}），强冷保持关闭；工作设定已清除。")
        return True

    def _restore_oem(self) -> bool:
        st, tb, _ = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if _sbool(st.get("FAN_SafetyProtect")):
            self._log("固件风扇保护生效中，已取消还原。", "warn")
            return False
        name = st.get("FAN_TableName")
        if not name:
            raise RuntimeError("未取到当前风扇表名")
        if _sbool(st.get("FanBoostEnable")):
            self._boost_change(False)
        c = self.c
        if c is None:
            raise RuntimeError("尚未连接到 GCUService")
        c.publish(fc.FAN_CONTROL, {"Action": "RESTORE_FAN_SPEED_CURVE_SETTING", "Name": name})
        time.sleep(1.0)
        tb2 = self._read_table(name, 3.0)
        try:
            restored_resp = bool(tb2.get("FanControlRespective")) if isinstance(tb2, dict) else False
            self._set_respective(name, restored_resp)
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"恢复分表开关失败（{exc}）。", "warn")
        self.state["tables"].pop(name, None)
        self._active_manual_pct = None
        self._boost_prev = None
        self._clear_desired()
        if tb2 and tb2.get("Name") == name:
            curve = _curve_duties(tb2)
            if curve:
                self._seen_curves[name] = curve
        save_state(self.state, self.state_path)
        self._log(f"{name} 已调用原厂服务恢复 OEM 默认风扇曲线，强冷保持关闭；工作设定已清除。")
        return True

    # ---------------------------------------------------------- short tests

    # --------------------------------------------------------------- evaluate
    # --------------------------------------------------------------- evaluate

    def _restore_boost_baseline(self, prefix: str):
        if self._boost_prev is None:
            return
        try:
            st, _, _ = self._request_fresh(1.5)
            cur = _sbool((st or self._status or {}).get("FanBoostEnable"))
            if cur != self._boost_prev:
                ok = self._set_boost_raw(bool(self._boost_prev))
                self._last_boost = bool(self._boost_prev)
                if ok:
                    self._log(f"{prefix}：强冷已恢复为{'开启' if self._boost_prev else '关闭'}。")
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"{prefix}：恢复强冷状态失败（{exc}）。", "warn")

    def _restore_manual_overrides(self, keep_backups: bool, prefix: str):
        """Restore every table with a manual override to its curve backup.

        Inactive tables are written first; the active table's final curve is
        written last so the EC ends up holding the active table's curve."""
        tables = self.state["tables"]
        manual_names = [n for n, r in tables.items() if r.get("manual") is not None]
        if not manual_names:
            return
        st = tb = None
        try:
            st, tb, _ = self._request_fresh(2.0)
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"{prefix}：无法读取当前状态（{exc}）。", "warn")
        active_name = (st or {}).get("FAN_TableName")
        active_curve = _curve_duties(tb) if tb and tb.get("Name") == active_name else None
        orig_resp = {n: _backup_respective(tables.get(n)) for n in manual_names}

        wrote_inactive = False
        for n in manual_names:
            if n == active_name:
                continue
            rec = tables.get(n)
            bak = _backup_curve(rec)
            if bak is None:
                rec.pop("manual", None)
                rec.pop("manual_gpu", None)
                tables.pop(n, None)
                continue
            try:
                self._write_curve_only(n, bak)
            except (OSError, RuntimeError, ValueError) as exc:
                self._log(f"{prefix}：{n} 恢复失败（{exc}）。", "warn")
                continue
            wrote_inactive = True
            try:
                self._set_respective(n, orig_resp.get(n, False))
            except (OSError, RuntimeError, ValueError) as exc:
                self._log(f"{prefix}：{n} 恢复分表开关失败（{exc}）。", "warn")
            rec.pop("manual", None)
            rec.pop("manual_gpu", None)
            if keep_backups:
                rec["released_at"] = _now_iso()
            else:
                tables.pop(n, None)
            self._log(f"{prefix}：{n} 已恢复为原曲线。")

        rec = tables.get(active_name) if active_name else None
        final_active = None
        active_pop_after = False
        need_resync = False
        if rec is not None and rec.get("manual") is not None:
            bak = _backup_curve(rec)
            cpu_man = int(rec["manual"])
            gpu_man = _rec_gpu_manual(rec)
            if (
                bak is not None
                and active_curve is not None
                and (
                    _same_curve(active_curve, _target_curve(cpu_man, gpu_man))
                    or _partially_flat_curve(active_curve, cpu_man, gpu_man)
                )
            ):
                final_active = bak
                active_pop_after = True
            else:
                if active_curve is not None:
                    rec["backup"] = _make_backup(active_curve, orig_resp.get(active_name, False))
                rec.pop("manual", None)
                rec.pop("manual_gpu", None)
                if keep_backups:
                    rec["released_at"] = _now_iso()
                else:
                    tables.pop(active_name, None)
                self._log(
                    f"{prefix}：{active_name} 曲线已被其他程序修改，保留现状并结束手动固定。",
                    "warn",
                )
                need_resync = wrote_inactive
        elif wrote_inactive and active_name and active_curve is not None:
            need_resync = True

        if final_active is None and need_resync and active_curve is not None:
            final_active = active_curve
        if final_active is not None and active_name:
            try:
                self._write_curve_only(active_name, final_active)
            except (OSError, RuntimeError, ValueError) as exc:
                self._log(f"{prefix}：{active_name} 写入失败（{exc}）。", "warn")
            else:
                if active_pop_after:
                    rec.pop("manual", None)
                    rec.pop("manual_gpu", None)
                    if keep_backups:
                        rec["released_at"] = _now_iso()
                    else:
                        tables.pop(active_name, None)
                    self._log(f"{prefix}：{active_name} 已恢复为原曲线。")
                elif need_resync:
                    self._log(f"{prefix}：已重新同步当前表 {active_name}。")
                self._seen_curves[active_name] = {
                    "CPU": list(final_active["CPU"]),
                    "GPU": list(final_active["GPU"]),
                }
        if active_name:
            try:
                if active_name in orig_resp:
                    self._set_respective(active_name, orig_resp[active_name])
                elif wrote_inactive:
                    current_resp = bool(tb.get("FanControlRespective")) if isinstance(tb, dict) else False
                    self._set_respective(active_name, current_resp)
            except (OSError, RuntimeError, ValueError) as exc:
                self._log(f"{prefix}：{active_name} 恢复分表开关失败（{exc}）。", "warn")
        self._active_manual_pct = None
        save_state(self.state, self.state_path)

    def _pause_overrides(self, source: str = "gate"):
        self._restore_manual_overrides(keep_backups=True, prefix="暂停")
        self._restore_boost_baseline("暂停")
        save_state(self.state, self.state_path)

    def _evaluate(self, first: bool = False):
        st = self._status or {}
        tb = self._table or {}
        name = st.get("FAN_TableName")
        if not name:
            return
        boost = _sbool(st.get("FanBoostEnable"))
        safety = _sbool(st.get("FAN_SafetyProtect"))

        if safety != self._safety:
            if safety:
                self._log(
                    "固件风扇保护（过热保护）已生效：OEM 服务强制使用默认风扇表，手动控制已暂停。",
                    "warn",
                )
            else:
                self._log("固件风扇保护已解除，手动控制恢复可用。")
            self._safety = safety

        # ---- power source / Type-C gate
        kind = classify_power(st)
        self._power_kind = kind
        gate_on = bool(self.state["settings"].get("only_type_c"))
        allowed = (not gate_on) or kind == "type_c"
        prev_allowed = self._gate_allowed
        self._gate_allowed = allowed
        if not first and prev_allowed is not None and allowed != prev_allowed:
            if allowed:
                self._log("检测到 Type-C 供电：恢复已保存的工作设定。")
                if not safety:
                    self.cmds.put(("_apply_desired", "power"))
            else:
                self._log(
                    f"已离开 Type-C 供电（{POWER_LABELS.get(kind, kind)}）："
                    "暂停手动控制并恢复原厂曲线/强冷。",
                    "warn",
                )
                self.cmds.put(("_pause", "power"))

        # ---- profile / table switch
        if not first and self._last_table is not None and name != self._last_table:
            old = self._last_table
            active_was = self._active_manual_pct
            self._log(f"当前风扇表已切换：{old} → {name}（性能模式/电源状态改变）。")
            des = self.state["desired"]
            auto = bool(self.state["settings"].get("auto_reapply"))
            if des.get("manual_pct") is not None:
                if gate_on and not allowed:
                    # Leaving Type-C changes the table (AC -> DC). Keep the
                    # remembered speed pending so the pause/restore path can
                    # return to the OEM/custom curve now and re-apply later.
                    if des.get("table") != name:
                        des["table"] = name
                        save_state(self.state, self.state_path)
                elif auto:
                    des["table"] = name
                    save_state(self.state, self.state_path)
                    self._log(f"按“自动重新固定”设置，将在新风扇表 {name} 上重新应用 {des['manual_pct']}%。")
                    self.cmds.put(("_apply_desired", "auto"))
                elif active_was is None:
                    # pending desire (e.g. waiting for Type-C): follow the new table
                    des["table"] = name
                    save_state(self.state, self.state_path)
                else:
                    des["manual_pct"] = None
                    des["gpu_pct"] = None
                    des["table"] = None
                    save_state(self.state, self.state_path)
                    self._log(
                        f"未开启“自动重新固定”：新风扇表 {name} 不应用工作转速（{old} 的固定曲线保留）。",
                        "warn",
                    )
            self._active_manual_pct = None
        self._last_table = name

        # ---- boost changed by somebody else
        if not first and self._last_boost is not None and boost != self._last_boost:
            self._log(f"检测到强冷状态被外部改变：{'开启' if boost else '关闭'}。", "warn")
            rec = self.state["tables"].get(name)
            des = self.state["desired"]
            dirty = False
            if boost:
                if rec and rec.get("manual") is not None:
                    bak = _backup_curve(rec)
                    orig_resp = _backup_respective(rec)
                    if bak is not None and not safety:
                        try:
                            self._write_curve_only(name, bak)
                            self._log(
                                "外部强冷已接管：结束手动固定，并把该表曲线还原为原设置（强冷保持开启）。",
                                "warn",
                            )
                        except (OSError, RuntimeError, ValueError) as exc:
                            self._log(f"结束手动固定时写入原曲线失败：{exc}", "error")
                    try:
                        self._set_respective(name, orig_resp)
                    except (OSError, RuntimeError, ValueError) as exc:
                        self._log(f"结束手动固定时恢复分表开关失败：{exc}", "warn")
                    rec.pop("manual", None)
                    rec.pop("manual_gpu", None)
                    self._active_manual_pct = None
                    dirty = True
                    if des.get("manual_pct") is not None:
                        des["manual_pct"] = None
                        des["gpu_pct"] = None
                        des["table"] = None
                if des.get("boost") is False:
                    des["boost"] = None
                    dirty = True
            else:
                if des.get("boost") is True:
                    des["boost"] = None
                    dirty = True
                    self._log("外部关闭了强冷：已按外部状态让位（不再自动恢复强冷）。", "warn")
            if dirty:
                save_state(self.state, self.state_path)
        self._last_boost = boost

        # ---- curve checks for the active table
        curve = _curve_duties(tb) if tb.get("Name") == name else None
        if curve is None:
            return
        des = self.state["desired"]
        rec = self.state["tables"].get(name)
        man = rec.get("manual") if rec else None
        man_gpu = _rec_gpu_manual(rec) if man is not None else None
        prev = self._seen_curves.get(name)
        if (
            not first
            and prev is not None
            and not _same_curve(prev, curve)
            and man is not None
        ):
            target = _target_curve(man, man_gpu)
            if not _same_curve(curve, target):
                if self.state["settings"].get("auto_reapply") and not boost and not safety:
                    desc = (
                        f"{man}%"
                        if man == man_gpu
                        else f"CPU {man}% / GPU {man_gpu}%"
                    )
                    self._log(
                        f"{name} 曲线被外部修改，按“自动重新固定”设置重新应用固定占空比 {desc}。",
                        "warn",
                    )
                    self.cmds.put(("_auto_manual", int(man), int(man_gpu)))
                else:
                    orig_resp = _backup_respective(rec)
                    rec["backup"] = _make_backup(curve, orig_resp)
                    rec.pop("manual", None)
                    rec.pop("manual_gpu", None)
                    self._active_manual_pct = None
                    if des.get("manual_pct") is not None:
                        des["manual_pct"] = None
                        des["gpu_pct"] = None
                        des["table"] = None
                    try:
                        self._set_respective(name, orig_resp)
                    except (OSError, RuntimeError, ValueError) as exc:
                        self._log(f"让位时恢复分表开关失败：{exc}", "warn")
                    save_state(self.state, self.state_path)
                    self._log(
                        f"{name} 曲线被电竞控制台或其他程序修改：已结束手动固定并让位，以新曲线作为还原基准。",
                        "warn",
                    )
        self._seen_curves[name] = {"CPU": list(curve["CPU"]), "GPU": list(curve["GPU"])}

        rec = self.state["tables"].get(name)
        man = rec.get("manual") if rec else None
        man_gpu = _rec_gpu_manual(rec) if man is not None else None
        if des.get("manual_pct") is None and man is not None and not safety:
            des["manual_pct"] = int(man)
            des["gpu_pct"] = int(man_gpu) if man_gpu != man else None
            des["table"] = name
            save_state(self.state, self.state_path)

        if (
            man is not None
            and not safety
            and _same_curve(curve, _target_curve(man, man_gpu))
        ):
            self._active_manual_pct = int(man)
        else:
            self._active_manual_pct = None

    # --------------------------------------------------------------- shutdown

    def _shutdown_session(self):
        c = self.c
        if c is None:
            return
        try:
            if self.state["settings"].get("restore_on_exit"):
                try:
                    self._restore_for_exit()
                except (OSError, RuntimeError, ValueError) as exc:
                    self._log(f"退出还原失败：{exc}", "error")
            save_state(self.state, self.state_path)
            if self._monitor_changed:
                try:
                    self.c.publish(fc.SYSTEM_CONTROL, {"Action": "SYSTEM_OFF"})
                    self.c.pump(0.25)
                except Exception:
                    pass
        finally:
            try:
                self.c.close()
            except Exception:
                pass

    def _restore_for_exit(self):
        has_manual = any(r.get("manual") is not None for r in self.state["tables"].values())
        if not has_manual and self._boost_prev is None:
            return
        self._restore_manual_overrides(keep_backups=False, prefix="退出还原")
        self._restore_boost_baseline("退出还原")
        save_state(self.state, self.state_path)
