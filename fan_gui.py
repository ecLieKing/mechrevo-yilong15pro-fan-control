#!/usr/bin/env python3
"""Tkinter front end for MECHREVO fan control."""

from __future__ import annotations

import copy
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
from tkinter import ttk

import fan_tray
from fan_core import (
    CURVE_POINTS,
    POWER_KEYS,
    FanEngine,
    MAX_DUTY,
    MIN_DUTY,
    TEMP_CPU_DEFAULT,
    TEMP_GPU_DEFAULT,
    TEMP_MAX,
    TEMP_MIN,
    load_state,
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

SURFACE = "#202b38"
SURFACE_HOVER = "#263c49"
DISABLED = "#798999"
SOURCE_LABELS = {"ac": "圆口 240W", "type_c": "Type-C 100W", "battery": "电池"}
FANS = ("CPU", "GPU")
STATUS_LABELS = {
    "offline": "OEM 服务离线",
    "waiting": "等待切换供电",
    "paused": "供电策略已暂停",
    "protection": "固件风扇保护中",
    "boost": "强冷已开启",
    "pending": "等待应用",
    "applied": "配置已应用",
    "auto": "跟随控制台",
    "failed": "配置应用失败",
    "yielded": "已让位给控制台",
}
STATUS_COLORS = {
    "offline": BAD, "protection": BAD, "failed": BAD,
    "waiting": WARN, "paused": WARN, "boost": WARN, "pending": WARN, "yielded": WARN,
    "applied": GOOD, "auto": GOOD,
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
        enabled = bool(enabled)
        if enabled == self.enabled:
            return
        self.enabled = enabled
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
        self.has_floor = False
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
        if self.has_floor:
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
        self.has_floor = floor is not None
        fl = [max(0, min(100, int(v))) for v in (floor or [])[:CURVE_POINTS]]
        fl += [0] * (CURVE_POINTS - len(fl))
        vals = [max(0, min(100, int(v))) for v in list(values)[:CURVE_POINTS]]
        vals += fl[len(vals):]
        self.floor = fl
        self.values = [max(self.floor[i], vals[i]) for i in range(CURVE_POINTS)]
        if isinstance(actual, list) and len(actual) >= CURVE_POINTS:
            self.actual = [
                max(0, min(100, int(actual[i])))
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
    def __init__(self, root: tk.Tk, start_hidden=False, engine=None,
                 init_autostart=True, init_tray=True):
        self.root = root
        self.q = queue.Queue()
        self.snap = {}
        self.closing = self._closed = self._destroyed = False
        self._start_hidden = start_hidden
        self._tray = None
        self._tray_ok = False
        self._show_event = threading.Event()
        self._tray_exit_event = threading.Event()
        self._last_visibility = None
        self._pending_settings = {}
        self._cache = {}
        self._request_id = 0
        self._pending_config = None
        self.edit_source = None
        self.choices = {}
        self.drafts = {}
        self.messages = {}
        self.follow_notice = None
        self.form_key = None
        self.form = None
        self.loading_form = False
        self.curves_open = False
        self.chart_signature = None

        self._build()
        if engine is None:
            self.engine = FanEngine(self.q.put)
            self.engine.start()
        else:
            self.engine = engine
        if init_autostart:
            self._init_autostart_var()
        else:
            self.var_autostart.set(bool(engine.state.get("settings", {}).get("autostart")))
        if init_tray:
            self._init_tray()
        self._append_log(time.strftime("%H:%M:%S"), "info", "正在连接 OEM 服务。")
        self.root.after(UI_PUMP_MS, self._pump)

    def _sp(self, n):
        return round(n * self.scale)

    def _set(self, widget, **options):
        cache = self._cache.setdefault(widget, {})
        changes = {k: v for k, v in options.items() if k not in cache or cache[k] != v}
        if changes:
            widget.configure(**changes)
            cache.update(changes)

    def _label(self, parent, text="", *, font=None, fg=TEXT, **opts):
        return tk.Label(parent, text=text, font=font or self.f_body, fg=fg,
                        bg=parent["bg"], anchor="w", justify="left", **opts)

    def _frame(self, parent):
        return tk.Frame(parent, bg=parent["bg"])

    def _card(self, parent, x=15, y=10):
        card = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        inner = self._frame(card)
        inner.pack(fill="both", expand=True, padx=self._sp(x), pady=self._sp(y))
        return card, inner

    def _button(self, parent, text, command, *, accent=False, compact=False):
        return tk.Button(
            parent, text=text, command=command, font=self.f_small if compact else self.f_bold,
            bg=ACCENT if accent else SURFACE, fg=BG if accent else TEXT,
            activebackground="#89e2eb" if accent else SURFACE_HOVER,
            activeforeground=BG if accent else TEXT, disabledforeground=DISABLED,
            relief="flat", bd=0, highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT_DIM, cursor="hand2",
            padx=self._sp(12), pady=self._sp(4 if compact else 7),
        )

    def _check(self, parent, text, var, command):
        return tk.Checkbutton(
            parent, text=text, variable=var, command=command, font=self.f_body,
            bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
            selectcolor=CARD_DARK, disabledforeground=DISABLED, anchor="w",
            bd=0, highlightthickness=0, cursor="hand2",
        )

    def _separator(self, parent):
        tk.Frame(parent, height=1, bg=BORDER).pack(fill="x", pady=self._sp(5))

    def _build(self):
        root = self.root
        root.title(APP_TITLE)
        root.configure(bg=BG)
        try:
            root.iconbitmap(_resource("assets/fan.ico"))
        except tk.TclError:
            pass
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        family = "Microsoft YaHei UI"
        self.f_title = tkfont.Font(family=family, size=21, weight="bold")
        self.f_state = tkfont.Font(family=family, size=18, weight="bold")
        self.f_bold = tkfont.Font(family=family, size=10, weight="bold")
        self.f_value = tkfont.Font(family=family, size=23, weight="bold")
        self.f_body = tkfont.Font(family=family, size=10)
        self.f_small = tkfont.Font(family=family, size=9)
        self.f_axis = tkfont.Font(family="Segoe UI", size=8)

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Vertical.TScrollbar", background=SURFACE, troughcolor=CARD_DARK,
                        bordercolor=CARD_DARK, arrowcolor=MUTED, gripcount=0)
        style.configure("Config.TCombobox", background=SURFACE, bordercolor=BORDER,
                        arrowcolor=MUTED, lightcolor=BORDER, darkcolor=BORDER)
        style.map("Config.TCombobox", fieldbackground=[("readonly", CARD_DARK)],
                  foreground=[("disabled", DISABLED), ("readonly", TEXT)],
                  selectbackground=[("readonly", CARD_DARK)], selectforeground=[("readonly", TEXT)])
        root.option_add("*TCombobox*Listbox.background", CARD_DARK)
        root.option_add("*TCombobox*Listbox.foreground", TEXT)
        root.option_add("*TCombobox*Listbox.selectBackground", SURFACE_HOVER)
        root.option_add("*TCombobox*Listbox.selectForeground", TEXT)

        shell = self._frame(root)
        shell.pack(fill="both", expand=True, padx=self._sp(22), pady=self._sp(14))
        header = self._frame(shell)
        header.pack(fill="x")
        self._label(header, APP_TITLE, font=self.f_title).pack(side="left")
        self.conn_lbl = self._label(header, "● 正在连接", fg=MUTED, font=self.f_small)
        self.conn_lbl.pack(side="right")
        nav = self._frame(shell)
        nav.pack(fill="x", pady=(self._sp(10), 0))
        self.nav = {}
        for key, title in (("overview", "总览"), ("config", "配置"), ("settings", "设置与诊断")):
            item = self._frame(nav)
            item.pack(side="left", padx=(0, self._sp(6)))
            btn = self._button(item, title, lambda k=key: self._show_tab(k))
            btn.pack(fill="x")
            line = tk.Frame(item, bg=BG, height=self._sp(2))
            line.pack(fill="x")
            self.nav[key] = btn, line
        tk.Frame(shell, bg=BORDER, height=1).pack(fill="x", pady=(0, self._sp(10)))
        host = self._frame(shell)
        host.pack(fill="both", expand=True)
        self.pages = {name: self._frame(host) for name in self.nav}
        self._build_overview(self.pages["overview"])
        self._build_config(self.pages["config"])
        self._build_settings(self.pages["settings"])
        self._show_tab("overview")

        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        width = min(self._sp(1100), sw - self._sp(30))
        height = min(self._sp(710), sh - self._sp(55))
        root.geometry(f"{width}x{height}+{(sw - width) // 2}+{(sh - height) // 3}")
        root.minsize(min(self._sp(865), width), min(self._sp(570), height))

    def _build_overview(self, page):
        hero, inside = self._card(page, y=12)
        hero.pack(fill="x")
        left = self._frame(inside)
        left.pack(side="left", fill="x", expand=True)
        self.over_context = self._label(left, "供电未知 · OEM 模式未知", font=self.f_small, fg=MUTED)
        self.over_context.pack(anchor="w")
        self.over_state = self._label(left, "正在连接", font=self.f_state)
        self.over_state.pack(anchor="w", pady=self._sp(3))
        self.over_active = self._label(left, "当前配置  —")
        self.over_active.pack(anchor="w")
        self.over_notice = self._label(left, font=self.f_small, fg=MUTED, wraplength=self._sp(580))
        self.over_notice.pack(anchor="w")
        actions = self._frame(inside)
        actions.pack(side="right")
        self.boost_btn = self._button(actions, "开启临时强冷", self._toggle_boost, accent=True)
        self.boost_btn.pack(fill="x")
        self.follow_btn = self._button(actions, "跟随控制台", self._follow_oem)
        self.follow_btn.pack(fill="x", pady=(self._sp(5), 0))

        telemetry = self._frame(page)
        telemetry.pack(fill="x", pady=self._sp(8))
        self.metrics = {}
        for col, (key, label, unit) in enumerate((
            ("cpu_temp", "CPU 温度", "°C"), ("gpu_temp", "GPU 温度", "°C"),
            ("rpm", "CPU 风扇", "RPM"), ("gpu_rpm", "GPU 风扇", "RPM"),
        )):
            telemetry.columnconfigure(col, weight=1, uniform="metrics")
            card, inside = self._card(telemetry, x=12, y=8)
            card.grid(row=0, column=col, sticky="nsew", padx=(0, self._sp(7) if col < 3 else 0))
            self._label(inside, label, font=self.f_small, fg=MUTED).pack(anchor="w")
            row = self._frame(inside)
            row.pack(fill="x")
            value = self._label(row, "—", font=self.f_value)
            value.pack(side="left")
            self._label(row, unit, font=self.f_small, fg=MUTED).pack(
                side="left", anchor="s", padx=(self._sp(4), 0), pady=(0, self._sp(4)))
            self.metrics[key] = value

        feature_card, inside = self._card(page, y=7)
        feature_card.pack(fill="x")
        self._label(inside, "当前运行的功能", font=self.f_bold).pack(anchor="w")
        self.feature_labels = {}
        for key, title in (("curve", "自定义曲线"), ("fixed", "固定最低转速"), ("temp", "目标温度")):
            row = self._frame(inside)
            row.pack(fill="x")
            self._label(row, title, font=self.f_small, fg=MUTED, width=15).pack(side="left")
            value = self._label(row, "—", font=self.f_small)
            value.pack(side="left", fill="x", expand=True)
            self.feature_labels[key] = value

        self._label(page, "供电策略", font=self.f_bold).pack(anchor="w", pady=(self._sp(8), self._sp(4)))
        policy = self._frame(page)
        policy.pack(fill="x")
        self.policy_cards = {}
        for col, source in enumerate(POWER_KEYS):
            policy.columnconfigure(col, weight=1, uniform="power")
            card, inside = self._card(policy, x=11, y=6)
            card.grid(row=0, column=col, sticky="nsew", padx=(0, self._sp(7) if col < 2 else 0))
            title = self._button(inside, SOURCE_LABELS[source], lambda s=source: self._open_source(s), compact=True)
            title.pack(fill="x")
            rule = self._label(inside, "—", font=self.f_small, fg=MUTED)
            rule.pack(fill="x", pady=(self._sp(3), 0))
            selected = self._label(inside, "—", font=self.f_small, fg=MUTED, width=20)
            selected.pack(fill="x")
            self.policy_cards[source] = card, title, rule, selected

    def _build_config(self, page):
        footer, actions = self._card(page, y=7)
        footer.pack(side="bottom", fill="x", pady=(self._sp(7), 0))
        self.use_btn = self._button(actions, "使用此配置", self._activate_config, accent=True)
        self.use_btn.pack(side="right")
        self.save_btn = self._button(actions, "保存配置", self._save_config)
        self.save_btn.pack(side="right", padx=self._sp(7))
        self.form_status = self._label(actions, font=self.f_small, fg=MUTED, wraplength=self._sp(500))
        self.form_status.pack(side="left", fill="x", expand=True)

        pane = self._frame(page)
        pane.pack(fill="both", expand=True)
        canvas = tk.Canvas(pane, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(pane, orient="vertical", command=canvas.yview)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.configure(yscrollcommand=scroll.set)
        self.config_canvas = canvas
        body = tk.Frame(canvas, bg=BG)
        child = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(child, width=e.width))
        self.root.bind("<MouseWheel>", self._scroll_config)

        card, inner = self._card(body, y=7)
        card.pack(fill="x")
        self._label(inner, "供电类型", font=self.f_bold).pack(side="left", padx=(0, self._sp(12)))
        self.source_btns = {}
        for source in POWER_KEYS:
            button = self._button(inner, SOURCE_LABELS[source], lambda s=source: self._select_source(s), compact=True)
            button.pack(side="left", padx=(0, self._sp(5)))
            self.source_btns[source] = button
        self.source_status = self._label(inner, font=self.f_small, fg=MUTED)
        self.source_status.pack(side="right")

        card, inner = self._card(body, y=8)
        card.pack(fill="x", pady=self._sp(7))
        row = self._frame(inner)
        row.pack(fill="x")
        self._label(row, "配置库", font=self.f_bold).pack(side="left", padx=(0, self._sp(15)))
        self.profile_combo = ttk.Combobox(row, state="readonly", style="Config.TCombobox",
                                          font=self.f_body, width=21)
        self.profile_combo.pack(side="left", padx=(0, self._sp(8)))
        self.profile_combo.bind("<<ComboboxSelected>>", self._select_profile)
        self.new_btn = self._button(row, "新建配置", self._new_profile, compact=True)
        self.new_btn.pack(side="left")
        self.delete_btn = self._button(row, "删除", self._delete_profile, compact=True)
        self.delete_btn.pack(side="left", padx=self._sp(5))
        self.config_status = self._label(inner, font=self.f_small, fg=MUTED)
        self.config_status.pack(fill="x", pady=(self._sp(4), 0))

        card, inner = self._card(body, y=8)
        card.pack(fill="x")
        row = self._frame(inner)
        row.pack(fill="x", pady=(0, self._sp(3)))
        self._label(row, "配置名称", font=self.f_bold, width=13).pack(side="left")
        self.var_name = tk.StringVar()
        self.var_name.trace_add("write", self._change_name)
        self.name_entry = tk.Entry(
            row, textvariable=self.var_name, font=self.f_body, bg=CARD_DARK, fg=TEXT,
            disabledbackground=CARD_DARK, disabledforeground=DISABLED, insertbackground=TEXT,
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT_DIM, width=25,
        )
        self.name_entry.pack(side="left", ipady=self._sp(4))
        self.var_curve = tk.BooleanVar()
        self.var_fixed = tk.BooleanVar()
        self.var_temp = tk.BooleanVar()
        self.var_adaptive = tk.BooleanVar()

        self._separator(inner)
        row = self._frame(inner)
        row.pack(fill="x")
        self.curve_check = self._check(row, "自定义曲线", self.var_curve, self._toggle_curve)
        self.curve_check.pack(side="left")
        self.curve_hint = self._label(row, font=self.f_small, fg=MUTED)
        self.curve_hint.pack(side="left", padx=self._sp(8))
        self.curve_toggle = self._button(row, "展开曲线", self._toggle_curves, compact=True)
        self.curve_toggle.pack(side="right")

        self._separator(inner)
        row = self._frame(inner)
        row.pack(fill="x")
        self.fixed_check = self._check(row, "固定最低转速", self.var_fixed, self._change_features)
        self.fixed_check.pack(side="left")
        self.fixed_slider, self.fixed_value = self._slider(row, MIN_DUTY, MAX_DUTY, 40, "%")

        self._separator(inner)
        row = self._frame(inner)
        row.pack(fill="x")
        self.temp_check = self._check(row, "目标温度", self.var_temp, self._change_features)
        self.temp_check.pack(side="left")
        self.temp_sliders = {}
        for fan, default in (("CPU", TEMP_CPU_DEFAULT), ("GPU", TEMP_GPU_DEFAULT)):
            target = self._frame(row)
            target.pack(side="left", fill="x", expand=True, padx=(self._sp(9), 0))
            self._label(target, fan, font=self.f_small, fg=MUTED).pack(side="left")
            self.temp_sliders[fan] = self._slider(target, TEMP_MIN, TEMP_MAX, default, "°C")
        self.adaptive_check = self._check(row, "自适应", self.var_adaptive, self._change_features)
        self.adaptive_check.pack(side="right", padx=(self._sp(8), 0))
        self._build_curves(body)

    def _slider(self, parent, lo, hi, default, unit):
        value = self._label(parent, f"{default}{unit}", font=self.f_small, fg=ACCENT, width=5)
        value.pack(side="right")
        slider = FanSlider(parent, lo, hi, value=default, command=lambda _v: self._change_features(),
                           height=self._sp(24), width=self._sp(75))
        slider.pack(side="left", fill="x", expand=True, padx=(self._sp(7), 0))
        return slider, value

    def _build_curves(self, body):
        self.curve_wrap, inside = self._card(body, x=11, y=6)
        row = self._frame(inside)
        row.pack(fill="x")
        self._label(row, "曲线预设", font=self.f_bold).pack(side="left", padx=(0, self._sp(6)))
        self.preset_btns = []
        for title, preset in (
            ("官方基准", 0), ("温和 +10", 10), ("性能 +20", 20), ("全速 100%", 100),
            ("游戏", "M1T1"), ("办公", "M2T1"), ("狂暴", "M3T1"),
        ):
            button = self._button(row, title, lambda p=preset: self._apply_preset(p), compact=True)
            button.pack(side="left", padx=(0, self._sp(4)))
            self.preset_btns.append((preset, button))
        self.curve_context = self._label(inside, font=self.f_small, fg=MUTED)
        self.curve_context.pack(fill="x", pady=(self._sp(4), 0))

        charts = self._frame(inside)
        charts.pack(fill="x")
        self.editors, self.curve_details = {}, {}
        for col, fan in enumerate(FANS):
            charts.columnconfigure(col, weight=1, uniform="charts")
            chart = self._frame(charts)
            chart.grid(row=0, column=col, sticky="nsew", padx=(0, self._sp(7) if not col else 0))
            legend = self._frame(chart)
            legend.pack(fill="x", pady=self._sp(2))
            self._label(legend, f"{fan} 占空比 (%)", font=self.f_bold).pack(side="left")
            for color, title in ((ACCENT, "— 草稿"), (FLOOR_COLOR, "┄ 官方基准"), (WARN, "┈ 实际读回")):
                self._label(legend, title, font=self.f_small, fg=color).pack(side="left", padx=(self._sp(6), 0))
            editor = CurveEditor(chart, self.f_axis, self.scale, height=self._sp(155),
                                 detail_cb=lambda ed, f=fan: self._curve_changed(f, ed))
            editor.pack(fill="x")
            self.editors[fan] = editor
            self.curve_details[fan] = self._label(chart, font=self.f_small, fg=MUTED)
            self.curve_details[fan].pack(fill="x", pady=(self._sp(2), 0))

    def _build_settings(self, page):
        columns = self._frame(page)
        columns.pack(fill="x")
        columns.columnconfigure((0, 1), weight=1, uniform="settings")
        left, behavior = self._card(columns)
        right, diagnostic = self._card(columns)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, self._sp(4)))
        right.grid(row=0, column=1, sticky="nsew", padx=(self._sp(4), 0))

        self._label(behavior, "供电策略", font=self.f_bold).pack(anchor="w")
        self.policy_hint = self._label(behavior, "勾选后允许在该供电下应用所选配置。",
                                       font=self.f_small, fg=MUTED)
        self.policy_hint.pack(anchor="w")
        row = self._frame(behavior)
        row.pack(fill="x", pady=(self._sp(3), 0))
        self._policy_vars = {source: tk.BooleanVar(value=source != "ac") for source in POWER_KEYS}
        self._policy_checks = {}
        for source, var in self._policy_vars.items():
            check = self._check(row, SOURCE_LABELS[source], var, lambda s=source: self._change_policy(s))
            check.pack(side="left", padx=(0, self._sp(8)))
            self._policy_checks[source] = check
        self._separator(behavior)
        self._label(behavior, "启动与运行", font=self.f_bold).pack(anchor="w")
        self.var_restore = tk.BooleanVar(value=True)
        self.var_auto = tk.BooleanVar()
        self.var_bg = tk.BooleanVar(value=True)
        self.var_autostart = tk.BooleanVar()
        self._setting_vars = {
            "restore_on_exit": self.var_restore, "auto_reapply": self.var_auto,
            "minimize_to_tray": self.var_bg, "autostart": self.var_autostart,
        }
        for key, title in (
            ("restore_on_exit", "退出时还原改动前的曲线"),
            ("auto_reapply", "控制台改动曲线后自动重新应用配置"),
            ("minimize_to_tray", "关闭窗口后最小化到托盘"),
        ):
            var = self._setting_vars[key]
            self._check(behavior, title, var, lambda k=key, v=var: self._send_setting(k, v.get())).pack(anchor="w")
        self._check(behavior, "登录后静默启动", self.var_autostart, self._on_autostart_setting).pack(anchor="w")

        self._label(diagnostic, "OEM 服务", font=self.f_bold).pack(anchor="w")
        self.diag_meta = self._label(diagnostic, "正在连接…", fg=MUTED, font=self.f_small, wraplength=self._sp(355))
        self.diag_meta.pack(fill="x", pady=(self._sp(3), self._sp(6)))
        self._separator(diagnostic)
        self._label(diagnostic, "曲线恢复", font=self.f_bold).pack(anchor="w")
        row = self._frame(diagnostic)
        row.pack(fill="x", pady=(self._sp(5), 0))
        self.oem_btn = self._button(row, "恢复当前 OEM 默认", self._restore_oem, compact=True)
        self.oem_btn.pack(side="left", padx=(0, self._sp(5)))
        self.restore_all_btn = self._button(row, "恢复全部原曲线", self._restore_all, compact=True)
        self.restore_all_btn.pack(side="left")
        self.exit_btn = self._button(diagnostic, "退出程序", self._on_close, compact=True)
        self.exit_btn.pack(side="right", pady=(self._sp(7), 0))

        card, inner = self._card(page, x=11, y=7)
        card.pack(fill="both", expand=True, pady=(self._sp(8), 0))
        self._label(inner, "运行日志", font=self.f_bold).pack(anchor="w")
        log_area = self._frame(inner)
        log_area.pack(fill="both", expand=True, pady=(self._sp(4), 0))
        self.log_text = tk.Text(log_area, state="disabled", font=self.f_small, height=5, width=1,
                                bg=CARD_DARK, fg=TEXT, relief="flat", padx=self._sp(7), pady=self._sp(4))
        scroll = ttk.Scrollbar(log_area, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for tag, fg in (("info", MUTED), ("warn", WARN), ("error", BAD), ("ok", GOOD)):
            self.log_text.tag_configure(tag, foreground=fg)

    def _show_tab(self, key):
        for name, page in self.pages.items():
            button, underline = self.nav[name]
            active = name == key
            self._set(button, bg=SURFACE_HOVER if active else BG, fg=TEXT if active else MUTED)
            self._set(underline, bg=ACCENT if active else BG)
            if not active:
                page.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        self.active_tab = key
        self._render()

    def _scroll_config(self, event):
        if self.active_tab == "config" and event.widget != self.profile_combo:
            self.config_canvas.yview_scroll(-int(event.delta / 120), "units")

    def _open_source(self, source):
        self._select_source(source)
        self._show_tab("config")

    def _select_source(self, source):
        self.edit_source = source
        self.config_canvas.yview_moveto(0)
        self._render_config()

    def _source(self):
        return self.edit_source or self._current_source() or "type_c"

    def _source_data(self, source):
        return (self.snap.get("sources") or {}).get(source) or {}

    def _current_source(self):
        if self.snap.get("connected"):
            source = self.snap.get("source") or self.snap.get("power_kind")
            if source in POWER_KEYS:
                return source
        return None

    @staticmethod
    def _config_values(profile):
        fixed = profile.get("fixed") or {}
        temp = profile.get("temp") or {}
        return {
            "id": profile.get("id"),
            "name": profile.get("name", ""),
            "curve_enabled": bool(profile.get("curve_enabled")),
            **{fan: list(profile[fan]) for fan in FANS if fan in profile},
            "fixed": {"enabled": bool(fixed.get("enabled")), "percent": fixed.get("percent", 40)},
            "temp": {
                "enabled": bool(temp.get("enabled")), "adaptive": bool(temp.get("adaptive")),
                "cpu_target": temp.get("cpu_target", TEMP_CPU_DEFAULT),
                "gpu_target": temp.get("gpu_target", TEMP_GPU_DEFAULT),
            },
        }

    def _select_profile(self, _event=None):
        index = self.profile_combo.current()
        if index >= 0:
            self.edit_source = self._source()
            self.choices[self.edit_source] = self.profile_ids[index]
            self._render_config()

    def _new_profile(self):
        source = self._source()
        self.edit_source = source
        self.drafts.setdefault((source, None), self._config_values({"name": "新配置"}))
        self.choices[source] = None
        self.messages.pop(source, None)
        self._render_config()
        self.name_entry.focus_set()
        self.name_entry.selection_range(0, "end")

    def _profile(self, source, pid):
        return next((p for p in self._source_data(source).get("profiles", []) if p["id"] == pid), None)

    def _render_config(self):
        source = self._source()
        data = self._source_data(source)
        profiles = data.get("profiles") or []
        current = self._current_source()
        active = data.get("active") or {}
        policy = self._policy()
        for kind, button in self.source_btns.items():
            self._set(button, text=SOURCE_LABELS[kind] + (" · 当前" if kind == current else ""),
                      bg=SURFACE_HOVER if kind == source else SURFACE,
                      fg=ACCENT if kind == source else TEXT)
        location = "当前供电" if source == current else ("其他供电" if current else "等待供电识别")
        self._set(self.source_status, text=f"{location} · {'允许应用' if policy[source] else '策略已暂停'}")

        ids = [p["id"] for p in profiles]
        names = [p["name"] for p in profiles]
        if (source, None) in self.drafts:
            ids.append(None)
            names.append("未保存的新配置")
        pid = self.choices.get(source)
        if pid not in ids:
            pid = active.get("id") if active.get("id") in ids and active else (ids[0] if ids else None)
            self.choices[source] = pid
        self.profile_ids = ids
        self._set(self.profile_combo, values=names, state="readonly" if ids else "disabled")
        if ids:
            index = ids.index(pid)
            if self.profile_combo.current() != index or self.profile_combo.get() != names[index]:
                self.profile_combo.current(index)
        else:
            self.profile_combo.set("尚无配置")

        saved = self._profile(source, pid)
        key = (source, pid)
        form = self.drafts.get(key) or (self._config_values(saved) if saved else None)
        if key != self.form_key or form != self.form:
            self.form_key = key
            self._load_form(form)

        status = "当前选择：跟随控制台"
        if active:
            status = f"所选配置「{active['name']}」 · {STATUS_LABELS.get(data.get('control_status'), '等待状态')}"
            if data.get("update_available"):
                status += " · 库中有新版本"
        self._set(self.config_status, text=status)
        self._refresh_form()

    def _load_form(self, form):
        self.form = copy.deepcopy(form)
        values = form or self._config_values({})
        fixed, temp = values["fixed"], values["temp"]
        self.loading_form = True
        try:
            self.var_name.set(values["name"])
            self.var_curve.set(values["curve_enabled"])
            self.var_fixed.set(fixed["enabled"])
            self.var_temp.set(temp["enabled"])
            self.var_adaptive.set(temp["adaptive"])
            self.fixed_slider.set(fixed["percent"])
            for fan in FANS:
                self.temp_sliders[fan][0].set(temp[f"{fan.lower()}_target"])
        finally:
            self.loading_form = False
        self.chart_signature = None

    def _store_draft(self):
        source, pid = self.form_key
        self.edit_source = source
        saved = self._profile(source, pid)
        if saved and self.form == self._config_values(saved):
            self.drafts.pop(self.form_key, None)
        else:
            self.drafts[self.form_key] = copy.deepcopy(self.form)
        self.messages.pop(source, None)

    def _change_name(self, *_args):
        if not self.loading_form and self.form is not None:
            self.form["name"] = self.var_name.get()
            self._store_draft()
            self._refresh_form()

    def _change_features(self):
        if self.form is None:
            return
        self.form["fixed"].update(enabled=self.var_fixed.get(), percent=self.fixed_slider.get())
        self.form["temp"].update(
            enabled=self.var_temp.get(), adaptive=self.var_adaptive.get(),
            cpu_target=self.temp_sliders["CPU"][0].get(), gpu_target=self.temp_sliders["GPU"][0].get(),
        )
        self._store_draft()
        self._refresh_form()

    def _toggle_curve(self):
        if self.form is None:
            return
        self.form["curve_enabled"] = self.var_curve.get()
        if self.var_curve.get():
            baseline = self._chart_context()[1] or {}
            for fan in FANS:
                self.form.setdefault(fan, list(baseline.get(fan) or [0] * CURVE_POINTS))
        self._store_draft()
        self._refresh_form()

    def _toggle_curves(self):
        self.curves_open = not self.curves_open
        if self.curves_open:
            self.curve_wrap.pack(fill="x", pady=(self._sp(7), 0))
            self._refresh_curves()
            self.config_canvas.after_idle(lambda: self.config_canvas.yview_moveto(1))
        else:
            self.curve_wrap.pack_forget()
        self._set(self.curve_toggle, text="收起曲线" if self.curves_open else "展开曲线")

    @staticmethod
    def _valid_curve(curve):
        return isinstance(curve, dict) and all(
            isinstance(curve.get(fan), list) and len(curve[fan]) == CURVE_POINTS for fan in FANS
        )

    def _chart_context(self):
        slot = next((s for s in self.snap.get("slots") or [] if s.get("active")), {})
        baseline = slot.get("official") or self.snap.get("official_curve")
        actual = self.snap.get("curve") if self._current_source() == self._source() else None
        return slot, baseline if self._valid_curve(baseline) else None, actual if self._valid_curve(actual) else None

    def _refresh_curves(self):
        if not self.curves_open:
            return
        slot, baseline, actual = self._chart_context()
        form = self.form or {}
        editable = bool(form.get("curve_enabled")) and not self.closing and not self._pending_config
        levels = slot.get("levels") or self.snap.get("temp_levels") or {}
        up_temps = slot.get("up_temps") or {}
        mode = slot.get("label") or (self.snap.get("mode_info") or {}).get("title")
        if baseline:
            hint = f"参考风扇表 {mode or '当前模式'} · 草稿按参考基准预览，应用时使用实际模式的基准"
        else:
            hint = "官方基准暂不可用。仍可编辑占空比，应用时按实际模式的基准限制。"
        self._set(self.curve_context, text=hint)

        signature = (self.form_key, form.get("CPU"), form.get("GPU"), baseline, actual, levels, up_temps)
        if signature != self.chart_signature:
            self.chart_signature = copy.deepcopy(signature)
            for fan, editor in self.editors.items():
                point_count = (levels.get(fan) or CURVE_POINTS) if baseline else CURVE_POINTS
                thresholds = up_temps.get(fan) or []
                labels = []
                for index in range(CURVE_POINTS):
                    temp = thresholds[index] if index < len(thresholds) else None
                    if index == 0 and len(thresholds) > 1 and isinstance(thresholds[1], int) and 0 < thresholds[1] < 255:
                        labels.append(f"<{thresholds[1]}°")
                    elif isinstance(temp, int) and 0 < temp < 255:
                        labels.append(f"{temp}°")
                    else:
                        labels.append(str(index + 1))
                floor = baseline[fan] if baseline else None
                values = form.get(fan) or floor or [0] * CURVE_POINTS
                editor.set_data(floor, values, labels, point_count, actual[fan] if actual else None)
                self._curve_detail(fan, editor)
        available = {s["table"] for s in self.snap.get("slots") or [] if self._valid_curve(s.get("official"))}
        for preset, button in self.preset_btns:
            enabled = editable and (preset in available if isinstance(preset, str) else preset == 100 or baseline)
            self._set(button, state="normal" if enabled else "disabled")
        for editor in self.editors.values():
            editor.set_enabled(editable)

    def _curve_detail(self, fan, editor):
        index = editor.get_active()
        actual = f" · 读回 {editor.actual[index]}%" if editor.actual is not None else ""
        baseline = f" · 基准 {editor.floor[index]}%" if editor.has_floor else ""
        self._set(self.curve_details[fan], text=f"档位 {index + 1} · 草稿 {editor.values[index]}%{baseline}{actual}")

    def _curve_changed(self, fan, editor):
        self._curve_detail(fan, editor)
        if self.form and self.form["curve_enabled"]:
            index = editor.get_active()
            value = editor.values[index]
            if value != max(self.form[fan][index], editor.floor[index]):
                self.form[fan][index] = value
                self._store_draft()
                self._refresh_form(redraw=False)

    def _apply_preset(self, preset):
        if not self.form or not self.form["curve_enabled"]:
            return
        _, baseline, _ = self._chart_context()
        if isinstance(preset, str):
            values = next((s.get("official") for s in self.snap.get("slots") or [] if s.get("table") == preset), None)
        elif preset == 100:
            values = {fan: [100] * CURVE_POINTS for fan in FANS}
        elif baseline:
            values = {fan: [min(100, value + preset) for value in baseline[fan]] for fan in FANS}
        else:
            return
        if self._valid_curve(values):
            self.form.update({fan: list(values[fan]) for fan in FANS})
            self._store_draft()
            self._refresh_form()

    def _refresh_form(self, *, redraw=True):
        source, form = self._source(), self.form
        pid = form["id"] if form else None
        ready = bool(self.snap.get("sources")) and not self.closing and not self._pending_config
        editing = ready and form is not None
        dirty = self.form_key in self.drafts
        data = self._source_data(source)
        active_id = (data.get("active") or {}).get("id")
        update = pid and active_id == pid and data.get("update_available")
        already = pid and active_id == pid and not update
        retry = data.get("control_status") in ("failed", "yielded")
        for widget in (self.name_entry, self.curve_check, self.fixed_check, self.temp_check):
            self._set(widget, state="normal" if editing else "disabled")
        self._set(self.curve_toggle, state="normal" if form else "disabled")
        self._set(self.new_btn, state="normal" if ready else "disabled")
        self._set(self.delete_btn, state="normal" if editing else "disabled",
                  text="删除" if pid or not form else "放弃草稿")
        self._set(self.save_btn, state="normal" if editing and dirty and form["name"].strip() else "disabled")
        can_use = ready and pid and not dirty and (not already or retry)
        self._set(self.use_btn, state="normal" if can_use else "disabled",
                  bg=ACCENT if can_use else SURFACE,
                  text="使用已保存的新版本" if update else "重新应用" if already and retry else "使用此配置")

        can_change_temp = editing and form["temp"]["enabled"]
        self._set(self.adaptive_check, state="normal" if can_change_temp else "disabled")
        self.fixed_slider.set_enabled(bool(editing and form["fixed"]["enabled"]))
        self._set(self.fixed_value, text=f"{self.fixed_slider.get()}%")
        for slider, value in self.temp_sliders.values():
            slider.set_enabled(bool(can_change_temp))
            self._set(value, text=f"{slider.get()}°C")
        self._set(self.curve_hint, text="CPU 与 GPU 各 16 点" if form and form["curve_enabled"] else
                  "使用实际模式的基准曲线" if form else "")

        message, color = self.messages.get(source, ("", MUTED))
        if self._pending_config and self._pending_config[1] == source:
            message, color = "正在处理配置…", ACCENT
        elif dirty and not message:
            message, color = "草稿有未保存的改动", WARN
        elif not message:
            if not form:
                message = "新建配置后可设置曲线、最低转速和目标温度。"
            elif update:
                message, color = "当前选择仍是此前启用的版本。", WARN
            elif not self.snap.get("connected"):
                message = "OEM 服务离线，配置可保存和选用。"
            else:
                message = "保存写入配置库，使用后才会应用。"
        self._set(self.form_status, text=message, fg=color)
        if redraw:
            self._refresh_curves()

    def _request_config(self, command, source, value):
        if self._pending_config or self.closing:
            return
        self._request_id += 1
        self._pending_config = self._request_id, source, command, self.form_key
        self._send((command, source, value, self._request_id))
        self._render()

    def _save_config(self):
        if self.form and self.form["name"].strip():
            data = copy.deepcopy(self.form)
            data["name"] = data["name"].strip()
            self._request_config("save_config", self._source(), data)

    def _activate_config(self):
        if self.form and self.form["id"] and self.form_key not in self.drafts:
            self._request_config("activate_config", self._source(), self.form["id"])

    def _follow_oem(self):
        source = self._current_source()
        if source:
            self.follow_notice = None
            self._request_config("activate_config", source, None)

    def _delete_profile(self):
        if self.form is None:
            return
        source, pid = self.form_key
        if pid is None:
            if messagebox.askyesno(APP_TITLE, "放弃这份未保存的新配置？", parent=self.root):
                self.drafts.pop(self.form_key, None)
                self._render_config()
            return
        active = self._source_data(source).get("active") or {}
        scope = f"将删除{SOURCE_LABELS[source]}配置库中的「{self._profile(source, pid)['name']}」。"
        if active.get("id") == pid:
            scope += f"\n{SOURCE_LABELS[source]}将改为跟随控制台。"
        if messagebox.askyesno(APP_TITLE, scope, parent=self.root):
            self._request_config("delete_config", source, pid)

    def _config_result(self, message):
        if not self._pending_config or message.get("request_id") != self._pending_config[0]:
            return
        _, source, command, form_key = self._pending_config
        self._pending_config = None
        ok = bool(message.get("ok"))
        if ok and command in ("save_config", "delete_config"):
            self.drafts.pop(form_key, None)
            if command == "save_config":
                self.choices[source] = message.get("profile_id")
        detail = message.get("message") or ("操作完成。" if ok else "操作失败。")
        if not ok and command == "save_config":
            detail += " 草稿仍在。"
        self.messages[source] = detail, GOOD if ok else BAD
        if self.active_tab == "overview" and command == "activate_config":
            self.follow_notice = source, detail, GOOD if ok else BAD
        self._render()

    def _boost_on(self):
        return self.snap.get("connected") and (self.snap.get("mode") == "boost" or str(
            (self.snap.get("status") or {}).get("FanBoostEnable")
        ).lower() in ("1", "true"))

    def _toggle_boost(self):
        self._send(("boost", not self._boost_on()))

    def _restore_oem(self):
        source = SOURCE_LABELS.get(self._current_source(), "当前供电")
        if messagebox.askyesno(
            APP_TITLE,
            f"将当前 OEM 风扇表恢复为出厂默认，并清除{source}的配置选择。\n已保存的配置保留。",
            parent=self.root,
        ):
            self._send(("restore_oem",))

    def _restore_all(self):
        if messagebox.askyesno(
            APP_TITLE,
            "将所有由本程序改动的风扇表恢复为改动前的曲线，并清除三种供电的配置选择。\n已保存的配置保留。",
            parent=self.root,
        ):
            self._send(("restore_all",))

    def _policy(self):
        policy = self.snap.get("power_policy") or (self.snap.get("settings") or {}).get("power_policy") or {}
        return {source: bool(policy.get(source, source != "ac")) for source in POWER_KEYS}

    def _send_setting(self, key, value):
        self._pending_settings[key] = bool(value)
        self._send(("set_setting", key, bool(value)))

    def _change_policy(self, source):
        self._send_setting(f"allow_{source}", self._policy_vars[source].get())

    def _on_autostart_setting(self):
        want = self.var_autostart.get()
        ok, message = autostart_set(want)
        now = time.strftime("%H:%M:%S")
        if ok:
            self._send_setting("autostart", want)
            self._append_log(now, "info", "登录后静默启动已开启。" if want else "登录后静默启动已关闭。")
        else:
            self.var_autostart.set(not want)
            self._append_log(now, "error", f"设置登录后静默启动失败：{message}")

    def _apply_state(self, snapshot, force=False):
        self.snap = snapshot
        if force or self.root.state() not in ("withdrawn", "iconic"):
            self._render()

    def _render(self):
        connected = bool(self.snap.get("connected"))
        self._set(self.conn_lbl, text="● OEM 服务已连接" if connected else
                  "● OEM 服务离线" if self.snap else "● 正在连接",
                  fg=GOOD if connected else BAD if self.snap else MUTED)
        if self.active_tab == "config":
            self._render_config()
        elif self.active_tab == "settings":
            self._render_settings()
        else:
            self._render_overview()

    def _render_overview(self):
        snapshot = self.snap
        source = self._current_source()
        data = self._source_data(source)
        status = data.get("control_status") or ("offline" if snapshot and not snapshot.get("connected") else "")
        if snapshot.get("mode") == "protection":
            status = "protection"
        elif self._boost_on():
            status = "boost"
        status_title = STATUS_LABELS.get(status, "正在连接")
        color = STATUS_COLORS.get(status, MUTED)
        if snapshot.get("connected") and not source and status in ("", "offline"):
            status_title, color = "正在识别供电", WARN
        mode_info = (snapshot.get("mode_info") or {}) if snapshot.get("connected") else {}
        mode = mode_info.get("title") or mode_info.get("label")
        active = data.get("active")
        self._set(self.over_context, text=f"{SOURCE_LABELS.get(source, '供电未知')}  ·  {mode or 'OEM 模式未知'}")
        self._set(self.over_state, text=status_title, fg=color)
        name = active["name"] if active else ("跟随控制台" if source else "—")
        suffix = "  ·  库中有新版本" if data.get("update_available") else ""
        self._set(self.over_active, text=f"所选配置  {name}{suffix}")

        gpu = [str(snapshot[key]) for key in ("gpu0_temp", "gpu1_temp") if snapshot.get(key)]
        for key, label in self.metrics.items():
            value = " / ".join(gpu) if key == "gpu_temp" else snapshot.get(key)
            if key in ("rpm", "gpu_rpm") and not snapshot.get("connected"):
                value = None
            self._set(label, text="—" if value in (None, "") else str(value))
        self._render_features(active or {}, status)

        policy = self._policy()
        for kind, (card, title, rule, selected) in self.policy_cards.items():
            entry = self._source_data(kind)
            config = entry.get("active") or {}
            is_live = kind == source
            self._set(card, highlightbackground=ACCENT_DIM if is_live else BORDER)
            self._set(title, text=SOURCE_LABELS[kind] + (" · 当前" if is_live else ""),
                      bg=SURFACE_HOVER if is_live else SURFACE, fg=ACCENT if is_live else TEXT)
            self._set(rule, text="允许应用" if policy[kind] else "暂停应用", fg=GOOD if policy[kind] else WARN)
            self._set(selected, text=config.get("name") or "跟随控制台")

        ready = snapshot.get("connected") and not snapshot.get("busy") and not self.closing
        can_boost = ready and status != "protection" and snapshot.get("mode") != "protection"
        self._set(self.boost_btn, text="关闭强冷" if self._boost_on() else "开启临时强冷 100%",
                  bg=ACCENT if can_boost else SURFACE,
                  state="normal" if can_boost else "disabled")
        self._set(self.follow_btn, state="normal" if source and active and not self._pending_config and not self.closing else "disabled")
        if snapshot.get("busy"):
            self._set(self.over_notice, text=snapshot["busy"], fg=ACCENT)
        elif self._pending_config and self._pending_config[1] == source:
            self._set(self.over_notice, text="正在处理配置…", fg=ACCENT)
        elif snapshot.get("error") and not snapshot.get("connected"):
            self._set(self.over_notice, text=str(snapshot["error"])[:130], fg=MUTED)
        else:
            notice_source, message, color = self.follow_notice or (None, "", MUTED)
            if source != notice_source:
                message = ""
            self._set(self.over_notice, text=message, fg=color)

    def _render_features(self, active, status):
        fixed = active.get("fixed") or {}
        temp = active.get("temp") or {}
        tc = self.snap.get("temp_control") or {}
        lines = {
            "curve": (active.get("curve_enabled"), "自定义，占空比按当前模式基准限制"),
            "fixed": (fixed.get("enabled"), f"{fixed.get('percent', 40)}%"),
            "temp": (temp.get("enabled"), f"CPU {temp.get('cpu_target', TEMP_CPU_DEFAULT)}°C / "
                     f"GPU {temp.get('gpu_target', TEMP_GPU_DEFAULT)}°C"),
        }
        for key, (enabled, detail) in lines.items():
            color = MUTED
            if not enabled:
                text = "未启用"
            elif status == "applied":
                text, color = detail, GOOD
                if key == "temp":
                    text += f"  ·  动态偏移 +{tc.get('offset_cpu', 0)}% / +{tc.get('offset_gpu', 0)}%"
                    if temp.get("adaptive"):
                        text += "  ·  自适应"
            else:
                text = f"{detail}  ·  {STATUS_LABELS.get(status, '等待应用')}"
            self._set(self.feature_labels[key], text=text, fg=color)

    def _sync_setting(self, key, var, actual):
        if key in self._pending_settings:
            if actual != self._pending_settings[key]:
                return
            self._pending_settings.pop(key)
        if var.get() != actual:
            var.set(actual)

    def _render_settings(self):
        snapshot = self.snap
        connected = snapshot.get("connected")
        settings = snapshot.get("settings") or {}
        policy = self._policy()
        self._set(
            self.policy_hint,
            text="勾选后允许在该供电下应用所选配置。" if connected else "连接 OEM 服务后可修改供电策略。",
        )
        for source, var in self._policy_vars.items():
            key = f"allow_{source}"
            if not connected:
                self._pending_settings.pop(key, None)
            self._sync_setting(key, var, policy[source])
            self._set(self._policy_checks[source], state="normal" if connected and not self.closing else "disabled")
        for key, var in self._setting_vars.items():
            if key in settings:
                self._sync_setting(key, var, bool(settings[key]))

        status = snapshot.get("status") or {}
        details = [
            f"供电  {SOURCE_LABELS.get(self._current_source(), '—')}",
            f"性能配置  {status.get('ProfileName') or '—'}",
            f"风扇表  {status.get('FAN_TableName') or '—'}",
        ]
        if snapshot.get("backup_saved_at"):
            details.append(f"原曲线备份  {snapshot['backup_saved_at']}")
        if snapshot.get("error") and not connected:
            details.append(str(snapshot["error"])[:130])
        self._set(self.diag_meta, text="\n".join(details))
        can_restore = connected and not snapshot.get("busy") and snapshot.get("mode") != "protection" and not self.closing
        for button in (self.oem_btn, self.restore_all_btn):
            self._set(button, state="normal" if can_restore else "disabled")
        self._set(self.exit_btn, state="disabled" if self.closing else "normal")

    def _send(self, command):
        if not self.closing:
            self.engine.cmds.put(command)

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
            self.root.after(80, self._render)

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
                elif kind == "config_result":
                    self._config_result(msg)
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
        self.engine.request_quit()
        self._render()
        self._set(self.conn_lbl, text="● 正在退出", fg=WARN)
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
