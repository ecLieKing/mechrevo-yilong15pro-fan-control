"""Regression tests for saved and applied per-source fan configurations."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fan_core
from fan_core import FanEngine


OFFICE_FLOOR = {"CPU": [30] * 8 + [55] * 8, "GPU": [25] * 8 + [50] * 8}
TURBO_FLOOR = {"CPU": [45] * 8 + [100] * 8, "GPU": [40] * 8 + [98] * 8}


def config(name="Quiet", duty=60, **options):
    return {
        "name": name,
        "curve_enabled": True,
        "CPU": [duty] * 16,
        "GPU": [duty] * 16,
        "fixed": {"enabled": False, "percent": 40},
        "temp": {"enabled": False, "cpu_target": 75, "gpu_target": 70, "adaptive": False},
        **options,
    }


class FanConfigTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state_path = Path(directory.name) / "state.json"
        self.oem_dir = Path(directory.name) / "oem"
        self.events = []
        self.power = "type_c"
        self.table_name = "M1T1"
        self.boost = False
        self.safety = False
        self.curves = {"M1T1": OFFICE_FLOOR, "M1T3": TURBO_FLOOR}
        self.respective = {name: False for name in self.curves}
        power_patcher = mock.patch.object(fan_core, "classify_power", side_effect=lambda _: self.power)
        power_patcher.start()
        self.addCleanup(power_patcher.stop)
        ac_patcher = mock.patch.object(fan_core, "windows_ac_online", return_value=None)
        ac_patcher.start()
        self.addCleanup(ac_patcher.stop)
        self.engine = self.open_engine()

    def open_engine(self):
        engine = FanEngine(self.events.append, state_path=self.state_path, oem_dir=self.oem_dir)
        engine._refresh_gpu_temps = mock.Mock(return_value=(0, 0))
        engine._poll = mock.Mock()
        engine._topic = mock.Mock(return_value=None)
        engine._request_fresh = mock.Mock(side_effect=self.fresh_status)
        engine._read_table = mock.Mock(side_effect=lambda name, *args, **kwargs: self.live_table(name))
        engine._write_curve_verified = mock.Mock(wraps=engine._write_curve_verified)
        engine._write_curve_only = mock.Mock(side_effect=self.write_curve)
        engine._set_respective = mock.Mock(side_effect=self.set_respective)
        engine._set_boost_raw = mock.Mock(return_value=True)
        return engine

    def live_table(self, name):
        return {
            "Name": name,
            "FanControlRespective": self.respective[name],
            **{
                fan: [{"ID": i, "Duty": duty} for i, duty in enumerate(values)]
                for fan, values in self.curves[name].items()
            },
        }

    def fresh_status(self, _timeout=2.5, with_table=True, **_kwargs):
        status = {
            "FAN_TableName": self.table_name,
            "FanBoostEnable": str(int(self.boost)),
            "FAN_SafetyProtect": str(int(self.safety)),
        }
        self.engine._status = status
        if with_table:
            self.engine._table = self.live_table(self.table_name)
        return status, self.engine._table if with_table else None, True

    def write_curve(self, name, curve):
        self.curves[name] = curve
        if name == self.table_name:
            self.engine._table = self.live_table(name)

    def set_respective(self, name, flag, *_args, **_kwargs):
        self.respective[name] = flag
        if name == self.table_name:
            self.engine._table = self.live_table(name)

    def connect(self):
        self.engine.connected = True
        self.engine.c = object()
        self.fresh_status()
        self.engine._evaluate(first=True)

    def evaluate(self):
        self.fresh_status()
        self.engine._evaluate()
        self.engine._drain_commands()

    def command(self, action, source, data, *, ok=True):
        request_id = f"test-{len(self.events)}"
        self.engine.cmds.put((action, source, data, request_id))
        self.engine._drain_commands()
        matching = [
            event for event in self.events
            if event.get("type") == "config_result" and event.get("request_id") == request_id
        ]
        self.assertEqual(len(matching), 1)
        self.assertIs(matching[0]["ok"], ok, matching[0])
        return matching[0]

    def save(self, data, source="type_c"):
        profile_id = self.command("save_config", source, data)["profile_id"]
        self.assertTrue(profile_id)
        return profile_id

    def source(self, name="type_c"):
        return self.engine.snapshot()["sources"][name]

    def test_save_activate_switch_to_oem_source_and_return(self):
        self.connect()
        profile_id = self.save(config())
        self.assertEqual(self.source()["profiles"][0]["id"], profile_id)
        self.assertIsNone(self.source()["selected"])
        self.assertIsNone(self.source()["active"])
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)
        self.engine._write_curve_verified.assert_not_called()

        self.command("activate_config", "type_c", profile_id)
        self.assertEqual(self.source()["selected"], profile_id)
        self.assertEqual(self.source()["active"]["id"], profile_id)
        self.assertEqual(self.source()["control_status"], "applied")
        self.assertEqual(self.curves[self.table_name], {"CPU": [60] * 16, "GPU": [60] * 16})

        self.power = "battery"
        self.evaluate()
        self.assertIsNone(self.source("battery")["active"])
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)
        self.assertEqual(self.source()["active"]["id"], profile_id)

        self.power = "type_c"
        self.evaluate()
        self.assertEqual(self.source()["control_status"], "applied")
        self.assertEqual(self.curves[self.table_name], {"CPU": [60] * 16, "GPU": [60] * 16})

    def test_edit_of_active_saved_config_preserves_its_snapshot(self):
        self.connect()
        profile_id = self.save(config())
        self.command("activate_config", "type_c", profile_id)
        active = self.source()["active"]
        applied = self.curves[self.table_name]
        self.engine._write_curve_verified.reset_mock()

        self.save(config(name="Edited", duty=80, id=profile_id))
        source = self.source()
        self.assertEqual(source["profiles"][0]["name"], "Edited")
        self.assertEqual(source["active"], active)
        self.assertTrue(source["update_available"])
        self.assertEqual(self.curves[self.table_name], applied)
        self.engine._write_curve_verified.assert_not_called()

        self.engine = self.open_engine()
        self.assertEqual(self.source()["active"], active)
        self.assertTrue(self.source()["update_available"])
        self.connect()
        self.command("activate_config", "type_c", profile_id)
        self.assertFalse(self.source()["update_available"])
        self.assertEqual(self.source()["active"]["name"], "Edited")
        self.assertEqual(self.curves[self.table_name], {"CPU": [80] * 16, "GPU": [80] * 16})

    def test_offline_save_and_persistence_failure_roll_back(self):
        profile_id = self.save(config(), source="battery")
        saved = self.state_path.read_bytes()
        expected = self.source("battery")

        commands = (
            ("save_config", config(name="Unsaved", id=profile_id)),
            ("activate_config", profile_id),
            ("delete_config", profile_id),
        )
        with mock.patch.object(fan_core, "save_state", return_value=False):
            for action, data in commands:
                with self.subTest(action=action):
                    self.command(action, "battery", data, ok=False)
                    self.assertEqual(self.source("battery"), expected)
                    self.assertEqual(self.state_path.read_bytes(), saved)

        self.engine._request_fresh.assert_not_called()
        self.engine._write_curve_verified.assert_not_called()
        self.engine = self.open_engine()
        self.assertEqual(self.source("battery"), expected)

    def test_activating_for_another_source_waits_for_the_power_switch(self):
        self.connect()
        profile_id = self.save(config(), source="battery")
        self.command("activate_config", "battery", profile_id)

        self.assertEqual(self.source("battery")["active"]["id"], profile_id)
        self.assertIsNone(self.source()["active"])
        self.engine._write_curve_verified.assert_not_called()

        self.power = "battery"
        self.evaluate()
        self.assertEqual(self.source("battery")["control_status"], "applied")
        self.assertEqual(self.curves[self.table_name], {"CPU": [60] * 16, "GPU": [60] * 16})

    def test_follow_oem_persists_across_restart_with_config_still_saved(self):
        self.connect()
        profile_id = self.save(config())
        self.command("activate_config", "type_c", profile_id)
        self.command("activate_config", "type_c", None)
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)

        self.engine = self.open_engine()
        self.connect()
        self.engine._apply_desired("connect")
        source = self.source()
        self.assertIsNone(source["selected"])
        self.assertIsNone(source["active"])
        self.assertEqual([saved["id"] for saved in source["profiles"]], [profile_id])
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)
        self.engine._write_curve_verified.assert_not_called()

    def test_only_deleting_the_active_config_restores_oem(self):
        self.connect()
        active_id = self.save(config())
        inactive_id = self.save(config(name="Louder", duty=80))
        self.command("activate_config", "type_c", active_id)
        applied = self.curves[self.table_name]

        self.command("delete_config", "type_c", inactive_id)
        self.assertEqual(self.source()["active"]["id"], active_id)
        self.assertEqual(self.curves[self.table_name], applied)

        self.command("delete_config", "type_c", active_id)
        source = self.source()
        self.assertEqual(source["profiles"], [])
        self.assertIsNone(source["active"])
        self.assertIsNone(source["selected"])
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)

    def test_verification_failure_keeps_config_intent_and_reports_failed_control(self):
        self.connect()
        profile_id = self.save(config())
        self.engine._write_curve_only.side_effect = None

        result = self.command("activate_config", "type_c", profile_id)

        self.assertTrue(result["message"])
        source = self.source()
        self.assertEqual(source["selected"], profile_id)
        self.assertEqual(source["active"]["id"], profile_id)
        self.assertEqual(source["control_status"], "failed")
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)
        self.engine._write_curve_only.assert_called()
        self.engine._read_table.assert_called()

    def test_matching_readback_without_respective_control_reports_failure(self):
        self.connect()
        profile_id = self.save(config())
        self.engine._set_respective.side_effect = None

        self.command("activate_config", "type_c", profile_id)

        self.assertEqual(self.source()["control_status"], "failed")
        self.assertEqual(self.curves[self.table_name], {"CPU": [60] * 16, "GPU": [60] * 16})
        self.assertFalse(self.respective[self.table_name])

    def test_partial_write_recovers_the_original_curve_after_restart(self):
        self.connect()
        profile_id = self.save(config())
        target = {"CPU": [60] * 16, "GPU": [60] * 16}

        def write_cpu_only(name, curve):
            self.write_curve(name, {"CPU": curve["CPU"], "GPU": self.curves[name]["GPU"]})

        self.engine._write_curve_only.side_effect = write_cpu_only
        self.command("activate_config", "type_c", profile_id)
        self.evaluate()

        self.engine._write_curve_only.assert_called_once_with(self.table_name, target)
        self.assertEqual(self.source()["control_status"], "failed")
        self.assertEqual(self.curves[self.table_name], {"CPU": target["CPU"], "GPU": OFFICE_FLOOR["GPU"]})

        self.engine = self.open_engine()
        self.connect()
        record = self.engine.state["tables"][self.table_name]
        self.assertEqual({fan: record["backup"][fan] for fan in OFFICE_FLOOR}, OFFICE_FLOOR)
        self.assertEqual(record["pending_write"], {"before": OFFICE_FLOOR, "target": target})

        self.command("activate_config", "type_c", None)

        self.engine._write_curve_only.assert_called_once_with(self.table_name, OFFICE_FLOOR)
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)
        self.assertFalse(self.respective[self.table_name])
        self.assertIsNone(self.source()["active"])
        self.assertEqual(self.source()["control_status"], "auto")
        self.assertNotIn("pending_write", fan_core.load_state(self.state_path)["tables"][self.table_name])

    def test_protection_entering_between_status_reads_cancels_the_write(self):
        self.connect()
        profile_id = self.save(config())
        before = self.fresh_status()
        self.safety = True
        protected = self.fresh_status()
        self.engine._request_fresh.side_effect = [before, protected]

        self.command("activate_config", "type_c", profile_id)

        self.assertEqual(self.source()["active"]["id"], profile_id)
        self.assertEqual(self.source()["control_status"], "protection")
        self.engine._set_respective.assert_not_called()
        self.engine._write_curve_only.assert_not_called()
        self.assertEqual(self.curves[self.table_name], OFFICE_FLOOR)

    def test_temperature_offset_combines_with_the_active_curve_and_fixed_minimum(self):
        self.connect()
        profile_id = self.save(config(
            CPU=[45] * 8 + [70] * 8,
            GPU=[35] * 8 + [65] * 8,
            fixed={"enabled": True, "percent": 60},
            temp={"enabled": True, "cpu_target": 75, "gpu_target": 70, "adaptive": False},
        ))
        self.command("activate_config", "type_c", profile_id)
        active = self.source()["active"]
        fixed_base = {"CPU": [60] * 8 + [70] * 8, "GPU": [60] * 8 + [65] * 8}
        self.assertEqual(self.curves[self.table_name], fixed_base)
        self.engine._topic.return_value = {"CpuTemperature": 80}
        self.engine._refresh_gpu_temps.return_value = (60, 72)
        self.engine._write_curve_only.reset_mock()
        self.engine._read_table.reset_mock()

        self.engine._temp_control_step()

        expected = {"CPU": [74] * 8 + [84] * 8, "GPU": [68] * 8 + [73] * 8}
        self.engine._write_curve_only.assert_called_once_with(self.table_name, expected)
        self.engine._read_table.assert_called_once()
        self.assertEqual(self.curves[self.table_name], expected)
        snapshot = self.engine.snapshot()
        self.assertEqual(snapshot["applied_curve"], expected)
        self.assertEqual(snapshot["temp_control"]["offset_cpu"], 14)
        self.assertEqual(snapshot["temp_control"]["offset_gpu"], 8)
        self.assertEqual(snapshot["sources"]["type_c"]["active"], active)
        self.assertEqual(snapshot["sources"]["type_c"]["control_status"], "applied")

    def test_activation_defers_under_boost_and_protection_then_resumes(self):
        self.connect()
        for override, control_status in (("boost", "boost"), ("safety", "protection")):
            with self.subTest(override=override):
                profile_id = self.save(config(name=override))
                setattr(self, override, True)
                self.evaluate()
                self.engine._write_curve_verified.reset_mock()

                self.command("activate_config", "type_c", profile_id)

                self.assertEqual(self.source()["active"]["id"], profile_id)
                self.assertEqual(self.source()["control_status"], control_status)
                self.engine._write_curve_verified.assert_not_called()
                self.engine._set_boost_raw.assert_not_called()

                setattr(self, override, False)
                self.evaluate()
                self.assertEqual(self.source()["control_status"], "applied")
                self.engine._write_curve_verified.assert_called()
                self.command("activate_config", "type_c", None)

    def test_same_active_curve_uses_each_tables_floor(self):
        self.connect()
        profile_id = self.save(config(duty=50))
        self.command("activate_config", "type_c", profile_id)
        self.assertEqual(self.curves["M1T1"], {"CPU": [50] * 8 + [55] * 8, "GPU": [50] * 16})

        self.table_name = "M1T3"
        self.evaluate()

        expected = {"CPU": [50] * 8 + [100] * 8, "GPU": [50] * 8 + [98] * 8}
        self.assertEqual(self.curves["M1T3"], expected)
        self.assertEqual(self.source()["active"]["CPU"], [50] * 16)
        self.assertEqual(self.source()["profiles"][0]["GPU"], [50] * 16)

    def test_v5_migration_preserves_active_curve_fixed_and_temp(self):
        fixed = {"enabled": True, "percent": 52}
        temp = {"enabled": True, "cpu_target": 68, "gpu_target": 65, "adaptive": True}
        self.state_path.write_text(json.dumps({
            "version": 5,
            "desired": {"sources": {
                "type_c": {
                    "profiles": [{"id": "quiet", "name": "Quiet", "CPU": [60] * 16, "GPU": [56] * 16}],
                    "profile": "quiet",
                    "fixed": fixed,
                    "temp": {**temp, "offset_cpu": 8, "offset_gpu": 3},
                },
                "battery": {"profile": None, "fixed": fixed, "temp": temp},
            }},
        }), encoding="utf-8")

        self.engine = self.open_engine()
        self.assertEqual(self.engine.state["version"], 6)
        source = self.source()
        self.assertEqual(source["selected"], "quiet")
        self.assertEqual(source["active"]["CPU"], [60] * 16)
        self.assertEqual(source["active"]["GPU"], [56] * 16)
        for active in (source["active"], self.source("battery")["active"]):
            self.assertEqual(active["fixed"], fixed)
            self.assertEqual({key: active["temp"][key] for key in temp}, temp)
        self.assertFalse(self.source("battery")["active"]["curve_enabled"])
        self.assertIsNone(self.source("ac")["active"])


if __name__ == "__main__":
    unittest.main()
