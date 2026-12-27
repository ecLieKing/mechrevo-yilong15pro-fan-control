#!/usr/bin/env python3
"""Core engine for MechrevoFanGUI (MECHREVO Yilong 15 Pro / GM5HG7A).

All fan writes go through the OEM GCUService local MQTT service, exactly like
the OEM Control Center and fan_ctl.py. Nothing here touches EC registers
directly, so EC ownership stays with GCUService.

Features
  * custom 16-point CPU/GPU fan curves (duty edited per temperature level,
    every point clamped to at least the official baseline curve)
  * one saved curve per operating-mode fan table (M1T* gaming, M2T* office,
    M3T* turbo, M4T* custom); inactive modes are only stored in state.json and
    applied when the OEM service activates their table
  * "target temperature" closed-loop mode: raises the active baseline curve
    when CPU/GPU temperature reaches the target and slowly decays it back
    once the temperature is comfortably below the target
  * per-power-source policy (round jack / Type-C / battery): outside the
    selected sources overrides are paused and the pre-change curve restored,
    then re-applied when an allowed source returns
  * remembered settings across restarts, profile/table switches and Type-C
    round-trips
  * yields to the Control Center when it edits the curve or turns boost on
    (unless the explicit "auto reapply" option is on)
  * never writes while the firmware fan-safety protection is active
  * snapshots each fan table before changing it and restores that snapshot
    (not just the OEM default) on pause, explicit restore or exit
  * recognizes a half-written own curve after a forced reboot and keeps the
    original backup as the baseline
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
import uuid
from ctypes import wintypes
from pathlib import Path

import fan_ctl as fc
from gpu_temp import read_gpu_temperatures

APP_NAME = "MechrevoFanGUI"
APP_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_NAME
STATE_PATH = APP_DIR / "state.json"
LOG_PATH = APP_DIR / "actions.log"

STATE_VERSION = 6
CURVE_POINTS = 16
MIN_DUTY = 0
MAX_DUTY = 100
POLL_INTERVAL = 2.0
TABLE_POLL_INTERVAL = 10.0

# Operating modes are stored by the OEM service as separate fan tables:
#   M1T* gaming, M2T* office, M3T* turbo, M4T* custom (profile index 1..n).
# The table name is the stable key for a saved custom curve.
TABLE_META = {
    "M1T1": ("gaming", "游戏模式", 1),
    "M1T2": ("gaming", "游戏模式", 2),
    "M2T1": ("office", "办公模式", 1),
    "M2T2": ("office", "办公模式", 2),
    "M3T1": ("turbo", "狂暴模式", 1),
    "M3T2": ("turbo", "狂暴模式", 2),
    "M4T1": ("custom", "自定义模式", 1),
    "M4T2": ("custom", "自定义模式", 2),
    "M4T3": ("custom", "自定义模式", 3),
    "M4T4": ("custom", "自定义模式", 4),
    "M4T5": ("custom", "自定义模式", 5),
}
MODE_TABLE_SLOTS = tuple(TABLE_META)
MODE_SHORT_LABELS = {
    "gaming": "游戏",
    "office": "办公",
    "turbo": "狂暴",
    "custom": "自定义",
}
# OEM OperatingMode value -> mode key (used when a table name is unknown).
OPERATING_MODE_KEYS = {"1": "gaming", "0": "office", "2": "turbo", "3": "custom"}

TEMP_MIN = 45
TEMP_MAX = 95
TEMP_CPU_DEFAULT = 80
TEMP_GPU_DEFAULT = 75
# Dynamic target-temperature control pacing. Writes are throttled so the EC
# has time to ramp and the OEM table JSON is not rewritten every poll.
TEMP_WRITE_INTERVAL = 4.0
TEMP_LOG_INTERVAL = 12.0
# While hidden in the tray with no active policy, poll less often.
IDLE_POLL_INTERVAL = 10.0
# Adaptive mode smooths the temperature samples (EMA) and caps the offset
# change per EC write, so fans glide instead of jumping between speeds.
ADAPTIVE_SMOOTHING = 0.5

POWER_KEYS = ("ac", "type_c", "battery")
DEFAULT_POWER_POLICY = {"ac": False, "type_c": True, "battery": True}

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


def _clamp_int(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(v)))


def _clean_duties(arr):
    if not isinstance(arr, list) or len(arr) != CURVE_POINTS:
        return None
    try:
        return [max(0, min(100, int(x))) for x in arr]
    except (TypeError, ValueError, OverflowError):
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


def _clean_curve_dict(obj):
    """Return a plain {'CPU': [...16], 'GPU': [...16]} from a dict, or None."""
    if not isinstance(obj, dict):
        return None
    cpu = _clean_duties(obj.get("CPU"))
    gpu = _clean_duties(obj.get("GPU"))
    if cpu is None or gpu is None:
        return None
    return {"CPU": cpu, "GPU": gpu}


def _target_curve(cpu_pct: int, gpu_pct=None):
    cpu_pct = int(cpu_pct)
    gpu_pct = cpu_pct if gpu_pct is None else int(gpu_pct)
    return {"CPU": [cpu_pct] * CURVE_POINTS, "GPU": [gpu_pct] * CURVE_POINTS}


def _flat_curve(pct: int):
    return _target_curve(pct, pct)


def _same_curve(a, b) -> bool:
    return (
        isinstance(a, dict)
        and isinstance(b, dict)
        and a.get("CPU") == b.get("CPU")
        and a.get("GPU") == b.get("GPU")
    )


def _partially_matched(curve, applied) -> bool:
    """True when exactly one fan side equals the applied curve (half write)."""
    if not isinstance(curve, dict) or not isinstance(applied, dict):
        return False
    if curve.get("CPU") is None or curve.get("GPU") is None:
        return False
    cpu_same = curve.get("CPU") == applied.get("CPU")
    gpu_same = curve.get("GPU") == applied.get("GPU")
    return cpu_same != gpu_same


def _clamp_curve(curve, floor):
    """Clamp every duty point to [floor[i], 100] (never below official curve)."""
    if not isinstance(curve, dict) or not isinstance(floor, dict):
        return None
    cpu = _clean_duties(curve.get("CPU"))
    gpu = _clean_duties(curve.get("GPU"))
    fcpu = _clean_duties(floor.get("CPU"))
    fgpu = _clean_duties(floor.get("GPU"))
    if None in (cpu, gpu, fcpu, fgpu):
        return None
    return {
        "CPU": [max(fcpu[i], min(100, cpu[i])) for i in range(CURVE_POINTS)],
        "GPU": [max(fgpu[i], min(100, gpu[i])) for i in range(CURVE_POINTS)],
    }


def _offset_curve(base, floor, cpu_offset: int, gpu_offset: int):
    """Raise base by a per-fan offset, clamped to [floor, 100]."""
    if not isinstance(base, dict) or not isinstance(floor, dict):
        return None
    clamped = _clamp_curve(base, floor)
    if clamped is None:
        return None
    co = max(0, int(cpu_offset))
    go = max(0, int(gpu_offset))
    return {
        "CPU": [max(floor["CPU"][i], min(100, clamped["CPU"][i] + co)) for i in range(CURVE_POINTS)],
        "GPU": [max(floor["GPU"][i], min(100, clamped["GPU"][i] + go)) for i in range(CURVE_POINTS)],
    }


def _fixed_min_curve(curve, percent):
    """Raise every duty point below ``percent``; higher points stay unchanged."""
    clean = _clean_curve_dict(curve)
    if clean is None:
        return None
    pct = _clamp_int(_to_int(percent) or 0, 0, 100)
    return {
        "CPU": [max(pct, clean["CPU"][i]) for i in range(CURVE_POINTS)],
        "GPU": [max(pct, clean["GPU"][i]) for i in range(CURVE_POINTS)],
    }


def _curve_desc(curve: dict) -> str:
    cpu = curve["CPU"]
    gpu = curve["GPU"]
    if len(set(cpu)) == 1 and len(set(gpu)) == 1:
        if cpu[0] == gpu[0]:
            return f"整表 {cpu[0]}%"
        return f"CPU {cpu[0]}% / GPU {gpu[0]}%"
    return f"CPU {min(cpu)}–{max(cpu)}% / GPU {min(gpu)}–{max(gpu)}%（16 点）"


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
    """Original FanControlRespective (EC 0x7C5 bit7 split tables) of a backup."""
    bak = (rec or {}).get("backup")
    if isinstance(bak, dict) and isinstance(bak.get("FanControlRespective"), bool):
        return bak["FanControlRespective"]
    return False


def _rec_applied(rec):
    """Return the curve currently held by this tool on a table, or None."""
    if not isinstance(rec, dict):
        return None
    return _clean_curve_dict(rec.get("applied"))


def _owns_live_curve(rec, live) -> bool:
    if live is None:
        return False
    pending = (rec or {}).get("pending_write")
    if pending:
        return all(live[fan] in (pending["before"][fan], pending["target"][fan])
                   for fan in ("CPU", "GPU"))
    applied = _rec_applied(rec)
    return _same_curve(live, applied) or _partially_matched(live, applied)


def _has_override(rec) -> bool:
    return bool((rec or {}).get("pending_write") or _rec_applied(rec))


def _official_curve(rec, live):
    """Official baseline / floor of a table: pre-change backup, else live curve."""
    bak = _backup_curve(rec)
    if bak is not None:
        return bak
    return live


def _desired_active(des: dict) -> bool:
    if not isinstance(des, dict):
        return False
    temp = des.get("temp") or {}
    fixed = des.get("fixed") or {}
    return (
        bool(des.get("curves"))
        or bool(temp.get("enabled"))
        or bool(fixed.get("enabled"))
        or des.get("boost") is not None
    )


def _desired_curve_for(des: dict, name):
    """Saved custom curve for one fan table (or None = follow OEM curve).

    State curves are validated when loaded/saved, so this read path avoids
    converting 32 duties to int every poll.
    """
    if not isinstance(des, dict) or not name:
        return None
    curves = des.get("curves")
    if not isinstance(curves, dict):
        return None
    curve = curves.get(name)
    if not isinstance(curve, dict):
        return None
    cpu = curve.get("CPU")
    gpu = curve.get("GPU")
    if not isinstance(cpu, list) or not isinstance(gpu, list):
        return None
    if len(cpu) != CURVE_POINTS or len(gpu) != CURVE_POINTS:
        return None
    return curve


def _clamp_target(value, default: int) -> int:
    v = _to_int(value)
    if v is None:
        v = int(default)
    return _clamp_int(v, TEMP_MIN, TEMP_MAX)


def power_allowed(kind: str, policy: dict) -> bool:
    if kind not in POWER_KEYS:
        return False
    if not isinstance(policy, dict):
        return False
    return bool(policy.get(kind))


def temp_next_offset(current: int, temp, target: int) -> int:
    """Steer the dynamic curve offset for one fan from a temperature sample.

    * temp >= target      : raise quickly (proportional, capped per poll)
    * temp <= target - 2  : lower slowly (avoids fan hunting)
    * otherwise           : hold (1 °C hysteresis below target)
    * missing sensor      : hold
    """
    cur = _clamp_int(_to_int(current) or 0, 0, 100)
    t = _to_int(temp)
    if t is None or t <= 0:
        return cur
    target = int(target)
    if t >= target:
        inc = 2 + (t - target + 1) * 2
        inc = max(2, min(20, inc))
        return min(100, cur + inc)
    if t <= target - 2:
        dec = 1 + ((target - 2) - t) // 3
        dec = max(1, min(4, dec))
        return max(0, cur - dec)
    return cur


def adaptive_next_offset(current: int, temp, target: int, trend: float = 0.0) -> int:
    """Ramp-limited offset steering for adaptive mode.

    * +1..+2 °C over target: small step, far over target: at most +8
    * -2 °C or lower: slow decay (at most -3 per write)
    * ±1 °C around target: hold (deadband)
    * rising/falling trend nudges the step by one notch
    """
    cur = _clamp_int(_to_int(current) or 0, 0, 100)
    t = _to_int(temp)
    if t is None or t <= 0:
        return cur
    target = int(target)
    err = t - target
    if err >= 6:
        step = 8
    elif err >= 3:
        step = 6
    elif err >= 1:
        step = 3
    elif err <= -6:
        step = -3
    elif err <= -3:
        step = -2
    elif err <= -2:
        step = -1
    else:
        step = 0
    if trend >= 1.0 and err >= -1:
        step = min(10, step + 2)
    elif trend <= -1.0 and err <= -2:
        step = max(-4, step - 1)
    return max(0, min(100, cur + step))


def _active_levels(points) -> int:
    """Number of meaningful temperature levels in a Fan/Table fan array."""
    if not isinstance(points, list) or not points:
        return 10
    n = 0
    for p in points[:CURVE_POINTS]:
        if not isinstance(p, dict):
            break
        upt = _to_int(p.get("UpT"))
        if upt is None or upt == 255:
            break
        n += 1
    if n < 2:
        return 10
    return min(CURVE_POINTS, n)


# --------------------------------------------------------------------------
# OEM fan tables (read-only)
# --------------------------------------------------------------------------

OEM_FAN_TABLE_SUBDIR = ("UniwillService", "MyControlCenter", "UserFanTables")
_OEM_DIR_CACHE = [False, None]
_OEM_TABLE_CACHE = {}


def oem_fan_table_dir():
    """Locate the OEM ``UserFanTables`` directory without admin rights."""
    if _OEM_DIR_CACHE[0]:
        return _OEM_DIR_CACHE[1]
    found = None
    try:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Services\GCUBridge",
            ) as key:
                image, _ = winreg.QueryValueEx(key, "ImagePath")
            exe = Path(str(image).strip().strip('"'))
            candidate = exe.parent.joinpath(*OEM_FAN_TABLE_SUBDIR)
            if candidate.is_dir():
                found = candidate
        except OSError:
            pass
        if found is None:
            try:
                root = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as base:
                    index = 0
                    while True:
                        try:
                            sub = winreg.EnumKey(base, index)
                        except OSError:
                            break
                        index += 1
                        try:
                            with winreg.OpenKey(base, sub) as entry:
                                loc, _ = winreg.QueryValueEx(entry, "InstallLocation")
                        except OSError:
                            continue
                        candidate = Path(str(loc)).joinpath(*OEM_FAN_TABLE_SUBDIR)
                        if candidate.is_dir():
                            found = candidate
                            break
            except OSError:
                pass
    except ImportError:
        pass
    _OEM_DIR_CACHE[0] = True
    _OEM_DIR_CACHE[1] = found
    return found


def _oem_points(raw, fan):
    out = []
    for p in (raw.get(fan) or [])[:CURVE_POINTS]:
        if isinstance(p, dict):
            out.append({
                "UpT": _to_int(p.get("UpT")),
                "DownT": _to_int(p.get("DownT")),
                "Duty": _to_int(p.get("Duty")),
            })
    return out


def read_oem_table(name: str, base_dir=None):
    """Read ``UserFanTables\\<name>.json`` (read-only, mtime cached).

    Returns ``{CPU, GPU, temp_points, levels, respective, mtime}`` or None.
    Never writes OEM files; writes always go through the MQTT service.
    """
    if not isinstance(name, str) or not name:
        return None
    base = Path(base_dir) if base_dir else oem_fan_table_dir()
    if base is None:
        return None
    path = base / f"{name}.json"
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path)
    cached = _OEM_TABLE_CACHE.get(key)
    if cached is not None and cached[0] == stat.st_mtime and cached[1] == stat.st_size:
        return cached[2]
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    curve = _curve_duties(raw)
    if curve is None:
        return None
    points = {"CPU": _oem_points(raw, "CPU"), "GPU": _oem_points(raw, "GPU")}
    levels = {}
    for fan, field in (("CPU", "CpuTemp_DefaultMaxLevel"), ("GPU", "GpuTemp_DefaultMaxLevel")):
        lv = _to_int(raw.get(field))
        if lv is None or lv < 2:
            lv = _active_levels(points[fan])
        levels[fan] = max(2, min(CURVE_POINTS, lv))
    data = {
        "name": name,
        "CPU": curve["CPU"],
        "GPU": curve["GPU"],
        "temp_points": points,
        "levels": levels,
        "up_temps": {
            "CPU": [p.get("UpT") for p in points["CPU"]],
            "GPU": [p.get("UpT") for p in points["GPU"]],
        },
        "respective": bool(raw.get("FanControlRespective")),
        "mtime": stat.st_mtime,
    }
    _OEM_TABLE_CACHE[key] = (stat.st_mtime, stat.st_size, data)
    # Callers treat this as read-only; avoid a deepcopy on every 2s poll.
    return data


def table_label(name) -> str:
    meta = TABLE_META.get(name or "")
    if not meta:
        return str(name or "")
    return f"{meta[1]} · 档位{meta[2]}"


def table_short_label(name) -> str:
    meta = TABLE_META.get(name or "")
    if not meta:
        return str(name or "")
    return f"{MODE_SHORT_LABELS.get(meta[0], meta[0])}{meta[2]}"


def mode_info(status) -> dict:
    st = status or {}
    table = st.get("FAN_TableName") or None
    op = str(st.get("OperatingMode") if st.get("OperatingMode") is not None else "")
    meta = TABLE_META.get(table or "")
    key = meta[0] if meta else OPERATING_MODE_KEYS.get(op)
    return {
        "key": key,
        "label": meta[1] if meta else "未知模式",
        "profile_index": (meta[2] - 1) if meta else None,
        "profile_name": st.get("ProfileName"),
        "table": table,
        "operating_mode": op,
        "title": table_label(table) if table else "",
    }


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

def _default_temp() -> dict:
    return {
        "enabled": False,
        "cpu_target": TEMP_CPU_DEFAULT,
        "gpu_target": TEMP_GPU_DEFAULT,
        "offset_cpu": 0,
        "offset_gpu": 0,
        "adaptive": False,
    }


def _default_fixed() -> dict:
    return {"enabled": False, "percent": 40}


def _default_source() -> dict:
    return {
        "profiles": [],
        "profile": None,
        "fixed": _default_fixed(),
        "temp": _default_temp(),
    }


def _default_desired() -> dict:
    return {
        "table": None,
        "source": "type_c",
        "sources": {key: _default_source() for key in POWER_KEYS},
        # Materialized cache of the currently selected power source. The
        # existing apply/temperature code keeps using these fields.
        "curves": {},
        "temp": _default_temp(),
        "fixed": _default_fixed(),
        "boost": None,
    }


def _clean_profile_name(name, fallback="自定义挡位") -> str:
    text = str(name or "").strip()
    return text[:24] or fallback


def _source_state(des: dict, source: str) -> dict:
    sources = des.get("sources")
    if not isinstance(sources, dict):
        sources = {}
        des["sources"] = sources
    src = source if source in POWER_KEYS else "type_c"
    s = sources.get(src)
    if not isinstance(s, dict):
        s = _default_source()
        sources[src] = s
    if not isinstance(s.get("profiles"), list):
        s["profiles"] = []
    if not isinstance(s.get("fixed"), dict):
        s["fixed"] = _default_fixed()
    if not isinstance(s.get("temp"), dict):
        s["temp"] = _default_temp()
    return s


def _profile_curve(profiles, pid):
    for prof in profiles:
        if prof.get("id") == pid:
            return prof
    return None


def _selected_profile(des: dict, source: str):
    s = _source_state(des, source)
    if "active" in s:
        return s["active"]
    return _profile_curve(s["profiles"], s.get("profile"))


def _config_controls(config) -> bool:
    return bool(config and (config["curve_enabled"] or config["fixed"]["enabled"]
                            or config["temp"]["enabled"]))


def _clean_config(raw, fallback_fixed=None, fallback_temp=None):
    if not isinstance(raw, dict):
        return None
    curve = _clean_curve_dict(raw)
    curve_enabled = _sbool(raw.get("curve_enabled", curve is not None))
    if curve_enabled and curve is None:
        return None
    return {
        "id": str(raw.get("id") or "").strip()[:24] or uuid.uuid4().hex[:8],
        "name": _clean_profile_name(raw.get("name"), "自定义配置"),
        "curve_enabled": curve_enabled,
        **(curve or {}),
        "fixed": _load_fixed(raw.get("fixed") or fallback_fixed),
        "temp": _load_temp(raw.get("temp") or fallback_temp),
    }


def _load_fixed(raw) -> dict:
    if not isinstance(raw, dict):
        return _default_fixed()
    percent = _to_int(raw.get("percent"))
    return {"enabled": _sbool(raw.get("enabled")),
            "percent": 40 if percent is None else _clamp_int(percent, 0, 100)}


def _load_temp(raw, keep_offsets=False) -> dict:
    if not isinstance(raw, dict):
        return _default_temp()
    return {
        "enabled": _sbool(raw.get("enabled")),
        "cpu_target": _clamp_target(raw.get("cpu_target"), TEMP_CPU_DEFAULT),
        "gpu_target": _clamp_target(raw.get("gpu_target"), TEMP_GPU_DEFAULT),
        "adaptive": _sbool(raw.get("adaptive")),
        "offset_cpu": _clamp_int(_to_int(raw.get("offset_cpu")) or 0, 0, 100) if keep_offsets else 0,
        "offset_gpu": _clamp_int(_to_int(raw.get("offset_gpu")) or 0, 0, 100) if keep_offsets else 0,
    }


def _load_source(raw, migrate_profiles=False) -> dict:
    out = _default_source()
    if not isinstance(raw, dict):
        if migrate_profiles:
            out["active"] = None
        return out
    profiles = raw.get("profiles")
    seen = set()
    for obj in profiles if isinstance(profiles, list) else []:
        if not isinstance(obj, dict):
            continue
        profile = _clean_config(obj, raw.get("fixed"), raw.get("temp"))
        if profile is None:
            continue
        if profile["id"] in seen:
            profile["id"] = uuid.uuid4().hex[:8]
        seen.add(profile["id"])
        out["profiles"].append(profile)
    selected = raw.get("profile")
    if isinstance(selected, str) and _profile_curve(out["profiles"], selected):
        out["profile"] = selected
    elif "profile" not in raw and out["profiles"]:
        out["profile"] = out["profiles"][0]["id"]
    out["fixed"] = _load_fixed(raw.get("fixed"))
    out["temp"] = _load_temp(raw.get("temp"), keep_offsets=True)
    if "active" in raw:
        out["active"] = _clean_config(raw["active"])
    elif migrate_profiles:
        selected = _profile_curve(out["profiles"], out["profile"])
        if selected is None and (out["fixed"]["enabled"] or out["temp"]["enabled"]):
            selected = _clean_config({"name": "旧版温控"}, out["fixed"], out["temp"])
            out["profiles"].append(selected)
        out["active"] = copy.deepcopy(selected)
    if "active" in out:
        active = out["active"]
        out["profile"] = active["id"] if active else None
    return out


def _sources_from_legacy(des: dict) -> dict:
    """v4 -> v5: turn saved per-table curves into reusable power-source profiles."""
    profiles = []
    by_curve = {}
    for table, curve in (des.get("curves") or {}).items():
        clean = _clean_curve_dict(curve)
        if clean is None:
            continue
        key = (tuple(clean["CPU"]), tuple(clean["GPU"]))
        if key in by_curve:
            continue
        pid = f"legacy-{table}"
        profiles.append({
            "id": pid,
            "name": table_short_label(table),
            "CPU": clean["CPU"],
            "GPU": clean["GPU"],
        })
        by_curve[key] = pid
    if not profiles and des.get("legacy_curve") is not None:
        clean = _clean_curve_dict(des.get("legacy_curve"))
        if clean is not None:
            profiles.append({
                "id": "legacy",
                "name": "自定义挡位",
                "CPU": clean["CPU"],
                "GPU": clean["GPU"],
            })
            by_curve[(tuple(clean["CPU"]), tuple(clean["GPU"]))] = "legacy"

    selected = None
    table = des.get("table")
    if table and isinstance(des.get("curves"), dict) and table in des["curves"]:
        curve = _clean_curve_dict(des["curves"][table])
        if curve is not None:
            selected = by_curve.get((tuple(curve["CPU"]), tuple(curve["GPU"])))
    if selected is None and profiles:
        selected = profiles[0]["id"]

    sources = {}
    for src in POWER_KEYS:
        sources[src] = {
            "profiles": copy.deepcopy(profiles),
            "profile": selected,
            "fixed": copy.deepcopy(des.get("fixed") or _default_fixed()),
            "temp": copy.deepcopy(des.get("temp") or _default_temp()),
        }
    return sources


def _default_power_policy() -> dict:
    return dict(DEFAULT_POWER_POLICY)


def _default_state() -> dict:
    return {
        "version": STATE_VERSION,
        "settings": {
            "restore_on_exit": True,
            "auto_reapply": False,
            "last_percent": 80,
            "last_gpu_percent": 80,
            "minimize_to_tray": True,
            "autostart": False,
            "power_policy": _default_power_policy(),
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


def _load_power_policy(settings: dict) -> dict:
    policy = _default_power_policy()
    raw = settings.get("power_policy")
    if isinstance(raw, dict):
        for key in POWER_KEYS:
            if isinstance(raw.get(key), bool):
                policy[key] = raw[key]
        return policy
    # v2 migration: only_type_c=True meant "only on Type-C". The v3 default
    # extends control to battery too (still leaving the round jack alone);
    # only_type_c=False had no gate at all -> all sources allowed.
    otc = settings.get("only_type_c")
    if isinstance(otc, bool):
        if otc:
            policy = {"ac": False, "type_c": True, "battery": True}
        else:
            policy = {"ac": True, "type_c": True, "battery": True}
    return policy


def _load_table_record(rec) -> dict:
    clean = {}
    bak = _backup_curve(rec)
    pending = rec.get("pending_write")
    if isinstance(pending, dict):
        before = _clean_curve_dict(pending.get("before"))
        target = _clean_curve_dict(pending.get("target"))
        if before and target:
            clean["pending_write"] = {"before": before, "target": target}
    if bak is not None:
        clean["backup"] = {
            "CPU": bak["CPU"],
            "GPU": bak["GPU"],
            "saved_at": str((rec.get("backup") or {}).get("saved_at") or ""),
        }
        resp = (rec.get("backup") or {}).get("FanControlRespective")
        if isinstance(resp, bool):
            clean["backup"]["FanControlRespective"] = resp
    applied = _clean_curve_dict(rec.get("applied"))
    if applied is not None:
        entry = {
            "CPU": applied["CPU"],
            "GPU": applied["GPU"],
            "kind": str(rec["applied"].get("kind") or "curve"),
            "at": str(rec["applied"].get("at") or ""),
        }
        off = rec["applied"].get("offset")
        if isinstance(off, dict):
            entry["offset"] = {
                "CPU": _clamp_int(_to_int(off.get("CPU")) or 0, 0, 100),
                "GPU": _clamp_int(_to_int(off.get("GPU")) or 0, 0, 100),
            }
        clean["applied"] = entry
    else:
        # v2 migration: "manual"/"manual_gpu" were flat duty overrides.
        man = rec.get("manual")
        if isinstance(man, int) and 0 <= man <= 100:
            mg = rec.get("manual_gpu")
            gpu = mg if isinstance(mg, int) and 0 <= mg <= 100 else man
            clean["applied"] = {
                **_target_curve(man, gpu),
                "kind": "curve",
                "at": str(rec.get("manual_at") or ""),
                "offset": {"CPU": 0, "GPU": 0},
            }
    return clean


def _load_desired(raw_des, tables) -> dict:
    des = _default_desired()
    tables = tables if isinstance(tables, dict) else {}
    if not isinstance(raw_des, dict):
        # v1 migration: adopt the first table override as that table's curve.
        for name, rec in tables.items():
            applied = _rec_applied(rec)
            if applied is not None:
                des["curves"][name] = {"CPU": list(applied["CPU"]), "GPU": list(applied["GPU"])}
                des["table"] = name
                break
        raw_des = {}

    raw_curves = raw_des.get("curves")
    has_curves_key = isinstance(raw_curves, dict)
    if has_curves_key:
        for name, obj in raw_curves.items():
            if not isinstance(name, str) or not name:
                continue
            curve = _clean_curve_dict(obj)
            if curve is not None:
                des["curves"][name] = curve

    table_value = None
    tb = raw_des.get("table")
    if isinstance(tb, str) and tb:
        table_value = tb

    # v3 -> v4: one global desired.curve becomes the curve of its last table.
    legacy_curve = None
    if not has_curves_key and "curve" in raw_des:
        legacy_curve = _clean_curve_dict(raw_des.get("curve"))
    elif not has_curves_key and "temp" not in raw_des:
        # v2: manual_pct / gpu_pct flat work speed becomes a curve.
        mp = raw_des.get("manual_pct")
        if isinstance(mp, int) and 0 <= mp <= 100:
            gp = raw_des.get("gpu_pct")
            gpu = gp if isinstance(gp, int) and 0 <= gp <= 100 else mp
            legacy_curve = _target_curve(mp, gpu)
    if legacy_curve is not None:
        target = table_value
        if not target:
            for name, rec in tables.items():
                if _rec_applied(rec) is not None:
                    target = name
                    break
        if target:
            des["curves"].setdefault(target, legacy_curve)
        else:
            # Which mode owned the old global value is unknown: keep it in the
            # state file instead of guessing across every mode.
            des["legacy_curve"] = legacy_curve

    raw_temp = raw_des.get("temp")
    if isinstance(raw_temp, dict):
        temp = des["temp"]
        temp["enabled"] = bool(raw_temp.get("enabled")) if isinstance(raw_temp.get("enabled"), bool) else _sbool(raw_temp.get("enabled"))
        temp["cpu_target"] = _clamp_target(raw_temp.get("cpu_target"), TEMP_CPU_DEFAULT)
        temp["gpu_target"] = _clamp_target(raw_temp.get("gpu_target"), TEMP_GPU_DEFAULT)
        temp["offset_cpu"] = _clamp_int(_to_int(raw_temp.get("offset_cpu")) or 0, 0, 100)
        temp["offset_gpu"] = _clamp_int(_to_int(raw_temp.get("offset_gpu")) or 0, 0, 100)
        adv = raw_temp.get("adaptive")
        temp["adaptive"] = adv if isinstance(adv, bool) else _sbool(adv)
    elif not has_curves_key and "curve" not in raw_des and "manual_pct" not in raw_des:
        # Very old state files may only keep the applied override on a table.
        for name, rec in tables.items():
            applied = _rec_applied(rec)
            if applied is not None:
                des["curves"].setdefault(name, {"CPU": list(applied["CPU"]), "GPU": list(applied["GPU"])})
                if not table_value:
                    des["table"] = name
                break

    raw_fixed = raw_des.get("fixed")
    if isinstance(raw_fixed, dict):
        fixed = des["fixed"]
        enabled = raw_fixed.get("enabled")
        fixed["enabled"] = enabled if isinstance(enabled, bool) else _sbool(enabled)
        fixed["percent"] = _clamp_int(_to_int(raw_fixed.get("percent")) or 0, 0, 100)

    if table_value:
        des["table"] = table_value
    raw_sources = raw_des.get("sources")
    if isinstance(raw_sources, dict):
        for src in POWER_KEYS:
            des["sources"][src] = _load_source(raw_sources.get(src), migrate_profiles=True)
        source_value = raw_des.get("source")
        des["source"] = source_value if source_value in POWER_KEYS else "type_c"
    else:
        des["sources"] = _sources_from_legacy(des)
        for src, settings in des["sources"].items():
            des["sources"][src] = _load_source(settings, migrate_profiles=True)
        des["source"] = "type_c"
    des["boost"] = None
    return des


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
        for key in ("restore_on_exit", "auto_reapply", "minimize_to_tray", "autostart"):
            if isinstance(settings.get(key), bool):
                st["settings"][key] = settings[key]
        lp = settings.get("last_percent")
        if isinstance(lp, int) and MIN_DUTY <= lp <= MAX_DUTY:
            st["settings"]["last_percent"] = lp
        lg = settings.get("last_gpu_percent")
        if isinstance(lg, int) and MIN_DUTY <= lg <= MAX_DUTY:
            st["settings"]["last_gpu_percent"] = lg
        st["settings"]["power_policy"] = _load_power_policy(settings)

    tables = raw.get("tables")
    if isinstance(tables, dict):
        for name, rec in tables.items():
            if not isinstance(rec, dict):
                continue
            clean = _load_table_record(rec)
            if clean:
                st["tables"][str(name)] = clean

    st["desired"] = _load_desired(raw.get("desired"), st["tables"])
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
        ("save_config", source, config, request_id)
        ("activate_config", source, profile_id_or_none, request_id)
        ("delete_config", source, profile_id, request_id)
        ("boost", enabled)
        ("restore_oem",)
        ("restore_all",)
        ("set_setting", key, value)
        ("quit",)
    Messages emitted to ``emit``:
        {"type": "state", "data": {...}}
        {"type": "config_result", "request_id": ..., "ok": bool, "profile_id": ..., "message": str}
        {"type": "log", "text": str, "level": str, "time": "HH:MM:SS"}
        {"type": "closed"}
    """

    def __init__(self, emit, state_path=None, poll_interval=POLL_INTERVAL, oem_dir=None):
        super().__init__(name="fan-engine", daemon=True)
        self.emit = emit
        self.state_path = Path(state_path or STATE_PATH)
        self.state = load_state(self.state_path)
        self.poll_interval = poll_interval
        # Read-only OEM fan table directory (auto-detected when None).
        self.oem_dir = Path(oem_dir) if oem_dir else None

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
        self._seen_curves = {}
        self._power_kind = "unknown"
        self._gate_allowed = None
        self._config_context = None
        self._config_outcome = None
        self._config_write_context = None

        self._orig_monitor_on = None
        self._monitor_changed = False
        self._last_monitor_poke = 0.0
        self._gpu_temps = (0, 0)
        self._last_gpu_temp_poll = 0.0
        self._temp_last_write = 0.0
        self._temp_last_log = 0.0
        self._temp_smooth = {}
        self._temp_trend = {}
        self._points_cache = None
        self._ui_visible = True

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

    def _power_policy(self) -> dict:
        return self.state["settings"].get("power_policy") or _default_power_policy()

    def _active_table_points(self):
        """Temp points / levels / up-temps of the current live table."""
        table = self._table
        name = (self._status or {}).get("FAN_TableName")
        if not name or not isinstance(table, dict) or table.get("Name") != name:
            return None, None, None
        cached = self._points_cache
        if cached is not None and cached[0] is table:
            return cached[1], cached[2], cached[3]
        points = {}
        levels = {}
        for fan in ("CPU", "GPU"):
            pts = table.get(fan)
            arr = []
            if isinstance(pts, list):
                for p in pts[:CURVE_POINTS]:
                    if isinstance(p, dict):
                        arr.append({
                            "UpT": _to_int(p.get("UpT")),
                            "DownT": _to_int(p.get("DownT")),
                            "Duty": _to_int(p.get("Duty")),
                        })
            points[fan] = arr
            levels[fan] = _active_levels(arr)
        up_temps = {
            "CPU": [p.get("UpT") for p in points["CPU"]],
            "GPU": [p.get("UpT") for p in points["GPU"]],
        }
        self._points_cache = (table, points, levels, up_temps)
        return points, levels, up_temps

    def _floor_for_table(self, name, rec=None, live=None):
        """Official baseline (floor) of one table and where it came from."""
        rec = rec if isinstance(rec, dict) else (self.state["tables"].get(name) or {})
        bak = _backup_curve(rec)
        if bak is not None:
            return bak, "backup"
        if live is not None:
            return live, "live"
        oem = read_oem_table(name, self.oem_dir)
        if oem is not None:
            return {"CPU": oem["CPU"], "GPU": oem["GPU"]}, "oem_file"
        return None, "unknown"

    def _live_curve_for(self, table):
        if isinstance(self._table, dict) and self._table.get("Name") == table:
            return _curve_duties(self._table)
        return None

    def _materialize_source(
        self, source=None, reset_offsets: bool = True, live=None, active_name=None
    ) -> str:
        """Load one power source's profiles/fixed/temp into the legacy fields.

        The existing apply/temperature code only reads ``desired.curves`` /
        ``desired.fixed`` / ``desired.temp``; keeping that cache in sync makes
        power-source switching a matter of re-materializing here.
        """
        des = self.state["desired"]
        src = source if source in POWER_KEYS else des.get("source")
        if src not in POWER_KEYS:
            src = "type_c"
        if (
            not self._uses_configs()
            and not any(_source_state(des, k)["profiles"] for k in POWER_KEYS)
            and des.get("curves")
        ):
            # Pre-v5 live state (or a test writing legacy curves directly):
            # adopt the per-table curves as profiles for this source.
            des["sources"] = _sources_from_legacy(des)
        sdes = _source_state(des, src)
        prof = _selected_profile(des, src)
        if "active" in sdes:
            des["curves"] = {}
            if prof and prof["curve_enabled"] and active_name:
                des["curves"][active_name] = _clean_curve_dict(prof)
            des["temp"] = copy.deepcopy(prof["temp"]) if prof else _default_temp()
            des["fixed"] = copy.deepcopy(prof["fixed"]) if prof else _default_fixed()
            des["source"] = src
            des["table"] = active_name
            return src
        wanted = {"CPU": prof["CPU"], "GPU": prof["GPU"]} if prof else None
        curves = {}
        for table in MODE_TABLE_SLOTS:
            rec = self.state["tables"].get(table) or {}
            live_here = live if (active_name and table == active_name) else self._live_curve_for(table)
            floor, _origin = self._floor_for_table(table, rec, live_here)
            clamped = _clamp_curve(wanted, floor) if wanted is not None else None
            if clamped is not None:
                curves[table] = clamped
        des["curves"] = curves
        temp = copy.deepcopy(sdes["temp"])
        if reset_offsets:
            temp["offset_cpu"] = 0
            temp["offset_gpu"] = 0
        des["temp"] = temp
        des["fixed"] = copy.deepcopy(sdes["fixed"])
        des["source"] = src
        return src

    def _current_source(self) -> str:
        kind = self._power_kind
        if kind in POWER_KEYS:
            return kind
        des = self.state["desired"]
        src = des.get("source")
        return src if src in POWER_KEYS else "type_c"

    def _uses_configs(self) -> bool:
        return any("active" in src for src in self.state["desired"]["sources"].values())

    def _control_status(self, src, active, power, name, applying):
        if not self.connected:
            return "offline"
        if src != power:
            return "waiting" if active else "auto"
        st = self._status or {}
        if self._safety or _sbool(st.get("FAN_SafetyProtect")):
            return "protection"
        if _sbool(st.get("FanBoostEnable")):
            return "boost"
        if (src, name) == self._config_context and self._config_outcome in ("failed", "yielded"):
            return self._config_outcome
        if not _config_controls(active):
            return "auto"
        if not power_allowed(src, self._power_policy()):
            return "paused"
        if applying and (src, name) == self._config_context and self._config_outcome == "applied":
            return "applied"
        return "pending"

    def _source_entries(self, power, name, applying) -> dict:
        des = self.state["desired"]
        out = {}
        for src in POWER_KEYS:
            sdes = _source_state(des, src)
            profiles = copy.deepcopy(sdes["profiles"])
            active = sdes.get("active")
            saved = _profile_curve(profiles, active["id"]) if active else None
            out[src] = {
                "label": POWER_LABELS.get(src, src),
                "current": src == self._power_kind,
                "profiles": profiles,
                "selected": sdes.get("profile"),
                "active": copy.deepcopy(active),
                "update_available": saved is not None and saved != active,
                "control_status": self._control_status(src, active, power, name, applying),
                "fixed": copy.deepcopy(sdes["fixed"]),
                "temp": copy.deepcopy(sdes["temp"]),
            }
        return out

    def _source_has_policy(self, source) -> bool:
        sdes = _source_state(self.state["desired"], source)
        return bool(
            sdes.get("profile")
            or sdes["fixed"].get("enabled")
            or sdes["temp"].get("enabled")
        )

    def _slot_entries(self, active_name, live_curve):
        """Per fan table slot data for the mode/profile selector."""
        des = self.state["desired"]
        active_points, active_levels, active_up = self._active_table_points()
        slots = []
        for table in MODE_TABLE_SLOTS:
            rec = self.state["tables"].get(table) or {}
            custom = _desired_curve_for(des, table)
            active = table == active_name
            # Read the OEM table at most once per slot: its curve may be the
            # fallback baseline and its temperature points drive the labels.
            oem = None
            if not active or active_points is None:
                oem = read_oem_table(table, self.oem_dir)
            bak = _backup_curve(rec)
            if bak is not None:
                official, source = bak, "backup"
            elif active and live_curve is not None:
                official, source = live_curve, "live"
            elif oem is not None:
                official = {"CPU": oem["CPU"], "GPU": oem["GPU"]}
                source = "oem_file"
            else:
                official, source = None, "unknown"
            if active and active_points is not None:
                levels, up_temps = active_levels, active_up
            elif oem is not None:
                levels = oem["levels"]
                up_temps = oem.get("up_temps")
            else:
                levels, up_temps = None, None
            meta = TABLE_META.get(table, ("", table, 0))
            slots.append({
                "table": table,
                "mode": meta[0],
                "mode_label": meta[1],
                "profile_index": meta[2] - 1,
                "label": table_label(table),
                "short_label": table_short_label(table),
                "active": active,
                "has_custom": custom is not None,
                "custom": custom,
                "official": official,
                "official_source": source,
                "levels": levels,
                "up_temps": up_temps,
            })
        return slots

    def snapshot(self) -> dict:
        gpu0_temp, gpu1_temp = self._refresh_gpu_temps()
        st = self._status or {}
        info = self._topic("System/FanInfo") or {}
        cpu = self._topic("System/CpuInfo") or {}
        name = st.get("FAN_TableName")
        rec = self.state["tables"].get(name, {}) if name else {}
        curve = self._curve_current(name) if name else None
        applied = _rec_applied(rec) if rec else None
        if applied is not None:
            official = _backup_curve(rec) or curve
        else:
            official = curve or _backup_curve(rec)
        safety = self._safety or _sbool(st.get("FAN_SafetyProtect"))
        boost = _sbool(st.get("FanBoostEnable"))
        des = self.state["desired"]
        temp_des = des.get("temp") or _default_temp()
        settings = self.state["settings"]
        policy = self._power_policy()
        gate_on = not all(bool(policy.get(k)) for k in POWER_KEYS)
        power_kind = self._power_kind if self.connected else "unknown"
        allowed = power_allowed(power_kind, policy)
        has_policy = _desired_active(des)
        applying = applied is not None and curve is not None and _same_curve(curve, applied)
        fixed_des = des.get("fixed") or _default_fixed()
        fixed_on = bool(fixed_des.get("enabled"))
        temp_on = bool(temp_des.get("enabled"))
        # A target-temperature loop that currently needs no extra speed does
        # not own the mode; the effective policy is the fixed minimum duty.
        temp_raising = temp_on and (
            _clamp_int(_to_int(temp_des.get("offset_cpu")) or 0, 0, 100) > 0
            or _clamp_int(_to_int(temp_des.get("offset_gpu")) or 0, 0, 100) > 0
        )

        if not self.connected:
            mode = "offline"
        elif safety:
            mode = "protection"
        elif boost:
            mode = "boost"
        elif has_policy and not allowed:
            mode = "paused"
        elif applying and temp_raising:
            mode = "temp"
        elif applying and fixed_on:
            mode = "fixed"
        elif applying and temp_on:
            mode = "temp"
        elif applying:
            mode = "curve"
        else:
            mode = "auto"

        temp_points, levels, _active_up = self._active_table_points()
        if temp_points is None:
            levels = {"CPU": 10, "GPU": 10}

        return {
            "connected": self.connected,
            "error": self._conn_error,
            "busy": self._busy,
            "mode": mode,
            "has_backup": _backup_curve(rec) is not None,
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
            "official_curve": copy.deepcopy(official),
            "applied_curve": copy.deepcopy(applied),
            "temp_points": temp_points,
            "temp_levels": levels,
            "mode_info": mode_info(st),
            "slots": self._slot_entries(name, curve),
            "source": power_kind,
            "sources": self._source_entries(power_kind, name, applying),
            "duty": _to_int(info.get("CpuFanDuty")),
            "rpm": _to_int(info.get("CpuFanRpm")),
            "gpu_rpm": _to_int(info.get("GpuFanRpm")),
            "cpu_temp": _to_int(cpu.get("CpuTemperature")),
            "gpu0_temp": int(gpu0_temp),
            "gpu1_temp": int(gpu1_temp),
            "cpu_usage": _to_int(cpu.get("CpuUsage")),
            "settings": copy.deepcopy(settings),
            "desired": copy.deepcopy(des),
            "fixed": copy.deepcopy(des.get("fixed") or _default_fixed()),
            "temp_control": {
                "enabled": bool(temp_des.get("enabled")),
                "cpu_target": int(temp_des.get("cpu_target", TEMP_CPU_DEFAULT)),
                "gpu_target": int(temp_des.get("gpu_target", TEMP_GPU_DEFAULT)),
                "offset_cpu": int(temp_des.get("offset_cpu", 0)),
                "offset_gpu": int(temp_des.get("offset_gpu", 0)),
                "adaptive": bool(temp_des.get("adaptive")),
            },
            "power_kind": power_kind,
            "power_label": POWER_LABELS.get(power_kind, power_kind),
            "power_policy": copy.deepcopy(policy),
            "gate_on": gate_on,
            "gate_allows": allowed,
            "windows_ac_online": windows_ac_online(),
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
        if not self._pump_until(lambda: c.arrival.get("Fan/Table", 0.0) > t0, timeout):
            return None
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
        if _same_curve(cur, curve) and (self._config_write_context is None
                                        or _sbool(tb.get("FanControlRespective"))):
            return True
        if self._config_write_context is not None:
            return False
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
        self._safety = False
        self._gate_allowed = None
        self._power_kind = "unknown"
        self._seen_curves.clear()
        self._config_context = self._config_outcome = None
        self._temp_last_write = 0.0
        self._temp_smooth.clear()
        self._temp_trend.clear()

        self._request_fresh(2.0)
        self._last_table_poll = time.time()
        self._evaluate(first=True)
        self._log("已连接 OEM 服务（GCUService，127.0.0.1:13688）。")
        self._emit_state()
        try:
            self._apply_desired("connect")
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"应用已保存的风扇设定失败：{exc}", "warn")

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
                    if self._drain_commands():
                        break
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
                    if now - self._last_poll >= self._current_poll_interval():
                        self._poll()
                        self._last_poll = time.time()
                        if not self._stop_evt.is_set():
                            self._temp_control_step()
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
            if kind == "visibility":
                visible = bool(item[1])
                if visible and not self._ui_visible:
                    # Refresh immediately when the window is shown again.
                    self._last_poll = 0.0
                self._ui_visible = visible
                continue
            if kind in ("save_config", "activate_config", "delete_config"):
                self._run_config_command(*item)
                continue
            if kind == "set_setting":
                key = item[1]
                value = item[2]
                if key in ("allow_ac", "allow_type_c", "allow_battery"):
                    if self.c is None:
                        self._log("尚未连接到 GCUService，供电策略设置已忽略。", "warn")
                        continue
                    self._run("正在切换供电策略…", self._change_power_policy, key, bool(value))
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
            if kind == "apply_curve":
                self._run("正在应用自定义曲线…", self._command_apply_curve, item[1], item[2])
            elif kind == "save_profile":
                self._run("正在保存自定义挡位…", self._command_save_profile,
                          item[1], item[2], item[3], item[4], item[5])
            elif kind == "select_profile":
                self._run("正在切换自定义挡位…", self._command_select_profile,
                          item[1], item[2])
            elif kind == "delete_profile":
                self._run("正在删除自定义挡位…", self._command_delete_profile,
                          item[1], item[2])
            elif kind == "rename_profile":
                self._run("正在重命名自定义挡位…", self._command_rename_profile,
                          item[1], item[2], item[3])
            elif kind == "restore_source":
                self._run("正在恢复该供电原曲线…", self._command_restore_source, item[1])
            elif kind == "save_curve":
                self._run("正在保存自定义曲线…", self._command_save_curve,
                          item[1], item[2], item[3])
            elif kind == "clear_curve":
                self._run("正在恢复当前模式原曲线…", self._command_clear_curve, item[1])
            elif kind == "fixed":
                src = item[3] if len(item) > 3 else None
                self._run("正在应用固定最低转速…", self._command_fixed,
                          bool(item[1]), item[2], src)
            elif kind == "set_adaptive":
                src = item[2] if len(item) > 2 else None
                self._run("正在切换自适应模式…", self._command_set_adaptive,
                          bool(item[1]), src)
            elif kind == "restore_all":
                self._run("正在恢复全部模式原曲线…", self._restore_all)
            elif kind == "_revert_table":
                self._run("正在恢复该模式原曲线…", self._command_revert_table, item[1])
            elif kind == "set_manual":
                gpu = int(item[2]) if len(item) > 2 and item[2] is not None else None
                self._run("正在应用风扇转速…", self._command_set_manual, int(item[1]), gpu)
            elif kind == "set_temp":
                src = item[4] if len(item) > 4 else None
                self._run("正在更新目标温度控制…", self._command_set_temp,
                          bool(item[1]), item[2], item[3], src)
            elif kind == "boost":
                self._run("正在切换强冷…", self._command_boost, bool(item[1]))
            elif kind == "restore_original":
                self._run("正在恢复原曲线…", self._restore_original)
            elif kind == "restore_oem":
                self._run("正在恢复 OEM 默认曲线…", self._restore_oem)
            elif kind == "_apply_desired":
                self._run("正在应用保存的风扇设定…", self._apply_desired,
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
            "auto_reapply": "曲线被外部修改后自动重新固定",
            "restore_on_exit": "退出时还原风扇设置",
            "minimize_to_tray": "关闭窗口后最小化到托盘",
            "autostart": "登录后静默启动",
        }[key]
        self._log(f"设置：{label} → {'开' if value else '关'}")

    def _change_power_policy(self, key: str, value) -> bool:
        source = key[len("allow_"):] if key.startswith("allow_") else key
        if source not in POWER_KEYS:
            return False
        value = bool(value)
        st, _tb, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        policy = self._power_policy()
        policy[source] = value
        self.state["settings"]["power_policy"] = policy
        save_state(self.state, self.state_path)
        self._log(f"设置：在{POWER_LABELS.get(source, source)}时应用控制 → {'开' if value else '关'}")
        return self._apply_desired("gate")

    def _run_config_command(self, command, source, value, request_id):
        ok = False
        pid = None
        message = "该供电类型不可用。"
        if source in POWER_KEYS:
            self._busy = "正在保存配置…" if command == "save_config" else "正在更新配置…"
            try:
                ok, pid, message = self._update_config(command, source, value)
            finally:
                self._busy = ""
        self._log(message, "info" if ok else "error")
        self._emit_state()
        self._emit({"type": "config_result", "request_id": request_id,
                    "ok": ok, "profile_id": pid, "message": message})

    def _update_config(self, command, source, value):
        des = self.state["desired"]
        previous = des["sources"]
        sources = {src: _load_source(previous.get(src), migrate_profiles=True) for src in POWER_KEYS}
        updated = sources[source]
        library = updated["profiles"]
        active = updated["active"]
        pid = value
        if command == "save_config":
            profile = _clean_config(value)
            if profile is None:
                return False, None, "曲线配置无效。CPU 和 GPU 各需要 16 个占空比。"
            pid = profile["id"]
            existing = _profile_curve(library, pid)
            if existing is None and value.get("id"):
                return False, pid, "这套配置已不存在。"
            if existing is None:
                library.append(profile)
            else:
                library[library.index(existing)] = profile
            message = f"已保存「{profile['name']}」到配置库。"
        elif command == "delete_config":
            profile = _profile_curve(library, pid)
            if profile is None:
                return False, pid, "这套配置已不存在。"
            library.remove(profile)
            if active and active["id"] == pid:
                updated["active"] = None
            message = f"已删除「{profile['name']}」。"
        else:
            profile = _profile_curve(library, pid)
            if pid is not None and profile is None:
                return False, pid, "这套配置已不存在。"
            updated["active"] = copy.deepcopy(profile)
            message = f"已选用「{profile['name']}」。" if profile else "已设为跟随控制台。"

        selected = updated["active"]
        updated["profile"] = selected["id"] if selected else None
        updated["fixed"] = copy.deepcopy(selected["fixed"]) if selected else _default_fixed()
        updated["temp"] = copy.deepcopy(selected["temp"]) if selected else _default_temp()
        des["sources"] = sources
        if not save_state(self.state, self.state_path):
            des["sources"] = previous
            return False, pid, "写入配置文件失败。请检查目录权限或磁盘空间后重试。"

        should_apply = command == "activate_config" or (command == "delete_config" and active != selected)
        if should_apply and self.c is not None:
            try:
                if not self._apply_config_for_source(source):
                    message += " 风扇设定等待应用，请查看概览。"
            except (OSError, RuntimeError, ValueError) as exc:
                self._config_outcome = "failed"
                self._log(f"应用配置失败：{exc}", "error")
                message += " 风扇应用失败，请查看运行日志。"
        return True, pid, message

    def _current_poll_interval(self) -> float:
        """Poll less often when tray-hidden and nothing needs closed-loop control."""
        if not self._ui_visible:
            des = self.state.get("desired") or {}
            active = _desired_active(des) or _sbool(
                (self._status or {}).get("FanBoostEnable")
            )
            if not active:
                return IDLE_POLL_INTERVAL
        return self.poll_interval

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
        self.state["desired"] = _default_desired()

    def _log_pending_note(self):
        if self._gate_allowed:
            return
        des = self.state["desired"]
        bits = []
        curves = des.get("curves") or {}
        if curves:
            labels = [table_short_label(n) for n in curves]
            bits.append(f"自定义风扇曲线（{'、'.join(labels)}）")
        temp = des.get("temp") or {}
        if temp.get("enabled"):
            bits.append(
                f"目标温度控制（CPU {temp.get('cpu_target', TEMP_CPU_DEFAULT)}°C / "
                f"GPU {temp.get('gpu_target', TEMP_GPU_DEFAULT)}°C）"
            )
        fixed = des.get("fixed") or {}
        if fixed.get("enabled"):
            bits.append(f"固定最低转速 {int(fixed.get('percent') or 0)}%")
        if des.get("boost") is not None:
            bits.append("强冷" + ("开启" if des["boost"] else "关闭"))
        if not bits:
            return
        kind = self._power_kind
        self._log(
            f"当前为{POWER_LABELS.get(kind, '供电状态未知')}，该供电未启用控制："
            f"已记住 {'、'.join(bits)}，切换到已勾选的供电后自动应用。",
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

    def _apply_curve(self, curve: dict, kind: str = "curve", source: str = "user",
                     announce: bool = True) -> bool:
        """Write a CPU/GPU curve to the current table, clamped to official floor.

        Saves the pre-change curve as the table's backup on first touch (or
        when another program changed the table since our last write). Updates
        ``state['tables'][name]['applied']`` on success.
        """
        requested = _clean_curve_dict(curve)
        if requested is None:
            raise ValueError("曲线数据无效（需要 CPU/GPU 各 16 个 0–100 的值）")
        st, tb, fresh = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        context = self._config_write_context
        if context is not None and (
            not fresh or context != (classify_power(st), st.get("FAN_TableName"))
            or _sbool(st.get("FanBoostEnable"))
        ):
            self._log("供电、风扇表或强冷状态发生变化，本次曲线写入已取消。", "warn")
            return False
        if _sbool(st.get("FAN_SafetyProtect")):
            self._safety = True
            self._log("固件风扇保护生效中，已取消应用风扇曲线。", "warn")
            return False
        name = st.get("FAN_TableName")
        if not name:
            raise RuntimeError("未取到当前风扇表名")
        if self.c is None:
            raise RuntimeError("尚未连接到 GCUService")
        kind_now = classify_power(st)
        self._power_kind = kind_now
        allowed = power_allowed(kind_now, self._power_policy())
        self._gate_allowed = allowed
        if not allowed:
            self._log("当前供电未启用控制，已跳过风扇曲线写入。", "warn")
            return False

        live = _curve_duties(tb) if tb and tb.get("Name") == name else None
        if live is None:
            raise RuntimeError("未取到当前风扇曲线")

        rec = self.state["tables"].setdefault(name, {})
        cur_resp = bool(tb.get("FanControlRespective")) if isinstance(tb, dict) else False
        if not (rec.get("backup") and _owns_live_curve(rec, live)):
            # First time taking over this table, or somebody else changed the
            # curve since our last write: current curve becomes the baseline.
            # A half-written own curve after a forced reboot keeps the old backup.
            rec["backup"] = _make_backup(live, cur_resp)

        floor = _backup_curve(rec)
        target = _clamp_curve(requested, floor)
        clamped_count = sum(
            1
            for fan in ("CPU", "GPU")
            for i in range(CURVE_POINTS)
            if requested[fan][i] < floor[fan][i]
        )

        if _sbool(st.get("FanBoostEnable")):
            self._boost_change(False)

        if context is not None:
            previous_pending = rec.get("pending_write")
            rec["pending_write"] = {"before": live, "target": target}
            if not save_state(self.state, self.state_path):
                if previous_pending is not None:
                    rec["pending_write"] = previous_pending
                else:
                    rec.pop("pending_write", None)
                self._log("无法保存恢复记录，本次曲线写入已取消。", "error")
                return False

        # The EC only follows the universal fan table when split tables are
        # enabled (0x7C5 bit7). The OEM action also persists the flag in the
        # table JSON so a profile re-init by the Control Center keeps it.
        try:
            self._set_respective(name, True)
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"启用分表曲线失败（{exc}）；EC 可能不会跟随写入的曲线。", "warn")

        if not self._write_curve_verified(name, target):
            save_state(self.state, self.state_path)
            self._log(
                f"警告：{name} 回读的曲线与目标（{_curve_desc(target)}）不一致，可能被其他程序改写；曲线备份已保留。",
                "error",
            )
            return False

        rec["applied"] = {
            "CPU": list(target["CPU"]),
            "GPU": list(target["GPU"]),
            "kind": kind,
            "at": _now_iso(),
            "offset": {"CPU": 0, "GPU": 0},
        }
        rec.pop("pending_write", None)
        for legacy in ("manual", "manual_gpu", "manual_at", "released_at"):
            rec.pop(legacy, None)
        self.state["settings"]["last_percent"] = int(round(sum(target["CPU"]) / CURVE_POINTS))
        self.state["settings"]["last_gpu_percent"] = int(round(sum(target["GPU"]) / CURVE_POINTS))
        self._seen_curves[name] = {"CPU": list(target["CPU"]), "GPU": list(target["GPU"])}
        save_state(self.state, self.state_path)
        if announce:
            label = _curve_desc(target)
            extra = f"（{clamped_count} 个低于官方基准的点已抬升到基准）" if clamped_count else ""
            prefix = "目标温度基准曲线" if kind == "temp" else "自定义风扇曲线"
            self._log(
                f"{name} 已应用{prefix} {label}{extra}。EC 会平滑过渡，RPM 变化需要一些时间。"
            )
        return True

    def _apply_temp_curve(self, effective: dict, name: str, off_cpu: int, off_gpu: int) -> bool:
        ok = self._apply_curve(effective, kind="temp", source="temp", announce=False)
        if not ok:
            return False
        rec = self.state["tables"].get(name)
        if isinstance(rec, dict) and isinstance(rec.get("applied"), dict):
            rec["applied"]["kind"] = "temp"
            rec["applied"]["offset"] = {"CPU": int(off_cpu), "GPU": int(off_gpu)}
        des = self.state["desired"]
        des["table"] = name
        temp = des["temp"]
        temp["offset_cpu"] = int(off_cpu)
        temp["offset_gpu"] = int(off_gpu)
        save_state(self.state, self.state_path)

        now = time.time()
        if now - self._temp_last_log >= TEMP_LOG_INTERVAL or (off_cpu == 0 and off_gpu == 0):
            self._temp_last_log = now
            cpu_temp = _to_int((self._topic("System/CpuInfo") or {}).get("CpuTemperature"))
            g0, g1 = self._gpu_temps
            gpu_temps = [v for v in (g0, g1) if isinstance(v, int) and 0 < v <= 150]
            gpu_show = max(gpu_temps) if gpu_temps else "—"
            self._log(
                f"目标温度控制：CPU {cpu_temp if cpu_temp else '—'}°C / 目标 {temp['cpu_target']}°C，"
                f"GPU {gpu_show}°C / 目标 {temp['gpu_target']}°C；"
                f"动态偏移 CPU +{off_cpu}% / GPU +{off_gpu}%。"
            )
        return True

    def _smoothed_temp(self, fan, temp):
        """EMA-smoothed temperature plus per-poll trend for adaptive mode."""
        prev = self._temp_smooth.get(fan)
        if temp is None or temp <= 0:
            self._temp_trend[fan] = 0.0
            return None
        value = float(temp) if prev is None else (
            ADAPTIVE_SMOOTHING * float(temp) + (1.0 - ADAPTIVE_SMOOTHING) * prev
        )
        self._temp_trend[fan] = 0.0 if prev is None else value - prev
        self._temp_smooth[fan] = value
        return int(round(value))

    def _temp_control_step(self):
        """One closed-loop tick for target-temperature mode (called after poll)."""
        if not self.connected or self.c is None or self._safety:
            return
        if self._gate_allowed is not True:
            return
        des = self.state["desired"]
        temp = des.get("temp") or {}
        if not temp.get("enabled"):
            return
        st = self._status or {}
        if _sbool(st.get("FAN_SafetyProtect")):
            return
        if _sbool(st.get("FanBoostEnable")):
            # Full-speed OEM boost overrides every curve; leave it alone until
            # the user turns boost off again.
            return
        name = st.get("FAN_TableName")
        if not name:
            return
        config_mode = self._uses_configs()
        if config_mode and (self._config_context != (self._power_kind, name)
                            or self._config_outcome != "applied"):
            return
        rec = self.state["tables"].get(name)
        applied = _rec_applied(rec)
        if applied is None:
            return

        cpu_temp = _to_int((self._topic("System/CpuInfo") or {}).get("CpuTemperature"))
        if cpu_temp is not None and (cpu_temp <= 0 or cpu_temp > 150):
            cpu_temp = None
        gpu0, gpu1 = self._refresh_gpu_temps()
        gpu_valid = [v for v in (gpu0, gpu1) if isinstance(v, int) and 0 < v <= 150]
        gpu_meas = max(gpu_valid) if gpu_valid else cpu_temp

        cpu_target = _clamp_target(temp.get("cpu_target"), TEMP_CPU_DEFAULT)
        gpu_target = _clamp_target(temp.get("gpu_target"), TEMP_GPU_DEFAULT)
        old_cpu = _clamp_int(_to_int(temp.get("offset_cpu")) or 0, 0, 100)
        old_gpu = _clamp_int(_to_int(temp.get("offset_gpu")) or 0, 0, 100)
        adaptive = bool(temp.get("adaptive"))
        if adaptive:
            # One ramp-limited adjustment per allowed EC write (4s), so the
            # fans glide instead of jumping between offsets.
            if time.time() - self._temp_last_write < TEMP_WRITE_INTERVAL:
                return
            cpu_ctrl = self._smoothed_temp("CPU", cpu_temp)
            gpu_ctrl = self._smoothed_temp("GPU", gpu_meas)
            new_cpu = adaptive_next_offset(
                old_cpu, cpu_ctrl, cpu_target, self._temp_trend.get("CPU", 0.0)
            )
            new_gpu = adaptive_next_offset(
                old_gpu, gpu_ctrl, gpu_target, self._temp_trend.get("GPU", 0.0)
            )
        else:
            self._temp_smooth.clear()
            self._temp_trend.clear()
            new_cpu = temp_next_offset(old_cpu, cpu_temp, cpu_target)
            new_gpu = temp_next_offset(old_gpu, gpu_meas, gpu_target)

        floor = _backup_curve(rec)
        if floor is None:
            return
        custom = _desired_curve_for(des, name)
        base = _clamp_curve(custom, floor) if custom else floor
        fixed = des.get("fixed") or {}
        if base is not None and fixed.get("enabled"):
            base = _fixed_min_curve(base, fixed.get("percent"))
        effective = _offset_curve(base, floor, new_cpu, new_gpu)
        if effective is None:
            return

        changed_offsets = (new_cpu != old_cpu) or (new_gpu != old_gpu)
        if not config_mode or _same_curve(effective, applied):
            temp["offset_cpu"] = new_cpu
            temp["offset_gpu"] = new_gpu
        if _same_curve(effective, applied):
            if changed_offsets:
                save_state(self.state, self.state_path)
            return
        if time.time() - self._temp_last_write < TEMP_WRITE_INTERVAL:
            return

        self._temp_last_write = time.time()
        if config_mode:
            self._config_write_context = self._config_context
        try:
            if not self._apply_temp_curve(effective, name, new_cpu, new_gpu) and config_mode:
                self._config_outcome = "failed"
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"目标温度控制写入失败：{exc}", "error")
            if self.c is not None:
                self._disconnect(f"与 GCUService 的连接中断：{exc}")
            return
        finally:
            self._config_write_context = None
        # Refresh live view after a successful dynamic write.
        try:
            self._poll(emit=True)
        except (OSError, RuntimeError, ValueError) as exc:
            self._disconnect(f"与 GCUService 的连接中断：{exc}")

    def _command_apply_curve(self, cpu, gpu) -> bool:
        """Compatibility shortcut: save a curve for the active source/profile."""
        return self._command_save_curve(None, cpu, gpu)

    def _save_profile(self, source, profile_id, name, cpu, gpu):
        cpu_l = _clean_duties(cpu)
        gpu_l = _clean_duties(gpu)
        if cpu_l is None or gpu_l is None:
            self._log("自定义曲线数据无效：需要 CPU/GPU 各 16 个 0–100 的占空比。", "error")
            return None, None
        src = source if source in POWER_KEYS else self._current_source()
        des = self.state["desired"]
        sdes = _source_state(des, src)
        prof = _profile_curve(sdes["profiles"], profile_id) if profile_id else None
        if prof is None:
            pid = uuid.uuid4().hex[:8]
            prof = {
                "id": pid,
                "name": _clean_profile_name(name, f"自定义 {len(sdes['profiles']) + 1}"),
                "CPU": cpu_l,
                "GPU": gpu_l,
            }
            sdes["profiles"].append(prof)
        else:
            prof["CPU"] = cpu_l
            prof["GPU"] = gpu_l
            if name:
                prof["name"] = _clean_profile_name(name, prof.get("name"))
        sdes["profile"] = prof["id"]
        return src, prof

    def _command_save_profile(
        self, source, profile_id, name, cpu, gpu, live=None, active_name=None
    ) -> bool:
        src, prof = self._save_profile(source, profile_id, name, cpu, gpu)
        if prof is None:
            return False
        current = src == self._current_source()
        if current:
            self._materialize_source(src, live=live, active_name=active_name)
            save_state(self.state, self.state_path)
            self._log(
                f"已保存 {POWER_LABELS.get(src, src)} 挡位「{prof['name']}」"
                f"（{_curve_desc({'CPU': prof['CPU'], 'GPU': prof['GPU']})}）。"
            )
            return self._apply_desired("user")
        save_state(self.state, self.state_path)
        self._log(
            f"已保存到 {POWER_LABELS.get(src, src)} 挡位「{prof['name']}」；"
            "切换到该供电后自动应用。"
        )
        return True

    def _command_select_profile(self, source, profile_id) -> bool:
        src = source if source in POWER_KEYS else self._current_source()
        des = self.state["desired"]
        sdes = _source_state(des, src)
        prof = _profile_curve(sdes["profiles"], profile_id)
        if prof is None:
            self._log("要切换的自定义挡位不存在。", "warn")
            return False
        sdes["profile"] = profile_id
        if src == self._current_source():
            self._materialize_source(src)
            save_state(self.state, self.state_path)
            self._log(f"已切换到挡位「{prof['name']}」。")
            return self._apply_desired("user")
        save_state(self.state, self.state_path)
        self._log(
            f"已选择 {POWER_LABELS.get(src, src)} 挡位「{prof['name']}」；"
            "切换到该供电后自动应用。"
        )
        return True

    def _command_delete_profile(self, source, profile_id) -> bool:
        src = source if source in POWER_KEYS else self._current_source()
        des = self.state["desired"]
        sdes = _source_state(des, src)
        prof = _profile_curve(sdes["profiles"], profile_id)
        if prof is None:
            return False
        sdes["profiles"] = [p for p in sdes["profiles"] if p.get("id") != profile_id]
        if sdes.get("profile") == profile_id:
            sdes["profile"] = sdes["profiles"][0]["id"] if sdes["profiles"] else None
        if src == self._current_source():
            self._materialize_source(src)
            save_state(self.state, self.state_path)
            self._log(f"已删除挡位「{prof['name']}」。")
            return self._apply_desired("user")
        save_state(self.state, self.state_path)
        self._log(f"已从 {POWER_LABELS.get(src, src)} 删除挡位「{prof['name']}」。")
        return True

    def _command_rename_profile(self, source, profile_id, name) -> bool:
        src = source if source in POWER_KEYS else self._current_source()
        sdes = _source_state(self.state["desired"], src)
        prof = _profile_curve(sdes["profiles"], profile_id)
        if prof is None:
            return False
        prof["name"] = _clean_profile_name(name, prof.get("name"))
        save_state(self.state, self.state_path)
        self._log(f"挡位已重命名为「{prof['name']}」。")
        return True

    def _command_restore_source(self, source) -> bool:
        src = source if source in POWER_KEYS else self._current_source()
        des = self.state["desired"]
        sdes = _source_state(des, src)
        sdes["profile"] = None
        sdes["fixed"] = _default_fixed()
        sdes["temp"] = _default_temp()
        if src == self._current_source():
            self._materialize_source(src)
            save_state(self.state, self.state_path)
            self._log(
                f"已清除 {POWER_LABELS.get(src, src)} 的挡位选择与固定/目标温度设定"
                "，恢复原曲线；已保存的挡位仍保留。"
            )
            return self._apply_desired("user")
        save_state(self.state, self.state_path)
        self._log(f"已清除 {POWER_LABELS.get(src, src)} 的控制设定。")
        return True

    def _command_save_curve(self, table, cpu, gpu) -> bool:
        """Compatibility: inactive tables keep a per-table curve; active ones
        become the current power source's selected profile."""
        st, tb, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        active = st.get("FAN_TableName")
        table = table or active
        if not table:
            raise RuntimeError("未取到当前风扇表名")
        rec = self.state["tables"].get(table) or {}
        live = _curve_duties(tb) if (tb and tb.get("Name") == table) else None
        floor, _origin = self._floor_for_table(
            table, rec, live if table == active else None
        )
        if floor is None:
            self._log(
                f"{table_label(table)}（{table}）没有可用的官方基准曲线，"
                "未保存自定义曲线；请先切换到该模式读取一次。",
                "warn",
            )
            return False
        target = _clamp_curve({"CPU": cpu, "GPU": gpu}, floor)
        if target is None:
            self._log("自定义曲线数据无效，未保存。", "error")
            return False
        if table != active:
            self.state["desired"]["curves"][table] = target
            save_state(self.state, self.state_path)
            self._log(
                f"已保存 {table_label(table)}（{table}）的自定义曲线；"
                "切换到该模式后生效。"
            )
            return True
        return self._command_save_profile(
            self._current_source(), None, None, target["CPU"], target["GPU"],
            live=live, active_name=active,
        )

    def _restore_table_override(self, name, live, cur_resp, log_prefix="恢复原曲线") -> bool:
        """Write one table's backup back and drop its applied override."""
        rec = self.state["tables"].get(name)
        applied = _rec_applied(rec)
        if applied is None and not (rec or {}).get("pending_write"):
            return False
        bak = _backup_curve(rec)
        if bak is None:
            rec.pop("applied", None)
            rec.pop("pending_write", None)
            return False
        if _owns_live_curve(rec, live):
            self._write_curve_only(name, bak)
            if self._uses_configs():
                tb = self._read_table(name)
                readback = _curve_duties(tb) if tb and tb.get("Name") == name else None
                if not _same_curve(readback, bak):
                    self._log(f"{log_prefix}：{name} 原曲线回读不一致，已保留恢复记录。", "error")
                    return False
            self._set_respective(name, _backup_respective(rec))
            self._seen_curves[name] = {"CPU": list(bak["CPU"]), "GPU": list(bak["GPU"])}
            rec.pop("applied", None)
            rec.pop("pending_write", None)
            self._log(f"{log_prefix}：{table_label(name)}（{name}）已恢复为改动前的原曲线。")
            return True
        if live is not None:
            rec["backup"] = _make_backup(live, bool(cur_resp))
        rec.pop("applied", None)
        rec.pop("pending_write", None)
        self._log(
            f"{log_prefix}：{name} 曲线已被其他程序修改，保留现状并结束手动控制。",
            "warn",
        )
        return False

    def _command_revert_table(self, table) -> bool:
        """Restore a newly activated table that has a leftover override."""
        st, tb, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if st.get("FAN_TableName") != table:
            return False
        live = _curve_duties(tb) if tb and tb.get("Name") == table else None
        cur_resp = bool(tb.get("FanControlRespective")) if isinstance(tb, dict) else False
        ok = self._restore_table_override(table, live, cur_resp, log_prefix="切换模式")
        save_state(self.state, self.state_path)
        return ok

    def _command_clear_curve(self, table) -> bool:
        """Compatibility: inactive tables drop their per-table curve."""
        if table:
            st, _, _ = self._request_fresh(2.0)
            active = (st or {}).get("FAN_TableName")
            if table != active:
                had = self.state["desired"]["curves"].pop(table, None) is not None
                save_state(self.state, self.state_path)
                if had:
                    self._log(
                        f"已清除 {table_label(table)}（{table}）保存的自定义曲线。"
                    )
                return had
        return self._command_restore_source(self._current_source())

    def _command_fixed(self, enabled, percent, source=None) -> bool:
        """Fixed minimum duty for one power source."""
        enabled = bool(enabled)
        pct = _clamp_int(_to_int(percent) or 0, 0, 100)
        st, tb, _ = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        des = self.state["desired"]
        src = source if source in POWER_KEYS else self._current_source()
        sdes = _source_state(des, src)
        sdes["fixed"] = {"enabled": enabled, "percent": pct}

        if src != self._current_source():
            save_state(self.state, self.state_path)
            self._log(
                f"已保存到 {POWER_LABELS.get(src, src)}：固定最低转速 "
                f"{'开启' if enabled else '关闭'}（{pct}%）；切换到该供电后生效。"
            )
            return True

        fixed = des.setdefault("fixed", _default_fixed())
        was_enabled = bool(fixed.get("enabled"))
        fixed["enabled"] = enabled
        fixed["percent"] = pct
        temp = des["temp"]
        temp["offset_cpu"] = 0
        temp["offset_gpu"] = 0
        self._temp_smooth.clear()
        self._temp_trend.clear()
        des["boost"] = False
        save_state(self.state, self.state_path)
        name = st.get("FAN_TableName")
        if enabled:
            self._log(
                f"固定最低转速已开启：{pct}%。原厂/自定义曲线中低于 {pct}% 的点会抬到 {pct}%，"
                "更高的点保持原值。"
            )
        else:
            if not was_enabled:
                return True
            self._log("固定最低转速已关闭。")
        if (
            not enabled
            and not bool(temp.get("enabled"))
            and name
            and not (des.get("curves") or {}).get(name)
        ):
            live = _curve_duties(tb) if tb and tb.get("Name") == name else None
            cur_resp = bool(tb.get("FanControlRespective")) if isinstance(tb, dict) else False
            self._restore_table_override(
                name, live, cur_resp, log_prefix="关闭固定最低转速"
            )
            save_state(self.state, self.state_path)
            return True
        return self._apply_desired("user")

    def _command_set_adaptive(self, want, source=None) -> bool:
        want = bool(want)
        des = self.state["desired"]
        src = source if source in POWER_KEYS else self._current_source()
        sdes = _source_state(des, src)
        if bool(sdes["temp"].get("adaptive")) == want:
            return True
        sdes["temp"]["adaptive"] = want
        if src != self._current_source():
            save_state(self.state, self.state_path)
            self._log(
                f"已保存到 {POWER_LABELS.get(src, src)}：自适应模式"
                f"{'开启' if want else '关闭'}。"
            )
            return True
        temp = des["temp"]
        temp["adaptive"] = want
        self._temp_smooth.clear()
        self._temp_trend.clear()
        save_state(self.state, self.state_path)
        if want:
            self._log(
                "自适应模式已开启：温度采样做平滑，每次写入的升速最多 +8%、降速最多 -3%，"
                "风扇过渡更平滑，同时按目标温度闭环。"
            )
        else:
            self._log("自适应模式已关闭，目标温度控制恢复快速响应。")
        return True

    def _command_set_manual(self, pct: int, gpu_pct=None) -> bool:
        cpu = _to_int(pct)
        if cpu is None:
            return False
        gpu = cpu if gpu_pct is None else _to_int(gpu_pct)
        if gpu is None:
            return False
        cpu = _clamp_int(cpu, MIN_DUTY, MAX_DUTY)
        gpu = _clamp_int(gpu, MIN_DUTY, MAX_DUTY)
        return self._command_apply_curve([cpu] * CURVE_POINTS, [gpu] * CURVE_POINTS)

    def _command_set_temp(self, enabled: bool, cpu_target, gpu_target, source=None) -> bool:
        enabled = bool(enabled)
        ct = _clamp_target(cpu_target, TEMP_CPU_DEFAULT)
        gt = _clamp_target(gpu_target, TEMP_GPU_DEFAULT)
        st, _, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        des = self.state["desired"]
        src = source if source in POWER_KEYS else self._current_source()
        sdes = _source_state(des, src)
        target_temp = sdes["temp"]
        target_temp["cpu_target"] = ct
        target_temp["gpu_target"] = gt
        target_temp["enabled"] = enabled
        if src != self._current_source():
            target_temp["offset_cpu"] = 0
            target_temp["offset_gpu"] = 0
            save_state(self.state, self.state_path)
            self._log(
                f"已保存到 {POWER_LABELS.get(src, src)}：目标温度控制"
                f"{'开启' if enabled else '关闭'}（CPU {ct}°C / GPU {gt}°C）；"
                "切换到该供电后生效。"
            )
            return True

        temp = des["temp"]
        table_now = st.get("FAN_TableName")
        curve_here = bool((des.get("curves") or {}).get(table_now))
        was_enabled = bool(temp.get("enabled"))
        temp["cpu_target"] = ct
        temp["gpu_target"] = gt
        if enabled:
            if not was_enabled:
                temp["offset_cpu"] = 0
                temp["offset_gpu"] = 0
            self._temp_smooth.clear()
            self._temp_trend.clear()
            temp["enabled"] = True
            des["boost"] = False
            save_state(self.state, self.state_path)
            baseline = "当前供电选中的自定义挡位" if curve_here else "该模式官方基准曲线"
            self._log(
                f"目标温度控制已开启：CPU {ct}°C / GPU {gt}°C，基准={baseline}；"
                "温度达到目标时自动抬高曲线，低于目标 2°C 以上时缓慢回落。"
            )
            return self._apply_desired("user")
        temp["enabled"] = False
        temp["offset_cpu"] = 0
        temp["offset_gpu"] = 0
        self._temp_smooth.clear()
        self._temp_trend.clear()
        save_state(self.state, self.state_path)
        fixed_on = bool((des.get("fixed") or {}).get("enabled"))
        if curve_here or fixed_on:
            if curve_here:
                self._log("目标温度控制已关闭，恢复保持当前供电选中的自定义挡位。")
            else:
                self._log("目标温度控制已关闭，继续按固定最低转速运行。")
            return self._apply_desired("user")
        self._restore_manual_overrides(keep_backups=True, prefix="结束目标温度控制")
        des["boost"] = None
        des["table"] = None
        save_state(self.state, self.state_path)
        self._log("目标温度控制已关闭，已恢复原曲线。")
        return True

    def _command_boost(self, want) -> bool:
        want = bool(want)
        st, _, fresh = self._request_fresh(2.0, with_table=False)
        if not st or not fresh:
            raise RuntimeError("未收到 Fan/Status 回复")
        if _sbool(st.get("FAN_SafetyProtect")):
            self._log("固件风扇保护生效中，已取消强冷切换。", "warn")
            return False
        if not self._boost_change(want):
            return False
        self._config_context = self._config_outcome = None
        return want or self._apply_desired("boost")

    def _apply_config_for_source(self, source) -> bool:
        st, tb, fresh = self._request_fresh(2.5)
        if not fresh or not st:
            self._config_context = (source, (self._status or {}).get("FAN_TableName"))
            self._config_outcome = "failed"
            return False
        if classify_power(st) != source:
            return True
        return self._apply_config_state(st, tb)

    def _apply_config_state(self, st, tb) -> bool:
        source = classify_power(st)
        name = st.get("FAN_TableName")
        self._power_kind = source
        self._safety = _sbool(st.get("FAN_SafetyProtect"))
        self._gate_allowed = power_allowed(source, self._power_policy())
        self._config_context = (source, name)
        self._config_outcome = "pending"
        if source in POWER_KEYS:
            self._materialize_source(source, active_name=name)
        self._temp_smooth.clear()
        self._temp_trend.clear()
        if self._safety or _sbool(st.get("FanBoostEnable")):
            return False
        live = _curve_duties(tb) if tb and tb.get("Name") == name else None
        if live is None:
            self._config_outcome = "failed"
            return False

        rec = self.state["tables"].get(name) or {}
        applied = _rec_applied(rec)
        if not self._gate_allowed or not _desired_active(self.state["desired"]):
            if _has_override(rec):
                if source not in POWER_KEYS:
                    return False
                self._restore_table_override(name, live, _sbool(tb.get("FanControlRespective")),
                                             log_prefix="跟随控制台")
                save_state(self.state, self.state_path)
                if _has_override(rec):
                    self._config_outcome = "failed"
                    return False
            self._config_outcome = "auto"
            return True

        floor = live
        if _owns_live_curve(rec, live):
            floor = _backup_curve(rec) or live
        des = self.state["desired"]
        custom = _desired_curve_for(des, name)
        target = _clamp_curve(custom, floor) if custom else floor
        if des["fixed"]["enabled"]:
            target = _fixed_min_curve(target, des["fixed"]["percent"])

        verified = not rec.get("pending_write") and _same_curve(live, target) and _same_curve(applied, target) and _sbool(
            tb.get("FanControlRespective")
        )
        if not verified:
            self._config_write_context = (source, name)
            try:
                verified = self._apply_curve(target, "temp" if des["temp"]["enabled"] else "curve",
                                             "config", announce=True)
            finally:
                self._config_write_context = None
        self._config_outcome = "applied" if verified else "failed"
        return bool(verified)

    def _apply_desired(self, source: str = "user") -> bool:
        st, tb, fresh = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if self._uses_configs():
            if not fresh:
                self._config_context = (classify_power(st), st.get("FAN_TableName"))
                self._config_outcome = "failed"
                return False
            return self._apply_config_state(st, tb)
        if _sbool(st.get("FAN_SafetyProtect")):
            self._safety = True
            self._log("固件风扇保护生效中，未应用风扇设定。", "warn")
            return False
        name = st.get("FAN_TableName")
        if not name:
            raise RuntimeError("未取到当前风扇表名")
        kind = classify_power(st)
        self._power_kind = kind
        policy = self._power_policy()
        allowed = power_allowed(kind, policy)
        self._gate_allowed = allowed
        if not allowed:
            self._pause_overrides("gate")
            self._log_pending_note()
            return False

        des = self.state["desired"]
        temp = des["temp"]
        temp_on = bool(temp.get("enabled"))
        curve_des = _desired_curve_for(des, name)
        fixed = des.get("fixed") or {}
        fixed_on = bool(fixed.get("enabled"))
        rec = self.state["tables"].get(name) or {}
        live = _curve_duties(tb) if tb and tb.get("Name") == name else None
        applied_here = _rec_applied(rec)
        floor = (_backup_curve(rec) or live) if applied_here is not None else live
        base = _clamp_curve(curve_des, floor) if curve_des else floor
        if base is not None and fixed_on:
            base = _fixed_min_curve(base, fixed.get("percent"))
        target = None
        kind_applied = "curve"
        if temp_on:
            if base is not None:
                target = _offset_curve(
                    base, floor,
                    _to_int(temp.get("offset_cpu")) or 0,
                    _to_int(temp.get("offset_gpu")) or 0,
                )
                kind_applied = "temp"
        elif base is not None and (curve_des is not None or fixed_on):
            target = base
            kind_applied = "curve"

        if target is None:
            rec_now = self.state["tables"].get(name) or {}
            applied = _rec_applied(rec_now)
            if applied is not None and live is not None and (
                _same_curve(live, applied) or _partially_matched(live, applied)
            ):
                self._restore_table_override(
                    name, live, bool(tb.get("FanControlRespective")) if tb else False,
                    log_prefix="切换供电",
                )
                save_state(self.state, self.state_path)
            return True

        if target is not None:
            applied = _rec_applied(self.state["tables"].get(name) or {})
            already = (
                applied is not None
                and _same_curve(applied, target)
                and live is not None
                and _same_curve(live, target)
            )
            if not already:
                old_table = des.get("table")
                if old_table and old_table != name:
                    self._log(f"当前设定跟随风扇表切换：{old_table} → {name}。")
                if not self._apply_curve(target, kind_applied, source, announce=True):
                    return False
            des["table"] = name

        if des.get("boost") is not None:
            cur = _sbool((self._status or {}).get("FanBoostEnable"))
            if cur != bool(des.get("boost")):
                self._boost_change(bool(des.get("boost")))
        save_state(self.state, self.state_path)
        return True

    def _restore_original(self) -> bool:
        """Restore the active mode's pre-change curve and forget its custom curve.

        Other modes keep their saved curves; use ``_restore_all`` for a global
        reset. Only the active table is written (inactive tables are never
        pushed to the OEM service in advance).
        """
        st, tb, _ = self._request_fresh(2.0)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if _sbool(st.get("FAN_SafetyProtect")):
            self._log("固件风扇保护生效中，已取消还原。", "warn")
            return False
        name = st.get("FAN_TableName")
        if not name:
            raise RuntimeError("未取到当前风扇表名")
        des = self.state["desired"]
        rec = self.state["tables"].get(name)
        src = self._current_source()
        if (
            not any(_source_state(des, k)["profiles"] for k in POWER_KEYS)
            and des.get("curves")
        ):
            des["sources"] = _sources_from_legacy(des)
        sdes = _source_state(des, src)
        had_curve = sdes.get("profile") is not None
        sdes["profile"] = None
        sdes["fixed"] = _default_fixed()
        sdes["temp"] = _default_temp()
        des["curves"] = {}
        had_applied = _rec_applied(rec) is not None
        has_backup = _backup_curve(rec) is not None
        if not had_curve and not had_applied and not has_backup:
            self._log(
                f"{table_label(name)}（{name}）没有原曲线备份或自定义曲线，未做修改。",
                "warn",
            )
            return False
        if _sbool(st.get("FanBoostEnable")):
            self._boost_change(False)
        live = _curve_duties(tb) if tb and tb.get("Name") == name else None
        cur_resp = bool(tb.get("FanControlRespective")) if isinstance(tb, dict) else False
        self._restore_table_override(name, live, cur_resp)
        temp = des["temp"]
        temp["enabled"] = False
        temp["offset_cpu"] = 0
        temp["offset_gpu"] = 0
        fixed = des.get("fixed") or {}
        fixed["enabled"] = False
        self._temp_smooth.clear()
        self._temp_trend.clear()
        rec = self.state["tables"].get(name)
        if isinstance(rec, dict) and _rec_applied(rec) is None:
            self.state["tables"].pop(name, None)
        self._boost_prev = None
        save_state(self.state, self.state_path)
        self._log(
            f"{table_label(name)}（{name}）已恢复为改动前的原曲线（强冷保持关闭）；"
            "已清除当前模式的自定义曲线与目标温度设定，其它模式保存的曲线保留。"
        )
        return True

    def _restore_all(self) -> bool:
        """Restore every overridden table; keep saved profiles but deselect them."""
        st, _, fresh = self._request_fresh(2.0)
        if not st or not fresh:
            raise RuntimeError("未收到 Fan/Status 回复")
        if _sbool(st.get("FAN_SafetyProtect")):
            self._log("固件风扇保护生效中，已取消还原。", "warn")
            return False
        if _sbool(st.get("FanBoostEnable")) and not self._boost_change(False):
            return False
        self._restore_manual_overrides(keep_backups=False, prefix="恢复全部模式")
        for n in list(self.state["tables"]):
            if not _has_override(self.state["tables"][n]):
                self.state["tables"].pop(n, None)
        self._boost_prev = None
        des = self.state["desired"]
        for src in POWER_KEYS:
            sdes = _source_state(des, src)
            sdes["profile"] = None
            if "active" in sdes:
                sdes["active"] = None
            sdes["fixed"] = _default_fixed()
            sdes["temp"] = _default_temp()
        des["curves"] = {}
        des["temp"] = _default_temp()
        des["fixed"] = _default_fixed()
        des["table"] = None
        des["boost"] = None
        self._config_context = self._config_outcome = None
        if not save_state(self.state, self.state_path):
            self._log("保存全部配置的还原状态失败。", "error")
            return False
        if any(_has_override(rec) for rec in self.state["tables"].values()):
            self._log("部分风扇表未能确认还原，已保留备份和恢复记录。", "warn")
            return False
        self._log(
            "已恢复全部模式的改动前原曲线，并清除三个供电的挡位选择与目标温度设定；"
            "已保存的挡位仍保留。"
        )
        return True

    def _restore_oem(self) -> bool:
        st, tb, fresh = self._request_fresh(2.5)
        if not st:
            raise RuntimeError("未收到 Fan/Status 回复")
        if not fresh:
            self._log("未读到实时风扇表，已取消恢复 OEM 默认曲线。", "warn")
            return False
        if _sbool(st.get("FAN_SafetyProtect")):
            self._log("固件风扇保护生效中，已取消还原。", "warn")
            return False
        name = st.get("FAN_TableName")
        if not name:
            raise RuntimeError("未取到当前风扇表名")
        if _sbool(st.get("FanBoostEnable")) and not self._boost_change(False):
            return False
        source = classify_power(st)
        if source not in POWER_KEYS:
            self._log("当前供电未知，已取消恢复 OEM 默认曲线。", "warn")
            return False
        c = self.c
        if c is None:
            raise RuntimeError("尚未连接到 GCUService")
        c.publish(fc.FAN_CONTROL, {"Action": "RESTORE_FAN_SPEED_CURVE_SETTING", "Name": name})
        time.sleep(1.0)
        tb2 = self._read_table(name, 3.0)
        if self._uses_configs():
            curve = _curve_duties(tb2) if tb2 and tb2.get("Name") == name else None
            self._config_context = (source, name)
            if curve is None:
                self._config_outcome = "failed"
                self._log("未能确认 OEM 默认曲线，已保留原备份和配置选择。", "error")
                return False
            sdes = _source_state(self.state["desired"], source)
            sdes.update(active=None, profile=None, fixed=_default_fixed(), temp=_default_temp())
            self.state["tables"].pop(name, None)
            self._materialize_source(source, active_name=name)
            self._config_outcome = "auto"
            if not save_state(self.state, self.state_path):
                self._log("已恢复当前表，保存配置选择失败。", "error")
                return False
            self._log(f"{name} 已通过原厂服务恢复默认曲线。当前供电已设为跟随控制台。")
            return True
        try:
            restored_resp = bool(tb2.get("FanControlRespective")) if isinstance(tb2, dict) else False
            self._set_respective(name, restored_resp)
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"恢复分表开关失败（{exc}）。", "warn")

        # Restore any inactive tables we still hold an override on.
        tables = self.state["tables"]
        for n in [n for n, r in tables.items() if n != name and _rec_applied(r) is not None]:
            rec = tables[n]
            bak = _backup_curve(rec)
            try:
                if bak is not None:
                    self._write_curve_only(n, bak)
                    self._set_respective(n, _backup_respective(rec))
                    self._seen_curves[n] = {"CPU": list(bak["CPU"]), "GPU": list(bak["GPU"])}
            except (OSError, RuntimeError, ValueError) as exc:
                self._log(f"OEM 还原：{n} 恢复备份失败（{exc}）。", "warn")
            tables.pop(n, None)
        tables.pop(name, None)
        for n in list(tables):
            if _rec_applied(tables[n]) is None:
                tables.pop(n, None)
        self._boost_prev = None
        des = self.state["desired"]
        des["curves"].pop(name, None)
        temp = des["temp"]
        temp["enabled"] = False
        temp["offset_cpu"] = 0
        temp["offset_gpu"] = 0
        fixed = des.get("fixed") or {}
        fixed["enabled"] = False
        self._temp_smooth.clear()
        self._temp_trend.clear()
        des["boost"] = None
        des["table"] = name
        if tb2 and tb2.get("Name") == name:
            curve = _curve_duties(tb2)
            if curve:
                self._seen_curves[name] = curve
        save_state(self.state, self.state_path)
        self._log(f"{name} 已调用原厂服务恢复 OEM 默认风扇曲线，强冷保持关闭；自定义曲线与目标温度设定已清除。")
        return True

    # --------------------------------------------------------------- evaluate

    def _restore_boost_baseline(self, prefix: str):
        if self._boost_prev is None:
            return
        try:
            st, _, fresh = self._request_fresh(1.5)
            if not fresh or not st or _sbool(st.get("FAN_SafetyProtect")):
                return
            cur = _sbool((st or self._status or {}).get("FanBoostEnable"))
            if cur != self._boost_prev:
                ok = self._set_boost_raw(bool(self._boost_prev))
                self._last_boost = bool(self._boost_prev)
                if ok:
                    self._log(f"{prefix}：强冷已恢复为{'开启' if self._boost_prev else '关闭'}。")
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"{prefix}：恢复强冷状态失败（{exc}）。", "warn")

    def _restore_manual_overrides(self, keep_backups: bool, prefix: str):
        """Restore every table with an applied override to its curve backup.

        Inactive tables are written first; the active table's final curve is
        written last so the EC ends up holding the active table's curve."""
        tables = self.state["tables"]
        names = [n for n, r in tables.items() if _has_override(r)]
        if not names:
            return
        st = tb = None
        fresh = False
        try:
            st, tb, fresh = self._request_fresh(2.0)
        except (OSError, RuntimeError, ValueError) as exc:
            self._log(f"{prefix}：无法读取当前状态（{exc}）。", "warn")
        active_name = (st or {}).get("FAN_TableName")
        active_curve = _curve_duties(tb) if tb and tb.get("Name") == active_name else None
        if self._uses_configs() and (not fresh or active_curve is None
                                     or _sbool(st.get("FAN_SafetyProtect"))):
            self._log(f"{prefix}：当前无法安全确认风扇表，已保留恢复记录。", "warn")
            return
        orig_resp = {n: _backup_respective(tables.get(n)) for n in names}

        wrote_inactive = False
        for n in names:
            if n == active_name:
                continue
            rec = tables.get(n)
            bak = _backup_curve(rec)
            if bak is None:
                rec.pop("applied", None)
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
            rec.pop("applied", None)
            rec.pop("pending_write", None)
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
        if _has_override(rec):
            bak = _backup_curve(rec)
            if (
                bak is not None
                and _owns_live_curve(rec, active_curve)
            ):
                final_active = bak
                active_pop_after = True
            else:
                if active_curve is not None:
                    rec["backup"] = _make_backup(active_curve, orig_resp.get(active_name, False))
                rec.pop("applied", None)
                rec.pop("pending_write", None)
                rec.pop("manual", None)
                rec.pop("manual_gpu", None)
                if keep_backups:
                    rec["released_at"] = _now_iso()
                else:
                    tables.pop(active_name, None)
                self._log(
                    f"{prefix}：{active_name} 曲线已被其他程序修改，保留现状并结束手动控制。",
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
                if active_pop_after and rec is not None:
                    rec.pop("applied", None)
                    rec.pop("pending_write", None)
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
        save_state(self.state, self.state_path)

    def _pause_overrides(self, source: str = "gate"):
        self._restore_manual_overrides(keep_backups=True, prefix="暂停")
        self._restore_boost_baseline("暂停")
        temp = self.state["desired"].get("temp") or {}
        temp["offset_cpu"] = 0
        temp["offset_gpu"] = 0
        save_state(self.state, self.state_path)

    def _evaluate(self, first: bool = False):
        st = self._status or {}
        tb = self._table or {}
        name = st.get("FAN_TableName")
        if not name:
            return
        if self._uses_configs():
            self._evaluate_config(st, tb, first)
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

        # ---- power source / policy gate
        kind = classify_power(st)
        self._power_kind = kind
        policy = self._power_policy()
        allowed = power_allowed(kind, policy)
        prev_allowed = self._gate_allowed
        self._gate_allowed = allowed
        des = self.state["desired"]
        old_source = des.get("source")
        source_changed = kind in POWER_KEYS and kind != old_source
        if source_changed:
            live_now = _curve_duties(tb) if tb and tb.get("Name") == name else None
            self._materialize_source(kind, live=live_now, active_name=name)
            if not first:
                old = old_source
                self._log(
                    f"供电切换：{POWER_LABELS.get(old, old or '未知')} → "
                    f"{POWER_LABELS.get(kind, kind)}，已载入该供电的独立设定。"
                )
            save_state(self.state, self.state_path)
        table_also_changed = (
            self._last_table is not None and name != self._last_table
        )
        if not first and source_changed:
            if allowed and not safety:
                if not table_also_changed and (
                    self._source_has_policy(kind) or des.get("boost") is not None
                ):
                    self.cmds.put(("_apply_desired", "power"))
            elif not allowed:
                self.cmds.put(("_pause", "power"))
        elif not first and prev_allowed is not None and allowed != prev_allowed:
            if allowed:
                self._log(f"检测到{POWER_LABELS.get(kind, '允许的供电')}：恢复已保存的风扇设定。")
                if not safety:
                    self.cmds.put(("_apply_desired", "power"))
            else:
                self._log(
                    f"已离开受控供电（当前为{POWER_LABELS.get(kind, kind)}）："
                    "暂停控制并恢复原厂/原曲线与强冷状态。",
                    "warn",
                )
                self.cmds.put(("_pause", "power"))

        # ---- profile / table switch
        if not first and self._last_table is not None and name != self._last_table:
            old = self._last_table
            self._log(
                f"操作模式切换：{table_label(old)}（{old}）→ {table_label(name)}"
                f"（{name} / {st.get('ProfileName') or '—'}）。"
            )
            des = self.state["desired"]
            temp = des.get("temp") or {}
            des["table"] = name
            if temp.get("offset_cpu") or temp.get("offset_gpu"):
                temp["offset_cpu"] = 0
                temp["offset_gpu"] = 0
            self._temp_smooth.clear()
            self._temp_trend.clear()
            save_state(self.state, self.state_path)
            rec = self.state["tables"].get(name) or {}
            has_curve = _desired_curve_for(des, name) is not None
            temp_on = bool(temp.get("enabled"))
            fixed_on = bool((des.get("fixed") or {}).get("enabled"))
            if allowed and not safety:
                if has_curve or temp_on or fixed_on:
                    if temp_on:
                        what = "目标温度控制"
                    elif has_curve:
                        what = "已保存的自定义曲线"
                    else:
                        what = "固定最低转速"
                    self._log(f"将把{what}应用到 {table_label(name)}（{name}）。")
                    self.cmds.put(("_apply_desired", "switch"))
                elif _rec_applied(rec) is not None:
                    # Leftover override from an earlier session without a
                    # saved curve: give the OEM curve back on activation.
                    self.cmds.put(("_revert_table", name))
                else:
                    self._log(
                        f"{table_label(name)}（{name}）没有保存的自定义曲线，"
                        "保持该模式的原厂曲线。"
                    )
            elif has_curve or temp_on or fixed_on:
                self._log(
                    f"{table_label(name)}（{name}）：当前供电未启用控制，设定保持待应用。"
                )
        self._last_table = name

        # ---- boost changed by somebody else
        if not first and self._last_boost is not None and boost != self._last_boost:
            self._log(f"检测到强冷状态被外部改变：{'开启' if boost else '关闭'}。", "warn")
            rec = self.state["tables"].get(name)
            des = self.state["desired"]
            dirty = False
            if boost:
                applied = _rec_applied(rec)
                if applied is not None and rec is not None:
                    bak = _backup_curve(rec)
                    orig_resp = _backup_respective(rec)
                    if bak is not None and not safety:
                        try:
                            self._write_curve_only(name, bak)
                            self._log(
                                "外部强冷已接管：结束手动控制，并把该表曲线还原为原设置（强冷保持开启）。",
                                "warn",
                            )
                        except (OSError, RuntimeError, ValueError) as exc:
                            self._log(f"结束手动控制时写入原曲线失败：{exc}", "error")
                    try:
                        self._set_respective(name, orig_resp)
                    except (OSError, RuntimeError, ValueError) as exc:
                        self._log(f"结束手动控制时恢复分表开关失败：{exc}", "warn")
                    rec.pop("applied", None)
                    rec.pop("manual", None)
                    rec.pop("manual_gpu", None)
                    dirty = True
                temp = des["temp"]
                fixed = des.get("fixed") or {}
                changed = (
                    des["curves"].pop(name, None) is not None
                    or temp.get("enabled")
                    or fixed.get("enabled")
                )
                if changed:
                    temp["enabled"] = False
                    temp["offset_cpu"] = 0
                    temp["offset_gpu"] = 0
                    fixed["enabled"] = False
                    self._temp_smooth.clear()
                    self._temp_trend.clear()
                    des["table"] = name
                    dirty = True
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
        applied = _rec_applied(rec) if rec else None
        prev = self._seen_curves.get(name)
        if prev is not None and not _same_curve(prev, curve):
            if applied is not None and not _same_curve(curve, applied):
                if self.state["settings"].get("auto_reapply") and not boost and not safety and allowed:
                    self._log(
                        f"{name} 曲线被外部修改，按“自动重新固定”设置重新应用当前策略。",
                        "warn",
                    )
                    self.cmds.put(("_apply_desired", "auto"))
                else:
                    orig_resp = _backup_respective(rec)
                    rec["backup"] = _make_backup(curve, orig_resp)
                    rec.pop("applied", None)
                    rec.pop("manual", None)
                    rec.pop("manual_gpu", None)
                    temp = des["temp"]
                    fixed = des.get("fixed") or {}
                    changed = (
                        des["curves"].pop(name, None) is not None
                        or temp.get("enabled")
                        or fixed.get("enabled")
                    )
                    if changed:
                        temp["enabled"] = False
                        temp["offset_cpu"] = 0
                        temp["offset_gpu"] = 0
                        fixed["enabled"] = False
                        self._temp_smooth.clear()
                        self._temp_trend.clear()
                        des["table"] = name
                    try:
                        self._set_respective(name, orig_resp)
                    except (OSError, RuntimeError, ValueError) as exc:
                        self._log(f"让位时恢复分表开关失败：{exc}", "warn")
                    save_state(self.state, self.state_path)
                    self._log(
                        f"{name} 曲线被电竞控制台或其他程序修改：已结束手动控制并让位，"
                        "以新曲线作为官方基准。",
                        "warn",
                    )
        self._seen_curves[name] = {"CPU": list(curve["CPU"]), "GPU": list(curve["GPU"])}

        if _desired_active(des) and des.get("table") != name:
            des["table"] = name
            save_state(self.state, self.state_path)

    def _evaluate_config(self, st, tb, first):
        source = classify_power(st)
        name = st["FAN_TableName"]
        safety = _sbool(st.get("FAN_SafetyProtect"))
        boost = _sbool(st.get("FanBoostEnable"))
        allowed = power_allowed(source, self._power_policy())
        changed = (source, name) != (self._power_kind, self._last_table)
        resumed = (self._safety and not safety) or (self._last_boost is True and not boost)
        if changed and not first:
            self._log(f"当前供电与风扇表：{POWER_LABELS.get(source, source)} · {table_label(name)}。")
        if self._safety != safety:
            self._log("固件风扇保护已启动。" if safety else "固件风扇保护已解除。", "warn" if safety else "info")
        if self._last_boost is not None and self._last_boost != boost:
            self._log("原厂强冷已启动。" if boost else "原厂强冷已关闭。")

        needs_apply = changed or resumed or allowed != self._gate_allowed
        self._power_kind, self._last_table = source, name
        self._safety, self._last_boost, self._gate_allowed = safety, boost, allowed
        if needs_apply:
            if self._config_context != (source, name) or resumed:
                self._config_context = self._config_outcome = None
            if not first and not safety and not boost:
                transition = "switch" if changed else "resume"
                self.cmds.put(("_apply_desired", transition))
            return
        if first or safety or boost:
            return

        live = _curve_duties(tb) if tb and tb.get("Name") == name else None
        rec = self.state["tables"].get(name) or {}
        applied = _rec_applied(rec)
        if (self._config_context == (source, name) and self._config_outcome == "applied"
                and live is not None and applied is not None and not _same_curve(live, applied)):
            if self.state["settings"]["auto_reapply"] and allowed:
                self._config_outcome = "pending"
                self.cmds.put(("_apply_desired", "auto"))
                self._log("风扇曲线已被外部修改，正在重新应用已选配置。", "warn")
            else:
                rec["backup"] = _make_backup(live, _sbool(tb.get("FanControlRespective")))
                rec.pop("applied", None)
                self._config_outcome = "yielded"
                save_state(self.state, self.state_path)
                self._log("风扇曲线已被外部修改，本工具已让位。", "warn")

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
        has_applied = any(_has_override(r) for r in self.state["tables"].values())
        if not has_applied and self._boost_prev is None:
            return
        self._restore_manual_overrides(keep_backups=False, prefix="退出还原")
        self._restore_boost_baseline("退出还原")
        temp = self.state["desired"].get("temp") or {}
        temp["offset_cpu"] = 0
        temp["offset_gpu"] = 0
        save_state(self.state, self.state_path)
