"""Tests for dw-sensor, with made-up Suricata lines and pcap files (no root, no network).

Run from the practice-proxmox folder:
    python3 -m unittest discover -s tests -v

The full end-to-end test (real bridges, Suricata, tcpdump) is tests/netns-e2e.sh; it needs root.

License: GPL-3.0, Dire Wolf Security.
"""

import base64
import importlib.machinery
import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SENSOR = os.path.join(HERE, "..", "sensor", "dw-sensor")


def eve(kind: str, iface: str, when: str, **extra) -> str:
    line = {"timestamp": when, "event_type": kind, "in_iface": iface, "src_ip": "10.13.13.10",
            "src_port": 40000, "dest_ip": "10.13.13.50", "dest_port": 22, "proto": "TCP"}
    if kind == "flow":
        line["flow"] = {"start": when, "end": when, "pkts_toserver": 3, "pkts_toclient": 2,
                        "bytes_toserver": 180, "bytes_toclient": 120, "state": "closed"}
    if kind == "alert":
        line["alert"] = {"signature_id": 2001219, "signature": "ET SCAN Potential SSH Scan",
                         "category": "Attempted Information Leak", "severity": 2}
    line.update(extra)
    return json.dumps(line)


def pcap(packets: list[tuple[float, bytes]]) -> bytes:
    out = [struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)]
    for when, frame in packets:
        out.append(struct.pack("<IIII", int(when), int((when % 1) * 1_000_000), len(frame), len(frame)))
        out.append(frame)
    return b"".join(out)


class DwSensorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "var/log/dw-sensor"))
        os.makedirs(os.path.join(self.root, "etc/dw-sensor/rules"))
        with open(os.path.join(self.root, "etc/dw-sensor/rules/et.rules"), "w") as f:
            f.write("# comment\nalert tcp any any -> any 22 (msg:\"x\"; sid:1;)\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_sensor(self, *args: str) -> dict:
        env = dict(os.environ, DW_SENSOR_ROOT=self.root)
        done = subprocess.run([sys.executable, SENSOR, *args], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def read_parts(self, manifest: dict) -> bytes:
        return b"".join(open(os.path.join(manifest["dir"], p), "rb").read() for p in manifest["parts"])

    def test_events_keep_only_one_card_and_the_window(self):
        lines = [
            eve("flow", "lab1003", "2026-12-21T14:00:10.000000+0000"),
            eve("alert", "lab1003", "2026-12-21T14:00:11.000000+0000"),
            eve("flow", "lab1004", "2026-12-21T14:00:12.000000+0000"),     # another lab, same addresses
            eve("flow", "lab1003", "2026-12-21T13:00:00.000000+0000"),     # before the window
            eve("dns", "lab1003", "2026-12-21T14:00:13.000000+0000"),      # not a flow or alert
            '{"half a line',
        ]
        with open(os.path.join(self.root, "var/log/dw-sensor/eve.json"), "w") as f:
            f.write("\n".join(lines))
        since = 1797861600.0   # 2026-12-21 14:00:00 UTC
        out = self.run_sensor("events", "--iface", "lab1003", "--since", str(since),
                              "--until", str(since + 60), "--out", "run1")
        self.assertEqual((out["flows"], out["alerts"]), (1, 1))
        self.assertEqual(out["rules"], 1)
        events = [json.loads(x) for x in self.read_parts(out).decode().splitlines()]
        self.assertEqual([e["t"] for e in events], ["flow", "alert"])
        self.assertEqual(events[0]["bytes_out"], 180)
        self.assertEqual(events[1]["sig"], "ET SCAN Potential SSH Scan")

    def test_rotated_eve_files_are_read_too(self):
        log = os.path.join(self.root, "var/log/dw-sensor")
        since = 1797861600.0
        with open(os.path.join(log, f"eve-{int(since) + 30}.json"), "w") as f:
            f.write(eve("flow", "lab1003", "2026-12-21T14:00:10.000000+0000") + "\n")
        with open(os.path.join(log, f"eve-{int(since) - 7200}.json"), "w") as f:   # closed long before: skipped
            f.write(eve("flow", "lab1003", "2026-12-21T14:00:20.000000+0000") + "\n")
        out = self.run_sensor("events", "--iface", "lab1003", "--since", str(since),
                              "--until", str(since + 60), "--out", "run2")
        self.assertEqual(out["flows"], 1)

    def test_capture_cuts_the_window_across_files_and_parts(self):
        folder = os.path.join(self.root, "var/lib/dw-sensor/pcap/lab1003")
        os.makedirs(folder)
        frame = b"\x00" * 60
        with open(os.path.join(folder, "1000.pcap"), "wb") as f:
            f.write(pcap([(1000.5, frame), (1590.0, frame + b"a")]))
        with open(os.path.join(folder, "1600.pcap"), "wb") as f:
            # The last packet is half-written (tcpdump still busy): it must be skipped, not crash.
            f.write(pcap([(1600.1, frame + b"b"), (2500.0, frame)])[:-10])
        out = self.run_sensor("capture", "--iface", "lab1003", "--since", "1500", "--until", "1700", "--out", "cap")
        self.assertEqual(out["packets"], 2)
        self.assertFalse(out["truncated"])
        data = base64.b64decode(self.read_parts(out))
        self.assertEqual(data[:4], b"\xd4\xc3\xb2\xa1")
        self.assertEqual(len(data), 24 + 2 * 16 + 61 + 61)

    def test_capture_stops_at_max_size(self):
        folder = os.path.join(self.root, "var/lib/dw-sensor/pcap/lab1003")
        os.makedirs(folder)
        big = b"\x00" * 60000
        with open(os.path.join(folder, "1000.pcap"), "wb") as f:
            f.write(pcap([(1000 + i, big) for i in range(40)]))
        out = self.run_sensor("capture", "--iface", "lab1003", "--since", "1000", "--until", "2000",
                              "--out", "cap", "--max-mb", "1")
        self.assertTrue(out["truncated"])
        self.assertLess(out["bytes"], 1024 * 1024 + 1)

    def test_bad_names_are_refused(self):
        env = dict(os.environ, DW_SENSOR_ROOT=self.root)
        for args in (["events", "--iface", "eth0", "--since", "1", "--until", "2", "--out", "x"],
                     ["events", "--iface", "lab1003", "--since", "1", "--until", "2", "--out", "../x"],
                     ["clean", "a/b"]):
            done = subprocess.run([sys.executable, SENSOR, *args], env=env, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)

    def test_mac_names_the_card(self):
        loader = importlib.machinery.SourceFileLoader("dw_sensor", SENSOR)
        spec = importlib.util.spec_from_loader("dw_sensor", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        self.assertEqual(module.lab_name_for_mac("02:44:57:53:03:eb"), "lab1003")
        self.assertEqual(module.lab_name_for_mac("BC:24:11:00:00:01"), None)

    def test_suricata_config_lists_each_card(self):
        loader = importlib.machinery.SourceFileLoader("dw_sensor2", SENSOR)
        spec = importlib.util.spec_from_loader("dw_sensor2", loader)
        module = importlib.util.module_from_spec(spec)
        with open(os.path.join(self.root, "etc/dw-sensor/suricata.yaml.in"), "w") as f:
            with open(os.path.join(HERE, "..", "sensor", "suricata.yaml.in")) as src:
                f.write(src.read())
        os.environ["DW_SENSOR_ROOT"] = self.root
        try:
            loader.exec_module(module)
            text = module.suricata_config(["lab1001", "lab1002"])
        finally:
            del os.environ["DW_SENSOR_ROOT"]
        self.assertIn("  - interface: lab1001\n    cluster-id: 1001", text)
        self.assertIn("  - interface: lab1002", text)
        self.assertNotIn("@", text.split("vars:")[1].split("af-packet:")[1].split("flow:")[0])


if __name__ == "__main__":
    unittest.main()
