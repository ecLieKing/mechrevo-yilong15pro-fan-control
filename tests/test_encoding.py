"""UTF-8 / GBK compatibility tests for state and action logs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fan_core import ActionLog, decode_text_bytes, load_state, save_state


class EncodingTests(unittest.TestCase):
    def test_decode_utf8_utf8_bom_and_gbk(self):
        text = "已连接 OEM 服务：风扇 80%"
        for encoding in ("utf-8", "utf-8-sig", "gbk"):
            decoded, detected = decode_text_bytes(text.encode(encoding))
            self.assertEqual(decoded, text)
            self.assertEqual(detected, encoding)

    def test_load_state_accepts_utf8_bom_and_gbk(self):
        state = {
            "settings": {"only_type_c": False, "last_percent": 65},
            "desired": {"manual_pct": 65, "table": "测试表", "boost": False},
            "tables": {},
        }
        payload = json.dumps(state, ensure_ascii=False)
        with tempfile.TemporaryDirectory() as tmp:
            for encoding in ("utf-8", "utf-8-sig", "gbk"):
                path = Path(tmp) / f"state-{encoding}.json"
                path.write_bytes(payload.encode(encoding))
                loaded = load_state(path)
                self.assertEqual(loaded["settings"]["last_percent"], 65)
                self.assertEqual(
                    loaded["settings"]["power_policy"],
                    {"ac": True, "type_c": True, "battery": True},
                )
                self.assertEqual(loaded["desired"]["table"], "测试表")
                self.assertEqual(loaded["desired"]["curves"]["测试表"]["CPU"], [65] * 16)

    def test_save_state_always_writes_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = {"settings": {}, "desired": {"table": "中文表"}, "tables": {}}
            self.assertTrue(save_state(state, path))
            raw = path.read_bytes()
            self.assertIn("中文表", raw.decode("utf-8"))
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))

    def test_action_log_normalizes_gbk_and_appends_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "actions.log"
            path.write_bytes("旧日志：已连接 OEM 服务\n".encode("gbk"))
            log = ActionLog(path)
            log.write("新日志：风扇 80%", "info")
            text = path.read_bytes().decode("utf-8")
            self.assertIn("旧日志：已连接 OEM 服务", text)
            self.assertIn("新日志：风扇 80%", text)

    def test_action_log_removes_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "actions.log"
            path.write_bytes("旧日志\n".encode("utf-8-sig"))
            ActionLog(path)
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(raw.decode("utf-8").splitlines(), ["旧日志"])


if __name__ == "__main__":
    unittest.main()
