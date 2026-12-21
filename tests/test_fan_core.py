"""State-machine tests for curves, power policy and target temperature."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import fan_core
from fan_core import (
    FanEngine,
    _clamp_curve,
    _flat_curve,
    _offset_curve,
    _target_curve,
    temp_next_offset,
)


OFFICIAL = {
    "CPU": [0, 30, 30, 35, 45, 55, 65, 75, 85, 95, 95, 95, 95, 95, 95, 95],
    "GPU": [0, 0, 30, 35, 45, 55, 65, 75, 85, 95, 95, 95, 95, 95, 95, 95],
}
OFFICE_OFFICIAL = {
    "CPU": [0, 30, 35, 40, 45, 50, 52, 52, 55, 55, 55, 55, 55, 55, 55, 55],
    "GPU": [0, 30, 35, 40, 45, 50, 52, 52, 55, 55, 55, 55, 55, 55, 55, 55],
}
TURBO_OFFICIAL = {
    "CPU": [0, 30, 30, 35, 40, 50, 60, 70, 80, 90, 100, 100, 100, 100, 100, 100],
    "GPU": [0, 0, 30, 35, 40, 50, 60, 70, 80, 90, 100, 100, 100, 100, 100, 100],
}


def write_oem_table(base, name, curve, levels=10):
    """Write a minimal OEM UserFanTables fixture (read-only in the app)."""
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)

    def points(fan):
        out = []
        for i in range(16):
            if i == 0:
                upt = 0
            elif i < levels:
                upt = 45 + i * 3
            else:
                upt = 255
            out.append({
                "ID": i,
                "UpT": upt,
                "DownT": 255 if i >= levels else upt + 4,
                "Duty": curve[fan][i],
            })
        return out

    payload = {
        "Activated": False,
        "Name": name,
        "FanControlRespective": False,
        "CpuTemp_DefaultMaxLevel": levels,
        "GpuTemp_DefaultMaxLevel": levels,
        "CPU": points("CPU"),
        "GPU": points("GPU"),
    }
    (base / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = FanEngine(lambda _msg: None, state_path=Path(self.tmp.name) / "state.json")
        self.engine.oem_dir = Path(self.tmp.name) / "oem"
        self.engine.state["settings"]["power_policy"] = {
            "ac": False, "type_c": True, "battery": True,
        }
        self.engine.state["settings"]["auto_reapply"] = False
        self.engine._last_boost = False
        self.engine._safety = False

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def status(table, power="0", boost="0", safety="0"):
        return {
            "FAN_TableName": table,
            "FanBoostEnable": boost,
            "FAN_SafetyProtect": safety,
            "PowerMode": power,
        }

    @staticmethod
    def table(name, curve=None, respective=False):
        curve = curve or OFFICIAL
        return {
            "Name": name,
            "FanControlRespective": respective,
            "CPU": [{"ID": i, "UpT": 0, "DownT": 0, "Duty": v} for i, v in enumerate(curve["CPU"])],
            "GPU": [{"ID": i, "UpT": 0, "DownT": 0, "Duty": v} for i, v in enumerate(curve["GPU"])],
        }

    @staticmethod
    def official_table(name, respective=False):
        return EngineTestBase.table(name, OFFICIAL, respective)

    def drained(self):
        out = []
        while not self.engine.cmds.empty():
            out.append(self.engine.cmds.get_nowait())
        return out


class CurveFloorTests(unittest.TestCase):
    def test_clamp_curve_never_goes_below_floor_or_above_100(self):
        floor = OFFICIAL
        requested = {"CPU": [0] * 16, "GPU": [100] * 16}
        got = _clamp_curve(requested, floor)
        self.assertEqual(got["CPU"], floor["CPU"])
        self.assertEqual(got["GPU"], [100] * 16)
        self.assertTrue(all(got["CPU"][i] >= floor["CPU"][i] for i in range(16)))

    def test_offset_curve_raises_base_and_stays_in_range(self):
        base = {"CPU": list(OFFICIAL["CPU"]), "GPU": list(OFFICIAL["GPU"])}
        got = _offset_curve(base, OFFICIAL, 10, 0)
        for i in range(16):
            self.assertEqual(got["CPU"][i], min(100, base["CPU"][i] + 10))
            self.assertEqual(got["GPU"][i], base["GPU"][i])
            self.assertGreaterEqual(got["CPU"][i], OFFICIAL["CPU"][i])


class TempOffsetTests(unittest.TestCase):
    def test_offset_rises_when_at_or_above_target(self):
        self.assertGreater(temp_next_offset(0, 80, 80), 0)
        self.assertGreater(temp_next_offset(10, 85, 80), 10)
        self.assertEqual(temp_next_offset(95, 120, 80), 100)
        self.assertLessEqual(temp_next_offset(0, 200, 80) - 0, 20)

    def test_offset_decays_slowly_below_target_and_holds_near_target(self):
        self.assertEqual(temp_next_offset(10, 79, 80), 10)   # 1 below: hold
        self.assertEqual(temp_next_offset(10, 78, 80), 9)    # 2 below: -1
        self.assertEqual(temp_next_offset(10, 60, 80), 6)    # far below: -4
        self.assertEqual(temp_next_offset(0, 50, 80), 0)
        self.assertEqual(temp_next_offset(10, None, 80), 10)
        self.assertEqual(temp_next_offset(10, 0, 80), 10)


class ApplyCurveTests(EngineTestBase):
    def test_apply_curve_clamps_to_official_and_records_backup(self):
        status = self.status("M1T1")
        table = self.table("M1T1", OFFICIAL)
        self.engine._write_curve_verified = mock.MagicMock(return_value=True)
        self.engine._set_respective = mock.MagicMock()
        self.engine.c = object()
        with (
            mock.patch.object(fan_core, "classify_power", return_value="type_c"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            ok = self.engine._apply_curve({"CPU": [0] * 16, "GPU": [40] * 16}, "curve")
        self.assertTrue(ok)
        expected = _clamp_curve({"CPU": [0] * 16, "GPU": [40] * 16}, OFFICIAL)
        self.engine._write_curve_verified.assert_called_once_with("M1T1", expected)
        rec = self.engine.state["tables"]["M1T1"]
        self.assertEqual(rec["backup"]["CPU"], OFFICIAL["CPU"])
        self.assertEqual(rec["backup"]["GPU"], OFFICIAL["GPU"])
        self.assertEqual(rec["applied"]["CPU"], expected["CPU"])
        self.assertEqual(rec["applied"]["GPU"], expected["GPU"])
        self.assertEqual(rec["applied"]["kind"], "curve")

    def test_apply_curve_keeps_old_backup_for_half_written_own_curve(self):
        written = {"CPU": [80] * 15 + [95], "GPU": OFFICIAL["GPU"]}
        status = self.status("M1T1")
        table = self.table("M1T1", written, respective=True)
        rec = self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t", "FanControlRespective": False},
            "applied": {**written, "kind": "curve", "at": "t", "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine._write_curve_verified = mock.MagicMock(return_value=True)
        self.engine._set_respective = mock.MagicMock()
        self.engine.c = object()
        with (
            mock.patch.object(fan_core, "classify_power", return_value="type_c"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            self.assertTrue(self.engine._apply_curve(written, "curve"))
        self.assertEqual(self.engine.state["tables"]["M1T1"]["backup"]["CPU"], OFFICIAL["CPU"])
        self.assertIs(self.engine.state["tables"]["M1T1"], rec)

    def test_external_new_curve_becomes_new_backup(self):
        external = _flat_curve(60)
        status = self.status("M1T1")
        table = self.table("M1T1", external)
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(80), "kind": "curve", "at": "t", "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine._write_curve_verified = mock.MagicMock(return_value=True)
        self.engine._set_respective = mock.MagicMock()
        self.engine.c = object()
        with (
            mock.patch.object(fan_core, "classify_power", return_value="type_c"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            self.assertTrue(self.engine._apply_curve(_flat_curve(85), "curve"))
        rec = self.engine.state["tables"]["M1T1"]
        self.assertEqual(rec["backup"]["CPU"], [60] * 16)
        self.assertEqual(rec["applied"]["CPU"], [85] * 16)

    def test_apply_curve_blocked_by_safety_protection(self):
        status = self.status("M1T1", safety="1")
        table = self.table("M1T1")
        self.engine._write_curve_verified = mock.MagicMock()
        with mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)):
            self.assertFalse(self.engine._apply_curve(_flat_curve(85), "curve"))
        self.engine._write_curve_verified.assert_not_called()


class PowerPolicyTests(EngineTestBase):
    def test_default_power_policy_allows_type_c_and_battery_only(self):
        policy = fan_core._default_power_policy()
        self.assertFalse(policy["ac"])
        self.assertTrue(policy["type_c"])
        self.assertTrue(policy["battery"])
        self.assertTrue(fan_core.power_allowed("type_c", policy))
        self.assertTrue(fan_core.power_allowed("battery", policy))
        self.assertFalse(fan_core.power_allowed("ac", policy))
        self.assertFalse(fan_core.power_allowed("unknown", policy))

    def test_apply_desired_on_battery_applies_custom_curve(self):
        curve = {"CPU": [60] * 16, "GPU": [55] * 16}
        self.engine.state["desired"]["curves"]["M2T1"] = curve
        status = self.status("M2T1")
        table = self.official_table("M2T1")
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        with (
            mock.patch.object(fan_core, "classify_power", return_value="battery"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            self.assertTrue(self.engine._apply_desired("connect"))
        expected = _clamp_curve(curve, OFFICIAL)
        self.engine._apply_curve.assert_called_once_with(expected, "curve", "connect", announce=True)
        self.assertEqual(self.engine.state["desired"]["table"], "M2T1")

    def test_apply_desired_on_round_jack_pauses_and_keeps_desired(self):
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        status = self.status("M1T1", power="1")
        table = self.official_table("M1T1")
        self.engine._pause_overrides = mock.MagicMock()
        self.engine._apply_curve = mock.MagicMock()
        with (
            mock.patch.object(fan_core, "classify_power", return_value="ac"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            ok = self.engine._apply_desired("user")
        self.assertFalse(ok)
        self.engine._pause_overrides.assert_called_once_with("gate")
        self.engine._apply_curve.assert_not_called()
        self.assertEqual(self.engine.state["desired"]["curves"]["M1T1"], _flat_curve(70))

    def test_leaving_type_c_for_ac_queues_pause_and_keeps_desired(self):
        curve = _flat_curve(70)
        self.engine.state["desired"]["curves"]["M1T1"] = curve
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._last_table = "M1T1"
        self.engine._status = self.status("M1T1", power="1")
        self.engine._table = self.official_table("M1T1")
        self.engine._seen_curves = {"M1T1": dict(OFFICIAL)}
        self.drained()
        with mock.patch.object(fan_core, "classify_power", return_value="ac"):
            self.engine._evaluate(first=False)
        queued = self.drained()
        self.assertIn(("_pause", "power"), queued)
        expected = _clamp_curve(curve, OFFICIAL)
        self.assertEqual(self.engine.state["desired"]["curves"]["M1T1"], expected)
        profiles = self.engine.state["desired"]["sources"]["type_c"]["profiles"]
        self.assertTrue(any(p["CPU"] == curve["CPU"] for p in profiles))

    def test_entering_allowed_source_queues_apply_desired(self):
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        self.engine._power_kind = "ac"
        self.engine._gate_allowed = False
        self.engine._last_table = "M1T1"
        self.engine._status = self.status("M1T1", power="0")
        self.engine._table = self.official_table("M1T1")
        self.engine._seen_curves = {}
        self.drained()
        with mock.patch.object(fan_core, "classify_power", return_value="battery"):
            self.engine._evaluate(first=False)
        self.assertEqual(self.drained()[0], ("_apply_desired", "power"))

    def test_table_switch_to_table_without_curve_keeps_oem_curve(self):
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        self.engine._power_kind = "battery"
        self.engine._gate_allowed = True
        self.engine._last_table = "M1T1"
        self.engine._status = self.status("M2T1", power="0")
        self.engine._table = self.official_table("M2T1")
        self.engine._seen_curves = {}
        self.drained()
        with mock.patch.object(fan_core, "classify_power", return_value="battery"):
            self.engine._evaluate(first=False)
        self.assertIn(("_apply_desired", "switch"), self.drained())
        self.assertEqual(self.engine.state["desired"]["table"], "M2T1")
        self.assertIn("M2T1", self.engine.state["desired"]["curves"])

    def test_change_power_policy_persists_and_reapplies(self):
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M1T1"), self.official_table("M1T1"), True)
        )
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        self.assertTrue(self.engine._change_power_policy("allow_ac", True))
        self.assertTrue(self.engine.state["settings"]["power_policy"]["ac"])
        self.engine._apply_desired.assert_called_once_with("gate")

    def test_legacy_only_type_c_true_migrates_to_type_c_and_battery(self):
        legacy = {
            "settings": {"only_type_c": True, "last_percent": 65},
            "desired": {"manual_pct": 55, "gpu_pct": 60, "table": "M1T1", "boost": False},
            "tables": {
                "M1T1": {
                    "backup": {**OFFICIAL, "saved_at": "t", "FanControlRespective": False},
                    "manual": 40,
                    "manual_gpu": 40,
                }
            },
        }
        path = Path(self.tmp.name) / "legacy.json"
        path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        state = fan_core.load_state(path)
        policy = state["settings"]["power_policy"]
        self.assertTrue(policy["type_c"])
        self.assertTrue(policy["battery"])
        self.assertFalse(policy["ac"])
        self.assertEqual(state["desired"]["curves"]["M1T1"], _target_curve(55, 60))
        self.assertEqual(state["desired"]["table"], "M1T1")
        rec = state["tables"]["M1T1"]
        self.assertEqual(rec["applied"]["CPU"], [40] * 16)
        self.assertEqual(rec["backup"]["CPU"], OFFICIAL["CPU"])

    def test_legacy_only_type_c_false_migrates_to_all_sources(self):
        legacy = {"settings": {"only_type_c": False}, "desired": {"manual_pct": None}, "tables": {}}
        path = Path(self.tmp.name) / "legacy2.json"
        path.write_text(json.dumps(legacy), encoding="utf-8")
        state = fan_core.load_state(path)
        self.assertEqual(
            state["settings"]["power_policy"], {"ac": True, "type_c": True, "battery": True}
        )
        self.assertEqual(state["desired"]["curves"], {})


class TargetTemperatureTests(EngineTestBase):
    def _prepare_live(self, applied=None, custom=None, cpu_temp=80, gpu_temps=(45, 70)):
        curve = applied or OFFICIAL
        rec = {
            "backup": {**OFFICIAL, "saved_at": "t", "FanControlRespective": False},
            "applied": {
                "CPU": list(curve["CPU"]), "GPU": list(curve["GPU"]),
                "kind": "temp", "at": "t", "offset": {"CPU": 0, "GPU": 0},
            },
        }
        self.engine.state["tables"]["M1T1"] = rec
        if custom is not None:
            self.engine.state["desired"]["curves"]["M1T1"] = custom
        else:
            self.engine.state["desired"]["curves"].pop("M1T1", None)
        temp = self.engine.state["desired"]["temp"]
        temp.update({"enabled": True, "cpu_target": 75, "gpu_target": 70,
                     "offset_cpu": 0, "offset_gpu": 0})
        self.engine.connected = True
        self.engine.c = object()
        self.engine._gate_allowed = True
        self.engine._safety = False
        self.engine._power_kind = "type_c"
        self.engine._status = self.status("M1T1")
        self.engine._table = self.official_table("M1T1")
        self.engine._topic = mock.MagicMock(
            return_value={"CpuTemperature": cpu_temp, "CpuUsage": 50}
        )
        self.engine._refresh_gpu_temps = mock.MagicMock(return_value=gpu_temps)
        self.engine._poll = mock.MagicMock()
        self.engine._apply_temp_curve = mock.MagicMock(return_value=True)
        return rec

    def test_target_temp_raises_curve_when_over_target(self):
        self._prepare_live(cpu_temp=80, gpu_temps=(45, 78))
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_called_once()
        effective, name, off_cpu, off_gpu = self.engine._apply_temp_curve.call_args.args
        self.assertEqual(name, "M1T1")
        # CPU 80 vs target 75 -> +14; GPU max(45,78)=78 vs 70 -> +20 (capped)
        self.assertEqual(off_cpu, 14)
        self.assertEqual(off_gpu, 20)
        for fan, off in (("CPU", off_cpu), ("GPU", off_gpu)):
            for i in range(16):
                self.assertGreaterEqual(effective[fan][i], OFFICIAL[fan][i])
                self.assertEqual(effective[fan][i], min(100, OFFICIAL[fan][i] + off))
        # Offsets are persisted in the desired state.
        self.assertEqual(self.engine.state["desired"]["temp"]["offset_cpu"], 14)
        self.assertEqual(self.engine.state["desired"]["temp"]["offset_gpu"], 20)

    def test_target_temp_decays_and_never_below_base(self):
        custom = _clamp_curve({"CPU": [50] * 16, "GPU": [45] * 16}, OFFICIAL)
        rec = self._prepare_live(applied=custom, custom=custom, cpu_temp=60, gpu_temps=(40, 50))
        temp = self.engine.state["desired"]["temp"]
        temp["offset_cpu"] = 10
        temp["offset_gpu"] = 10
        self.engine._apply_temp_curve = mock.MagicMock(return_value=True)
        self.engine._temp_control_step()
        effective, _name, off_cpu, off_gpu = self.engine._apply_temp_curve.call_args.args
        self.assertEqual(off_cpu, 6)
        self.assertEqual(off_gpu, 6)
        for fan in ("CPU", "GPU"):
            for i in range(16):
                self.assertGreaterEqual(effective[fan][i], custom[fan][i])
                self.assertGreaterEqual(effective[fan][i], OFFICIAL[fan][i])

    def test_target_temp_writes_are_throttled(self):
        self._prepare_live(cpu_temp=90, gpu_temps=(50, 80))
        self.engine._temp_last_write = time.time()
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_not_called()
        self.engine._temp_last_write = 0.0
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_called_once()

    def test_target_temp_noop_when_disabled_or_not_allowed(self):
        self._prepare_live(cpu_temp=95, gpu_temps=(50, 90))
        self.engine.state["desired"]["temp"]["enabled"] = False
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_not_called()
        self.engine.state["desired"]["temp"]["enabled"] = True
        self.engine._gate_allowed = False
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_not_called()

    def test_target_temp_skips_while_oem_boost_is_on(self):
        self._prepare_live(cpu_temp=95, gpu_temps=(50, 90))
        self.engine._status = self.status("M1T1", boost="1")
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_not_called()

    def test_command_set_temp_disable_restores_when_no_custom_curve(self):
        self.engine.state["desired"]["curves"] = {}
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M1T1"), self.official_table("M1T1"), True)
        )
        self.engine._restore_manual_overrides = mock.MagicMock()
        ok = self.engine._command_set_temp(False, 80, 75)
        self.assertTrue(ok)
        self.engine._restore_manual_overrides.assert_called_once()
        self.assertFalse(self.engine.state["desired"]["temp"]["enabled"])
        self.assertIsNone(self.engine.state["desired"]["boost"])
        self.assertIsNone(self.engine.state["desired"]["table"])

    def test_command_set_temp_disable_keeps_custom_curve(self):
        curve = _flat_curve(70)
        self.engine.state["desired"]["curves"]["M1T1"] = curve
        self.engine.state["desired"]["temp"]["enabled"] = True
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M1T1"), self.official_table("M1T1"), True)
        )
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        self.assertTrue(self.engine._command_set_temp(False, 80, 75))
        self.engine._apply_desired.assert_called_once_with("user")
        self.assertEqual(self.engine.state["desired"]["curves"]["M1T1"], curve)


    def test_apply_desired_temp_mode_uses_base_plus_offsets(self):
        self.engine.state["desired"]["curves"] = {}
        temp = self.engine.state["desired"]["temp"]
        temp.update({"enabled": True, "cpu_target": 79, "gpu_target": 74,
                     "offset_cpu": 6, "offset_gpu": 0})
        status = self.status("M1T1")
        table = self.official_table("M1T1")
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        with (
            mock.patch.object(fan_core, "classify_power", return_value="type_c"),
            mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)),
        ):
            self.assertTrue(self.engine._apply_desired("user"))
        expected = _offset_curve(OFFICIAL, OFFICIAL, 6, 0)
        self.engine._apply_curve.assert_called_once_with(expected, "temp", "user", announce=True)


class EvaluateAndRestoreTests(EngineTestBase):
    def test_external_curve_edit_yields_and_clears_custom_policy(self):
        curve = _flat_curve(60)
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(70), "kind": "curve", "at": "t", "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._last_table = "M1T1"
        self.engine._last_boost = False
        self.engine._status = self.status("M1T1", power="0")
        self.engine._table = self.table("M1T1", curve)
        self.engine._seen_curves = {"M1T1": _flat_curve(70)}
        self.engine._set_respective = mock.MagicMock()
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)
        rec = self.engine.state["tables"]["M1T1"]
        self.assertNotIn("applied", rec)
        self.assertEqual(rec["backup"]["CPU"], [60] * 16)
        self.assertNotIn("M1T1", self.engine.state["desired"]["curves"])
        self.assertEqual(self.drained(), [])

    def test_external_curve_edit_with_auto_reapply_queues(self):
        self.engine.state["settings"]["auto_reapply"] = True
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(70), "kind": "curve", "at": "t", "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._last_table = "M1T1"
        self.engine._last_boost = False
        self.engine._status = self.status("M1T1", power="0")
        self.engine._table = self.table("M1T1", _flat_curve(60))
        self.engine._seen_curves = {"M1T1": _flat_curve(70)}
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)
        self.assertIn(("_apply_desired", "auto"), self.drained())

    def test_external_boost_on_yields_and_restores_backup(self):
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(70), "kind": "curve", "at": "t", "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._last_table = "M1T1"
        self.engine._last_boost = False
        self.engine._status = self.status("M1T1", power="0", boost="1")
        self.engine._table = self.table("M1T1", _flat_curve(70))
        self.engine._seen_curves = {"M1T1": _flat_curve(70)}
        self.engine._write_curve_only = mock.MagicMock()
        self.engine._set_respective = mock.MagicMock()
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)
        self.engine._write_curve_only.assert_called_once_with("M1T1", OFFICIAL)
        rec = self.engine.state["tables"]["M1T1"]
        self.assertNotIn("applied", rec)
        self.assertNotIn("M1T1", self.engine.state["desired"]["curves"])

    def test_pause_recovers_half_written_override_without_losing_backup(self):
        backup = {**OFFICIAL, "saved_at": "t", "FanControlRespective": False}
        self.engine.state["tables"] = {
            "M1T1": {
                "backup": backup,
                "applied": {
                    **_flat_curve(80), "kind": "curve", "at": "t", "offset": {"CPU": 0, "GPU": 0},
                },
            }
        }
        partial = {"CPU": [80] * 16, "GPU": OFFICIAL["GPU"]}
        status = self.status("M1T1")
        table = self.table("M1T1", partial, respective=True)
        self.engine._write_curve_only = mock.MagicMock()
        self.engine._set_respective = mock.MagicMock()
        with mock.patch.object(self.engine, "_request_fresh", return_value=(status, table, True)):
            self.engine._restore_manual_overrides(keep_backups=True, prefix="暂停")
        self.engine._write_curve_only.assert_called_once_with("M1T1", OFFICIAL)
        rec = self.engine.state["tables"]["M1T1"]
        self.assertNotIn("applied", rec)
        self.assertEqual(rec["backup"]["CPU"], OFFICIAL["CPU"])
        self.assertEqual(rec["backup"]["GPU"], OFFICIAL["GPU"])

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

    def test_snapshot_includes_gpu_temps_and_curves(self):
        self.engine._last_gpu_temp_poll = 0.0
        self.engine._status = self.status("M1T1")
        self.engine._table = self.official_table("M1T1")
        self.engine.connected = True
        self.engine._power_kind = "type_c"
        self.engine._topic = mock.MagicMock(return_value={})
        with mock.patch.object(fan_core, "read_gpu_temperatures", return_value=(41, 0)):
            snap = self.engine.snapshot()
        self.assertEqual(snap["gpu0_temp"], 41)
        self.assertEqual(snap["gpu1_temp"], 0)
        self.assertEqual(snap["official_curve"]["CPU"], OFFICIAL["CPU"])
        self.assertEqual(snap["temp_levels"], {"CPU": 16, "GPU": 16})

    def test_restore_original_only_clears_active_mode(self):
        self.engine.state["desired"]["curves"] = {
            "M1T1": _flat_curve(70), "M2T1": _flat_curve(50),
        }
        self.engine.state["desired"]["temp"]["enabled"] = True
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(70), "kind": "curve", "at": "t", "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M1T1"), self.table("M1T1", _flat_curve(70)), True)
        )
        self.engine._write_curve_only = mock.MagicMock()
        self.engine._set_respective = mock.MagicMock()
        self.assertTrue(self.engine._restore_original())
        self.engine._write_curve_only.assert_called_once_with("M1T1", OFFICIAL)
        self.assertNotIn("M1T1", self.engine.state["desired"]["curves"])
        self.assertNotIn("M2T1", self.engine.state["desired"]["curves"])
        profiles = self.engine.state["desired"]["sources"]["type_c"]["profiles"]
        self.assertTrue(any(p["CPU"] == _flat_curve(50)["CPU"] for p in profiles))
        self.assertIsNone(self.engine.state["desired"]["sources"]["type_c"]["profile"])
        self.assertFalse(self.engine.state["desired"]["temp"]["enabled"])
        self.assertNotIn("M1T1", self.engine.state["tables"])

    def test_restore_all_clears_every_mode(self):
        self.engine.state["desired"]["curves"] = {
            "M1T1": _flat_curve(70), "M2T1": _flat_curve(50),
        }
        self.engine.state["desired"]["temp"]["enabled"] = True
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M1T1"), self.official_table("M1T1"), True)
        )
        self.engine._restore_manual_overrides = mock.MagicMock()
        self.assertTrue(self.engine._restore_all())
        self.engine._restore_manual_overrides.assert_called_once_with(
            keep_backups=False, prefix="恢复全部模式"
        )
        self.assertEqual(self.engine.state["desired"]["curves"], {})
        self.assertFalse(self.engine.state["desired"]["temp"]["enabled"])

    def test_normal_exit_restore_keeps_remembered_curve(self):
        class FakeConn:
            closed = False
            def close(self):
                self.closed = True

        conn = FakeConn()
        self.engine.c = conn
        self.engine._monitor_changed = False
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        self.engine.state["desired"]["temp"]["enabled"] = True
        self.engine.state["desired"]["temp"]["offset_cpu"] = 9
        self.engine._restore_for_exit = mock.MagicMock()
        self.engine._shutdown_session()
        self.engine._restore_for_exit.assert_called_once_with()
        self.assertEqual(self.engine.state["desired"]["curves"]["M1T1"], _flat_curve(70))
        self.assertTrue(self.engine.state["desired"]["temp"]["enabled"])
        self.assertTrue(conn.closed)

    def test_exit_restore_resets_temp_offsets_and_keeps_intent(self):
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(70)
        self.engine.state["desired"]["temp"]["enabled"] = True
        self.engine.state["desired"]["temp"]["offset_cpu"] = 12
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {"CPU": [82] * 16, "GPU": [80] * 16, "kind": "temp", "at": "t",
                        "offset": {"CPU": 12, "GPU": 10}},
        }
        self.engine._restore_manual_overrides = mock.MagicMock()
        self.engine._boost_prev = None
        self.engine._restore_for_exit()
        self.engine._restore_manual_overrides.assert_called_once_with(keep_backups=False, prefix="退出还原")
        self.assertEqual(self.engine.state["desired"]["temp"]["offset_cpu"], 0)
        self.assertEqual(self.engine.state["desired"]["curves"]["M1T1"], _flat_curve(70))


class PerTableCurveTests(EngineTestBase):
    def _active(self, table, live=None):
        live = live or OFFICIAL
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status(table), self.table(table, live), True)
        )

    def test_load_state_v3_curve_goes_to_its_table(self):
        state = {
            "version": 3,
            "desired": {
                "table": "M1T1",
                "curve": _flat_curve(50),
                "temp": {"enabled": False},
                "boost": False,
            },
            "tables": {
                "M1T1": {
                    "backup": {**OFFICIAL, "saved_at": "t"},
                    "applied": {**_flat_curve(60), "kind": "curve", "at": "t"},
                }
            },
        }
        path = Path(self.tmp.name) / "v3.json"
        path.write_text(json.dumps(state), encoding="utf-8")
        loaded = fan_core.load_state(path)
        self.assertEqual(loaded["desired"]["curves"], {"M1T1": _flat_curve(50)})
        self.assertIn("backup", loaded["tables"]["M1T1"])
        self.assertIn("applied", loaded["tables"]["M1T1"])

    def test_load_state_v3_curve_without_table_is_not_duplicated(self):
        state = {"desired": {"table": None, "curve": _flat_curve(50)}}
        path = Path(self.tmp.name) / "v3-unknown.json"
        path.write_text(json.dumps(state), encoding="utf-8")
        loaded = fan_core.load_state(path)
        self.assertEqual(loaded["desired"]["curves"], {})
        self.assertEqual(loaded["desired"]["legacy_curve"], _flat_curve(50))

    def test_save_curve_on_inactive_table_only_persists(self):
        write_oem_table(self.engine.oem_dir, "M2T1", OFFICE_OFFICIAL, 9)
        self._active("M1T1")
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        self.assertTrue(self.engine._command_save_curve("M2T1", [90] * 16, [90] * 16))
        self.engine._apply_desired.assert_not_called()
        saved = self.engine.state["desired"]["curves"]["M2T1"]
        self.assertEqual(saved["CPU"], [90] * 16)
        self.assertEqual(saved["GPU"], [90] * 16)
        self.assertNotIn("M2T1", self.engine.state["tables"])

    def test_save_curve_clamps_each_mode_to_its_own_official_floor(self):
        write_oem_table(self.engine.oem_dir, "M2T1", OFFICE_OFFICIAL, 9)
        write_oem_table(self.engine.oem_dir, "M3T1", TURBO_OFFICIAL, 11)
        self._active("M1T1")
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        for table in ("M1T1", "M2T1", "M3T1"):
            self.assertTrue(self.engine._command_save_curve(table, [0] * 16, [0] * 16))
        curves = self.engine.state["desired"]["curves"]
        self.assertEqual(curves["M1T1"]["CPU"], OFFICIAL["CPU"])
        self.assertEqual(curves["M2T1"]["CPU"], OFFICE_OFFICIAL["CPU"])
        self.assertEqual(curves["M3T1"]["CPU"], TURBO_OFFICIAL["CPU"])
        self.assertEqual(curves["M1T1"]["CPU"][-1], 95)
        self.assertEqual(curves["M2T1"]["CPU"][-1], 55)
        self.assertEqual(curves["M3T1"]["CPU"][-1], 100)

    def test_save_curve_rejects_table_without_official_baseline(self):
        self._active("M1T1")
        self.assertFalse(self.engine._command_save_curve("M3T1", [50] * 16, [50] * 16))
        self.assertNotIn("M3T1", self.engine.state["desired"]["curves"])

    def test_save_curve_on_active_table_applies_immediately(self):
        self._active("M1T1")
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        self.assertTrue(self.engine._command_save_curve("M1T1", [90] * 16, [90] * 16))
        self.engine._apply_desired.assert_called_once_with("user")
        expected = _clamp_curve(_flat_curve(90), OFFICIAL)
        self.assertEqual(self.engine.state["desired"]["curves"]["M1T1"]["CPU"], expected["CPU"])

    def test_clear_curve_for_inactive_table_keeps_other_modes(self):
        self.engine.state["desired"]["curves"] = {
            "M1T1": _flat_curve(40), "M2T1": _flat_curve(50),
        }
        self._active("M1T1")
        self.engine._write_curve_only = mock.MagicMock()
        self.engine._set_respective = mock.MagicMock()
        self.assertTrue(self.engine._command_clear_curve("M2T1"))
        self.assertNotIn("M2T1", self.engine.state["desired"]["curves"])
        self.assertIn("M1T1", self.engine.state["desired"]["curves"])
        self.engine._write_curve_only.assert_not_called()


class PerTableApplyTests(EngineTestBase):
    def _live(self, table, curve, power="0", boost="0"):
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._last_table = table
        self.engine._last_boost = False
        self.engine._safety = False
        self.engine._status = self.status(table, power=power, boost=boost)
        self.engine._table = self.table(table, curve)
        self.drained()

    def test_apply_desired_ignores_other_tables_curve(self):
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(40)
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M2T1"), self.official_table("M2T1"), True)
        )
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.assertTrue(self.engine._apply_desired("user"))
        self.engine._apply_curve.assert_not_called()

    def test_apply_desired_uses_active_tables_own_curve(self):
        self.engine.state["desired"]["curves"] = {
            "M1T1": _flat_curve(40), "M2T1": _flat_curve(60),
        }
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M2T1"), self.table("M2T1", OFFICE_OFFICIAL), True)
        )
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.assertTrue(self.engine._apply_desired("user"))
        expected = _clamp_curve(_flat_curve(60), OFFICE_OFFICIAL)
        self.engine._apply_curve.assert_called_once_with(expected, "curve", "user", announce=True)

    def test_table_switch_applies_saved_curve_for_new_table(self):
        self.engine.state["desired"]["curves"]["M2T1"] = _flat_curve(50)
        self._live("M2T1", OFFICE_OFFICIAL)
        self.engine._last_table = "M1T1"
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)
        self.assertIn(("_apply_desired", "switch"), self.drained())
        self.assertEqual(self.engine.state["desired"]["table"], "M2T1")

    def test_table_switch_restores_leftover_override(self):
        self.engine.state["tables"]["M2T1"] = {
            "backup": {**OFFICE_OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(50), "kind": "curve", "at": "t"},
        }
        self._live("M2T1", _flat_curve(50))
        self.engine._last_table = "M1T1"
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)
        self.assertIn(("_revert_table", "M2T1"), self.drained())

    def test_table_switch_resets_temp_offsets(self):
        self.engine.state["desired"]["curves"]["M2T1"] = _flat_curve(50)
        self.engine.state["desired"]["temp"].update(
            {"enabled": True, "offset_cpu": 12, "offset_gpu": 8}
        )
        self._live("M2T1", OFFICE_OFFICIAL)
        self.engine._last_table = "M1T1"
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)
        temp = self.engine.state["desired"]["temp"]
        self.assertEqual((temp["offset_cpu"], temp["offset_gpu"]), (0, 0))
        self.assertIn(("_apply_desired", "switch"), self.drained())

    def test_external_curve_edit_keeps_other_modes(self):
        self.engine.state["desired"]["curves"] = {
            "M1T1": _flat_curve(70), "M2T1": _flat_curve(50),
        }
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(70), "kind": "curve", "at": "t"},
        }
        self._live("M1T1", _flat_curve(60))
        self.engine._seen_curves = {"M1T1": _flat_curve(70)}
        self.engine._set_respective = mock.MagicMock()
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.engine._evaluate(first=False)
        curves = self.engine.state["desired"]["curves"]
        self.assertNotIn("M1T1", curves)
        self.assertEqual(curves["M2T1"], _flat_curve(50))
        self.assertNotIn("applied", self.engine.state["tables"]["M1T1"])


class PerTableTempTests(EngineTestBase):
    def test_temp_mode_uses_active_tables_custom_curve_and_floor(self):
        self.engine.state["desired"]["curves"] = {
            "M1T1": _flat_curve(80), "M2T1": _flat_curve(40),
        }
        temp = self.engine.state["desired"]["temp"]
        temp.update({"enabled": True, "cpu_target": 75, "gpu_target": 70,
                     "offset_cpu": 0, "offset_gpu": 0})
        self.engine.state["tables"]["M2T1"] = {
            "backup": {**OFFICE_OFFICIAL, "saved_at": "t"},
            "applied": {**OFFICE_OFFICIAL, "kind": "temp", "at": "t",
                        "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine.connected = True
        self.engine.c = object()
        self.engine._gate_allowed = True
        self.engine._safety = False
        self.engine._status = self.status("M2T1")
        self.engine._table = self.table("M2T1", OFFICE_OFFICIAL)
        self.engine._topic = mock.MagicMock(return_value={"CpuTemperature": 80})
        self.engine._refresh_gpu_temps = mock.MagicMock(return_value=(45, 70))
        self.engine._poll = mock.MagicMock()
        self.engine._apply_temp_curve = mock.MagicMock(return_value=True)
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_called_once()
        effective, name, off_cpu, off_gpu = self.engine._apply_temp_curve.call_args.args
        self.assertEqual(name, "M2T1")
        self.assertEqual(off_cpu, 14)
        self.assertEqual(off_gpu, 4)
        base = _clamp_curve(_flat_curve(40), OFFICE_OFFICIAL)
        expected = _offset_curve(base, OFFICE_OFFICIAL, 14, 4)
        self.assertEqual(effective, expected)
        for i in range(16):
            self.assertGreaterEqual(effective["CPU"][i], OFFICE_OFFICIAL["CPU"][i])


class OemTableReaderTests(unittest.TestCase):
    def test_read_oem_table_parses_levels_and_handles_bad_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_oem_table(tmp, "M2T1", OFFICE_OFFICIAL, 9)
            write_oem_table(tmp, "M3T1", TURBO_OFFICIAL, 11)
            office = fan_core.read_oem_table("M2T1", tmp)
            self.assertEqual(office["levels"], {"CPU": 9, "GPU": 9})
            self.assertEqual(office["CPU"][-1], 55)
            self.assertEqual(office["temp_points"]["CPU"][8]["UpT"], 69)
            turbo = fan_core.read_oem_table("M3T1", tmp)
            self.assertEqual(turbo["levels"]["CPU"], 11)
            self.assertEqual(turbo["CPU"][10], 100)
            self.assertIsNone(fan_core.read_oem_table("M9T9", tmp))
            bad = Path(tmp) / "M9T8.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertIsNone(fan_core.read_oem_table("M9T8", tmp))


class SnapshotSlotTests(EngineTestBase):
    def test_snapshot_slots_and_mode_labels(self):
        write_oem_table(self.engine.oem_dir, "M3T1", TURBO_OFFICIAL, 11)
        self.engine.state["desired"]["curves"]["M2T1"] = _flat_curve(50)
        self.engine._status = {
            "FAN_TableName": "M2T1",
            "OperatingMode": "0",
            "ProfileName": "Mode2_Profile1",
            "FanBoostEnable": "0",
            "FAN_SafetyProtect": "0",
            "PowerMode": "0",
        }
        table = self.table("M2T1", OFFICE_OFFICIAL)
        for fan in ("CPU", "GPU"):
            for i, point in enumerate(table[fan]):
                point["UpT"] = 0 if i == 0 else (45 + i * 3 if i < 9 else 255)
        self.engine._table = table
        self.engine.connected = True
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._topic = mock.MagicMock(return_value={})
        with mock.patch.object(fan_core, "read_gpu_temperatures", return_value=(0, 0)):
            snap = self.engine.snapshot()
        self.assertEqual(snap["mode_info"]["label"], "办公模式")
        self.assertEqual(snap["mode_info"]["title"], "办公模式 · 档位1")
        slots = {s["table"]: s for s in snap["slots"]}
        self.assertEqual(len(slots), 11)
        self.assertTrue(slots["M2T1"]["active"])
        self.assertTrue(slots["M2T1"]["has_custom"])
        self.assertEqual(slots["M2T1"]["official_source"], "live")
        self.assertEqual(slots["M2T1"]["levels"]["CPU"], 9)
        self.assertEqual(slots["M3T1"]["official_source"], "oem_file")
        self.assertEqual(slots["M3T1"]["levels"]["CPU"], 11)
        self.assertEqual(slots["M1T1"]["official_source"], "unknown")
        self.assertFalse(slots["M1T1"]["has_custom"])


class FixedMinimumTests(EngineTestBase):
    def _active(self, table="M1T1", live=None):
        live = live or OFFICIAL
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status(table), self.table(table, live), True)
        )

    def test_fixed_min_curve_only_raises_low_points(self):
        got = fan_core._fixed_min_curve(OFFICIAL, 40)
        self.assertEqual(got["CPU"][:5], [40, 40, 40, 40, 45])
        self.assertEqual(got["GPU"][:5], [40, 40, 40, 40, 45])
        self.assertEqual(got["CPU"][9:], [95] * 7)
        self.assertEqual(fan_core._fixed_min_curve(OFFICIAL, 100)["CPU"], [100] * 16)
        self.assertIsNone(fan_core._fixed_min_curve(None, 40))

    def test_fixed_only_marks_desired_active(self):
        des = fan_core._default_desired()
        des["fixed"]["enabled"] = True
        self.assertTrue(fan_core._desired_active(des))
        des["fixed"]["enabled"] = False
        self.assertFalse(fan_core._desired_active(des))

    def test_fixed_mode_applies_to_active_table(self):
        self.engine.state["desired"]["fixed"] = {"enabled": True, "percent": 40}
        self._active()
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.assertTrue(self.engine._apply_desired("user"))
        expected = fan_core._fixed_min_curve(OFFICIAL, 40)
        self.engine._apply_curve.assert_called_once_with(expected, "curve", "user", announce=True)

    def test_fixed_mode_uses_each_tables_official_curve(self):
        self.engine.state["desired"]["fixed"] = {"enabled": True, "percent": 40}
        self._active("M2T1", OFFICE_OFFICIAL)
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.assertTrue(self.engine._apply_desired("user"))
        expected = fan_core._fixed_min_curve(OFFICE_OFFICIAL, 40)
        self.engine._apply_curve.assert_called_once_with(expected, "curve", "user", announce=True)

    def test_fixed_mode_combines_with_custom_curve(self):
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(40)
        self.engine.state["desired"]["fixed"] = {"enabled": True, "percent": 50}
        self._active()
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.assertTrue(self.engine._apply_desired("user"))
        expected = fan_core._fixed_min_curve(OFFICIAL, 50)
        self.engine._apply_curve.assert_called_once_with(expected, "curve", "user", announce=True)

    def test_fixed_mode_off_without_curve_does_not_write(self):
        self.engine.state["desired"]["fixed"] = {"enabled": False, "percent": 40}
        self._active()
        self.engine._apply_curve = mock.MagicMock(return_value=True)
        with mock.patch.object(fan_core, "classify_power", return_value="type_c"):
            self.assertTrue(self.engine._apply_desired("user"))
        self.engine._apply_curve.assert_not_called()

    def test_disable_fixed_restores_backup_when_no_other_policy(self):
        fixed_curve = _flat_curve(50)
        self.engine.state["desired"]["fixed"] = {"enabled": True, "percent": 50}
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**fixed_curve, "kind": "curve", "at": "t"},
        }
        self._active("M1T1", fixed_curve)
        self.engine._write_curve_only = mock.MagicMock()
        self.engine._set_respective = mock.MagicMock()
        self.assertTrue(self.engine._command_fixed(False, 50))
        self.engine._write_curve_only.assert_called_once_with("M1T1", OFFICIAL)
        self.assertFalse(self.engine.state["desired"]["fixed"]["enabled"])
        self.assertNotIn("applied", self.engine.state["tables"]["M1T1"])

    def test_clear_original_disables_fixed(self):
        self.engine.state["desired"]["fixed"] = {"enabled": True, "percent": 50}
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**_flat_curve(70), "kind": "curve", "at": "t"},
        }
        self._active("M1T1", _flat_curve(70))
        self.engine._write_curve_only = mock.MagicMock()
        self.engine._set_respective = mock.MagicMock()
        self.assertTrue(self.engine._restore_original())
        self.assertFalse(self.engine.state["desired"]["fixed"]["enabled"])

    def test_load_state_reads_fixed_and_adaptive(self):
        state = {
            "desired": {
                "fixed": {"enabled": True, "percent": "55"},
                "temp": {"adaptive": True},
            }
        }
        path = Path(self.tmp.name) / "fixed.json"
        path.write_text(json.dumps(state), encoding="utf-8")
        loaded = fan_core.load_state(path)
        self.assertEqual(loaded["desired"]["fixed"], {"enabled": True, "percent": 55})
        self.assertTrue(loaded["desired"]["temp"]["adaptive"])


class AdaptiveOffsetTests(unittest.TestCase):
    def test_adaptive_offset_small_steps_and_deadband(self):
        self.assertEqual(fan_core.adaptive_next_offset(10, 75, 75), 10)
        self.assertEqual(fan_core.adaptive_next_offset(10, 74, 75), 10)
        self.assertEqual(fan_core.adaptive_next_offset(10, 76, 75), 13)
        self.assertEqual(fan_core.adaptive_next_offset(10, 85, 75), 18)
        self.assertEqual(fan_core.adaptive_next_offset(10, 60, 75), 7)
        self.assertEqual(fan_core.adaptive_next_offset(0, None, 75), 0)
        self.assertLessEqual(fan_core.adaptive_next_offset(0, 99, 75), 8)

    def test_adaptive_offset_trend_nudges_step(self):
        self.assertEqual(fan_core.adaptive_next_offset(10, 75, 75, trend=1.5), 12)
        self.assertEqual(fan_core.adaptive_next_offset(10, 60, 75, trend=-1.5), 6)


class AdaptiveTempTests(EngineTestBase):
    def _prepare(self, adaptive=True, cpu_temp=90, gpu_temp=70):
        temp = self.engine.state["desired"]["temp"]
        temp.update({
            "enabled": True, "cpu_target": 75, "gpu_target": 70,
            "offset_cpu": 0, "offset_gpu": 0, "adaptive": adaptive,
        })
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
            "applied": {**OFFICIAL, "kind": "temp", "at": "t",
                        "offset": {"CPU": 0, "GPU": 0}},
        }
        self.engine.connected = True
        self.engine.c = object()
        self.engine._gate_allowed = True
        self.engine._safety = False
        self.engine._status = self.status("M1T1")
        self.engine._table = self.official_table("M1T1")
        self.engine._topic = mock.MagicMock(return_value={"CpuTemperature": cpu_temp})
        self.engine._refresh_gpu_temps = mock.MagicMock(return_value=(45, gpu_temp))
        self.engine._poll = mock.MagicMock()
        self.engine._apply_temp_curve = mock.MagicMock(return_value=True)
        self.engine._temp_last_write = 0.0

    def test_adaptive_ramps_slowly_per_write(self):
        self._prepare(cpu_temp=90, gpu_temp=70)
        self.engine._temp_control_step()
        effective, name, off_cpu, off_gpu = self.engine._apply_temp_curve.call_args.args
        self.assertEqual(name, "M1T1")
        self.assertEqual(off_cpu, 8)
        self.assertEqual(off_gpu, 0)
        self.assertEqual(effective, _offset_curve(OFFICIAL, OFFICIAL, 8, 0))
        self.engine._apply_temp_curve.reset_mock()
        self.engine._temp_control_step()
        self.engine._apply_temp_curve.assert_not_called()

    def test_adaptive_smoothing_damps_spike(self):
        self._prepare(cpu_temp=95, gpu_temp=70)
        self.engine._temp_control_step()
        self.engine._temp_last_write = 0.0
        self.engine._topic = mock.MagicMock(return_value={"CpuTemperature": 60})
        self.engine._temp_control_step()
        _effective, _name, off_cpu, _off_gpu = self.engine._apply_temp_curve.call_args.args
        self.assertEqual(off_cpu, 14)

    def test_adaptive_off_keeps_fast_law(self):
        self._prepare(adaptive=False, cpu_temp=90, gpu_temp=70)
        self.engine._temp_control_step()
        _effective, _name, off_cpu, _off_gpu = self.engine._apply_temp_curve.call_args.args
        self.assertEqual(off_cpu, 20)


class ModeLabelTests(EngineTestBase):
    def _snapshot_with(self, effective):
        self.engine._status = self.status("M1T1")
        self.engine._table = self.table("M1T1", effective)
        self.engine.state["tables"]["M1T1"] = {
            "applied": {**effective, "kind": "temp", "at": "2026-12-21 18:00:00"},
        }
        self.engine.connected = True
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._topic = mock.MagicMock(return_value={})
        with mock.patch.object(fan_core, "read_gpu_temperatures", return_value=(45, 45)):
            return self.engine.snapshot()

    def test_fixed_only_reports_fixed_mode_even_with_idle_target(self):
        fixed_curve = fan_core._fixed_min_curve(OFFICIAL, 40)
        self.engine.state["desired"]["fixed"] = {"enabled": True, "percent": 40}
        self.engine.state["desired"]["temp"].update({
            "enabled": True, "cpu_target": 60, "gpu_target": 60,
            "offset_cpu": 0, "offset_gpu": 0,
        })
        snap = self._snapshot_with(fixed_curve)
        self.assertEqual(snap["mode"], "fixed")

    def test_raising_target_reports_temp_mode(self):
        fixed_curve = fan_core._fixed_min_curve(OFFICIAL, 40)
        effective = _offset_curve(fixed_curve, OFFICIAL, 6, 0)
        self.engine.state["desired"]["fixed"] = {"enabled": True, "percent": 40}
        self.engine.state["desired"]["temp"].update({
            "enabled": True, "cpu_target": 60, "gpu_target": 60,
            "offset_cpu": 6, "offset_gpu": 0,
        })
        snap = self._snapshot_with(effective)
        self.assertEqual(snap["mode"], "temp")

    def test_fixed_disabled_with_idle_target_still_reports_temp(self):
        effective = _offset_curve(OFFICIAL, OFFICIAL, 0, 0)
        self.engine.state["desired"]["fixed"] = {"enabled": False, "percent": 40}
        self.engine.state["desired"]["temp"].update({
            "enabled": True, "cpu_target": 60, "gpu_target": 60,
            "offset_cpu": 0, "offset_gpu": 0,
        })
        snap = self._snapshot_with(effective)
        self.assertEqual(snap["mode"], "temp")


class PollIntervalTests(EngineTestBase):
    def test_idle_hidden_uses_slow_interval(self):
        self.engine._ui_visible = False
        self.engine.state["desired"] = fan_core._default_desired()
        self.assertEqual(
            self.engine._current_poll_interval(), fan_core.IDLE_POLL_INTERVAL
        )
        self.engine._ui_visible = True
        self.assertEqual(self.engine._current_poll_interval(), fan_core.POLL_INTERVAL)

    def test_hidden_with_policy_stays_fast(self):
        self.engine._ui_visible = False
        self.engine.state["desired"]["curves"]["M1T1"] = _flat_curve(40)
        self.assertEqual(self.engine._current_poll_interval(), fan_core.POLL_INTERVAL)

    def test_visibility_command_updates_flag_without_connection(self):
        self.engine._ui_visible = True
        self.engine.cmds.put(("visibility", False))
        self.engine._drain_commands()
        self.assertFalse(self.engine._ui_visible)


class SourceProfileTests(EngineTestBase):
    def test_profile_saved_for_other_source_only_persists(self):
        self.engine._power_kind = "type_c"
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        ok = self.engine._command_save_profile(
            "battery", None, "夜间", [55] * 16, [45] * 16
        )
        self.assertTrue(ok)
        sdes = self.engine.state["desired"]["sources"]["battery"]
        self.assertEqual(sdes["profiles"][0]["name"], "夜间")
        self.assertEqual(sdes["profile"], sdes["profiles"][0]["id"])
        self.engine._apply_desired.assert_not_called()

    def test_switching_source_materializes_its_profile_and_queues_apply(self):
        self.engine.state["desired"]["sources"]["battery"] = {
            "profiles": [{
                "id": "b1", "name": "省电",
                "CPU": [50] * 16, "GPU": [45] * 16,
            }],
            "profile": "b1",
            "fixed": {"enabled": False, "percent": 40},
            "temp": fan_core._default_temp(),
        }
        self.engine.state["desired"]["source"] = "type_c"
        self.engine.state["tables"]["M1T1"] = {
            "backup": {**OFFICIAL, "saved_at": "t"},
        }
        self.engine._power_kind = "type_c"
        self.engine._gate_allowed = True
        self.engine._last_table = "M1T1"
        self.engine._status = self.status("M1T1", power="0")
        self.engine._table = self.official_table("M1T1")
        self.drained()
        with mock.patch.object(fan_core, "classify_power", return_value="battery"):
            self.engine._evaluate(first=False)
        self.assertEqual(self.engine.state["desired"]["source"], "battery")
        expected = _clamp_curve({"CPU": [50] * 16, "GPU": [45] * 16}, OFFICIAL)
        self.assertEqual(self.engine.state["desired"]["curves"]["M1T1"], expected)
        self.assertIn(("_apply_desired", "power"), self.drained())

    def test_fixed_and_temp_are_stored_per_source(self):
        self.engine._power_kind = "type_c"
        self.engine._request_fresh = mock.MagicMock(
            return_value=(self.status("M1T1"), self.official_table("M1T1"), True)
        )
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        self.assertTrue(self.engine._command_fixed(True, 55, "battery"))
        self.assertTrue(self.engine._command_set_temp(True, 65, 62, "battery"))
        sdes = self.engine.state["desired"]["sources"]["battery"]
        self.assertEqual(sdes["fixed"], {"enabled": True, "percent": 55})
        self.assertTrue(sdes["temp"]["enabled"])
        self.assertEqual(sdes["temp"]["cpu_target"], 65)
        self.assertFalse(self.engine.state["desired"]["fixed"]["enabled"])
        self.engine._apply_desired.assert_not_called()

    def test_rename_and_delete_profile(self):
        self.engine._power_kind = "type_c"
        self.engine._apply_desired = mock.MagicMock(return_value=True)
        self.assertTrue(self.engine._command_save_profile(
            "type_c", None, "旧名", [50] * 16, [50] * 16
        ))
        pid = self.engine.state["desired"]["sources"]["type_c"]["profile"]
        self.assertTrue(self.engine._command_rename_profile("type_c", pid, "新名"))
        self.assertEqual(
            self.engine.state["desired"]["sources"]["type_c"]["profiles"][0]["name"], "新名"
        )
        self.assertTrue(self.engine._command_delete_profile("type_c", pid))
        self.assertEqual(self.engine.state["desired"]["sources"]["type_c"]["profiles"], [])
        self.assertIsNone(self.engine.state["desired"]["sources"]["type_c"]["profile"])

    def test_v4_state_migrates_curves_into_profiles_for_every_source(self):
        state = {
            "version": 4,
            "desired": {
                "table": "M1T1",
                "curves": {"M1T1": _flat_curve(60), "M2T1": _flat_curve(50)},
                "temp": {"enabled": True, "cpu_target": 70, "gpu_target": 65},
                "fixed": {"enabled": True, "percent": 45},
            },
            "tables": {},
        }
        path = Path(self.tmp.name) / "v4.json"
        path.write_text(json.dumps(state), encoding="utf-8")
        loaded = fan_core.load_state(path)
        for src in ("ac", "type_c", "battery"):
            src_data = loaded["desired"]["sources"][src]
            self.assertEqual(len(src_data["profiles"]), 2)
            self.assertEqual(src_data["profile"], "legacy-M1T1")
            self.assertEqual(src_data["fixed"]["percent"], 45)
            self.assertEqual(src_data["temp"]["cpu_target"], 70)


if __name__ == "__main__":
    unittest.main()
