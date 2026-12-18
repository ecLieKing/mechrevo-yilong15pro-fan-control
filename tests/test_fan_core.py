"""State-machine tests for the Type-C gate and reboot restore path."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fan_core
from fan_core import FanEngine, _flat_curve


class TypeCGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = FanEngine(lambda _msg: None, state_path=Path(self.tmp.name) / "state.json")
        self.engine.state["settings"]["only_type_c"] = True
        self.engine.state["settings"]["auto_reapply"] = False
        self.engine.state["desired"] = {"manual_pct": 80, "table": "M1T1", "boost": False}
        self.engine._last_boost = False
        self.engine._safety = False

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def status(table):
        return {
            "FAN_TableName": table,
            "FanBoostEnable": "0",
            "FAN_SafetyProtect": "0",
            "PowerMode": "0",
        }

    @staticmethod
    def table(name):
        curve = _flat_curve(30)
        return {"Name": name, "FanControlRespective": False, **curve}

    def test_reboot_on_type_c_reapplies_last_speed_to_current_table(self):
        status = self.status("M2T1")
        table = self.table("M2T1")
        self.engine._apply_manual = mock.MagicMock(return_value=True)
        with (
            mock.patch.object(fan_core, "classify_power", return_value="type_c"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            ok = self.engine._apply_desired("connect")
        self.assertTrue(ok)
        self.engine._apply_manual.assert_called_once_with(80, "connect", None)
        self.assertEqual(self.engine.state["desired"]["table"], "M2T1")

    def test_reboot_on_type_c_reapplies_independent_gpu_speed(self):
        self.engine.state["desired"] = {
            "manual_pct": 80, "gpu_pct": 65, "table": "M1T1", "boost": False,
        }
        status = self.status("M2T1")
        table = self.table("M2T1")
        self.engine._apply_manual = mock.MagicMock(return_value=True)
        with (
            mock.patch.object(fan_core, "classify_power", return_value="type_c"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            self.assertTrue(self.engine._apply_desired("connect"))
        self.engine._apply_manual.assert_called_once_with(80, "connect", 65)
        self.assertEqual(self.engine.state["desired"]["gpu_pct"], 65)

    def test_command_set_manual_persists_sync_and_independent_gpu(self):
        status = self.status("M1T1")
        table = self.table("M1T1")
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        with mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)):
            self.assertTrue(self.engine._command_set_manual(70, None))
        self.assertEqual(self.engine.state["desired"]["manual_pct"], 70)
        self.assertIsNone(self.engine.state["desired"]["gpu_pct"])
        self.assertEqual(self.engine.state["settings"]["last_gpu_percent"], 70)

        with mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)):
            self.assertTrue(self.engine._command_set_manual(70, 55))
        self.assertEqual(self.engine.state["desired"]["manual_pct"], 70)
        self.assertEqual(self.engine.state["desired"]["gpu_pct"], 55)
        self.assertEqual(self.engine.state["settings"]["last_gpu_percent"], 55)

    def test_apply_manual_writes_distinct_cpu_and_gpu_curves(self):
        status = self.status("M1T1")
        source = self.table("M1T1")
        table = {
            "Name": "M1T1",
            "FanControlRespective": False,
            "CPU": [{"Duty": v} for v in source["CPU"]],
            "GPU": [{"Duty": v} for v in source["GPU"]],
        }
        self.engine._write_curve_verified = mock.MagicMock(return_value=True)
        self.engine._set_respective = mock.MagicMock()
        with (
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            self.assertTrue(self.engine._apply_manual(80, "UI", 65))
        expected = fan_core._target_curve(80, 65)
        self.engine._write_curve_verified.assert_called_once_with("M1T1", expected)
        rec = self.engine.state["tables"]["M1T1"]
        self.assertEqual(rec["manual"], 80)
        self.assertEqual(rec["manual_gpu"], 65)
        self.assertEqual(self.engine.state["settings"]["last_percent"], 80)
        self.assertEqual(self.engine.state["settings"]["last_gpu_percent"], 65)

    def test_reboot_on_dc_pauses_without_losing_last_speed(self):
        status = self.status("M2T1")
        table = self.table("M2T1")
        self.engine._pause_overrides = mock.MagicMock()
        with (
            mock.patch.object(fan_core, "classify_power", return_value="battery"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            ok = self.engine._apply_desired("connect")
        self.assertFalse(ok)
        self.engine._pause_overrides.assert_called_once_with("gate")
        self.assertEqual(self.engine.state["desired"]["manual_pct"], 80)
        self.assertEqual(self.engine.state["desired"]["table"], "M1T1")

    def test_switch_to_dc_table_keeps_pending_speed_and_queues_pause(self):
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._last_table = "M1T1"
        self.engine._active_manual_pct = 80
        self.engine._status = self.status("M2T1")
        self.engine._table = self.table("M2T1")
        self.engine._seen_curves = {"M1T1": _flat_curve(80)}
        with mock.patch.object(fan_core, "classify_power", return_value="battery"):
            self.engine._evaluate(first=False)

        self.assertEqual(self.engine.state["desired"]["manual_pct"], 80)
        self.assertEqual(self.engine.state["desired"]["table"], "M2T1")
        queued = []
        while not self.engine.cmds.empty():
            queued.append(self.engine.cmds.get_nowait())
        self.assertIn(("_pause", "power"), queued)
        self.assertNotIn(("_apply_desired", "power"), queued)

    def test_return_to_type_c_reapplies_remembered_speed(self):
        self.engine.state["desired"] = {"manual_pct": 80, "table": "M2T1", "boost": False}
        self.engine._power_kind = "battery"
        self.engine._gate_allowed = False
        self.engine._last_table = "M2T1"
        self.engine._active_manual_pct = None
        self.engine._status = self.status("M1T1")
        self.engine._table = self.table("M1T1")
        self.engine._seen_curves = {}
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)

        self.assertEqual(self.engine.state["desired"]["manual_pct"], 80)
        self.assertEqual(self.engine.state["desired"]["table"], "M1T1")
        self.assertEqual(self.engine.cmds.get_nowait(), ("_apply_desired", "power"))

        self.engine._apply_manual = mock.MagicMock(return_value=True)
        status = self.status("M1T1")
        table = self.table("M1T1")
        with (
            mock.patch.object(fan_core, "classify_power", return_value="type_c"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            self.assertTrue(self.engine._apply_desired("power"))
        self.engine._apply_manual.assert_called_once_with(80, "power", None)

    def test_poll_fetches_curve_every_ten_seconds(self):
        self.engine._ensure_monitor_stream = mock.MagicMock()
        self.engine._evaluate = mock.MagicMock()
        self.engine._emit_state = mock.MagicMock()
        self.engine._request_fresh = mock.MagicMock(return_value=({}, {}, True))
        with mock.patch.object(fan_core.time, "time", side_effect=[1000.0, 1002.0, 1010.0]):
            self.engine._poll(emit=False)
            self.engine._poll(emit=False)
            self.engine._poll(emit=False)
        self.engine._request_fresh.assert_has_calls([
            mock.call(2.0, with_table=True),
            mock.call(2.0, with_table=False),
            mock.call(2.0, with_table=True),
        ])

    def test_snapshot_includes_gpu0_and_gpu1_temperatures(self):
        self.engine._last_gpu_temp_poll = 0.0
        with mock.patch.object(fan_core, "read_gpu_temperatures", return_value=(41, 0)):
            snap = self.engine.snapshot()
        self.assertEqual(snap["gpu0_temp"], 41)
        self.assertEqual(snap["gpu1_temp"], 0)

    def test_autostart_state_defaults_false_and_requires_explicit_true(self):
        path = Path(self.tmp.name) / "autostart-state.json"
        self.assertFalse(fan_core.load_state(path)["settings"]["autostart"])
        state = fan_core.load_state(path)
        state["settings"]["autostart"] = True
        self.assertTrue(fan_core.save_state(state, path))
        self.assertTrue(fan_core.load_state(path)["settings"]["autostart"])

    def test_normal_exit_restore_keeps_remembered_speed(self):
        class FakeConn:
            closed = False
            def close(self):
                self.closed = True

        conn = FakeConn()
        self.engine.c = conn
        self.engine._monitor_changed = False
        self.engine._restore_for_exit = mock.MagicMock()
        self.engine._shutdown_session()
        self.engine._restore_for_exit.assert_called_once_with()
        self.assertEqual(self.engine.state["desired"]["manual_pct"], 80)
        self.assertTrue(conn.closed)

    def test_pause_recovers_half_written_override_without_losing_backup(self):
        backup = {"CPU": [30] * 16, "GPU": [35] * 16}
        self.engine.state["tables"] = {
            "M1T1": {
                "backup": {**backup, "saved_at": "2026-12-17 20:00:00", "FanControlRespective": False},
                "manual": 80,
            }
        }
        partial = {"CPU": [80] * 16, "GPU": [35] * 16}
        status = self.status("M1T1")
        table = {
            "Name": "M1T1",
            "FanControlRespective": True,
            "CPU": [{"Duty": v} for v in partial["CPU"]],
            "GPU": [{"Duty": v} for v in partial["GPU"]],
        }
        self.engine._write_curve_only = mock.MagicMock()
        self.engine._set_respective = mock.MagicMock()
        with mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)):
            self.engine._restore_manual_overrides(keep_backups=True, prefix="暂停")
        self.engine._write_curve_only.assert_called_once_with("M1T1", backup)
        rec = self.engine.state["tables"]["M1T1"]
        self.assertNotIn("manual", rec)
        self.assertEqual(rec["backup"]["CPU"], backup["CPU"])
        self.assertEqual(rec["backup"]["GPU"], backup["GPU"])


if __name__ == "__main__":
    unittest.main()
