"""Autostart launcher tests (no registry or Startup-folder writes)."""

from __future__ import annotations

import importlib.util
import unittest
from unittest import mock


HAS_TK = importlib.util.find_spec("tkinter") is not None


@unittest.skipUnless(HAS_TK, "tkinter not available in this Python")
class AutostartLauncherTests(unittest.TestCase):
    def test_vbs_launcher_checks_exe_and_marker_then_self_cleans(self):
        import fan_gui

        vbs = fan_gui._build_autostart_vbs(
            r"C:\测试目录\MechrevoFanGUI.exe",
            r"C:\Users\测试\AppData\Local\MechrevoFanGUI\autostart.on",
        )
        self.assertIn('fso.FileExists(exe) And fso.FileExists(marker)', vbs)
        self.assertIn('--background', vbs)
        self.assertIn('sh.RegDelete runKey', vbs)
        self.assertIn('fso.DeleteFile marker, True', vbs)
        self.assertIn('fso.DeleteFile WScript.ScriptFullName, True', vbs)
        self.assertIn(r"C:\测试目录\MechrevoFanGUI.exe", vbs)

    def test_vbs_quote_escapes_double_quotes(self):
        import fan_gui

        self.assertEqual(fan_gui._vbs_quote('a"b'), 'a""b')

    def test_autostart_command_uses_wscript_and_vbs(self):
        import fan_gui

        env = {
            "APPDATA": r"C:\Users\测试\AppData\Roaming",
            "SYSTEMROOT": r"C:\Windows",
        }
        with mock.patch.dict("os.environ", env, clear=False):
            command = fan_gui.autostart_command()
        self.assertIn("wscript.exe", command)
        self.assertIn("//B", command)
        self.assertIn("MechrevoFanGUI.vbs", command)

    def test_background_launch_rejected_when_autostart_state_is_false(self):
        import fan_gui

        with (
            mock.patch.object(fan_gui.sys, "argv", ["MechrevoFanGUI.exe", "--background"]),
            mock.patch.object(fan_gui, "load_state", return_value={"settings": {"autostart": False}}),
            mock.patch.object(fan_gui, "autostart_set") as cleanup,
            mock.patch.object(fan_gui, "_acquire_single_instance") as acquire,
        ):
            self.assertEqual(fan_gui.main(), 0)
        cleanup.assert_called_once_with(False)
        acquire.assert_not_called()


if __name__ == "__main__":
    unittest.main()
