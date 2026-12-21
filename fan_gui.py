#!/usr/bin/env python3
"""MechrevoFanGUI — GUI fan control for MECHREVO Yilong 15 Pro (GM5HG7A).

Uses the OEM GCUService local MQTT interface (same action set the OEM Control
Center uses). No direct EC access, no administrator rights required.

Options
  * custom 16-point CPU/GPU fan curves with visual editor; every point is
    clamped to at least the official baseline curve
  * target-temperature closed-loop control (CPU / GPU targets)
  * per-power-source policy (round jack / Type-C / battery)
  * tray / background running (close button hides to tray; tray menu exits)
  * silent autostart at logon (self-cleaning VBS + HKCU Run backup)
  * remembered settings across restarts / profile switches
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox
from tkinter import simpledialog
from tkinter import ttk

import fan_tray
from fan_core import (
    CURVE_POINTS,
    MODE_TABLE_SLOTS,
    POWER_KEYS,
    TABLE_META,
    FanEngine,
    MAX_DUTY,
    MIN_DUTY,
    TEMP_CPU_DEFAULT,
    TEMP_GPU_DEFAULT,
    TEMP_MAX,
    TEMP_MIN,
    load_state,
    table_label,
    table_short_label,
)
from fan_tray import TrayIcon

APP_TITLE = "机械革命风扇控制"
MUTEX_NAME = "Local\\MechrevoFanGUI.singleton"
ERROR_ALREADY_EXISTS = 183
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "MechrevoFanGUI"
STARTUP_LAUNCHER_NAME = "MechrevoFanGUI.vbs"
STARTUP_LEGACY_SHORTCUT_NAME = "MechrevoFanGUI.lnk"
AUTOSTART_MARKER_NAME = "autostart.on"
UI_PUMP_MS = 200
HIDDEN_PUMP_MS = 500

BG = "#0b1016"
CARD = "#151c25"
CARD_DARK = "#080c11"
BORDER = "#293646"
TEXT = "#e9f2fa"
MUTED = "#8c9bad"
ACCENT = "#46d3e6"
ACCENT_DIM = "#2a8c99"
GOOD = "#4ade80"
WARN = "#f5b942"
BAD = "#ff7a7a"
FLOOR_COLOR = "#5b89a3"
SOURCE_LABELS = {"ac": "240W", "type_c": "PD 100W", "battery": "电池"}
SOURCE_HINTS = {
    "ac": "圆口 240W",
    "type_c": "PD 100W",
    "battery": "电池",
}


def _resource(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def _acquire_single_instance():
    """Return (handle, already_running)."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return None, False
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None, True
        return handle, False
    except Exception:
        return None, False


# ------------------------------------------------------------- autostart

def _autostart_exe_path():
    if getattr(sys, "frozen", False):
        return sys.executable
    exe = Path(__file__).resolve().parent / "MechrevoFanGUI.exe"
    return str(exe) if exe.exists() else None


def _startup_dir():
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return (
        Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        / "Startup"
    )


def startup_launcher_path():
    return _startup_dir() / STARTUP_LAUNCHER_NAME


def legacy_startup_shortcut_path():
    return _startup_dir() / STARTUP_LEGACY_SHORTCUT_NAME


def autostart_marker_path():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MechrevoFanGUI"
    return base / AUTOSTART_MARKER_NAME


def autostart_command():
    wscript = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "wscript.exe"
    launcher = startup_launcher_path()
    return f'"{wscript}" //B //Nologo "{launcher}"'


def _vbs_quote(value: str) -> str:
    return str(value).replace('"', '""')


def _build_autostart_vbs(exe: str, marker: str) -> str:
    """Self-cleaning launcher: missing exe/marker removes itself and Run entry."""
    return (
        'Option Explicit\r\n'
        'On Error Resume Next\r\n'
        'Dim fso, sh, exe, marker, runKey, cmd\r\n'
        'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
        'Set sh = CreateObject("WScript.Shell")\r\n'
        f'exe = "{_vbs_quote(exe)}"\r\n'
        f'marker = "{_vbs_quote(marker)}"\r\n'
        'runKey = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\MechrevoFanGUI"\r\n'
        'If fso.FileExists(exe) And fso.FileExists(marker) Then\r\n'
        '    cmd = """" & exe & """ --background"\r\n'
        '    sh.Run cmd, 1, False\r\n'
        'Else\r\n'
        '    sh.RegDelete runKey\r\n'
        '    fso.DeleteFile marker, True\r\n'
        '    fso.DeleteFile WScript.ScriptFullName, True\r\n'
        'End If\r\n'
    )


def autostart_is_enabled() -> bool:
    return startup_launcher_path().exists() and autostart_marker_path().exists()


def _delete_autostart_run_value(errors: list):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass
    except OSError as exc:
        errors.append(f"注册表：{exc}")


def autostart_set(enabled: bool):
    """Enable/disable autostart via self-cleaning VBS + HKCU Run backup."""
    import winreg
    if enabled:
        exe = _autostart_exe_path()
        if not exe:
            return False, "未找到 MechrevoFanGUI.exe，无法设置自启动"
        marker = autostart_marker_path()
        launcher = startup_launcher_path()
        errors = []
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(exe + "\n", encoding="utf-8")
            launcher.parent.mkdir(parents=True, exist_ok=True)
            # UTF-16 with BOM keeps non-ASCII user paths readable by WSH.
            launcher.write_text(
                _build_autostart_vbs(exe, str(marker)), encoding="utf-16", newline=""
            )
        except OSError as exc:
            errors.append(f"启动器：{exc}")
            return False, "; ".join(errors)

        try:
            legacy_startup_shortcut_path().unlink(missing_ok=True)
        except OSError:
            pass

        ok_run = False
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
            ok_run = True
        except OSError as exc:
            errors.append(f"注册表：{exc}")
        if ok_run:
            return True, f"启动文件夹 + 注册表（{autostart_command()}）"
        return True, f"启动文件夹（注册表写入失败：{'; '.join(errors)}）"

    errors = []
    _delete_autostart_run_value(errors)
    for path in (startup_launcher_path(), legacy_startup_shortcut_path(), autostart_marker_path()):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            errors.append(f"{path.name}：{exc}")
    if errors:
        return False, "; ".join(errors)
    return True, ""


# ------------------------------------------------------------- widgets

class FanSlider(tk.Canvas):
    """Small dark-canvas slider with a visible thumb and integer values."""

    def __init__(self, master, lo: int, hi: int, value: int = 50, command=None, height: int = 30, **kw):
        super().__init__(master, height=height, bg=CARD, highlightthickness=0, bd=0, **kw)
        self.lo = int(lo)
        self.hi = int(hi)
        self.value = int(max(self.lo, min(self.hi, value)))
        self.command = command
        self.enabled = True
        self._dragging = False
        self._knob_r = 8
        self._track_w = 5
        self.configure(takefocus=1, cursor="hand2")
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Left>", lambda e: self._step(-1))
        self.bind("<Right>", lambda e: self._step(1))
        self.bind("<Home>", lambda e: self._user_set(self.lo))
        self.bind("<End>", lambda e: self._user_set(self.hi))

    def _geometry(self):
        pad = self._knob_r + 4
        w = max(2 * pad + 2, self.winfo_width())
        return pad, w - pad

    def _draw(self):
        self.delete("all")
        h = max(1, self.winfo_height())
        x0, x1 = self._geometry()
        y = h / 2
        self.create_line(x0, y, x1, y, fill="#2b3745", width=self._track_w, capstyle=tk.ROUND)
        frac = (self.value - self.lo) / float(max(1, self.hi - self.lo))
        kx = x0 + (x1 - x0) * max(0.0, min(1.0, frac))
        fill = ACCENT if self.enabled else "#3a4858"
        self.create_line(x0, y, kx, y, fill=fill, width=self._track_w, capstyle=tk.ROUND)
        r = self._knob_r
        self.create_oval(
            kx - r, y - r, kx + r, y + r,
            fill="#eef3f8" if self.enabled else "#5a6673",
            outline=ACCENT if self.enabled else "#3a4654", width=2,
        )

    def set(self, value, invoke: bool = False):
        v = max(self.lo, min(self.hi, int(round(float(value)))))
        if v != self.value:
            self.value = v
            self._draw()
            if invoke and self.command:
                self.command(v)

    def get(self) -> int:
        return self.value

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)
        try:
            self.configure(cursor="hand2" if self.enabled else "arrow")
        except tk.TclError:
            pass
        self._draw()

    def _value_at(self, x: float) -> int:
        x0, x1 = self._geometry()
        frac = (x - x0) / float(max(1, x1 - x0))
        frac = max(0.0, min(1.0, frac))
        return int(round(self.lo + frac * (self.hi - self.lo)))

    def _press(self, event):
        if not self.enabled:
            return
        self.focus_set()
        self._dragging = True
        self._user_set(self._value_at(event.x))

    def _drag(self, event):
        if not self.enabled or not self._dragging:
            return
        self._user_set(self._value_at(event.x))

    def _release(self, event):
        self._dragging = False

    def _step(self, delta: int):
        if not self.enabled:
            return
        self._user_set(self.value + delta)

    def _user_set(self, value: int):
        if not self.enabled:
            return
        v = max(self.lo, min(self.hi, int(value)))
        if v != self.value:
            self.value = v
            self._draw()
            if self.command:
                self.command(v)


class CurveEditor(tk.Canvas):
    """Interactive 16-point duty curve editor with a dashed official floor."""

    def __init__(self, master, axis_font, scale: float = 1.0, detail_cb=None, height: int = 230):
        super().__init__(
            master, height=height, bg=CARD_DARK, highlightthickness=1,
            highlightbackground=BORDER, bd=0, takefocus=1, cursor="hand2",
        )
        self.axis_font = axis_font
        self.scale = max(1.0, float(scale))
        self.detail_cb = detail_cb
        self.n = 10
        self.floor = [0] * CURVE_POINTS
        self.values = [0] * CURVE_POINTS
        self.actual = None
        self.labels = ["-"] * CURVE_POINTS
        self.active_idx = 0
        self.dragging = None
        self.enabled = True
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Left>", lambda e: self._move_active(-1))
        self.bind("<Right>", lambda e: self._move_active(1))
        self.bind("<Up>", lambda e: self._nudge(1))
        self.bind("<Down>", lambda e: self._nudge(-1))

    def _sp(self, n: int) -> int:
        return int(round(n * self.scale))

    def _geom(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 1:
            w = self.winfo_reqwidth()
        if h <= 1:
            h = self._sp(230)
        return w, h, self._sp(36), self._sp(12), self._sp(12), self._sp(26)

    def _x(self, i: int, w: int, left: int, right: int) -> float:
        return left + (w - left - right) * (i / float(max(1, self.n - 1)))

    def _y(self, v: int, h: int, top: int, bottom: int) -> float:
        return top + (h - top - bottom) * (1.0 - max(0.0, min(100.0, float(v))) / 100.0)

    def _draw(self):
        self.delete("all")
        w, h, left, right, top, bottom = self._geom()
        plot_h = h - top - bottom
        if w - left - right < 20 or plot_h < 20:
            return

        for v in (0, 25, 50, 75, 100):
            y = self._y(v, h, top, bottom)
            self.create_line(left, y, w - right, y, fill="#1a2530")
            self.create_text(
                left - self._sp(6), y, text=str(v), anchor="e",
                fill="#61707e", font=self.axis_font,
            )

        for i in range(self.n):
            x = self._x(i, w, left, right)
            self.create_line(x, top, x, h - bottom, fill="#141e27", dash=(2, 4))
            lbl = self.labels[i] if i < len(self.labels) else ""
            self.create_text(
                x, h - bottom + self._sp(11), text=lbl, anchor="center",
                fill="#7c8d9c", font=self.axis_font,
            )

        # Soft fill under the draft curve.
        coords = [self._x(0, w, left, right), self._y(0, h, top, bottom)]
        for i in range(self.n):
            coords.extend([
                self._x(i, w, left, right),
                self._y(self.values[i], h, top, bottom),
            ])
        coords.extend([
            self._x(self.n - 1, w, left, right),
            self._y(0, h, top, bottom),
        ])
        self.create_polygon(*coords, fill="#0d2731", outline="")

        # Dashed official baseline (lower bound).
        floor_pts = []
        for i in range(self.n):
            floor_pts.extend([
                self._x(i, w, left, right),
                self._y(self.floor[i], h, top, bottom),
            ])
        self.create_line(
            *floor_pts, fill=FLOOR_COLOR, width=1.5, dash=(4, 3),
            capstyle=tk.ROUND, joinstyle=tk.ROUND,
        )
        r = self._sp(2.5)
        for i in range(self.n):
            x = self._x(i, w, left, right)
            yf = self._y(self.floor[i], h, top, bottom)
            self.create_oval(x - r, yf - r, x + r, yf + r, outline=FLOOR_COLOR, width=1)

        # Currently effective curve (live fan table): amber dotted line.
        if self.actual is not None:
            act_pts = []
            for i in range(self.n):
                act_pts.extend([
                    self._x(i, w, left, right),
                    self._y(self.actual[i], h, top, bottom),
                ])
            self.create_line(
                *act_pts, fill=WARN, width=1.8, dash=(1, 3),
                capstyle=tk.ROUND, joinstyle=tk.ROUND,
            )
            ar = self._sp(2.6)
            for i in range(self.n):
                x = self._x(i, w, left, right)
                y = self._y(self.actual[i], h, top, bottom)
                self.create_rectangle(
                    x - ar, y - ar, x + ar, y + ar, outline=WARN, width=1
                )

        line_color = ACCENT if self.enabled else "#465565"
        val_pts = []
        for i in range(self.n):
            val_pts.extend([
                self._x(i, w, left, right),
                self._y(self.values[i], h, top, bottom),
            ])
        self.create_line(
            *val_pts, fill=line_color, width=2.4,
            capstyle=tk.ROUND, joinstyle=tk.ROUND,
        )

        for i in range(self.n):
            x = self._x(i, w, left, right)
            y = self._y(self.values[i], h, top, bottom)
            is_active = i == self.active_idx
            rad = self._sp(5.5 if is_active else 4)
            if is_active:
                ring = rad + self._sp(2)
                self.create_oval(
                    x - ring, y - ring, x + ring, y + ring,
                    outline=ACCENT if self.enabled else "#3a4854", width=1,
                )
            fill = "#f2fbff" if (is_active and self.enabled) else (ACCENT if self.enabled else "#52616f")
            outline = ACCENT if self.enabled else "#394653"
            self.create_oval(x - rad, y - rad, x + rad, y + rad, fill=fill, outline=outline, width=1.5)

    def _idx_at(self, x: float) -> int:
        _w, _h, left, right, _t, _b = self._geom()
        w = self.winfo_width()
        if w <= 1:
            w = self.winfo_reqwidth()
        span = float(max(1, w - left - right))
        idx = int(round((x - left) / span * (self.n - 1)))
        return max(0, min(self.n - 1, idx))

    def _val_at(self, y: float) -> int:
        _w, h, _l, _r, top, bottom = self._geom()
        span = float(max(1, h - top - bottom))
        frac = 1.0 - (y - top) / span
        frac = max(0.0, min(1.0, frac))
        return int(round(frac * 100.0))

    def _notify(self):
        if self.detail_cb is not None:
            try:
                self.detail_cb(self)
            except Exception:
                pass

    def _press(self, event):
        if not self.enabled:
            return
        self.focus_set()
        idx = self._idx_at(event.x)
        self.active_idx = idx
        self.dragging = idx
        v = max(self.floor[idx], min(100, self._val_at(event.y)))
        if v != self.values[idx]:
            self.values[idx] = v
        self._draw()
        self._notify()

    def _drag(self, event):
        if not self.enabled or self.dragging is None:
            return
        idx = self.dragging
        self.active_idx = idx
        v = max(self.floor[idx], min(100, self._val_at(event.y)))
        if v != self.values[idx]:
            self.values[idx] = v
            self._draw()
            self._notify()

    def _release(self, event):
        self.dragging = None

    def _nudge(self, delta: int):
        if not self.enabled:
            return
        idx = self.active_idx
        v = max(self.floor[idx], min(100, self.values[idx] + delta))
        if v != self.values[idx]:
            self.values[idx] = v
            self._draw()
            self._notify()

    def _move_active(self, delta: int):
        if not self.enabled:
            return
        self.active_idx = max(0, min(self.n - 1, self.active_idx + delta))
        self._draw()
        self._notify()

    def set_data(self, floor, values, labels, n: int, actual=None):
        fl = [max(0, min(100, int(v))) for v in list(floor)[:CURVE_POINTS]]
        fl += [0] * (CURVE_POINTS - len(fl))
        vals = [max(0, min(100, int(v))) for v in list(values)[:CURVE_POINTS]]
        vals += fl[len(vals):]
        self.floor = fl
        self.values = [max(self.floor[i], vals[i]) for i in range(CURVE_POINTS)]
        if isinstance(actual, list) and len(actual) >= CURVE_POINTS:
            self.actual = [
                max(self.floor[i], max(0, min(100, int(actual[i]))))
                for i in range(CURVE_POINTS)
            ]
        else:
            self.actual = None
        self.labels = list(labels)[:CURVE_POINTS]
        self.labels += ["-"] * (CURVE_POINTS - len(self.labels))
        self.n = max(2, min(CURVE_POINTS, int(n)))
        self.active_idx = max(0, min(self.n - 1, self.active_idx))
        self._draw()

    def set_enabled(self, enabled: bool):
        enabled = bool(enabled)
        if enabled != self.enabled:
            self.enabled = enabled
            try:
                self.configure(cursor="hand2" if self.enabled else "arrow")
            except tk.TclError:
                pass
            self._draw()

    def get_values(self):
        return list(self.values)

    def get_active(self) -> int:
        return self.active_idx


# ------------------------------------------------------------- main window

class FanGUI:
    def __init__(self, root: tk.Tk, start_hidden: bool = False, engine=None,
                 init_autostart: bool = True, init_tray: bool = True):
        self.root = root
        self.q: "queue.Queue[dict]" = queue.Queue()
        self.snap: dict = {}
        self.closing = False
        self._closed = False
        self._destroyed = False
        self._handle = None
        self._start_hidden = bool(start_hidden)
        self._tray = None
        self._tray_ok = False
        self._show_event = threading.Event()
        self._tray_exit_event = threading.Event()
        self._autostart_guard_done = False
        self._pending_settings = {}
        self._ui_cache = {}
        self._last_visibility = None

        self._controls_enabled = False
        self.draft = {"CPU": [0] * CURVE_POINTS, "GPU": [0] * CURVE_POINTS}
        self.draft_actual = {"CPU": None, "GPU": None}
        self.draft_floor = {"CPU": [0] * CURVE_POINTS, "GPU": [0] * CURVE_POINTS}
        self._curve_labels = {"CPU": ["-"] * CURVE_POINTS, "GPU": ["-"] * CURVE_POINTS}
        self._curve_n = {"CPU": 10, "GPU": 10}
        self.selected_table = None
        self.edit_source = None
        self.selected_profile = None
        self._source_pinned = False
        self._profile_ui_sig = None
        self._source_btn_state = {}
        self.drafts = {}
        self.dirty_tables = set()
        self._slot_sig = {}
        self._slot_btn_state = {}
        self._slot_info_text = None
        self._loaded_slot = None
        self.draft_loaded = False
        self._temp_targets_loaded = False
        self._temp_dirty = False
        self._temp_pending = None
        self._adaptive_pending = None
        self._fixed_dirty = False
        self._fixed_pending = None
        self._fixed_btn_text = None

        self._build()
        if engine is None:
            self.engine = FanEngine(self.q.put)
            self.engine.start()
        else:
            self.engine = engine
        if init_autostart:
            self._init_autostart_var()
        else:
            self.var_autostart.set(bool(self.engine.state.get("settings", {}).get("autostart")))
        if init_tray:
            self._init_tray()
        self._append_log(
            time.strftime("%H:%M:%S"), "info",
            "程序已在后台启动，正在连接 OEM 服务…" if start_hidden
            else "程序已启动，正在连接 OEM 服务…",
        )
        self.root.after(UI_PUMP_MS, self._pump)

    # ------------------------------------------------------------- geometry

    def _sp(self, n: int) -> int:
        return int(round(n * self.scale))

    def _fonts(self):
        yahei = "Microsoft YaHei UI"
        self.f_title = tkfont.Font(family=yahei, size=19, weight="bold")
        self.f_state = tkfont.Font(family=yahei, size=18, weight="bold")
        self.f_section = tkfont.Font(family=yahei, size=10, weight="bold")
        self.f_value = tkfont.Font(family=yahei, size=21, weight="bold")
        self.f_btn = tkfont.Font(family=yahei, size=9, weight="bold")
        self.f_smallbtn = tkfont.Font(family=yahei, size=8)
        self.f_body = tkfont.Font(family=yahei, size=9)
        self.f_sub = tkfont.Font(family=yahei, size=8)
        # YaHei UI has full CJK coverage; Consolas lacks Chinese glyphs and
        # can leave the first log line garbled in packaged Tk builds.
        self.f_mono = tkfont.Font(family=yahei, size=8)

    # -------------------------------------------------------------- widgets

    def _set(self, widget, **kw):
        """Configure a widget only when at least one option actually changes."""
        key = str(widget)
        cache = self._ui_cache.get(key)
        if cache is None:
            cache = {}
            self._ui_cache[key] = cache
        changes = {k: v for k, v in kw.items() if cache.get(k) != v}
        if not changes:
            return
        cache.update(changes)
        try:
            widget.configure(**changes)
        except tk.TclError:
            pass

    def _paint_header_strip(self, event=None):
        c = self.header_strip
        width = int(event.width if event is not None else c.winfo_width())
        height = int(c.winfo_height()) or 2
        c.delete("all")
        if width <= 1:
            return
        start = (70, 211, 230)
        end = (41, 54, 70)
        steps = max(8, min(120, width // 12))
        for i in range(steps):
            x0 = width * i // steps
            x1 = width * (i + 1) // steps
            t = i / max(1, steps - 1)
            color = "#%02x%02x%02x" % tuple(
                round(start[j] + (end[j] - start[j]) * t) for j in range(3)
            )
            c.create_rectangle(x0, 0, x1, height, fill=color, outline=color)

    def _card(self, parent):
        return tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER, bd=0)

    def _button(self, parent, text, command, kind="ghost"):
        if kind == "accent":
            bg, fg, abg, afg = ACCENT, "#062126", "#5ad9e7", "#062126"
        else:
            bg, fg, abg, afg = "#232c37", "#dbe6f0", "#2f3b49", "#ffffff"
        btn = tk.Button(
            parent, text=text, command=command, font=self.f_btn,
            bg=bg, fg=fg, activebackground=abg, activeforeground=afg,
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            padx=self._sp(13), pady=self._sp(6), disabledforeground="#5c6876",
        )
        btn.bind(
            "<Enter>",
            lambda _e, b=btn, c=abg: (
                b.configure(bg=c) if str(b["state"]) != "disabled" else None
            ),
        )
        btn.bind("<Leave>", lambda _e, b=btn, c=bg: b.configure(bg=c))
        return btn

    def _small_button(self, parent, text, command):
        btn = tk.Button(
            parent, text=text, command=command, font=self.f_smallbtn,
            bg="#202833", fg="#c9d7e4", activebackground="#2c3846",
            activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0,
            padx=self._sp(7), pady=self._sp(2), cursor="hand2",
            disabledforeground="#4f5b68",
        )
        btn.bind(
            "<Enter>",
            lambda _e, b=btn: (
                b.configure(bg="#2c3846") if str(b["state"]) != "disabled" else None
            ),
        )
        btn.bind("<Leave>", lambda _e, b=btn: b.configure(bg="#202833"))
        return btn

    def _temp_block(self, parent, caption):
        block = tk.Frame(parent, bg=CARD)
        block.pack(side="left", padx=(self._sp(14), 0))
        tk.Label(block, text=caption, font=self.f_sub, bg=CARD, fg=MUTED).pack(anchor="e")
        row = tk.Frame(block, bg=CARD)
        row.pack(anchor="e")
        val = tk.Label(row, text="—", font=self.f_value, bg=CARD, fg=TEXT)
        val.pack(side="left")
        tk.Label(row, text="°C", font=self.f_sub, bg=CARD, fg=MUTED).pack(
            side="left", anchor="s", padx=(self._sp(3), 0), pady=(0, self._sp(4)),
        )
        return val

    def _build(self):
        root = self.root
        root.title(APP_TITLE)
        root.configure(bg=BG)
        try:
            root.iconbitmap(_resource("assets/fan.ico"))
        except Exception:
            pass

        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        try:
            root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
        except Exception:
            pass
        self._fonts()
        try:
            style = ttk.Style(root)
            style.theme_use("clam")
            style.configure(
                "Vertical.TScrollbar",
                troughcolor="#0c1117", background="#2b3745",
                bordercolor="#0c1117", arrowcolor="#9fb2c4",
                gripcount=0, relief="flat",
            )
            style.map(
                "Vertical.TScrollbar",
                background=[("active", "#3b4c5f"), ("pressed", "#4a6076")],
            )
        except tk.TclError:
            pass

        main = tk.Frame(root, bg=BG)
        main.pack(fill="both", expand=True, padx=self._sp(16), pady=self._sp(8))

        # ---- compact header
        header = tk.Frame(main, bg=BG)
        header.pack(fill="x")
        brand = tk.Frame(header, bg=BG)
        brand.pack(side="left")
        tk.Label(brand, text="风扇控制", font=self.f_title, bg=BG, fg=TEXT).pack(side="left")
        tk.Label(
            brand, text="MECHREVO  /  FAN CONTROL", font=self.f_sub,
            bg=BG, fg=ACCENT,
        ).pack(side="left", padx=(self._sp(10), 0), pady=(self._sp(6), 0))
        tk.Label(
            brand,
            text="翼龙 15 Pro · 双显三模  /  自定义曲线 · 目标温度 · Type-C / 电池",
            font=self.f_sub, bg=BG, fg=MUTED,
        ).pack(side="left", padx=(self._sp(14), 0), pady=(self._sp(6), 0))
        self.conn_lbl = tk.Label(
            header, text="●  连接中…", font=self.f_body, bg=CARD, fg=MUTED,
            padx=self._sp(9), pady=self._sp(3),
        )
        self.conn_lbl.pack(side="right")

        self.header_strip = tk.Canvas(
            main, height=max(2, self._sp(2)), bg=BG,
            highlightthickness=0, bd=0,
        )
        self.header_strip.pack(fill="x", pady=(self._sp(7), 0))
        self.header_strip.bind("<Configure>", self._paint_header_strip)

        # ---- compact state strip (fan state left / CPU + GPU0 + GPU1 right)
        status_card = self._card(main)
        status_card.pack(fill="x", pady=(self._sp(6), 0))
        status = tk.Frame(status_card, bg=CARD)
        status.pack(fill="x", padx=self._sp(14), pady=self._sp(7))
        status.columnconfigure(0, weight=1)
        state_block = tk.Frame(status, bg=CARD)
        state_block.grid(row=0, column=0, sticky="w")
        state_row = tk.Frame(state_block, bg=CARD)
        state_row.pack(fill="x")
        self.mode_bar = tk.Frame(state_row, bg=ACCENT, width=self._sp(3))
        self.mode_bar.pack(side="left", fill="y", padx=(0, self._sp(9)), pady=self._sp(5))
        self.mode_lbl = tk.Label(state_row, text="—", font=self.f_state, bg=CARD, fg=TEXT)
        self.mode_lbl.pack(side="left")
        self.busy_lbl = tk.Label(state_row, text="", font=self.f_sub, bg=CARD, fg=ACCENT)
        self.busy_lbl.pack(side="left", padx=(self._sp(10), 0), pady=self._sp(6))
        self.mode_hint = tk.Label(
            state_block, text="正在读取原厂服务状态…", font=self.f_sub, bg=CARD,
            fg=MUTED, anchor="w", justify="left",
        )
        self.mode_hint.pack(fill="x", pady=(self._sp(1), 0))
        temps = tk.Frame(status, bg=CARD)
        temps.grid(row=0, column=1, sticky="e")
        self.m_temp = self._temp_block(temps, "CPU 温度")
        self.m_gpu0 = self._temp_block(temps, "GPU0")
        self.m_gpu1 = self._temp_block(temps, "GPU1")

        # ---- tab bar
        tabbar = tk.Frame(main, bg=BG)
        tabbar.pack(fill="x", pady=(self._sp(8), 0))
        self.tab_buttons = {}
        self.pages = {}
        for key, label in (("curve", "曲线调节"), ("temp", "目标温度"), ("settings", "设置与状态")):
            btn = tk.Button(
                tabbar, text=label, command=lambda k=key: self._show_tab(k),
                font=self.f_btn, bg=BG, fg=MUTED, activebackground="#1c2632",
                activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0,
                cursor="hand2", padx=self._sp(18), pady=self._sp(6),
            )
            btn.pack(side="left", padx=(0, self._sp(4)))
            self.tab_buttons[key] = btn

        # ---- persistent bottom: footer + log (packed bottom-up before pages)
        tk.Label(
            main,
            text="已测试：翼龙 15 Pro / 控制台 5.17.51.15   ·   原厂 GCUService 接口   ·   不直接读写 EC   ·   无需管理员权限",
            font=self.f_sub, bg=BG, fg="#6f7e8d", anchor="w", justify="left",
            wraplength=self._sp(980),
        ).pack(side="bottom", fill="x", pady=(self._sp(5), 0))

        log_card = self._card(main)
        log_card.pack(side="bottom", fill="x", pady=(self._sp(8), 0))
        self.log_card = log_card
        log_inner = tk.Frame(log_card, bg=CARD)
        log_inner.pack(fill="both", expand=True, padx=self._sp(14), pady=self._sp(6))
        log_header = tk.Frame(log_inner, bg=CARD)
        log_header.pack(fill="x")
        tk.Label(log_header, text="运行日志", font=self.f_section, bg=CARD, fg=TEXT).pack(side="left")
        self.log_toggle = self._small_button(log_header, "隐藏", self._toggle_log)
        self.log_toggle.pack(side="right")
        self.log_wrap = tk.Frame(
            log_inner, bg="#0c1117", highlightthickness=1, highlightbackground=BORDER,
        )
        self.log_wrap.pack(fill="both", expand=True, pady=(self._sp(4), 0))
        self.log_text = tk.Text(
            self.log_wrap, height=3, bg="#0c1117", fg="#c2cfdb", font=self.f_mono,
            relief="flat", wrap="word", bd=0, insertbackground=TEXT, state="disabled",
        )
        self.log_text.pack(side="left", fill="both", expand=True, padx=self._sp(8), pady=self._sp(5))
        scr = ttk.Scrollbar(self.log_wrap, orient="vertical", command=self.log_text.yview)
        scr.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scr.set)
        self.log_text.tag_configure("info", foreground="#9fb2c4")
        self.log_text.tag_configure("warn", foreground=WARN)
        self.log_text.tag_configure("error", foreground=BAD)
        self.log_text.tag_configure("ok", foreground=GOOD)

        # ---- page host
        self.page_host = tk.Frame(main, bg=BG)
        self.page_host.pack(fill="both", expand=True, pady=(self._sp(6), 0))
        self._build_curve_page()
        self._build_temp_page()
        self._build_settings_page()
        self._show_tab("curve")

        root.update_idletasks()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w = min(max(self._sp(1060), root.winfo_reqwidth()), sw - self._sp(40))
        h = min(max(self._sp(730), root.winfo_reqheight()), sh - self._sp(60))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 3)
        root.geometry(f"{w}x{h}+{x}+{y}")
        root.resizable(True, True)
        root.minsize(min(self._sp(980), sw), min(self._sp(690), sh - self._sp(40)))

    # ------------------------------------------------------------ curve page

    def _build_curve_page(self):
        page = tk.Frame(self.page_host, bg=BG)
        self.pages["curve"] = page

        top = tk.Frame(page, bg=BG)
        top.pack(fill="x")
        tk.Label(top, text="自定义风扇曲线", font=self.f_section, bg=BG, fg=TEXT).pack(side="left")
        tk.Label(
            top, text="拖动节点调整各温度档位占空比 · 每点不得低于官方基准（虚线）· 默认即官方曲线",
            font=self.f_sub, bg=BG, fg=MUTED,
        ).pack(side="left", padx=(self._sp(12), 0), pady=(self._sp(3), 0))

        preset_row = tk.Frame(top, bg=BG)
        preset_row.pack(side="right")
        tk.Label(preset_row, text="预设", font=self.f_sub, bg=BG, fg=MUTED).pack(
            side="left", padx=(0, self._sp(5))
        )
        self._preset_buttons = []
        for text, delta in (("官方基准", 0), ("温和 +10", 10), ("性能 +20", 20), ("全速 100", 100)):
            b = self._small_button(preset_row, text, lambda d=delta: self._apply_preset(d))
            b.pack(side="left", padx=self._sp(2))
            self._preset_buttons.append(b)

        source_row = tk.Frame(page, bg=BG)
        source_row.pack(fill="x", pady=(self._sp(6), 0))
        tk.Label(source_row, text="供电", font=self.f_body, bg=BG, fg=TEXT).pack(
            side="left", padx=(0, self._sp(8))
        )
        self.source_buttons = {}
        for src in POWER_KEYS:
            btn = tk.Button(
                source_row, text=SOURCE_LABELS[src],
                command=lambda k=src: self._select_source(k),
                font=self.f_smallbtn, bg="#161d25", fg="#9fb2c4",
                activebackground="#22303d", activeforeground=TEXT,
                relief="flat", bd=0, highlightthickness=1,
                highlightbackground=BORDER, cursor="hand2",
                padx=self._sp(10), pady=self._sp(3),
            )
            btn.pack(side="left", padx=(0, self._sp(4)))
            self.source_buttons[src] = btn
        self.source_info_lbl = tk.Label(
            source_row, text="", font=self.f_sub, bg=BG, fg=MUTED, anchor="e", justify="right",
        )
        self.source_info_lbl.pack(side="right")

        profile_row = tk.Frame(page, bg=BG)
        profile_row.pack(fill="x", pady=(self._sp(5), 0))
        tk.Label(profile_row, text="自定义挡位", font=self.f_body, bg=BG, fg=TEXT).pack(
            side="left", padx=(0, self._sp(8))
        )
        self.profile_host = tk.Frame(profile_row, bg=BG)
        self.profile_host.pack(side="left")
        self.profile_hint = tk.Label(
            profile_row, text="", font=self.f_sub, bg=BG, fg=MUTED, anchor="e", justify="right",
        )
        self.profile_hint.pack(side="right")
        self.del_profile_btn = self._small_button(profile_row, "删除", self._delete_profile)
        self.del_profile_btn.pack(side="right", padx=(self._sp(4), 0))
        self.rename_profile_btn = self._small_button(profile_row, "重命名", self._rename_profile)
        self.rename_profile_btn.pack(side="right", padx=(self._sp(4), 0))
        self.new_profile_btn = self._small_button(profile_row, "＋ 新建", self._new_profile)
        self.new_profile_btn.pack(side="right", padx=(self._sp(8), 0))

        quick_row = tk.Frame(page, bg=BG)
        quick_row.pack(fill="x", pady=(self._sp(4), 0))
        tk.Label(quick_row, text="快速基准", font=self.f_sub, bg=BG, fg=MUTED).pack(
            side="left", padx=(0, self._sp(6))
        )
        for table, label in (("M1T1", "游戏"), ("M2T1", "办公"), ("M3T1", "狂暴")):
            b = self._small_button(
                quick_row, label,
                lambda t=table, name=label: self._apply_mode_preset(t, name),
            )
            b.pack(side="left", padx=(0, self._sp(4)))
        self.slot_info_lbl = tk.Label(
            quick_row, text="", font=self.f_sub, bg=BG, fg=MUTED, anchor="e", justify="right",
        )
        self.slot_info_lbl.pack(side="right")

        editors_row = tk.Frame(page, bg=BG)
        editors_row.pack(fill="both", expand=True, pady=(self._sp(6), 0))
        editors_row.columnconfigure(0, weight=1, uniform="ed")
        editors_row.columnconfigure(1, weight=1, uniform="ed")
        editors_row.rowconfigure(0, weight=1)

        self.editors = {}
        self.curve_detail = {}
        for col, (fan, title) in enumerate((("CPU", "CPU 风扇曲线"), ("GPU", "GPU 风扇曲线"))):
            card = self._card(editors_row)
            card.grid(row=0, column=col, sticky="nsew", padx=(0, self._sp(5)) if col == 0 else (self._sp(5), 0))
            card.columnconfigure(0, weight=1)
            card.rowconfigure(1, weight=1)
            head = tk.Frame(card, bg=CARD)
            head.grid(row=0, column=0, sticky="ew", padx=self._sp(14), pady=(self._sp(8), self._sp(4)))
            tk.Label(head, text=title, font=self.f_section, bg=CARD, fg=TEXT).pack(side="left")
            legend = tk.Frame(head, bg=CARD)
            legend.pack(side="right")
            tk.Label(legend, text="— 草稿", font=self.f_sub, bg=CARD, fg=ACCENT).pack(side="left")
            tk.Label(legend, text="┈ 实际生效", font=self.f_sub, bg=CARD, fg=WARN).pack(
                side="left", padx=(self._sp(10), 0)
            )
            tk.Label(legend, text="┄ 官方基准", font=self.f_sub, bg=CARD, fg=FLOOR_COLOR).pack(
                side="left", padx=(self._sp(10), 0)
            )
            editor = CurveEditor(
                card, axis_font=self.f_sub, scale=self.scale,
                detail_cb=lambda ed, f=fan: self._on_curve_editor_changed(f, ed),
                height=self._sp(230),
            )
            editor.grid(row=1, column=0, sticky="nsew", padx=self._sp(12), pady=(0, self._sp(2)))
            self.editors[fan] = editor
            detail = tk.Label(
                card, text="等待风扇表数据…", font=self.f_sub, bg=CARD, fg="#9fb2c4",
                anchor="w", justify="left",
            )
            detail.grid(row=2, column=0, sticky="ew", padx=self._sp(14), pady=(self._sp(3), self._sp(8)))
            self.curve_detail[fan] = detail

        fixed_row = tk.Frame(page, bg=BG)
        fixed_row.pack(fill="x", pady=(self._sp(7), 0))
        tk.Label(fixed_row, text="固定最低转速", font=self.f_body, bg=BG, fg=TEXT).pack(side="left")
        self.fixed_slider = FanSlider(
            fixed_row, MIN_DUTY, MAX_DUTY, value=40,
            command=self._on_fixed_slider, height=self._sp(26),
        )
        self.fixed_slider.pack(side="left", fill="x", expand=True, padx=(self._sp(10), self._sp(8)))
        self.fixed_pct_lbl = tk.Label(
            fixed_row, text="40%", font=self.f_body, bg=BG, fg=ACCENT, width=5, anchor="e",
        )
        self.fixed_pct_lbl.pack(side="left")
        self.fixed_btn = self._small_button(fixed_row, "开启固定最低转速", self._toggle_fixed)
        self.fixed_btn.pack(side="left", padx=(self._sp(10), 0))

        actions = tk.Frame(page, bg=BG)
        actions.pack(fill="x", pady=(self._sp(8), 0))
        self.apply_curve_btn = self._button(actions, "应用自定义曲线并保持", self._apply_curve_now, "accent")
        self.apply_curve_btn.pack(side="left", fill="x", expand=True)
        self.restore_btn = self._button(actions, "恢复原曲线", self._restore_original, "ghost")
        self.restore_btn.pack(side="left", fill="x", expand=True, padx=(self._sp(8), 0))
        self.oem_btn = self._button(actions, "OEM 默认曲线", self._restore_oem, "ghost")
        self.oem_btn.pack(side="left", fill="x", expand=True, padx=(self._sp(8), 0))
        self.boost_btn = self._button(actions, "开启强冷 100%", self._toggle_boost, "ghost")
        self.boost_btn.pack(side="left", fill="x", expand=True, padx=(self._sp(8), 0))

        info_row = tk.Frame(page, bg=BG)
        info_row.pack(fill="x", pady=(self._sp(5), 0))
        self.curve_state_lbl = tk.Label(
            info_row, text="", font=self.f_sub, bg=BG, fg=MUTED, anchor="w", justify="left",
        )
        self.curve_state_lbl.pack(side="left")
        self.temp_overlay_lbl = tk.Label(
            info_row, text="", font=self.f_sub, bg=BG, fg=WARN, anchor="e", justify="right",
        )
        self.temp_overlay_lbl.pack(side="right")

        tk.Label(
            page,
            text="240W、PD 100W、电池各自拥有独立的挡位列表；每点不得低于当前模式的官方基准（虚线）。"
                 "可在任意供电下编辑另外两个供电，保存后切换供电自动应用；游戏/办公/狂暴只把对应基准复制到草稿。",
            font=self.f_sub, bg=BG, fg=MUTED, anchor="w", justify="left",
        ).pack(fill="x", pady=(self._sp(5), 0))

    def _select_source(self, source: str):
        self._source_pinned = True
        if source == self.edit_source:
            return
        self.edit_source = source
        self.selected_profile = None
        self._temp_targets_loaded = False
        self._fixed_dirty = False
        self._profile_ui_sig = None
        if self.snap:
            self._sync_curve_draft(self.snap, force=True)
            self._apply_state(self.snap)

    def _select_profile(self, profile_id: str):
        if profile_id == self.selected_profile:
            return
        self.selected_profile = profile_id
        self.drafts.pop(self._draft_key(), None)
        self.dirty_tables.discard(self._draft_key())
        self._send(("select_profile", self._edit_source_name(), profile_id))
        if self.snap:
            self._sync_curve_draft(self.snap, force=True)
            self._apply_state(self.snap)

    def _new_profile(self):
        if self.closing:
            return
        name = simpledialog.askstring(
            APP_TITLE, "新挡位名称：", initialvalue="自定义挡位", parent=self.root
        )
        if not name:
            return
        if self.draft_loaded:
            cpu = [max(self.draft_floor["CPU"][i], self.draft["CPU"][i]) for i in range(CURVE_POINTS)]
            gpu = [max(self.draft_floor["GPU"][i], self.draft["GPU"][i]) for i in range(CURVE_POINTS)]
        else:
            cpu = list(self.draft_floor["CPU"])
            gpu = list(self.draft_floor["GPU"])
        self.selected_profile = None
        self._send(("save_profile", self._edit_source_name(), None, name.strip(), cpu, gpu))

    def _rename_profile(self):
        pid = self.selected_profile
        if not pid:
            return
        name = simpledialog.askstring(
            APP_TITLE, "挡位新名称：", initialvalue=self._profile_name(pid), parent=self.root
        )
        if not name:
            return
        self._send(("rename_profile", self._edit_source_name(), pid, name.strip()))

    def _delete_profile(self):
        pid = self.selected_profile
        if not pid:
            return
        if not messagebox.askyesno(
            APP_TITLE, f"删除挡位「{self._profile_name(pid)}」？", parent=self.root
        ):
            return
        self.drafts.pop(f"{self._edit_source_name()}|{pid}", None)
        self.dirty_tables.discard(f"{self._edit_source_name()}|{pid}")
        self.selected_profile = None
        self._send(("delete_profile", self._edit_source_name(), pid))

    def _apply_preset(self, delta: int):
        if not self.draft_loaded:
            return
        if delta >= 100:
            vals = {fan: [100] * CURVE_POINTS for fan in ("CPU", "GPU")}
        else:
            vals = {
                fan: [
                    max(self.draft_floor[fan][i], min(100, self.draft_floor[fan][i] + delta))
                    for i in range(CURVE_POINTS)
                ]
                for fan in ("CPU", "GPU")
            }
        self._set_draft(vals)

    def _apply_mode_preset(self, table: str, label: str):
        d = self.snap or {}
        slot = next((s for s in d.get("slots") or [] if s.get("table") == table), None)
        official = (slot or {}).get("official")
        if not self._valid_curve(official):
            self._set(self.curve_state_lbl, text=f"{label}基准暂不可用：请先切换到该模式读取一次。", fg=WARN)
            return
        vals = self._clamp_to(official, self.draft_floor)
        self._set_draft(vals)
        self._set(self.curve_state_lbl, text=f"已将{label}模式的官方基准复制到当前草稿，可继续微调后保存。", fg=ACCENT)

    def _set_draft(self, vals):
        self.draft = {
            "CPU": [max(self.draft_floor["CPU"][i], int(vals["CPU"][i])) for i in range(CURVE_POINTS)],
            "GPU": [max(self.draft_floor["GPU"][i], int(vals["GPU"][i])) for i in range(CURVE_POINTS)],
        }
        key = self._draft_key()
        self.drafts[key] = {
            "CPU": list(self.draft["CPU"]), "GPU": list(self.draft["GPU"]),
        }
        self.dirty_tables.add(key)
        self._push_editors()
        self._refresh_curve_details()

    def _on_curve_selection(self, fan: str, editor: CurveEditor):
        self._on_curve_editor_changed(fan, editor)

    def _on_curve_editor_changed(self, fan: str, editor: CurveEditor):
        vals = editor.get_values()
        if vals != self.draft[fan]:
            self.draft[fan] = vals
            key = self._draft_key()
            if key:
                self.drafts[key] = {
                    "CPU": list(self.draft["CPU"]), "GPU": list(self.draft["GPU"]),
                }
                self.dirty_tables.add(key)
        self._refresh_curve_details()

    def _push_editors(self):
        for fan in ("CPU", "GPU"):
            editor = self.editors[fan]
            editor.set_data(
                self.draft_floor[fan], self.draft[fan],
                self._curve_labels[fan], self._curve_n[fan],
                self.draft_actual.get(fan),
            )
            editor.set_enabled(bool(self._controls_enabled))

    def _refresh_curve_details(self):
        for fan in ("CPU", "GPU"):
            editor = self.editors[fan]
            idx = editor.get_active()
            idx = max(0, min(self._curve_n[fan] - 1, idx))
            val = self.draft[fan][idx]
            flo = self.draft_floor[fan][idx]
            lbl = self._curve_labels[fan][idx]
            temp_txt = "低温基准" if idx == 0 else lbl.rstrip("°")
            if idx == 0 and lbl.startswith("<"):
                temp_txt = f"低温基准 {lbl}"
            elif idx > 0 and lbl:
                temp_txt = f"{lbl}"
            self._set(
                self.curve_detail[fan],
                text=f"点 {idx + 1}/{self._curve_n[fan]}  ·  {temp_txt}  ·  草稿 {val}%  ·  官方下限 {flo}%",
            )
        self._refresh_curve_status()

    def _refresh_curve_status(self):
        d = self.snap or {}
        src = self._edit_source_name(d)
        sdata = self._source_data(d)
        slot = self._selected_slot(d)
        key = self._draft_key()
        dirty = key in self.dirty_tables
        profile_name = self._profile_name(self.selected_profile) if self.selected_profile else None
        text, color = "", MUTED
        if dirty:
            text = "草稿有未保存的修改：点击“应用/保存”后写入。"
            color = WARN
        elif not slot:
            text = "等待风扇表数据…"
        elif not self._valid_curve(slot.get("official")):
            text = "暂无官方基准数据：请切换到已连接的模式读取一次后再编辑。"
            color = WARN
        elif not d.get("connected"):
            text = "尚未连接 GCUService，无法读取官方基准曲线。"
        elif profile_name is None:
            text = f"{SOURCE_LABELS.get(src, src)} 当前跟随原厂曲线；可直接编辑并保存为新挡位。"
        elif src != d.get("source"):
            text = (
                f"{SOURCE_LABELS.get(src, src)} 已选择挡位「{profile_name}」；"
                f"当前供电为 {SOURCE_LABELS.get(d.get('source'), d.get('source'))}，"
                "切换到该供电后自动应用。"
            )
            color = ACCENT
        else:
            text = f"当前生效：{SOURCE_LABELS.get(src, src)} · 挡位「{profile_name}」（每点不低于官方基准）。"
            color = GOOD
        fixed = sdata.get("fixed") or {}
        if fixed.get("enabled"):
            text = (text + " " if text else "") + f"固定最低转速 {int(fixed.get('percent', 40))}%。"
        self._set(self.curve_state_lbl, text=text, fg=color)
        tc = sdata.get("temp") or {}
        if tc.get("enabled"):
            off = int(tc.get("offset_cpu", 0)) + int(tc.get("offset_gpu", 0))
            fx_note = ""
            if fixed.get("enabled"):
                fx_note = f" 固定最低转速 {int(fixed.get('percent', 40))}% 同时生效。"
            msg = (
                "目标温度控制正在提速：动态偏移叠加在基准之上。"
                if off > 0
                else "目标温度控制已启用（当前偏移 0%，暂未需要提速）。"
            )
            self._set(self.temp_overlay_lbl, text=msg + fx_note, fg=WARN)
        else:
            self._set(self.temp_overlay_lbl, text="")

    def _build_temp_page(self):
        page = tk.Frame(self.page_host, bg=BG)
        self.pages["temp"] = page

        head = tk.Frame(page, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="目标温度控制", font=self.f_section, bg=BG, fg=TEXT).pack(side="left")
        tk.Label(
            head,
            text="温度达到或超过目标时自动抬高风扇曲线；低于目标 2°C 以上时缓慢回落",
            font=self.f_sub, bg=BG, fg=MUTED,
        ).pack(side="left", padx=(self._sp(12), 0), pady=(self._sp(3), 0))
        tk.Label(
            page,
            text="动态偏移叠加在当前供电选中的挡位曲线上（未选挡位时使用当前模式的官方基准），"
                 "任何时刻都不会低于该模式的基准/官方曲线。写入节流为 4 秒一次，避免频繁改写 EC；"
                 "控制受“设置与状态”中的供电策略限定。切换操作模式时动态偏移归零。",
            font=self.f_sub, bg=BG, fg=MUTED, anchor="w", justify="left",
        ).pack(fill="x", pady=(self._sp(4), self._sp(4)))
        temp_src = tk.Frame(page, bg=BG)
        temp_src.pack(fill="x", pady=(0, self._sp(4)))
        tk.Label(temp_src, text="供电", font=self.f_body, bg=BG, fg=TEXT).pack(
            side="left", padx=(0, self._sp(8))
        )
        self.temp_source_buttons = {}
        for src in POWER_KEYS:
            btn = tk.Button(
                temp_src, text=SOURCE_LABELS[src],
                command=lambda k=src: self._select_source(k),
                font=self.f_smallbtn, bg="#161d25", fg="#9fb2c4",
                activebackground="#22303d", activeforeground=TEXT,
                relief="flat", bd=0, highlightthickness=1,
                highlightbackground=BORDER, cursor="hand2",
                padx=self._sp(10), pady=self._sp(3),
            )
            btn.pack(side="left", padx=(0, self._sp(4)))
            self.temp_source_buttons[src] = btn
        self.temp_source_info = tk.Label(
            temp_src, text="", font=self.f_sub, bg=BG, fg=MUTED, anchor="e",
        )
        self.temp_source_info.pack(side="right")

        self.temp_base_lbl = tk.Label(
            page, text="当前基准：—", font=self.f_body, bg=BG, fg=ACCENT,
            anchor="w", justify="left",
        )
        self.temp_base_lbl.pack(fill="x", pady=(0, self._sp(6)))

        cards = tk.Frame(page, bg=BG)
        cards.pack(fill="x")
        cards.columnconfigure(0, weight=1, uniform="tc")
        cards.columnconfigure(1, weight=1, uniform="tc")

        self._temp_widgets = {}
        for col, (fan, title, default) in enumerate((
            ("CPU", "CPU 目标温度", TEMP_CPU_DEFAULT),
            ("GPU", "GPU 目标温度", TEMP_GPU_DEFAULT),
        )):
            card = self._card(cards)
            card.grid(row=0, column=col, sticky="nsew",
                      padx=(0, self._sp(5)) if col == 0 else (self._sp(5), 0))
            inner = tk.Frame(card, bg=CARD)
            inner.pack(fill="x", padx=self._sp(16), pady=self._sp(11))
            top = tk.Frame(inner, bg=CARD)
            top.pack(fill="x")
            left = tk.Frame(top, bg=CARD)
            left.pack(side="left")
            tk.Label(left, text=title, font=self.f_section, bg=CARD, fg=TEXT).pack(anchor="w")
            target_lbl = tk.Label(left, text=f"目标 {default}°C", font=self.f_body, bg=CARD, fg=ACCENT)
            target_lbl.pack(anchor="w", pady=(self._sp(2), 0))
            right = tk.Frame(top, bg=CARD)
            right.pack(side="right")
            tk.Label(right, text="当前温度", font=self.f_sub, bg=CARD, fg=MUTED).pack(anchor="e")
            cur_row = tk.Frame(right, bg=CARD)
            cur_row.pack(anchor="e")
            cur_lbl = tk.Label(cur_row, text="—", font=self.f_value, bg=CARD, fg=TEXT)
            cur_lbl.pack(side="left")
            tk.Label(cur_row, text="°C", font=self.f_sub, bg=CARD, fg=MUTED).pack(
                side="left", anchor="s", padx=(self._sp(3), 0), pady=(0, self._sp(4)),
            )

            slider = FanSlider(
                inner, TEMP_MIN, TEMP_MAX, value=default,
                command=lambda v, f=fan: self._on_target_slider(f, v),
                height=self._sp(30),
            )
            slider.set(default)
            slider.pack(fill="x", pady=(self._sp(8), self._sp(1)))
            scale_row = tk.Frame(inner, bg=CARD)
            scale_row.pack(fill="x")
            tk.Label(scale_row, text=f"{TEMP_MIN}°C", font=self.f_sub, bg=CARD, fg="#61707e").pack(side="left")
            tk.Label(scale_row, text="拖动设置目标温度", font=self.f_sub, bg=CARD, fg="#61707e").pack(side="left", expand=True)
            tk.Label(scale_row, text=f"{TEMP_MAX}°C", font=self.f_sub, bg=CARD, fg="#61707e").pack(side="right")
            status_lbl = tk.Label(
                inner, text="", font=self.f_body, bg=CARD, fg=MUTED, anchor="w", justify="left",
            )
            status_lbl.pack(fill="x", pady=(self._sp(8), 0))

            self._temp_widgets[fan] = {
                "target_lbl": target_lbl,
                "cur_lbl": cur_lbl,
                "slider": slider,
                "status_lbl": status_lbl,
            }

        actions = tk.Frame(page, bg=BG)
        actions.pack(fill="x", pady=(self._sp(10), 0))
        self.temp_apply_btn = self._button(actions, "启用目标温度控制", self._apply_temp_now, "accent")
        self.temp_apply_btn.pack(side="left", fill="x", expand=True)
        self.temp_stop_btn = self._button(actions, "停止目标温度控制", self._stop_temp_now, "ghost")
        self.temp_stop_btn.pack(side="left", fill="x", expand=True, padx=(self._sp(8), 0))

        adv_row = tk.Frame(page, bg=BG)
        adv_row.pack(fill="x", pady=(self._sp(8), 0))
        self.var_adaptive = tk.BooleanVar(value=False)
        self.cb_adaptive = tk.Checkbutton(
            adv_row, text="自适应模式（温度平滑 + 渐变限速）", variable=self.var_adaptive,
            command=self._on_adaptive_toggle, bg=BG, fg=TEXT,
            activebackground=BG, activeforeground=TEXT, selectcolor="#243140",
            font=self.f_body, highlightthickness=0, bd=0, anchor="w", cursor="hand2",
        )
        self.cb_adaptive.pack(side="left")
        tk.Label(
            adv_row, text="升速最多 +8%/次、降速最多 -3%/次，减少转速来回跳动",
            font=self.f_sub, bg=BG, fg=MUTED,
        ).pack(side="left", padx=(self._sp(10), 0))

        state_row = tk.Frame(page, bg=BG)
        state_row.pack(fill="x", pady=(self._sp(6), 0))
        self.temp_mode_lbl = tk.Label(
            state_row, text="尚未启用目标温度控制。", font=self.f_body, bg=BG, fg=MUTED,
            anchor="w", justify="left",
        )
        self.temp_mode_lbl.pack(side="left")
        self.temp_applied_lbl = tk.Label(
            state_row, text="", font=self.f_sub, bg=BG, fg=MUTED, anchor="e", justify="right",
        )
        self.temp_applied_lbl.pack(side="right")

        tk.Frame(page, bg=BORDER, height=1).pack(fill="x", pady=(self._sp(12), self._sp(9)))
        tk.Label(page, text="工作方式", font=self.f_section, bg=BG, fg=TEXT).pack(anchor="w")
        notes = (
            "• 温度 >= 目标：每个轮询周期按超出幅度快速抬升动态偏移（每次最多 +20%），风扇曲线整体上移。\n"
            "• 温度 <= 目标 - 2°C：每周期缓慢回落 1–4%，减少转速来回抖动；仅低于目标 1°C 时保持不变。\n"
            "• 自适应模式：温度采样做 EMA 平滑，每次写入升速最多 +8%、降速最多 -3%，并带 1°C 回差，风扇过渡更平滑。\n"
            "• 关闭目标温度控制：若已保存自定义曲线则恢复该曲线；否则恢复改动前的原曲线。\n"
            "• 基准下限：自定义曲线或官方基准曲线（开启固定最低转速时先抬到该百分比）；动态曲线始终 >= 基准。"
        )
        tk.Label(
            page, text=notes, font=self.f_sub, bg=BG, fg="#8b98a5", anchor="w", justify="left",
        ).pack(fill="x", pady=(self._sp(5), 0))

    def _on_target_slider(self, fan: str, value: int):
        w = self._temp_widgets[fan]
        self._set(w["target_lbl"], text=f"目标 {int(value)}°C")
        self._temp_dirty = True
        self._refresh_temp_status(self.snap or {})

    def _sync_temp_widgets(self, d: dict):
        tc = self._source_data(d).get("temp") or {}
        if not self._temp_targets_loaded:
            self._temp_targets_loaded = True
            self._temp_dirty = False
            self._temp_widgets["CPU"]["slider"].set(
                int(tc.get("cpu_target", TEMP_CPU_DEFAULT))
            )
            self._temp_widgets["GPU"]["slider"].set(
                int(tc.get("gpu_target", TEMP_GPU_DEFAULT))
            )
            for fan, key, default in (
                ("CPU", "cpu_target", TEMP_CPU_DEFAULT),
                ("GPU", "gpu_target", TEMP_GPU_DEFAULT),
            ):
                self._set(
                    self._temp_widgets[fan]["target_lbl"],
                    text=f"目标 {int(tc.get(key, default))}°C",
                )
        elif self._temp_pending is not None:
            want_cpu, want_gpu = self._temp_pending
            got_cpu = int(tc.get("cpu_target", TEMP_CPU_DEFAULT))
            got_gpu = int(tc.get("gpu_target", TEMP_GPU_DEFAULT))
            if got_cpu == want_cpu and got_gpu == want_gpu:
                self._temp_pending = None
            else:
                self._refresh_temp_status(d)
                return
        if not self._temp_dirty:
            for fan, key in (("CPU", "cpu_target"), ("GPU", "gpu_target")):
                target = int(
                    tc.get(key, TEMP_CPU_DEFAULT if fan == "CPU" else TEMP_GPU_DEFAULT)
                )
                slider = self._temp_widgets[fan]["slider"]
                if slider.get() != target:
                    slider.set(target)
                self._set(
                    self._temp_widgets[fan]["target_lbl"], text=f"目标 {target}°C"
                )
        self._refresh_temp_status(d)

    @staticmethod
    def _temp_status_line(temp_val, target: int, offset: int):
        if temp_val is None or temp_val <= 0:
            return f"当前温度不可用 · 动态偏移 +{offset}%", MUTED
        if temp_val >= target:
            over = temp_val - target
            if over == 0:
                return f"已达目标 {temp_val}°C（目标 {target}°C）· 动态偏移 +{offset}%", WARN
            return f"高于目标 {over}°C（当前 {temp_val}°C / 目标 {target}°C）· 动态偏移 +{offset}%", BAD
        diff = target - temp_val
        if diff <= 1:
            return f"接近目标（低 {diff}°C，当前 {temp_val}°C）· 动态偏移 +{offset}%", WARN
        suffix = f" · 动态偏移 +{offset}%（回落中）" if offset > 0 else " · 动态偏移 +0%"
        return f"低于目标 {diff}°C（当前 {temp_val}°C）{suffix}", GOOD

    def _refresh_temp_status(self, d: dict):
        tc = self._source_data(d).get("temp") or {}
        cpu_temp = d.get("cpu_temp")
        gpus = [
            v for v in (d.get("gpu0_temp"), d.get("gpu1_temp"))
            if isinstance(v, int) and v > 0
        ]
        gpu_temp = max(gpus) if gpus else None
        cpu_off = int(tc.get("offset_cpu", 0))
        gpu_off = int(tc.get("offset_gpu", 0))

        for fan, cur, off in (("CPU", cpu_temp, cpu_off), ("GPU", gpu_temp, gpu_off)):
            w = self._temp_widgets[fan]
            self._set(w["cur_lbl"], text=str(cur) if cur else "—")
            target = w["slider"].get()
            line, color = self._temp_status_line(cur, target, off)
            self._set(w["status_lbl"], text=line, fg=color)

        mode_info = d.get("mode_info") or {}
        src = self._edit_source_name(d)
        sdata = self._source_data(d)
        base_kind = "自定义挡位" if sdata.get("selected") else "官方基准曲线"
        self._set(
            self.temp_base_lbl,
            text=(
                f"正在编辑：{SOURCE_LABELS.get(src, src)} · "
                f"{mode_info.get('title') or '—'} · {base_kind}"
            ),
        )
        enabled = bool(tc.get("enabled"))
        adaptive = bool(tc.get("adaptive"))
        mode = d.get("mode")
        if enabled:
            baseline = "自定义挡位" if sdata.get("selected") else "官方基准曲线"
            suffix = ""
            color = GOOD
            if mode == "paused":
                suffix = " · 当前供电未启用控制，暂停中"
                color = WARN
            elif mode == "boost":
                suffix = " · 原厂强冷 100% 开启中，动态调整暂停"
                color = WARN
            elif mode == "protection":
                suffix = " · 固件风扇保护生效中"
                color = BAD
            elif not d.get("connected"):
                suffix = " · 尚未连接"
                color = MUTED
            tag = "（自适应）" if adaptive else ""
            self._set(
                self.temp_mode_lbl,
                text=(
                    f"已启用{tag} · 基准：{baseline} · "
                    f"目标 CPU {tc.get('cpu_target', TEMP_CPU_DEFAULT)}°C / "
                    f"GPU {tc.get('gpu_target', TEMP_GPU_DEFAULT)}°C{suffix}"
                ),
                fg=color,
            )
            self._set(
                self.temp_apply_btn,
                text=(
                    "更新目标温度"
                    if src == d.get("source")
                    else f"保存到{SOURCE_LABELS.get(src, src)}"
                ),
            )
            self._set(
                self.temp_applied_lbl,
                text=f"动态偏移  CPU +{cpu_off}%  ·  GPU +{gpu_off}%",
            )
        else:
            if adaptive:
                self._set(
                    self.temp_mode_lbl,
                    text="自适应模式已开启；启用目标温度控制后按平滑策略运行。",
                    fg=ACCENT,
                )
            else:
                self._set(self.temp_mode_lbl, text="尚未启用目标温度控制。", fg=MUTED)
            self._set(
                self.temp_apply_btn,
                text=(
                    "启用目标温度控制"
                    if src == d.get("source")
                    else f"保存到{SOURCE_LABELS.get(src, src)}"
                ),
            )
            self._set(self.temp_applied_lbl, text="")

    def _build_settings_page(self):
        page = tk.Frame(self.page_host, bg=BG)
        self.pages["settings"] = page
        page.columnconfigure(0, weight=1, uniform="st")
        page.columnconfigure(1, weight=1, uniform="st")
        page.rowconfigure(0, weight=1)

        # ---- left: run info
        info_card = self._card(page)
        info_card.grid(row=0, column=0, sticky="nsew", padx=(0, self._sp(5)))
        info = tk.Frame(info_card, bg=CARD)
        info.pack(fill="both", expand=True, padx=self._sp(16), pady=self._sp(11))
        tk.Label(info, text="运行信息", font=self.f_section, bg=CARD, fg=TEXT).pack(anchor="w")
        self.meta_lbl = tk.Label(
            info, text="等待状态…", font=self.f_body, bg=CARD, fg="#b7c4d1",
            anchor="w", justify="left",
        )
        self.meta_lbl.pack(fill="x", pady=(self._sp(8), self._sp(6)))
        tk.Frame(info, bg=BORDER, height=1).pack(fill="x", pady=(0, self._sp(8)))
        self.curve_lbl = tk.Label(
            info, text="", font=self.f_sub, bg=CARD, fg="#9fb2c4",
            anchor="w", justify="left",
        )
        self.curve_lbl.pack(fill="x")
        self.backup_lbl = tk.Label(
            info, text="原曲线备份：—", font=self.f_sub, bg=CARD, fg=MUTED, anchor="w",
        )
        self.backup_lbl.pack(fill="x", pady=(self._sp(6), 0))
        tk.Label(
            info,
            text="说明：官方基准 = 本程序首次接管该风扇表前的原曲线（或控制台当前曲线）；\n"
                 "所有自定义曲线点与动态目标温度曲线都不会低于该基准。",
            font=self.f_sub, bg=CARD, fg=MUTED, anchor="w", justify="left",
        ).pack(fill="x", pady=(self._sp(10), 0))

        # ---- right: policy + behavior + exit
        right = self._card(page)
        right.grid(row=0, column=1, sticky="nsew", padx=(self._sp(5), 0))
        inner = tk.Frame(right, bg=CARD)
        inner.pack(fill="both", expand=True, padx=self._sp(16), pady=self._sp(11))

        cb_kw = dict(
            bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
            selectcolor="#243140", font=self.f_body, highlightthickness=0, bd=0,
            anchor="w", justify="left", cursor="hand2",
        )

        tk.Label(inner, text="供电策略", font=self.f_section, bg=CARD, fg=TEXT).pack(anchor="w")
        tk.Label(
            inner, text="勾选后在该供电下应用其独立挡位与目标温度；未勾选则暂停并恢复原曲线，但保留该供电的挡位与设定。",
            font=self.f_sub, bg=CARD, fg=MUTED, anchor="w", justify="left",
            wraplength=self._sp(430),
        ).pack(fill="x", pady=(self._sp(2), self._sp(5)))
        self.var_allow_ac = tk.BooleanVar(value=False)
        self.var_allow_typec = tk.BooleanVar(value=True)
        self.var_allow_battery = tk.BooleanVar(value=True)
        self._policy_vars = {
            "ac": self.var_allow_ac,
            "type_c": self.var_allow_typec,
            "battery": self.var_allow_battery,
        }
        self.cb_allow_ac = tk.Checkbutton(
            inner, text="圆口交流电（原装 240W 圆口）", variable=self.var_allow_ac,
            command=lambda: self._on_policy_toggle("ac"), **cb_kw,
        )
        self.cb_allow_typec = tk.Checkbutton(
            inner, text="Type-C 供电（USB-C PD）", variable=self.var_allow_typec,
            command=lambda: self._on_policy_toggle("type_c"), **cb_kw,
        )
        self.cb_allow_battery = tk.Checkbutton(
            inner, text="电池供电", variable=self.var_allow_battery,
            command=lambda: self._on_policy_toggle("battery"), **cb_kw,
        )
        for cb in (self.cb_allow_ac, self.cb_allow_typec, self.cb_allow_battery):
            cb.pack(fill="x", anchor="w", pady=self._sp(1))

        tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", pady=(self._sp(7), self._sp(7)))

        tk.Label(inner, text="行为设置", font=self.f_section, bg=CARD, fg=TEXT).pack(anchor="w")
        self.var_restore = tk.BooleanVar(value=True)
        self.var_auto = tk.BooleanVar(value=False)
        self.var_bg = tk.BooleanVar(value=True)
        self.var_autostart = tk.BooleanVar(value=False)
        self.cb_restore = tk.Checkbutton(
            inner, text="退出时还原风扇设置", variable=self.var_restore,
            command=self._on_restore_setting, **cb_kw,
        )
        self.cb_auto = tk.Checkbutton(
            inner, text="曲线被外部修改后自动重新固定", variable=self.var_auto,
            command=self._on_auto_setting, **cb_kw,
        )
        self.cb_bg = tk.Checkbutton(
            inner, text="关闭窗口后最小化到托盘", variable=self.var_bg,
            command=self._on_tray_setting, **cb_kw,
        )
        self.cb_autostart = tk.Checkbutton(
            inner, text="登录后静默启动（供电限定开启时必需）", variable=self.var_autostart,
            command=self._on_autostart_setting, **cb_kw,
        )
        for cb in (self.cb_restore, self.cb_auto, self.cb_bg, self.cb_autostart):
            cb.pack(fill="x", anchor="w", pady=self._sp(1))

        self.restore_all_btn = self._button(
            inner, "恢复全部模式原曲线", self._restore_all, "ghost"
        )
        self.restore_all_btn.pack(fill="x", pady=(self._sp(9), 0))
        self.exit_btn = self._button(inner, "退出程序（还原风扇设置）", self._on_close, "ghost")
        self.exit_btn.pack(fill="x", pady=(self._sp(6), 0))

    # ------------------------------------------------------------ navigation

    def _show_tab(self, key: str):
        if key not in self.pages:
            return
        for k, page in self.pages.items():
            if k == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        for k, btn in self.tab_buttons.items():
            if k == key:
                btn.configure(bg="#1d2833", fg=ACCENT)
            else:
                btn.configure(bg=BG, fg=MUTED)
        self.active_tab = key

    def _toggle_log(self):
        if self.log_wrap.winfo_ismapped():
            self.log_wrap.pack_forget()
            self.log_toggle.configure(text="显示")
        else:
            self.log_wrap.pack(fill="both", expand=True, pady=(self._sp(4), 0))
            self.log_toggle.configure(text="隐藏")

    # ------------------------------------------------------- startup helpers

    def _init_autostart_var(self):
        enabled = bool(self.engine.state.get("settings", {}).get("autostart"))
        now = time.strftime("%H:%M:%S")
        if enabled:
            ok, message = autostart_set(True)
            if not ok:
                enabled = False
                self._send(("set_setting", "autostart", False))
                self._append_log(now, "error", f"修复自启动入口失败：{message}")
        else:
            # Remove stale entries from older versions; existing files alone
            # must never opt the new version into autostart.
            autostart_set(False)
        self.var_autostart.set(enabled)
        self._append_log(
            now, "info",
            "登录后静默自启动：已开启。" if enabled else "登录后静默自启动：未开启。",
        )

    def _init_tray(self):
        icon = _resource("assets/fan.ico")
        try:
            self._tray = TrayIcon(
                icon, "机械革命风扇控制（右键：显示/退出）",
                self._show_event.set, self._tray_exit_event.set,
            )
            self._tray_ok = self._tray.start()
        except Exception:
            self._tray_ok = False
        if not self._tray_ok:
            self._append_log(
                time.strftime("%H:%M:%S"), "warn",
                "托盘图标启动失败：关闭主窗口将直接退出。",
            )
            if self._start_hidden:
                try:
                    self.root.deiconify()
                except tk.TclError:
                    pass

    # ------------------------------------------------------------ ui actions

    def _send(self, cmd):
        if self.closing:
            return
        self.engine.cmds.put(cmd)

    def _apply_curve_now(self):
        if self.closing or not self.draft_loaded:
            return
        src = self._edit_source_name()
        cpu = [
            max(self.draft_floor["CPU"][i], min(100, int(self.draft["CPU"][i])))
            for i in range(CURVE_POINTS)
        ]
        gpu = [
            max(self.draft_floor["GPU"][i], min(100, int(self.draft["GPU"][i])))
            for i in range(CURVE_POINTS)
        ]
        self.draft = {"CPU": cpu, "GPU": gpu}
        key = self._draft_key()
        self.dirty_tables.discard(key)
        self.drafts.pop(key, None)
        self._slot_sig.pop(key, None)
        self._push_editors()
        self._refresh_curve_details()
        self._refresh_slot_buttons()
        pid = self.selected_profile
        name = self._profile_name(pid) if pid else "自定义挡位"
        self._send(("save_profile", src, pid, name, cpu, gpu))

    def _apply_temp_now(self):
        if self.closing:
            return
        ct = int(self._temp_widgets["CPU"]["slider"].get())
        gt = int(self._temp_widgets["GPU"]["slider"].get())
        self._temp_dirty = False
        self._temp_pending = (ct, gt)
        self._send(("set_temp", True, ct, gt, self._edit_source_name()))

    def _stop_temp_now(self):
        if self.closing:
            return
        ct = int(self._temp_widgets["CPU"]["slider"].get())
        gt = int(self._temp_widgets["GPU"]["slider"].get())
        self._temp_dirty = False
        self._temp_pending = None
        self._send(("set_temp", False, ct, gt, self._edit_source_name()))

    def _toggle_boost(self):
        st = self.snap.get("status") or {}
        boost = str(st.get("FanBoostEnable")) == "1"
        self._send(("boost", not boost))

    def _refresh_fixed_button(self, d):
        fixed = self._source_data(d).get("fixed") or {}
        enabled = bool(fixed.get("enabled"))
        pct = int(fixed.get("percent", 40))
        if not self._fixed_dirty and int(self.fixed_slider.get()) != pct:
            self.fixed_slider.set(pct)
        cur = int(self.fixed_slider.get())
        self._set(self.fixed_pct_lbl, text=f"{cur}%")
        if enabled and cur == pct:
            text = "关闭固定最低转速"
        elif enabled:
            text = "更新固定转速"
        else:
            text = "开启固定最低转速"
        if self._edit_source_name() != (d or {}).get("source"):
            text = "保存到该供电"
        if text != self._fixed_btn_text:
            self.fixed_btn.configure(text=text)
            self._fixed_btn_text = text

    def _on_fixed_slider(self, value):
        self._set(self.fixed_pct_lbl, text=f"{int(value)}%")
        self._fixed_dirty = True
        self._refresh_fixed_button(self.snap or {})

    def _toggle_fixed(self):
        src = self._edit_source_name()
        fixed = self._source_data().get("fixed") or {}
        enabled = bool(fixed.get("enabled"))
        pct = int(self.fixed_slider.get())
        want = not (enabled and pct == int(fixed.get("percent", 40)))
        self._fixed_dirty = False
        self._send(("fixed", want, pct, src))

    def _on_adaptive_toggle(self):
        want = bool(self.var_adaptive.get())
        self._adaptive_pending = want
        self._send(("set_adaptive", want, self._edit_source_name()))

    def _on_adaptive_toggle(self):
        want = bool(self.var_adaptive.get())
        self._adaptive_pending = want
        self._send(("set_adaptive", want))

    def _restore_original(self):
        src = self._edit_source_name()
        key = self._draft_key()
        self.dirty_tables.discard(key)
        self.drafts.pop(key, None)
        self._slot_sig.pop(key, None)
        self._send(("restore_source", src))

    def _restore_oem(self):
        self._send(("restore_oem",))

    def _restore_all(self):
        if not messagebox.askyesno(
            APP_TITLE,
            "恢复全部模式的改动前原曲线，并清除三个供电的挡位选择、固定最低转速与目标温度设定？"
            "（已保存的挡位名称和曲线仍保留）",
            parent=self.root,
        ):
            return
        self.dirty_tables.clear()
        self.drafts.clear()
        self._slot_sig.clear()
        self._send(("restore_all",))

    def _send_setting(self, pending_key: str, command_key: str, want: bool):
        self._pending_settings[pending_key] = bool(want)
        self._send(("set_setting", command_key, bool(want)))

    def _on_restore_setting(self):
        self._send_setting("restore_on_exit", "restore_on_exit", bool(self.var_restore.get()))

    def _on_auto_setting(self):
        self._send_setting("auto_reapply", "auto_reapply", bool(self.var_auto.get()))

    def _on_tray_setting(self):
        self._send_setting("minimize_to_tray", "minimize_to_tray", bool(self.var_bg.get()))

    def _on_policy_toggle(self, source: str):
        var = self._policy_vars[source]
        want = bool(var.get())
        if not want and not self.var_autostart.get():
            restricted_after = not all(bool(v.get()) for v in self._policy_vars.values())
            if restricted_after:
                self._enable_autostart("为在重启后继续执行供电限定，")
        self._send_setting(f"power_policy.{source}", f"allow_{source}", want)

    def _enable_autostart(self, reason: str = "") -> bool:
        """Turn on logon autostart and keep hidden tray mode usable."""
        ok, message = autostart_set(True)
        now = time.strftime("%H:%M:%S")
        if not ok:
            self.var_autostart.set(False)
            self._append_log(now, "error", f"设置开机自启动失败：{message}")
            return False
        self.var_autostart.set(True)
        self._send(("set_setting", "autostart", True))
        prefix = reason or "已"
        self._append_log(now, "info", f"{prefix}开启登录后静默自启动：{message}")
        if not self.var_bg.get():
            self.var_bg.set(True)
            self._send_setting("minimize_to_tray", "minimize_to_tray", True)
            self._append_log(now, "info", "已同时开启“关闭窗口后最小化到托盘”。")
        return True

    def _on_autostart_setting(self):
        want = bool(self.var_autostart.get())
        now = time.strftime("%H:%M:%S")
        restricted = not all(bool(v.get()) for v in self._policy_vars.values())
        if not want and restricted:
            self.var_autostart.set(True)
            self._append_log(
                now, "warn",
                "当前存在供电限定（部分供电类型不生效）：必须保留登录后静默自启动，"
                "重启后才能自动执行供电策略。如需关闭自启动，请先勾选全部供电类型。",
            )
            return
        if want:
            self._enable_autostart()
            return
        ok, message = autostart_set(False)
        if not ok:
            self.var_autostart.set(True)
            self._append_log(now, "error", f"设置开机自启动失败：{message}")
            return
        self._send(("set_setting", "autostart", False))
        self._append_log(now, "info", "已关闭登录后静默自启动。")

    # ------------------------------------------------------------ ui updates

    @staticmethod
    def _range_desc(values):
        try:
            nums = [int(x) for x in values]
        except (TypeError, ValueError):
            return "—"
        if not nums:
            return "—"
        if len(set(nums)) == 1:
            return f"{nums[0]}%"
        return f"{min(nums)}–{max(nums)}%"

    def _curve_summary(self, curve):
        if not isinstance(curve, dict):
            return "—"
        cpu = curve.get("CPU")
        gpu = curve.get("GPU")
        if not cpu or not gpu:
            return "—"
        return f"CPU {self._range_desc(cpu)} / GPU {self._range_desc(gpu)}"

    @staticmethod
    def _valid_curve(curve) -> bool:
        return (
            isinstance(curve, dict)
            and isinstance(curve.get("CPU"), list) and len(curve["CPU"]) == CURVE_POINTS
            and isinstance(curve.get("GPU"), list) and len(curve["GPU"]) == CURVE_POINTS
        )

    @staticmethod
    def _clamp_to(curve, floor):
        return {
            fan: [
                max(floor[fan][i], min(100, int(curve[fan][i])))
                for i in range(CURVE_POINTS)
            ]
            for fan in ("CPU", "GPU")
        }

    def _active_table(self, d=None):
        d = d if d is not None else (self.snap or {})
        return (d.get("status") or {}).get("FAN_TableName")

    @staticmethod
    def _labels_from_up(up, levels):
        labels = {}
        n_by = {}
        for fan in ("CPU", "GPU"):
            n = max(2, min(CURVE_POINTS, int((levels or {}).get(fan) or 10)))
            n_by[fan] = n
            ups = (up or {}).get(fan) or []
            first_up = ups[1] if len(ups) > 1 else None
            arr = []
            for i in range(CURVE_POINTS):
                if i == 0:
                    if isinstance(first_up, int) and 0 < first_up < 255:
                        arr.append(f"<{first_up}°")
                    else:
                        arr.append("起")
                else:
                    value = ups[i] if i < len(ups) else None
                    if isinstance(value, int) and 0 < value < 255:
                        arr.append(f"{value}°")
                    else:
                        arr.append("")
            labels[fan] = arr
        return labels, n_by

    def _edit_source_name(self, d=None) -> str:
        d = d or self.snap or {}
        src = self.edit_source
        if src not in POWER_KEYS:
            src = d.get("source") if d.get("source") in POWER_KEYS else "type_c"
            self.edit_source = src
        return src

    def _desired_curve_for(self, d=None) -> bool:
        """True when the current power source has a selected custom profile."""
        d = d or self.snap or {}
        src = d.get("source")
        sdata = (d.get("sources") or {}).get(src) or {}
        return bool(sdata.get("selected"))

    def _source_data(self, d=None) -> dict:
        d = d or self.snap or {}
        return (d.get("sources") or {}).get(self._edit_source_name(d)) or {}

    def _profile_name(self, pid) -> str:
        for prof in self._source_data().get("profiles") or []:
            if prof.get("id") == pid:
                return prof.get("name") or pid
        return str(pid or "自定义挡位")

    def _draft_key(self) -> str:
        return f"{self._edit_source_name()}|{self.selected_profile or ''}"

    def _selected_slot(self, d=None):
        d = d or self.snap or {}
        src = self._edit_source_name(d)
        sdata = self._source_data(d)
        profiles = sdata.get("profiles") or []
        ids = {p.get("id") for p in profiles}
        pid = self.selected_profile if self.selected_profile in ids else sdata.get("selected")
        if pid not in ids:
            pid = None
        self.selected_profile = pid
        prof = next((p for p in profiles if p.get("id") == pid), None)
        active_table = self._active_table(d)
        slot = next(
            (s for s in d.get("slots") or [] if s.get("table") == active_table), None
        ) or {}
        official = slot.get("official")
        official_source = slot.get("official_source")
        if not self._valid_curve(official) and self._valid_curve(d.get("official_curve")):
            official = d.get("official_curve")
            official_source = "live"
        up_temps = slot.get("up_temps")
        levels = slot.get("levels")
        if up_temps is None and self._valid_curve(d.get("official_curve")):
            points = d.get("temp_points") or {}
            up_temps = {
                "CPU": [p.get("UpT") if isinstance(p, dict) else None for p in points.get("CPU") or []],
                "GPU": [p.get("UpT") if isinstance(p, dict) else None for p in points.get("GPU") or []],
            }
            levels = d.get("temp_levels")
        return {
            "table": active_table,
            "active": src == d.get("source"),
            "label": f"{SOURCE_LABELS.get(src, src)} · {prof.get('name') if prof else '原厂曲线'}",
            "official": official,
            "official_source": official_source,
            "levels": levels,
            "up_temps": up_temps,
            "has_custom": prof is not None,
            "custom": (
                {"CPU": list(prof["CPU"]), "GPU": list(prof["GPU"])} if prof else None
            ),
            "profile_id": pid,
        }

    def _refresh_slot_buttons(self):
        d = self.snap or {}
        src = self._edit_source_name(d)
        sdata = self._source_data(d)
        current = d.get("source")
        for buttons in (self.source_buttons, getattr(self, "temp_source_buttons", {})):
            for key, btn in buttons.items():
                is_current = key == current
                selected = key == src
                text = ("● " if is_current else "") + SOURCE_LABELS.get(key, key)
                bg = "#1f2a36" if selected else "#161d25"
                fg = ACCENT if selected else ("#dbe6f0" if is_current else "#9fb2c4")
                border = ACCENT if selected else BORDER
                state = (text, bg, fg, border)
                cache_key = (str(btn), key)
                if self._source_btn_state.get(cache_key) != state:
                    btn.configure(text=text, bg=bg, fg=fg, highlightbackground=border)
                    self._source_btn_state[cache_key] = state

        profiles = sdata.get("profiles") or []
        selected = sdata.get("selected") if self.selected_profile is None else self.selected_profile
        sig = (
            src,
            tuple((p.get("id"), p.get("name")) for p in profiles),
            selected,
        )
        if sig != self._profile_ui_sig:
            self._profile_ui_sig = sig
            for child in self.profile_host.winfo_children():
                child.destroy()
            if not profiles:
                tk.Label(
                    self.profile_host, text="（无自定义挡位，当前跟随原厂曲线）",
                    font=self.f_sub, bg=BG, fg=MUTED,
                ).pack(side="left")
            for prof in profiles:
                active = prof.get("id") == selected
                b = tk.Button(
                    self.profile_host, text=prof.get("name") or "挡位",
                    command=lambda pid=prof.get("id"): self._select_profile(pid),
                    font=self.f_smallbtn,
                    bg="#22303d" if active else "#161d25",
                    fg=ACCENT if active else "#9fb2c4",
                    activebackground="#2b3b4a", activeforeground=TEXT,
                    relief="flat", bd=0, highlightthickness=1,
                    highlightbackground=ACCENT if active else BORDER,
                    cursor="hand2", padx=self._sp(8), pady=self._sp(3),
                )
                b.pack(side="left", padx=(0, self._sp(4)))

        if src == current:
            info = f"当前供电：{SOURCE_LABELS.get(current, current)} · 正在编辑"
        else:
            info = (
                f"当前供电：{SOURCE_LABELS.get(current, current or '未知')} · "
                f"正在编辑 {SOURCE_LABELS.get(src, src)}（保存后切换生效）"
            )
        self._set(self.source_info_lbl, text=info)
        if hasattr(self, "temp_source_info"):
            self._set(self.temp_source_info, text=info)
        hint = f"共 {len(profiles)} 个挡位" if profiles else ""
        self._set(self.profile_hint, text=hint)
        self._set(
            self.slot_info_lbl,
            text="曲线按供电独立保存；游戏/办公/狂暴仅把对应官方基准复制到草稿",
        )

    def _sync_curve_draft(self, d: dict, force: bool = False):
        self._edit_source_name(d)
        slot = self._selected_slot(d)
        official = slot.get("official")
        if not self._valid_curve(official):
            self.draft_loaded = False
            self.draft_actual = {"CPU": None, "GPU": None}
            for fan in ("CPU", "GPU"):
                self._set(
                    self.curve_detail[fan],
                    text="暂无官方基准数据：请切换到已连接的模式读取一次后再编辑。",
                )
                self.editors[fan].set_enabled(False)
            self._refresh_slot_buttons()
            self._refresh_curve_status()
            return
        floor = {
            "CPU": [max(0, min(100, int(x))) for x in official["CPU"]],
            "GPU": [max(0, min(100, int(x))) for x in official["GPU"]],
        }
        labels, n_by = self._labels_from_up(slot.get("up_temps"), slot.get("levels"))
        custom = slot.get("custom")
        want_custom = None
        if self._valid_curve(custom):
            want_custom = self._clamp_to(custom, floor)
        actual = None
        if slot.get("active"):
            live = d.get("curve")
            if self._valid_curve(live):
                actual = live
            elif self._valid_curve(d.get("applied_curve")):
                actual = d.get("applied_curve")
        self.draft_actual = {
            "CPU": list(actual["CPU"]) if actual else None,
            "GPU": list(actual["GPU"]) if actual else None,
        }
        key = self._draft_key()
        self.selected_table = key
        sig = (
            key,
            bool(slot.get("active")),
            tuple(floor["CPU"]), tuple(floor["GPU"]),
            tuple(labels["CPU"]), tuple(labels["GPU"]),
            n_by["CPU"], n_by["GPU"],
            tuple(want_custom["CPU"]) if want_custom else None,
            tuple(want_custom["GPU"]) if want_custom else None,
            tuple(actual["CPU"]) if actual else None,
            tuple(actual["GPU"]) if actual else None,
        )
        if not force and sig == self._slot_sig.get(key) and self._loaded_slot == key:
            self._refresh_slot_buttons()
            return
        self._slot_sig[key] = sig
        self.draft_floor = floor
        self._curve_labels = labels
        self._curve_n = n_by
        if key in self.dirty_tables:
            base = self.drafts.get(key) or self.draft
            self.draft = self._clamp_to(base, floor)
        else:
            base = want_custom or floor
            self.draft = self._clamp_to(base, floor)
            self.drafts.pop(key, None)
        self.draft_loaded = True
        self._loaded_slot = key
        self._push_editors()
        self._refresh_curve_details()
        self._refresh_slot_buttons()

    def _apply_state(self, d: dict, force: bool = False):
        if not isinstance(d, dict):
            return
        self.snap = d
        if not force and not self.closing and self.root.state() in ("withdrawn", "iconic"):
            # Hidden in the tray / minimized: keep the latest snapshot only.
            # The full UI render runs once when the window is shown again.
            return
        if not self._source_pinned:
            current = d.get("source")
            if current in POWER_KEYS and current != self.edit_source:
                self.edit_source = current
                self.selected_profile = None
                self._temp_targets_loaded = False
                self._fixed_dirty = False
                self._profile_ui_sig = None
        connected = bool(d.get("connected"))
        busy = bool(d.get("busy"))
        mode = d.get("mode") or "offline"
        safety = mode == "protection"
        st = d.get("status") or {}
        des = d.get("desired") or {}
        tc = d.get("temp_control") or {}
        power_label = d.get("power_label") or "供电状态未知"
        gate_on = bool(d.get("gate_on"))
        gate_allows = bool(d.get("gate_allows"))
        s = d.get("settings") or {}

        self._set(
            self.conn_lbl,
            text="● 已连接" if connected else "● 未连接",
            fg=GOOD if connected else BAD,
        )

        if mode == "offline":
            text = ("未连接", BAD, "请确认“机械革命电竞控制台”的后台服务（GCUBridge / GCUService）正在运行。")
        elif mode == "protection":
            text = ("风扇保护中", BAD, "固件过热保护生效，OEM 服务强制使用默认风扇表；手动控制已暂停。")
        elif mode == "boost":
            text = ("强冷 100%", WARN, "原厂全局强冷开启，覆盖所有风扇曲线。")
        elif mode == "paused":
            bits = []
            curves = des.get("curves") or {}
            if curves:
                names = "、".join(table_short_label(n) for n in curves)
                bits.append(f"自定义曲线（{names}）")
            if tc.get("enabled"):
                bits.append(f"目标温度（CPU {tc.get('cpu_target')}°C / GPU {tc.get('gpu_target')}°C）")
            fixed_snap = d.get("fixed") or {}
            if fixed_snap.get("enabled"):
                bits.append(f"固定最低转速 {int(fixed_snap.get('percent', 40))}%")
            if des.get("boost") is not None:
                bits.append("强冷" + ("开启" if des.get("boost") else "关闭"))
            want = "、".join(bits) if bits else "风扇设定"
            text = (
                "等待允许的供电",
                WARN,
                f"当前为{power_label}且未勾选该供电类型：已恢复原曲线；已记住 {want}，切换到已勾选的供电后自动应用。",
            )
        elif mode == "temp":
            baseline = "本模式自定义曲线" if self._desired_curve_for(d) else "本模式官方基准曲线"
            fx = d.get("fixed") or {}
            fx_note = ""
            if fx.get("enabled"):
                fx_note = f" · 固定最低转速 {int(fx.get('percent', 40))}% 同时生效"
            text = (
                "目标温度控制中",
                ACCENT,
                f"基准：{baseline} · 目标 CPU {tc.get('cpu_target')}°C / GPU {tc.get('gpu_target')}°C · "
                f"动态偏移 CPU +{tc.get('offset_cpu', 0)}% / GPU +{tc.get('offset_gpu', 0)}%（{power_label}）{fx_note}。",
            )
        elif mode == "fixed":
            pct = int((d.get("fixed") or {}).get("percent", 40))
            baseline = "本模式自定义曲线" if self._desired_curve_for(d) else "本模式官方基准曲线"
            text = (
                "固定最低转速保持中",
                ACCENT,
                f"基准：{baseline} · 低于 {pct}% 的点抬到 {pct}%，更高的点保持原值（{power_label}）。",
            )
        elif mode == "curve":
            text = (
                "自定义曲线保持中",
                ACCENT,
                f"当前曲线 {self._curve_summary(d.get('applied_curve') or d.get('curve'))}，每点不低于官方基准（{power_label}）。",
            )
        else:
            hint = "由原厂/控制台风扇曲线按温度自动调度。"
            if not gate_allows and connected:
                hint = f"当前为{power_label}，该供电未勾选；仅在已勾选的供电类型下应用设定。"
            text = ("跟随原厂曲线", GOOD, hint)

        self._set(self.mode_lbl, text=text[0], fg=text[1])
        self._set(self.mode_bar, bg=text[1])
        self._set(self.mode_hint, text=text[2])
        if not connected and d.get("error"):
            self._set(self.mode_hint, text=str(d.get("error"))[:160])

        self._set(
            self.busy_lbl,
            text="正在退出并还原…" if self.closing else (d.get("busy") or ""),
        )

        def setv(lbl, v):
            self._set(lbl, text="—" if v is None else str(v))

        setv(self.m_temp, d.get("cpu_temp"))
        setv(self.m_gpu0, 0 if d.get("gpu0_temp") is None else d.get("gpu0_temp"))
        setv(self.m_gpu1, 0 if d.get("gpu1_temp") is None else d.get("gpu1_temp"))

        # ---- settings page info
        prof = st.get("ProfileName") or "—"
        table = st.get("FAN_TableName") or "—"
        be = st.get("FanBoostEnable")
        boost_txt = "—" if be is None else ("开" if str(be) == "1" else "关")
        mode_short = {
            "offline": "未连接", "protection": "固件保护中", "boost": "原厂强冷 100%",
            "paused": "暂停（等待允许的供电）", "curve": "自定义曲线保持中",
            "fixed": "固定最低转速保持中", "temp": "目标温度控制中",
            "auto": "跟随原厂曲线",
        }.get(mode, mode)
        mode_title = (d.get("mode_info") or {}).get("title") or "—"
        self._set(
            self.meta_lbl,
            text=(
                f"供电      {power_label}\n"
                f"操作模式  {mode_title}\n"
                f"性能配置  {prof}\n"
                f"风扇表    {table}\n"
                f"强冷      {boost_txt}\n"
                f"控制状态  {mode_short}"
            )
        )
        gpu_rpm = d.get("gpu_rpm")
        cpu_usage = d.get("cpu_usage")
        extra = []
        if d.get("rpm") is not None:
            extra.append(f"CPU 风扇 {d.get('rpm')} RPM")
        if gpu_rpm is not None:
            extra.append(f"GPU 风扇 {gpu_rpm} RPM")
        if cpu_usage is not None:
            extra.append(f"CPU 占用 {cpu_usage}%")
        prof_bits = []
        for src_key, src_data in (d.get("sources") or {}).items():
            count = len(src_data.get("profiles") or [])
            if count:
                prof_bits.append(f"{SOURCE_LABELS.get(src_key, src_key)} {count}")
        self._set(
            self.curve_lbl,
            text=(
                f"当前曲线  {self._curve_summary(d.get('curve'))}\n"
                f"官方基准  {self._curve_summary(d.get('official_curve'))}\n"
                f"自定义挡位  {'、'.join(prof_bits) if prof_bits else '无'}\n"
                f"固定最低  {int((d.get('fixed') or {}).get('percent', 40))}% · "
                f"{'开' if (d.get('fixed') or {}).get('enabled') else '关'}\n"
                + ("  ·  ".join(extra) if extra else "")
            )
        )
        if d.get("has_backup"):
            self._set(
                self.backup_lbl,
                text=f"原曲线备份：{d.get('backup_saved_at') or '未知时间'}",
            )
        else:
            self._set(self.backup_lbl, text="原曲线备份：无")

        # ---- power policy + behavior checkboxes (keep pending user intent)
        policy = d.get("power_policy") or s.get("power_policy") or {}
        for source, var in self._policy_vars.items():
            key = f"power_policy.{source}"
            val = bool(policy.get(source))
            if key in self._pending_settings:
                if val == self._pending_settings[key]:
                    self._pending_settings.pop(key, None)
                    if bool(var.get()) != val:
                        var.set(val)
            elif bool(var.get()) != val:
                var.set(val)

        for key, var in (
            ("restore_on_exit", self.var_restore),
            ("auto_reapply", self.var_auto),
            ("minimize_to_tray", self.var_bg),
        ):
            val = bool(s.get(key))
            if key in self._pending_settings:
                if val == self._pending_settings[key]:
                    self._pending_settings.pop(key, None)
                    if bool(var.get()) != val:
                        var.set(val)
            elif bool(var.get()) != val:
                var.set(val)

        # A reboot can only enforce the power policy if the app starts again.
        if gate_on and not self._autostart_guard_done:
            self._autostart_guard_done = True
            if not self.var_autostart.get():
                self._enable_autostart("检测到供电限定已开启，")

        # ---- fixed minimum duty + adaptive mode widgets
        fixed_snap = d.get("fixed") or {}
        fixed_on = bool(fixed_snap.get("enabled"))
        fixed_pct = int(fixed_snap.get("percent", 40))
        if self._fixed_pending is not None:
            if (fixed_on, fixed_pct) == self._fixed_pending:
                self._fixed_pending = None
        if self._fixed_pending is None:
            if not self._fixed_dirty and self.fixed_slider.get() != fixed_pct:
                self.fixed_slider.set(fixed_pct)
            self.fixed_pct_lbl.configure(text=f"{int(self.fixed_slider.get())}%")
        self._refresh_fixed_button(d)
        adaptive = bool(tc.get("adaptive"))
        if self._adaptive_pending is not None:
            if adaptive == self._adaptive_pending:
                self._adaptive_pending = None
        if self._adaptive_pending is None and bool(self.var_adaptive.get()) != adaptive:
            self.var_adaptive.set(adaptive)

        # ---- curve editor sync + state label
        self._sync_curve_draft(d)
        self._refresh_slot_buttons()
        self._refresh_curve_status()

        # ---- target page
        self._sync_temp_widgets(d)

        # ---- control enablement
        enabled = connected and not busy and not safety and not self.closing and not self._closed
        self._controls_enabled = enabled
        wstate = "normal" if enabled else "disabled"
        slot = self._selected_slot(d) or {}
        slot_ok = self._valid_curve(slot.get("official"))
        edit_src = self._edit_source_name(d)
        edit_current = edit_src == d.get("source")
        edit_data = self._source_data(d)
        edit_fixed = edit_data.get("fixed") or {}
        edit_temp = edit_data.get("temp") or {}
        if not edit_current:
            apply_text = f"保存到{SOURCE_LABELS.get(edit_src, edit_src)}（切换后生效）"
        elif slot.get("profile_id"):
            apply_text = "应用自定义挡位并保持"
        else:
            apply_text = "保存为新挡位（当前供电）"
        self._set(
            self.apply_curve_btn,
            text=apply_text,
            state=wstate if slot_ok else "disabled",
        )
        can_restore = bool(
            slot.get("has_custom")
            or edit_fixed.get("enabled")
            or edit_temp.get("enabled")
            or (edit_current and (d.get("has_backup") or mode in ("curve", "temp")))
        )
        self._set(
            self.restore_btn,
            text=("恢复当前供电原曲线" if edit_current else "清除该供电的控制设定"),
            state="normal" if (enabled and can_restore) else "disabled",
        )
        self._set(self.oem_btn, state=wstate if edit_current else "disabled")
        self._set(
            self.boost_btn,
            text="关闭强冷" if str(be) == "1" else "开启强冷 100%",
            state=wstate,
        )
        for b in self._preset_buttons:
            self._set(b, state=wstate if slot_ok else "disabled")
        self.editors["CPU"].set_enabled(enabled and slot_ok)
        self.editors["GPU"].set_enabled(enabled and slot_ok)
        for fan in ("CPU", "GPU"):
            self._temp_widgets[fan]["slider"].set_enabled(enabled)
        self.fixed_slider.set_enabled(enabled)
        self._set(self.fixed_btn, state=wstate)
        self._set(self.cb_adaptive, state=wstate)
        temp_enabled = bool((self._source_data(d).get("temp") or {}).get("enabled"))
        self._set(self.temp_apply_btn, state=wstate)
        self._set(
            self.temp_stop_btn,
            state="normal" if (enabled and temp_enabled) else "disabled",
        )

        cstate = "normal" if (connected and not busy and not self.closing and not self._closed) else "disabled"
        for cb in (self.cb_restore, self.cb_auto, self.cb_bg,
                   self.cb_allow_ac, self.cb_allow_typec, self.cb_allow_battery):
            self._set(cb, state=cstate)
        self._set(
            self.cb_autostart,
            state="normal" if (not self.closing and not self._closed) else "disabled",
        )
        self._set(self.restore_all_btn, state=cstate)
        self._set(self.exit_btn, state="normal" if not self.closing else "disabled")

    def _append_log(self, ts, level, text):
        try:
            self.log_text.configure(state="normal")
            self.log_text.insert(
                "end", f"{ts}  {text}\n",
                level if level in ("info", "warn", "error", "ok") else "info",
            )
            self.log_text.configure(state="disabled")
            self.log_text.see("end")
            root_line = int(self.log_text.index("end-1c").split(".")[0])
            if root_line > 400:
                self.log_text.configure(state="normal")
                self.log_text.delete("1.0", "50.0")
                self.log_text.configure(state="disabled")
        except tk.TclError:
            pass

    def _show_window(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(150, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except tk.TclError:
            pass
        if self.snap and not self._closed:
            snap = self.snap
            self.root.after(80, lambda: self._apply_state(snap, force=True))

    def _pump(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg.get("type")
                if kind == "state":
                    self._apply_state(msg.get("data") or {})
                elif kind == "log":
                    self._append_log(
                        msg.get("time") or time.strftime("%H:%M:%S"),
                        msg.get("level") or "info",
                        msg.get("text") or "",
                    )
                elif kind == "closed":
                    self._closed = True
        except queue.Empty:
            pass

        if self._show_event.is_set():
            self._show_event.clear()
            if not self.closing and not self._closed:
                self._show_window()
        if self._tray_exit_event.is_set():
            self._tray_exit_event.clear()
            if not self.closing:
                self._on_close()

        try:
            visible = self.root.state() not in ("withdrawn", "iconic")
        except tk.TclError:
            visible = False
        if visible != self._last_visibility:
            self._last_visibility = visible
            self._send(("visibility", visible))

        if self._closed:
            self._stop_tray()
            if not self._destroyed:
                self._destroyed = True
                try:
                    self.root.destroy()
                except tk.TclError:
                    pass
            return
        try:
            delay = UI_PUMP_MS if self.root.winfo_viewable() else HIDDEN_PUMP_MS
            self.root.after(delay, self._pump)
        except tk.TclError:
            pass

    def _stop_tray(self):
        tray = self._tray
        self._tray = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass

    # --------------------------------------------------------------- closing

    def _on_window_close(self):
        if self.closing or self._closed:
            return
        minimize = bool((self.snap.get("settings") or {}).get("minimize_to_tray", self.var_bg.get()))
        if minimize and self._tray_ok:
            self.root.withdraw()
            self._append_log(
                time.strftime("%H:%M:%S"), "info",
                "已最小化到托盘，后台继续运行；右键托盘图标可显示主界面或退出。",
            )
            return
        self._on_close()

    def _on_close(self):
        if self.closing:
            return
        self.closing = True
        try:
            for editor in self.editors.values():
                editor.set_enabled(False)
            for w in self._temp_widgets.values():
                w["slider"].set_enabled(False)
        except tk.TclError:
            pass
        for w in (
            self.apply_curve_btn, self.restore_btn, self.oem_btn, self.boost_btn,
            self.temp_apply_btn, self.temp_stop_btn, self.exit_btn,
            self.cb_restore, self.cb_auto, self.cb_bg, self.cb_autostart,
            self.cb_allow_ac, self.cb_allow_typec, self.cb_allow_battery,
        ):
            try:
                w.configure(state="disabled")
            except tk.TclError:
                pass
        for b in self._preset_buttons:
            try:
                b.configure(state="disabled")
            except tk.TclError:
                pass
        self.busy_lbl.configure(text="正在退出并还原…")
        self.engine.request_quit()
        self.root.after(12000, self._force_close)

    def _force_close(self):
        if not self._destroyed:
            self._destroyed = True
            self._stop_tray()
            try:
                self.root.destroy()
            except tk.TclError:
                pass


def main() -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    start_hidden = any(a in ("--background", "--minimized", "--autostart") for a in sys.argv[1:])

    if start_hidden:
        saved = load_state()
        if not bool(saved.get("settings", {}).get("autostart")):
            # A stale launcher from an older version must not start the new
            # build. Clean it up silently instead of opening a window.
            autostart_set(False)
            return 0

    handle, already = _acquire_single_instance()
    if already:
        if not start_hidden:
            if not fan_tray.signal_show():
                r = tk.Tk()
                r.withdraw()
                messagebox.showinfo(APP_TITLE, "风扇控制程序已在运行。")
                r.destroy()
        return 0

    root = tk.Tk()
    if start_hidden:
        root.withdraw()
    try:
        app = FanGUI(root, start_hidden=start_hidden)
        root.protocol("WM_DELETE_WINDOW", app._on_window_close)
        root.mainloop()
    finally:
        if handle:
            try:
                ctypes.WinDLL("kernel32").CloseHandle(handle)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
