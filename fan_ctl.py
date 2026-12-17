#!/usr/bin/env python3
"""Manual fan control for MECHREVO Control Center (Uniwill GCUService), Windows.

Talks to the OEM service over its localhost MQTT bus (127.0.0.1:13688) and uses
the same Fan/Control actions as the Control Center app.

Commands:
    python fan_ctl.py status
    python fan_ctl.py boost on|off
    python fan_ctl.py duty 80
    python fan_ctl.py restore

No third-party packages are required.
"""

from __future__ import annotations

import argparse
import json
import select
import socket
import struct
import sys
import time

HOST = "127.0.0.1"
PORT = 13688

# Localhost credentials read from the installed GCUBridge.exe (ClientManager
# "UWPClient", account 19). They only work from 127.0.0.1 / ::1.
CLIENT_ID = "UWPClient_19"
USERNAME = "UWPClient_User_19"
PASSWORD = "UWPClient_Pwd888881772688_19"

FAN_CONTROL = "Fan/Control"
SYSTEM_CONTROL = "System/Control"


def enc_len(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            return bytes(out)


def enc_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


def make_packet(pkt_type: int, flags: int, payload: bytes) -> bytes:
    return bytes([(pkt_type << 4) | flags]) + enc_len(len(payload)) + payload


def read_packet(sock: socket.socket, timeout: float):
    r, _, _ = select.select([sock], [], [], timeout)
    if not r:
        return None
    hdr = sock.recv(1)
    if not hdr:
        return None
    length = 0
    mult = 1
    while True:
        b = sock.recv(1)
        if not b:
            return None
        length += (b[0] & 127) * mult
        if not (b[0] & 128):
            break
        mult *= 128
    body = bytearray()
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            break
        body += chunk
    return hdr[0] >> 4, hdr[0] & 15, bytes(body)


class GcuClient:
    def __init__(self):
        self.sock = socket.create_connection((HOST, PORT), timeout=5)
        self.cache: dict[str, str] = {}
        self.arrival: dict[str, float] = {}
        self._connect()
        self._subscribe("Fan/#", 1)
        self._subscribe("System/#", 2)

    def _connect(self):
        vh = enc_str("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 60)
        payload = enc_str(CLIENT_ID) + enc_str(USERNAME) + enc_str(PASSWORD)
        self.sock.sendall(make_packet(1, 0, vh + payload))
        res = read_packet(self.sock, 3.0)
        if not res or res[0] != 2 or not res[2] or res[2][-1] != 0:
            raise RuntimeError("GCU MQTT authentication failed (is GCUBridge running?)")

    def _subscribe(self, topic: str, pid: int):
        body = struct.pack("!H", pid) + enc_str(topic) + bytes([0])
        self.sock.sendall(make_packet(8, 2, body))
        deadline = time.time() + 2.0
        while time.time() < deadline:
            pkt = read_packet(self.sock, max(0.05, deadline - time.time()))
            if pkt and pkt[0] == 9:
                return
        raise RuntimeError(f"no SUBACK for {topic}")

    def publish(self, topic: str, payload: str | dict):
        if isinstance(payload, dict):
            payload = json.dumps(payload, separators=(",", ":"))
        self.sock.sendall(make_packet(3, 0, enc_str(topic) + payload.encode("utf-8")))

    def pump(self, seconds: float):
        end = time.time() + seconds
        while True:
            remaining = end - time.time()
            if remaining <= 0:
                break
            pkt = read_packet(self.sock, min(0.25, remaining))
            if pkt is None:
                continue
            self._handle(pkt)

    def wait_for(self, predicate, timeout: float) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            pkt = read_packet(self.sock, max(0.02, min(0.25, end - time.time())))
            if pkt is not None:
                self._handle(pkt)
        return predicate()

    def _handle(self, pkt):
        pkt_type, flags, body = pkt
        if pkt_type == 3:  # PUBLISH
            if len(body) < 2:
                return
            tlen = struct.unpack("!H", body[:2])[0]
            topic = body[2:2 + tlen].decode("utf-8", "replace")
            pos = 2 + tlen
            qos = (flags >> 1) & 3
            if qos:
                pid = struct.unpack("!H", body[pos:pos + 2])[0]
                pos += 2
                if qos == 1:
                    self.sock.sendall(make_packet(4, 0, struct.pack("!H", pid)))
            payload = body[pos:].decode("utf-8", "replace")
            self.cache[topic] = payload
            self.arrival[topic] = time.time()
        elif pkt_type == 6:  # PUBREL (QoS 2 flow, not expected here) -> PUBCOMP
            if len(body) >= 2:
                self.sock.sendall(make_packet(7, 0, body[:2]))

    def close(self):
        try:
            self.sock.sendall(make_packet(14, 0, b""))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def jget(topic: str, cache: dict[str, str]):
    raw = cache.get(topic)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def fan_status_line(cache) -> str:
    st = jget("Fan/Status", cache)
    if not st:
        return "Fan/Status: (no reply)"
    return (
        f"mode={st.get('OperatingMode')} profile={st.get('ProfileName')} "
        f"table={st.get('FAN_TableName')} fanboost={st.get('FanBoostEnable')} "
        f"power={st.get('PowerMode')}"
    )


def fan_info_line(cache) -> str:
    info = jget("System/FanInfo", cache)
    cpu = jget("System/CpuInfo", cache)
    parts = []
    if info:
        parts.append(f"duty={info.get('CpuFanDuty')}% rpm={info.get('CpuFanRpm')}")
        if info.get("GpuFanRpm") is not None:
            parts.append(f"gpu_rpm={info.get('GpuFanRpm')}")
    if cpu:
        parts.append(f"cpu={cpu.get('CpuUsage')}%@{cpu.get('CpuTemperature')}C")
    return " ".join(parts) if parts else "fan info: (no reply)"


def print_summary(cache, with_curve=False):
    print(fan_status_line(cache))
    print("fan: " + fan_info_line(cache))
    if with_curve:
        table = jget("Fan/Table", cache)
        if table:
            cpu = ",".join(str(p.get("Duty")) for p in table.get("CPU", []))
            gpu = ",".join(str(p.get("Duty")) for p in table.get("GPU", []))
            print(f"curve {table.get('Name')}: cpu=[{cpu}] gpu=[{gpu}]")


def ensure_monitor(c):
    c.publish(SYSTEM_CONTROL, {"Action": "SYSTEM_ON"})
    time.sleep(0.1)


def request(c, table=False):
    c.publish(FAN_CONTROL, {"Action": "GETSTATUS"})
    if table:
        c.publish(FAN_CONTROL, {"Action": "GET_FAN_SPEED_CURVE_SETTING"})


def wait_duty(c, target: int, newer_than: float, timeout: float = 14.0, tol: int = 1) -> bool:
    """Wait for the EC to slew to the requested duty (it ramps slowly, ~5-10 s)."""
    end = time.time() + timeout
    while time.time() < end:
        info = jget("System/FanInfo", c.cache) or {}
        try:
            current = int(info.get("CpuFanDuty"))
        except (TypeError, ValueError):
            current = None
        if (
            current is not None
            and abs(current - target) <= tol
            and c.arrival.get("System/FanInfo", 0.0) > newer_than
        ):
            return True
        c.pump(0.35)
    return False


def finish(c, keep_monitor: bool):
    if not keep_monitor:
        c.publish(SYSTEM_CONTROL, {"Action": "SYSTEM_OFF"})
        c.pump(0.2)
    c.close()


def cmd_status(args):
    c = GcuClient()
    try:
        ensure_monitor(c)
        t0 = time.time()
        request(c, table=True)
        c.wait_for(
            lambda: all(
                c.arrival.get(k, 0.0) > t0
                for k in ("Fan/Status", "Fan/Table", "System/FanInfo")
            ),
            3.5,
        )
        c.wait_for(lambda: c.arrival.get("System/CpuInfo", 0.0) > t0, 1.0)
        print_summary(c.cache, with_curve=True)
    finally:
        finish(c, args.keep_monitor)
    return 0


def cmd_boost(args):
    want = 1 if args.state == "on" else 0
    c = GcuClient()
    try:
        ensure_monitor(c)
        t0 = time.time()
        request(c)
        c.wait_for(
            lambda: c.arrival.get("Fan/Status", 0.0) > t0
            and c.arrival.get("System/FanInfo", 0.0) > t0,
            3.5,
        )
        print("before: " + fan_status_line(c.cache))
        t_action = time.time()
        c.publish(FAN_CONTROL, {"Action": "FAN_BOOST_ON" if want else "FAN_BOOST_OFF"})
        ok = c.wait_for(
            lambda: (jget("Fan/Status", c.cache) or {}).get("FanBoostEnable") == str(want),
            3.0,
        )
        if want:
            wait_duty(c, 100, newer_than=t_action, timeout=10.0)
        else:
            c.pump(4.0)  # the fan ramps down slowly
        t_req = time.time()
        request(c)
        c.wait_for(
            lambda: c.arrival.get("Fan/Status", 0.0) > t_req
            and c.arrival.get("System/FanInfo", 0.0) > t_req,
            1.5,
        )
        print("after : " + fan_status_line(c.cache))
        print("fan   : " + fan_info_line(c.cache))
        if not ok:
            print("warning: fanboost state did not change", file=sys.stderr)
            return 2
    finally:
        finish(c, args.keep_monitor)
    return 0


def cmd_duty(args):
    duty = args.percent
    if not 0 <= duty <= 100:
        print("duty must be 0..100", file=sys.stderr)
        return 2
    c = GcuClient()
    try:
        ensure_monitor(c)
        t0 = time.time()
        request(c, table=True)
        c.wait_for(
            lambda: all(
                c.arrival.get(k, 0.0) > t0
                for k in ("Fan/Status", "Fan/Table", "System/FanInfo")
            ),
            3.5,
        )
        st = jget("Fan/Status", c.cache)
        table = jget("Fan/Table", c.cache)
        if not st or not table:
            print("no fan status/table reply from GCUService", file=sys.stderr)
            return 2
        name = st.get("FAN_TableName")
        print("before: " + fan_status_line(c.cache))
        print("fan   : " + fan_info_line(c.cache))

        if st.get("FanBoostEnable") == "1":
            c.publish(FAN_CONTROL, {"Action": "FAN_BOOST_OFF"})
            c.wait_for(
                lambda: (jget("Fan/Status", c.cache) or {}).get("FanBoostEnable") == "0",
                3.0,
            )
            print("fan boost disabled so the manual curve can take effect")

        t_action = time.time()
        base = {"Action": "SET_FAN_SPEED_CURVE_SETTING", "Name": name}
        for fan_type in ("CPU", "GPU"):
            payload = dict(base)
            payload["Type"] = fan_type
            for i in range(16):
                payload[f"T{i}"] = duty
            c.publish(FAN_CONTROL, payload)
            time.sleep(0.15)

        time.sleep(0.5)
        t_req = time.time()
        request(c, table=True)
        curve_ok = c.wait_for(
            lambda: c.arrival.get("Fan/Table", 0.0) > t_req
            and (jget("Fan/Table", c.cache) or {}).get("Name") == name
            and len((jget("Fan/Table", c.cache) or {}).get("CPU", [])) == 16
            and all(
                p.get("Duty") == duty
                for p in (jget("Fan/Table", c.cache) or {}).get("CPU", [])
                + (jget("Fan/Table", c.cache) or {}).get("GPU", [])
            ),
            3.0,
        )
        settled = wait_duty(c, duty, newer_than=t_action, timeout=30.0)
        print("after : " + fan_status_line(c.cache))
        print("fan   : " + fan_info_line(c.cache))
        if not curve_ok:
            print(f"error: {name} curve did not read back as flat {duty}%", file=sys.stderr)
            return 2
        if not settled:
            print("note  : fan has not finished ramping to the requested duty yet", file=sys.stderr)
        print(
            "curve : "
            + f"{name} saved with flat duty {duty}% (persistent; use 'restore' to go back)"
        )
    finally:
        finish(c, args.keep_monitor)
    return 0


def cmd_restore(args):
    c = GcuClient()
    try:
        ensure_monitor(c)
        request(c, table=True)
        c.wait_for(lambda: "Fan/Status" in c.cache, 2.0)
        st = jget("Fan/Status", c.cache) or {}
        name = st.get("FAN_TableName")
        if not name:
            print("no Fan/Status reply from GCUService", file=sys.stderr)
            return 2
        print("before: " + fan_status_line(c.cache))

        if st.get("FanBoostEnable") == "1":
            c.publish(FAN_CONTROL, {"Action": "FAN_BOOST_OFF"})
            c.wait_for(
                lambda: (jget("Fan/Status", c.cache) or {}).get("FanBoostEnable") == "0",
                3.0,
            )
        c.publish(
            FAN_CONTROL,
            {"Action": "RESTORE_FAN_SPEED_CURVE_SETTING", "Name": name},
        )
        time.sleep(1.0)
        t_req = time.time()
        request(c, table=True)
        c.wait_for(lambda: c.arrival.get("Fan/Table", 0.0) > t_req, 3.0)
        c.pump(4.0)
        t_req = time.time()
        request(c)
        c.wait_for(lambda: c.arrival.get("Fan/Status", 0.0) > t_req, 1.5)
        print("after : " + fan_status_line(c.cache))
        print("fan   : " + fan_info_line(c.cache))
        print(f"curve : {name} restored from the OEM default table")
    finally:
        finish(c, args.keep_monitor)
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Manual fan control via the MECHREVO Control Center local service"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status", help="show fan curve, duty, RPM and CPU temperature")
    p.add_argument("--keep-monitor", action="store_true", help="leave System monitor stream on")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("boost", help="turn full-speed fan boost on or off")
    p.add_argument("state", choices=["on", "off"])
    p.add_argument("--keep-monitor", action="store_true")
    p.set_defaults(func=cmd_boost)

    p = sub.add_parser("duty", help="set a fixed manual fan duty (flat curve)")
    p.add_argument("percent", type=int, help="fan duty percentage, 0..100")
    p.add_argument("--keep-monitor", action="store_true")
    p.set_defaults(func=cmd_duty)

    p = sub.add_parser("restore", help="restore the current table's OEM default curve and turn boost off")
    p.add_argument("--keep-monitor", action="store_true")
    p.set_defaults(func=cmd_restore)

    args = parser.parse_args()
    try:
        return args.func(args)
    except (OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
