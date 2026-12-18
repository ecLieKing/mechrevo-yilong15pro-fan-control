#!/usr/bin/env python3
"""MechrevoFanGUI — GUI fan control for MECHREVO Yilong 15 Pro (GM5HG7A).

Uses the OEM GCUService local MQTT interface (same action set the OEM Control
Center uses). No direct EC access, no administrator rights required.

Options
  * tray / background running (close button hides to tray; tray menu exits)
  * silent autostart at logon (HKCU\\...\\Run -> "MechrevoFanGUI.exe" --background)
  * only effective on Type-C power
  * work speed (held, 80% by default)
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
from tkinter import ttk

import fan_tray
from fan_core import (
    FanEngine,
    MAX_DUTY,
    MIN_DUTY,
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

BG = "#0f1318"
CARD = "#171c23"
BORDER = "#2a333f"
TEXT = "#e6edf3"
MUTED = "#8b98a5"
ACCENT = "#3cc8d8"
GOOD = "#4ade80"
WARN = "#f5b942"
BAD = "#ff7a7a"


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


class FanGUI:
    def __init__(self, root: tk.Tk, start_hidden: bool = False):
        self.root = root
        self.q: "queue.Queue[dict]" = queue.Queue()
        self.snap: dict = {}
        self.closing = False
        self._closed = False
        self._destroyed = False
        self._slider_ready = False
        self._desired_ui_key = None
        self._handle = None
        self._start_hidden = bool(start_hidden)
        self._tray = None
        self._tray_ok = False
        self._show_event = threading.Event()
        self._tray_exit_event = threading.Event()
        self._autostart_guard_done = False

        self._build()
        self.engine = FanEngine(self.q.put)
        self._init_autostart_var()
        self._init_tray()
        self._append_log(
            time.strftime("%H:%M:%S"), "info",
            "程序已在后台启动，正在连接 OEM 服务…" if start_hidden
            else "程序已启动，正在连接 OEM 服务…",
        )
        self.engine.start()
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

    def _card(self, parent):
        return tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER, bd=0)

    def _button(self, parent, text, command, kind="ghost"):
        if kind == "accent":
            bg, fg, abg, afg = ACCENT, "#062126", "#5ad9e7", "#062126"
        else:
            bg, fg, abg, afg = "#232c37", "#dbe6f0", "#2f3b49", "#ffffff"
        return tk.Button(
            parent, text=text, command=command, font=self.f_btn,
            bg=bg, fg=fg, activebackground=abg, activeforeground=afg,
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            padx=self._sp(13), pady=self._sp(6), disabledforeground="#5c6876",
        )

    def _small_button(self, parent, text, command):
        return tk.Button(
            parent, text=text, command=command, font=self.f_smallbtn,
            bg="#202833", fg="#c9d7e4", activebackground="#2c3846",
            activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0,
            padx=self._sp(7), pady=self._sp(2), cursor="hand2",
            disabledforeground="#4f5b68",
        )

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

        # Compact header: product, scope and connection state share one row.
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
            text="翼龙 15 Pro · 双显三模机型  /  Type-C 供电保守风扇调度",
            font=self.f_sub, bg=BG, fg=MUTED,
        ).pack(side="left", padx=(self._sp(14), 0), pady=(self._sp(6), 0))
        self.conn_lbl = tk.Label(
            header, text="●  连接中…", font=self.f_body, bg=CARD, fg=MUTED,
            padx=self._sp(9), pady=self._sp(3),
        )
        self.conn_lbl.pack(side="right")

        # Compact state strip: fan mode on the left, CPU/GPU0/GPU1 on the right.
        status_card = self._card(main)
        status_card.pack(fill="x", pady=(self._sp(6), 0))
        status = tk.Frame(status_card, bg=CARD)
        status.pack(fill="x", padx=self._sp(14), pady=self._sp(7))
        status.columnconfigure(0, weight=1)
        state_block = tk.Frame(status, bg=CARD)
        state_block.grid(row=0, column=0, sticky="w")
        state_row = tk.Frame(state_block, bg=CARD)
        state_row.pack(fill="x")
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

        # Main workspace: frequent controls on the left, context and preferences
        # on the right. Both columns remain usable when the window is enlarged.
        workspace = tk.Frame(main, bg=BG)
        workspace.pack(fill="both", expand=True, pady=(self._sp(8), 0))
        workspace.columnconfigure(0, weight=3, uniform="workspace")
        workspace.columnconfigure(1, weight=2, uniform="workspace")
        workspace.rowconfigure(0, weight=1)
        left = tk.Frame(workspace, bg=BG)
        right = tk.Frame(workspace, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, self._sp(5)))
        right.grid(row=0, column=1, sticky="nsew", padx=(self._sp(5), 0))

        control_card = self._card(left)
        control_card.pack(fill="x")
        control = tk.Frame(control_card, bg=CARD)
        control.pack(fill="x", padx=self._sp(16), pady=self._sp(10))
        target_row = tk.Frame(control, bg=CARD)
        target_row.pack(fill="x")
        tk.Label(target_row, text="目标转速（CPU）", font=self.f_section, bg=CARD, fg=TEXT).pack(side="left")
        self.pct_lbl = tk.Label(target_row, text="80%", font=self.f_state, bg=CARD, fg=ACCENT)
        self.pct_lbl.pack(side="right")
        self.slider = FanSlider(
            control, MIN_DUTY, MAX_DUTY, value=80, command=self._on_slider,
            height=self._sp(32),
        )
        self.slider.set(80)
        self.slider.pack(fill="x", pady=(self._sp(3), self._sp(2)))

        presets = tk.Frame(control, bg=CARD)
        presets.pack(fill="x", pady=(0, self._sp(6)))
        tk.Label(presets, text="快捷", font=self.f_sub, bg=CARD, fg=MUTED).pack(
            side="left", padx=(0, self._sp(5))
        )
        self._preset_buttons = []
        for v in (20, 30, 40, 50, 60, 70, 80, 90, 100):
            b = self._small_button(presets, f"{v}", lambda v=v: self._set_slider(v))
            b.pack(side="left", padx=self._sp(2))
            self._preset_buttons.append(b)
        self.var_gpu_sync = tk.BooleanVar(value=True)
        self.cb_gpu_sync = tk.Checkbutton(
            presets, text="GPU 同步", variable=self.var_gpu_sync,
            command=self._on_gpu_sync_toggle,
            bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
            selectcolor="#243140", font=self.f_sub, highlightthickness=0, bd=0,
            cursor="hand2",
        )
        self.cb_gpu_sync.pack(side="right")

        self.gpu_block = tk.Frame(control, bg=CARD)
        gpu_row = tk.Frame(self.gpu_block, bg=CARD)
        gpu_row.pack(fill="x")
        tk.Label(gpu_row, text="GPU 目标转速", font=self.f_body, bg=CARD, fg=TEXT).pack(side="left")
        self.gpu_pct_lbl = tk.Label(gpu_row, text="80%", font=self.f_body, bg=CARD, fg=ACCENT)
        self.gpu_pct_lbl.pack(side="right")
        self.gpu_slider = FanSlider(
            self.gpu_block, MIN_DUTY, MAX_DUTY, value=80, command=self._on_gpu_slider,
            height=self._sp(26),
        )
        self.gpu_slider.set(80)
        self.gpu_slider.pack(fill="x", pady=(self._sp(1), 0))

        self.actions = tk.Frame(control, bg=CARD)
        self.actions.pack(fill="x")
        actions = self.actions
        self.apply_btn = self._button(actions, "应用并保持", self._apply_manual, "accent")
        self.apply_btn.pack(side="left", fill="x", expand=True)
        self.boost_btn = self._button(actions, "开启强冷 100%", self._toggle_boost, "ghost")
        self.boost_btn.pack(side="left", fill="x", expand=True, padx=(self._sp(8), 0))
        self.work_note = tk.Label(control, text="未设保持转速", font=self.f_body, bg=CARD, fg=MUTED)
        self.work_note.pack(anchor="w", pady=(self._sp(4), self._sp(1)))
        tk.Label(
            control,
            text="分别固定当前模式的 CPU/GPU 曲线；默认 GPU 与 CPU 同步，取消同步后可单独设置 GPU。供电切换后按设定恢复，EC 平滑调速需要一定时间。",
            font=self.f_sub, bg=CARD, fg=MUTED, anchor="w", justify="left",
            wraplength=self._sp(500),
        ).pack(fill="x", pady=(0, self._sp(6)))

        tk.Frame(control, bg=BORDER, height=1).pack(fill="x", pady=(0, self._sp(6)))
        tk.Label(control, text="恢复", font=self.f_section, bg=CARD, fg=TEXT).pack(anchor="w")
        restore_row = tk.Frame(control, bg=CARD)
        restore_row.pack(fill="x", pady=(self._sp(5), 0))
        self.restore_btn = self._button(restore_row, "恢复原曲线", self._restore_original, "ghost")
        self.restore_btn.pack(side="left", fill="x", expand=True)
        self.oem_btn = self._button(restore_row, "OEM 默认曲线", self._restore_oem, "ghost")
        self.oem_btn.pack(side="left", fill="x", expand=True, padx=(self._sp(8), 0))
        self.backup_lbl = tk.Label(
            control, text="原曲线备份：—", font=self.f_sub, bg=CARD, fg=MUTED,
        )
        self.backup_lbl.pack(anchor="w", pady=(self._sp(6), 0))

        info_card = self._card(right)
        info_card.pack(fill="x")
        info = tk.Frame(info_card, bg=CARD)
        info.pack(fill="x", padx=self._sp(14), pady=self._sp(9))
        tk.Label(info, text="运行信息", font=self.f_section, bg=CARD, fg=TEXT).pack(anchor="w")
        self.meta_lbl = tk.Label(
            info, text="等待状态…", font=self.f_body, bg=CARD, fg="#b7c4d1",
            anchor="w", justify="left", wraplength=self._sp(310),
        )
        self.meta_lbl.pack(fill="x", pady=(self._sp(7), self._sp(4)))
        self.curve_lbl = tk.Label(
            info, text="", font=self.f_sub, bg=CARD, fg=MUTED,
            anchor="w", justify="left", wraplength=self._sp(310),
        )
        self.curve_lbl.pack(fill="x")

        settings_card = self._card(right)
        settings_card.pack(fill="both", expand=True, pady=(self._sp(8), 0))
        settings = tk.Frame(settings_card, bg=CARD)
        settings.pack(fill="both", expand=True, padx=self._sp(14), pady=self._sp(9))
        tk.Label(settings, text="偏好设置", font=self.f_section, bg=CARD, fg=TEXT).pack(anchor="w")
        tk.Label(
            settings, text="默认只在 Type-C 供电时干预。", font=self.f_sub,
            bg=CARD, fg=MUTED, anchor="w",
        ).pack(fill="x", pady=(self._sp(2), self._sp(5)))

        self.var_restore = tk.BooleanVar(value=True)
        self.var_auto = tk.BooleanVar(value=False)
        self.var_bg = tk.BooleanVar(value=True)
        self.var_autostart = tk.BooleanVar(value=False)
        self.var_typec = tk.BooleanVar(value=True)
        cb_kw = dict(
            bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
            selectcolor="#243140", font=self.f_body, highlightthickness=0, bd=0,
            anchor="w", justify="left", cursor="hand2",
        )
        self.cb_restore = tk.Checkbutton(
            settings, text="退出时还原风扇设置", variable=self.var_restore,
            command=self._on_restore_setting, **cb_kw,
        )
        self.cb_auto = tk.Checkbutton(
            settings, text="切换性能模式后重新应用", variable=self.var_auto,
            command=self._on_auto_setting, **cb_kw,
        )
        self.cb_typec = tk.Checkbutton(
            settings, text="仅在 Type-C 供电时生效", variable=self.var_typec,
            command=self._on_typec_setting, **cb_kw,
        )
        self.cb_bg = tk.Checkbutton(
            settings, text="关闭窗口后最小化到托盘", variable=self.var_bg,
            command=self._on_tray_setting, **cb_kw,
        )
        self.cb_autostart = tk.Checkbutton(
            settings, text="登录后静默启动", variable=self.var_autostart,
            command=self._on_autostart_setting, **cb_kw,
        )
        for cb in (self.cb_restore, self.cb_auto, self.cb_typec, self.cb_bg, self.cb_autostart):
            cb.pack(fill="x", anchor="w", pady=self._sp(1))
        self.exit_btn = self._button(settings, "退出程序", self._on_close, "ghost")
        self.exit_btn.pack(fill="x", pady=(self._sp(7), 0))

        # The log shares the left column instead of adding another full-width
        # vertical section. It stays visible without wasting the right column.
        log_card = self._card(left)
        log_card.pack(fill="both", expand=True, pady=(self._sp(8), 0))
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

        tk.Label(
            main,
            text="已测试：翼龙 15 Pro / 控制台 5.17.51.15   ·   原厂 GCUService 接口   ·   不直接读写 EC   ·   无需管理员权限",
            font=self.f_sub, bg=BG, fg="#6f7e8d", anchor="w", justify="left",
            wraplength=self._sp(900),
        ).pack(fill="x", pady=(self._sp(5), 0))

        root.update_idletasks()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w = min(max(self._sp(980), root.winfo_reqwidth()), sw - self._sp(40))
        h = min(max(self._sp(600), root.winfo_reqheight()), sh - self._sp(60))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 3)
        root.geometry(f"{w}x{h}+{x}+{y}")
        root.resizable(True, True)
        root.minsize(min(self._sp(880), sw), min(self._sp(570), sh - self._sp(40)))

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

    def _on_slider(self, value):
        try:
            pct = int(round(float(value)))
            self.pct_lbl.configure(text=f"{pct}%")
            if self.var_gpu_sync.get():
                self.gpu_pct_lbl.configure(text=f"{pct}%")
        except (TypeError, ValueError):
            pass

    def _set_slider(self, value):
        if self.closing or not self.slider.enabled:
            return
        self.slider.set(value)
        self.pct_lbl.configure(text=f"{value}%")
        if self.var_gpu_sync.get():
            self.gpu_pct_lbl.configure(text=f"{value}%")

    def _on_gpu_slider(self, value):
        try:
            self.gpu_pct_lbl.configure(text=f"{int(round(float(value)))}%")
        except (TypeError, ValueError):
            pass

    def _show_gpu_slider(self, show: bool):
        if show:
            if not self.gpu_block.winfo_manager():
                self.gpu_block.pack(fill="x", before=self.actions, pady=(0, self._sp(6)))
                self.root.update_idletasks()
                need_h = self.root.winfo_reqheight()
                if self.root.winfo_height() < need_h:
                    self.root.geometry(f"{self.root.winfo_width()}x{need_h}")
        elif self.gpu_block.winfo_manager():
            self.gpu_block.pack_forget()

    def _on_gpu_sync_toggle(self):
        sync = bool(self.var_gpu_sync.get())
        self._show_gpu_slider(not sync)
        if sync:
            self.gpu_pct_lbl.configure(text=f"{self.slider.get()}%")
        else:
            enabled = self.snap and self.slider.enabled
            self.gpu_slider.set_enabled(bool(enabled))

    def _apply_manual(self):
        try:
            pct = int(self.slider.get())
        except (TypeError, ValueError):
            pct = 80
        pct = max(MIN_DUTY, min(MAX_DUTY, pct))
        if self.var_gpu_sync.get():
            gpu_pct = None
        else:
            try:
                gpu_pct = int(self.gpu_slider.get())
            except (TypeError, ValueError):
                gpu_pct = pct
            gpu_pct = max(MIN_DUTY, min(MAX_DUTY, gpu_pct))
        self._send(("set_manual", pct, gpu_pct))

    def _toggle_boost(self):
        st = self.snap.get("status") or {}
        boost = str(st.get("FanBoostEnable")) == "1"
        self._send(("boost", not boost))

    def _restore_original(self):
        self._send(("restore_original",))

    def _restore_oem(self):
        self._send(("restore_oem",))

    def _on_restore_setting(self):
        self._send(("set_setting", "restore_on_exit", bool(self.var_restore.get())))

    def _on_auto_setting(self):
        self._send(("set_setting", "auto_reapply", bool(self.var_auto.get())))

    def _on_typec_setting(self):
        want = bool(self.var_typec.get())
        if want and not self.var_autostart.get():
            self._enable_autostart("为在重启后继续执行 Type-C 限定，")
        self._send(("set_setting", "only_type_c", want))

    def _on_tray_setting(self):
        self._send(("set_setting", "minimize_to_tray", bool(self.var_bg.get())))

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
            self._send(("set_setting", "minimize_to_tray", True))
            self._append_log(now, "info", "已同时开启“关闭窗口后最小化到托盘”。")
        return True

    def _on_autostart_setting(self):
        want = bool(self.var_autostart.get())
        now = time.strftime("%H:%M:%S")
        if not want and bool(self.var_typec.get()):
            self.var_autostart.set(True)
            self._append_log(
                now, "warn",
                "“仅在 Type-C 供电时生效”已开启：必须保留登录后静默自启动，"
                "重启后才能在 Type-C 下自动应用、在圆口/电池下自动恢复。"
                "如需关闭自启动，请先取消 Type-C 限定。",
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

    def _apply_state(self, d: dict):
        if not isinstance(d, dict):
            return
        self.snap = d
        connected = bool(d.get("connected"))
        busy = bool(d.get("busy"))
        mode = d.get("mode") or "offline"
        safety = mode == "protection"
        st = d.get("status") or {}
        des = d.get("desired") or {}
        power_label = d.get("power_label") or "供电状态未知"
        gate_on = bool(d.get("gate_on"))
        gate_allows = bool(d.get("gate_allows"))
        s = d.get("settings") or {}

        self.conn_lbl.configure(text="● 已连接" if connected else "● 未连接", fg=GOOD if connected else BAD)

        if mode == "offline":
            text = ("未连接", BAD, "请确认“机械革命电竞控制台”的后台服务（GCUBridge / GCUService）正在运行。")
        elif mode == "protection":
            text = ("风扇保护中", BAD, "固件过热保护生效，OEM 服务强制使用默认风扇表；手动控制已暂停。")
        elif mode == "boost":
            text = ("强冷 100%", WARN, "原厂全局强冷开启，覆盖所有风扇曲线。")
        elif mode == "paused":
            bits = []
            if des.get("manual_pct") is not None:
                bits.append(f"工作转速 {des['manual_pct']}%")
            if des.get("boost") is not None:
                bits.append("强冷" + ("开启" if des.get("boost") else "关闭"))
            want = "、".join(bits) if bits else "工作设定"
            text = (
                "等待 Type-C 供电",
                WARN,
                f"当前为{power_label}：已恢复原厂曲线/强冷并暂停控制；{want}将在接入 Type-C 后自动应用。",
            )
        elif mode == "manual":
            text = (
                f"保持 {d.get('manual_pct')}%",
                ACCENT,
                f"工作转速固定中（{power_label}）。",
            )
        else:
            hint = "由原厂风扇曲线按温度自动调度。"
            if gate_on and not gate_allows:
                hint = f"“仅在 Type-C 供电时生效”已开启，当前为{power_label}；工作设定将在接入 Type-C 后应用。"
            text = ("跟随系统", GOOD, hint)

        self.mode_lbl.configure(text=text[0], fg=text[1])
        self.mode_hint.configure(text=text[2])
        if not connected and d.get("error"):
            self.mode_hint.configure(text=str(d.get("error"))[:160])

        if self.closing:
            self.busy_lbl.configure(text="正在退出并还原…")
        else:
            self.busy_lbl.configure(text=d.get("busy") or "")

        def setv(lbl, v):
            lbl.configure(text="—" if v is None else str(v))

        setv(self.m_temp, d.get("cpu_temp"))
        setv(self.m_gpu0, 0 if d.get("gpu0_temp") is None else d.get("gpu0_temp"))
        setv(self.m_gpu1, 0 if d.get("gpu1_temp") is None else d.get("gpu1_temp"))

        prof = st.get("ProfileName") or "—"
        table = st.get("FAN_TableName") or "—"
        be = st.get("FanBoostEnable")
        boost_txt = "—" if be is None else ("开" if str(be) == "1" else "关")
        self.meta_lbl.configure(
            text=(
                f"供电    {power_label}\n"
                f"模式    {prof}\n"
                f"风扇表  {table}\n"
                f"强冷    {boost_txt}    ·    Type-C 限定 {'开' if gate_on else '关'}"
            )
        )

        def curve_summary(values):
            try:
                numbers = [int(x) for x in values]
                if len(set(numbers)) == 1:
                    return f"{numbers[0]}% × {len(numbers)} 点"
                return f"{min(numbers)}–{max(numbers)}% · {len(numbers)} 点"
            except (TypeError, ValueError):
                return f"{len(values)} 点"

        curve = d.get("curve")
        if isinstance(curve, dict) and curve.get("CPU"):
            cpu_summary = curve_summary(curve.get("CPU", []))
            gpu_summary = curve_summary(curve.get("GPU", []))
            gpu_rpm = d.get("gpu_rpm")
            extra = f"GPU 风扇 {gpu_rpm} RPM" if gpu_rpm is not None else "GPU 风扇未检测到"
            self.curve_lbl.configure(
                text=f"CPU 曲线  {cpu_summary}\nGPU 曲线  {gpu_summary}\n{extra}"
            )
        else:
            self.curve_lbl.configure(text="风扇曲线  —")

        if d.get("has_backup"):
            self.backup_lbl.configure(text=f"原曲线备份：{d.get('backup_saved_at') or '未知时间'}")
        else:
            self.backup_lbl.configure(text="原曲线备份：无")

        for var, key in (
            (self.var_restore, "restore_on_exit"),
            (self.var_auto, "auto_reapply"),
            (self.var_bg, "minimize_to_tray"),
            (self.var_typec, "only_type_c"),
        ):
            val = bool(s.get(key))
            if bool(var.get()) != val:
                var.set(val)

        # A reboot can only enforce the Type-C gate if the app starts again.
        # Migrate old configurations where only_type_c was on but autostart off.
        if gate_on and not self._autostart_guard_done:
            self._autostart_guard_done = True
            if not self.var_autostart.get():
                self._enable_autostart("检测到 Type-C 限定已开启，")

        desired_key = (des.get("manual_pct"), des.get("gpu_pct"))
        if desired_key != self._desired_ui_key:
            self._desired_ui_key = desired_key
            manual = des.get("manual_pct")
            if manual is not None:
                try:
                    cpu_pct = max(MIN_DUTY, min(MAX_DUTY, int(manual)))
                except (TypeError, ValueError):
                    cpu_pct = 80
                gpu_raw = des.get("gpu_pct")
                sync = gpu_raw is None
                try:
                    gpu_pct = cpu_pct if sync else max(MIN_DUTY, min(MAX_DUTY, int(gpu_raw)))
                except (TypeError, ValueError):
                    gpu_pct = cpu_pct
            else:
                sync = True
                try:
                    cpu_pct = max(MIN_DUTY, min(MAX_DUTY, int(s.get("last_percent", 80))))
                except (TypeError, ValueError):
                    cpu_pct = 80
                try:
                    gpu_pct = max(MIN_DUTY, min(MAX_DUTY, int(s.get("last_gpu_percent", cpu_pct))))
                except (TypeError, ValueError):
                    gpu_pct = cpu_pct
            self.slider.set(cpu_pct)
            self.pct_lbl.configure(text=f"{cpu_pct}%")
            self.gpu_slider.set(gpu_pct)
            self.gpu_pct_lbl.configure(text=f"{gpu_pct}%")
            self.var_gpu_sync.set(sync)
            self._show_gpu_slider(not sync)
            self._slider_ready = True

        if des.get("manual_pct") is not None:
            if des.get("gpu_pct") is None:
                note = f"已设 {des['manual_pct']}%（GPU 同步）"
            else:
                note = f"已设 CPU {des['manual_pct']}% / GPU {des['gpu_pct']}%"
            if gate_on and not gate_allows:
                note += "（等待 Type-C）"
            self.work_note.configure(text=note)
        else:
            self.work_note.configure(text="未设保持转速")

        self.boost_btn.configure(text="关闭强冷" if str(be) == "1" else "开启强冷 100%")

        enabled = connected and not busy and not safety and not self.closing and not self._closed
        wstate = "normal" if enabled else "disabled"
        self.slider.set_enabled(enabled)
        self.gpu_slider.set_enabled(enabled and not bool(self.var_gpu_sync.get()))
        self.cb_gpu_sync.configure(state=wstate)
        self.apply_btn.configure(state=wstate)
        self.boost_btn.configure(state=wstate)
        self.restore_btn.configure(state="normal" if (enabled and d.get("has_backup")) else "disabled")
        self.oem_btn.configure(state=wstate)
        for b in self._preset_buttons:
            b.configure(state=wstate)

        cstate = "normal" if (connected and not busy and not self.closing and not self._closed) else "disabled"
        for cb in (self.cb_restore, self.cb_auto, self.cb_typec, self.cb_bg):
            cb.configure(state=cstate)
        self.exit_btn.configure(state="normal" if not self.closing else "disabled")

    def _append_log(self, ts, level, text):
        try:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"{ts}  {text}\n", level if level in ("info", "warn", "error", "ok") else "info")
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
            self.slider.set_enabled(False)
            self.gpu_slider.set_enabled(False)
        except tk.TclError:
            pass
        for w in (self.cb_gpu_sync, self.apply_btn, self.boost_btn, self.restore_btn, self.oem_btn, self.exit_btn):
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
