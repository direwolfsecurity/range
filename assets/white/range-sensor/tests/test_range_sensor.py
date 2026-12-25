"""range_sensor: alerts by network and time, per-minute traffic counts (also across a
rotation), the capture cut by network, and the API's token check. No root needed:
RANGE_SENSOR_ROOT moves every path into a temporary folder.

Run: python3 -m unittest discover -s tests -v   (from assets/white/range-sensor)
"""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
T0 = 1_797_966_000.0          # 2026-12-22 18:20 UTC, on a minute


def eve_ts(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+0000")


def alert(ts, src, dst, sid=2001219, sig="ET SCAN Potential SSH Scan"):
    return {"timestamp": eve_ts(ts), "event_type": "alert", "src_ip": src, "src_port": 50000,
            "dest_ip": dst, "dest_port": 22, "proto": "TCP",
            "alert": {"signature_id": sid, "signature": sig, "category": "Attempted Information Leak", "severity": 2}}


def flow(start, src, dst, nbytes=1000, pkts=10):
    return {"timestamp": eve_ts(start + 1), "event_type": "flow", "src_ip": src, "src_port": 50000,
            "dest_ip": dst, "dest_port": 80, "proto": "TCP",
            "flow": {"start": eve_ts(start), "end": eve_ts(start + 1), "bytes_toserver": nbytes // 2,
                     "bytes_toclient": nbytes - nbytes // 2, "pkts_toserver": pkts // 2,
                     "pkts_toclient": pkts - pkts // 2, "state": "closed"}}


def ipv4_frame(src: str, dst: str) -> bytes:
    eth = b"\x02" * 6 + b"\x04" * 6 + b"\x08\x00"
    ip = bytes([0x45, 0, 0, 20, 0, 0, 0, 0, 64, 6, 0, 0]) + bytes(map(int, src.split("."))) + bytes(map(int, dst.split(".")))
    return eth + ip


def write_pcap(path: Path, packets: list[tuple[float, bytes]]) -> None:
    with open(path, "wb") as handle:
        handle.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for when, frame in packets:
            seconds = int(when)
            handle.write(struct.pack("<IIII", seconds, int((when - seconds) * 1e6), len(frame), len(frame)))
            handle.write(frame)


class SensorTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        os.environ["RANGE_SENSOR_ROOT"] = str(self.root)
        spec = importlib.util.spec_from_file_location("range_sensor_t", HERE / "range_sensor.py")
        self.rs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.rs)
        for folder in (self.rs.LOG_DIR, self.rs.PCAP, self.rs.TRAFFIC, self.rs.STATE):
            os.makedirs(folder, exist_ok=True)

    def tearDown(self):
        os.environ.pop("RANGE_SENSOR_ROOT", None)

    def write_log(self, path, events, mode="w"):
        with open(path, mode, encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event) + "\n")

    # ---- alerts

    def test_alerts_are_picked_by_network_and_time(self):
        self.write_log(self.rs.ALERTS, [
            alert(T0 + 10, "172.16.13.10", "192.168.103.80"),      # red -> team 3
            alert(T0 + 20, "172.16.13.10", "192.168.104.80"),      # red -> team 4
            alert(T0 + 9000, "172.16.13.10", "192.168.103.80"),    # too late
        ])
        nets = self.rs.parse_nets(["192.168.103.0/24"])
        picked, more = self.rs.select_alerts(T0, T0 + 3600, nets)
        self.assertEqual([a["dst"] for a in picked], ["192.168.103.80"])
        self.assertFalse(more)
        self.assertEqual(picked[0]["sid"], 2001219)
        everything, _ = self.rs.select_alerts(T0, T0 + 3600, [])
        self.assertEqual(len(everything), 2)

    def test_rotated_alert_logs_are_still_read(self):
        self.write_log(os.path.join(self.rs.LOG_DIR, f"alerts-{int(T0 + 100)}.json"),
                       [alert(T0 + 10, "172.16.13.10", "192.168.103.80")])
        self.write_log(self.rs.ALERTS, [alert(T0 + 200, "192.168.103.80", "172.16.13.10")])
        picked, _ = self.rs.select_alerts(T0, T0 + 3600, self.rs.parse_nets(["192.168.103.0/24"]))
        self.assertEqual([a["ts"] for a in picked], [T0 + 10, T0 + 200])

    def test_a_half_written_last_line_is_skipped(self):
        with open(self.rs.ALERTS, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(alert(T0 + 10, "172.16.13.10", "192.168.103.80")) + "\n")
            handle.write('{"timestamp": "2026-')
        picked, _ = self.rs.select_alerts(T0, T0 + 3600, [])
        self.assertEqual(len(picked), 1)

    # ---- traffic counts

    def test_flows_are_counted_per_minute_and_pair(self):
        self.write_log(self.rs.FLOWS, [flow(T0 + 1, "172.16.13.10", "192.168.103.80"),
                                       flow(T0 + 30, "172.16.13.11", "192.168.103.81", nbytes=500),
                                       flow(T0 + 61, "172.16.12.60", "192.168.104.80")])
        self.rs.count_new_flows()
        self.rs.count_new_flows()                     # nothing new: nothing counted twice
        rows = self.rs.select_traffic(T0, T0 + 3600, self.rs.parse_nets(["192.168.103.0/24"]))
        self.assertEqual(rows, [{"t": int(T0), "src": "172.16.13.0/24", "dst": "192.168.103.0/24",
                                 "flows": 2, "bytes": 1500, "pkts": 20}])
        all_rows = self.rs.select_traffic(T0, T0 + 3600, [])
        self.assertEqual(len(all_rows), 2)

    def test_a_rotation_counts_the_last_lines_and_starts_over(self):
        self.write_log(self.rs.FLOWS, [flow(T0 + 1, "172.16.13.10", "192.168.103.80")])
        self.rs.count_new_flows()
        self.write_log(self.rs.FLOWS, [flow(T0 + 2, "172.16.13.10", "192.168.103.80")], mode="a")
        self.rs.cmd_rotate(None)                      # counts line 2, then deletes the flow log
        self.assertFalse(os.path.exists(self.rs.FLOWS))
        self.write_log(self.rs.FLOWS, [flow(T0 + 3, "172.16.13.10", "192.168.103.80")])
        self.rs.count_new_flows()
        rows = self.rs.select_traffic(T0, T0 + 3600, [])
        self.assertEqual(rows[0]["flows"], 3)

    # ---- capture

    def test_the_capture_is_cut_by_network_and_time(self):
        write_pcap(Path(self.rs.PCAP) / f"{int(T0)}.pcap", [
            (T0 + 1, ipv4_frame("172.16.13.10", "192.168.103.80")),
            (T0 + 2, ipv4_frame("172.16.13.10", "192.168.104.80")),
            (T0 + 3, ipv4_frame("192.168.103.80", "172.16.13.10")),
            (T0 + 5000, ipv4_frame("172.16.13.10", "192.168.103.80")),
        ])
        data, packets, truncated = self.rs.cut_capture(T0, T0 + 600, self.rs.parse_nets(["192.168.103.0/24"]),
                                                       10_000_000)
        self.assertEqual(packets, 2)
        self.assertFalse(truncated)
        self.assertEqual(data[:4], struct.pack("<I", 0xA1B2C3D4))

    # ---- API

    def test_the_api_wants_a_read_token(self):
        self.rs.write_tokens([{"name": "forgerange", "scope": "read",
                               "sha256": __import__("hashlib").sha256(b"rs_good").hexdigest()}])
        self.write_log(self.rs.ALERTS, [alert(T0 + 10, "172.16.13.10", "192.168.103.80")])
        server = self.rs.make_server(0, {"TLS_CERT": "/nope", "TLS_KEY": "/nope"})
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{port}/v1"
            self.assertTrue(json.load(urllib.request.urlopen(base + "/health"))["ok"])
            with self.assertRaises(urllib.error.HTTPError) as no_token:
                urllib.request.urlopen(base + "/status")
            self.assertEqual(no_token.exception.code, 401)
            ask = urllib.request.Request(f"{base}/alerts?since={T0}&until={T0 + 60}&net=192.168.103.0/24",
                                         headers={"Authorization": "Bearer rs_good"})
            body = json.load(urllib.request.urlopen(ask))
            self.assertEqual(len(body["alerts"]), 1)
            bad = urllib.request.Request(f"{base}/alerts?net=not-a-net", headers={"Authorization": "Bearer rs_good"})
            with self.assertRaises(urllib.error.HTTPError) as bad_net:
                urllib.request.urlopen(bad)
            self.assertEqual(bad_net.exception.code, 400)
        finally:
            server.shutdown()


if __name__ == "__main__":
    sys.exit(unittest.main())
