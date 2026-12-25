#!/usr/bin/env python3
"""range-sensor - the range's network sensor. Runs on its own box on WHITECELL.

The box has two network cards. One has an address on WHITECELL (172.16.12.70) for
its API. The other has no address and is plugged into a SPAN port of the core
switch, which copies the two edge uplinks to it: everything that crosses the core
between the team seats and the rest of the range (red, the checker, grey).
Suricata writes IDS alerts and flow records; tcpdump keeps a rolling capture.

ForgeRange asks over HTTPS (a token in the Authorization header, scope read):

  GET /v1/health                                    (no token) {"ok": true, ...}
  GET /v1/status                                    clock, Suricata, rules, capture card, disk
  GET /v1/alerts?since=T&until=T&net=CIDR...        IDS alerts that touch any of the networks
  GET /v1/traffic?since=T&until=T&net=CIDR...       flows, bytes and packets per minute, per /24 pair
  GET /v1/capture?since=T&until=T&net=CIDR...       the packets (a .pcap file), at most max_mb (50)

T is seconds since 1970 (UTC). net can be given more than once; without it, everything.

Commands on the box:

  range-sensor setup                 at boot: capture card up, no address, Suricata's config
  range-sensor serve                 the API, and the per-minute traffic counter
  range-sensor status                the same as GET /v1/status
  range-sensor rotate                start new log files (hourly timer)
  range-sensor clean                 delete what is older than the keep times
  range-sensor token add NAME        make a token (shown once); list; remove NAME

Settings: /etc/range-sensor/range-sensor.conf. Standard library only.
License: GPL-3.0, Dire Wolf Security.
"""

from __future__ import annotations

import argparse
import fcntl
import glob
import hashlib
import ipaddress
import json
import os
import secrets
import shutil
import signal
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.1.0"

# Every path can be moved with RANGE_SENSOR_ROOT, so the tests run without root.
ROOT = os.environ.get("RANGE_SENSOR_ROOT", "")
ETC = ROOT + "/etc/range-sensor"
CONF_FILE = ETC + "/range-sensor.conf"
RULES_DIR = ETC + "/rules"
STATE = ROOT + "/var/lib/range-sensor"
PCAP = STATE + "/pcap"
TRAFFIC = STATE + "/traffic"
TOKENS = STATE + "/tokens"
OFFSET_FILE = STATE + "/flows.offset"
LOCK_FILE = STATE + "/count.lock"
LOG_DIR = ROOT + "/var/log/range-sensor"
ALERTS = LOG_DIR + "/alerts.json"
FLOWS = LOG_DIR + "/flows.json"
PIDFILE = ROOT + "/run/range-suricata.pid"
SYS_NET = os.environ.get("RANGE_SENSOR_SYS_NET", "/sys/class/net")

DEFAULTS = {
    "CAPTURE_IF": "ens19",
    "API_PORT": "8443",
    "TLS_CERT": "/etc/range-sensor/tls/sensor.crt",
    "TLS_KEY": "/etc/range-sensor/tls/sensor.key",
    "ALERT_KEEP_DAYS": "30",     # alerts and the traffic counts: long enough for a week-long event
    "PCAP_KEEP_DAYS": "3",       # captures are big: kept a short time
}

MAX_ALERTS = 20000              # one answer holds at most this many; "more": true says there are more
CAPTURE_MAX_MB = 200
COUNT_EVERY_S = 10              # how often serve counts new flow lines


# ---------- small helpers ----------

def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def read_conf() -> dict:
    """KEY=value lines (like a shell file). Missing keys get the defaults."""
    conf = dict(DEFAULTS)
    for line in read_text(CONF_FILE).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        conf[key.strip()] = value.strip().strip('"').strip("'")
    return conf


def eve_time(text: str) -> float | None:
    """Suricata's time ("2026-12-21T14:00:00.123456+0000") as seconds since 1970."""
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()
    except ValueError:
        return None


def parse_nets(values: list[str]) -> list[ipaddress.IPv4Network]:
    nets = []
    for value in values:
        try:
            net = ipaddress.ip_network(value.strip(), strict=False)
        except ValueError:
            raise ValueError(f"not a network: {value!r}") from None
        if net.version != 4:
            raise ValueError(f"IPv4 networks only: {value!r}")
        nets.append(net)
    return nets


def in_nets(address: str | None, nets: list[ipaddress.IPv4Network]) -> bool:
    if not nets:
        return True
    if not address:
        return False
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in nets)


def net24(address: str | None) -> str | None:
    """10.1.2.3 -> 10.1.2.0/24. None for IPv6 or rubbish."""
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return None
    if ip.version != 4:
        return None
    return str(ipaddress.ip_network(f"{ip}/24", strict=False))


def suricata_running() -> bool:
    pid = read_text(PIDFILE)
    return pid.isdigit() and os.path.exists(f"/proc/{pid}")


def rule_count() -> int:
    count = 0
    for path in glob.glob(os.path.join(RULES_DIR, "*.rules")):
        with open(path, encoding="utf-8", errors="replace") as handle:
            count += sum(1 for line in handle if line.startswith(("alert", "drop", "pass")))
    return count


def card_counters(name: str) -> dict:
    base = os.path.join(SYS_NET, name)
    stats = {}
    for key in ("rx_packets", "rx_bytes", "rx_dropped"):
        value = read_text(os.path.join(base, "statistics", key))
        stats[key] = int(value) if value.isdigit() else None
    stats["up"] = read_text(os.path.join(base, "operstate")) in ("up", "unknown")
    stats["name"] = name
    stats["present"] = os.path.isdir(base)
    return stats


# ---------- alerts ----------

def log_files(current: str, since: float) -> list[str]:
    """The current log plus the rotated <name>-<time it was closed>.json files
    that can still hold lines from after `since`, oldest first."""
    stem = os.path.basename(current)[:-5]
    files = []
    for path in glob.glob(os.path.join(LOG_DIR, f"{stem}-*.json")):
        stamp = os.path.basename(path)[len(stem) + 1:-5]
        if stamp.isdigit() and int(stamp) >= since:
            files.append((int(stamp), path))
    picked = [path for _, path in sorted(files)]
    if os.path.exists(current):
        picked.append(current)
    return picked


def compact_alert(event: dict) -> dict | None:
    if event.get("event_type") != "alert":
        return None
    when = eve_time(event.get("timestamp", ""))
    if when is None:
        return None
    alert = event.get("alert") or {}
    return {"ts": when, "sid": alert.get("signature_id"), "sig": alert.get("signature"),
            "cat": alert.get("category"), "sev": alert.get("severity"),
            "src": event.get("src_ip"), "sport": event.get("src_port"),
            "dst": event.get("dest_ip"), "dport": event.get("dest_port"), "proto": event.get("proto")}


def select_alerts(since: float, until: float, nets: list, limit: int = MAX_ALERTS) -> tuple[list[dict], bool]:
    picked = []
    more = False
    for path in log_files(ALERTS, since):
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    item = compact_alert(json.loads(line))
                except ValueError:
                    continue                       # a half-written last line
                if item is None or not since <= item["ts"] <= until:
                    continue
                if not (in_nets(item["src"], nets) or in_nets(item["dst"], nets)):
                    continue
                if len(picked) >= limit:
                    more = True
                    break
                picked.append(item)
        if more:
            break
    picked.sort(key=lambda item: item["ts"])
    return picked, more


# ---------- traffic counts (per minute, per /24 pair) ----------
# A busy core writes millions of flow lines. Nobody reads them one by one: serve
# counts them into small hourly files, and the flow log itself is thrown away
# at the next rotation.

def hour_file(minute: int) -> str:
    return os.path.join(TRAFFIC, f"{minute - minute % 3600}.json")


def read_offset() -> tuple[int, int]:
    text = read_text(OFFSET_FILE).split()
    if len(text) == 2 and text[0].isdigit() and text[1].isdigit():
        return int(text[0]), int(text[1])
    return 0, 0


def write_offset(inode: int, offset: int) -> None:
    os.makedirs(STATE, exist_ok=True)
    tmp = OFFSET_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(f"{inode} {offset}\n")
    os.replace(tmp, OFFSET_FILE)


def add_flow(counts: dict, event: dict) -> None:
    if event.get("event_type") != "flow":
        return
    flow = event.get("flow") or {}
    start = eve_time(flow.get("start", ""))
    src, dst = net24(event.get("src_ip")), net24(event.get("dest_ip"))
    if start is None or src is None or dst is None:
        return
    minute = int(start) - int(start) % 60
    key = f"{minute}|{src}|{dst}"
    row = counts.setdefault(key, [0, 0, 0])
    row[0] += 1
    row[1] += int(flow.get("bytes_toserver") or 0) + int(flow.get("bytes_toclient") or 0)
    row[2] += int(flow.get("pkts_toserver") or 0) + int(flow.get("pkts_toclient") or 0)


def merge_counts(counts: dict) -> None:
    by_hour: dict[str, dict] = {}
    for key, row in counts.items():
        by_hour.setdefault(hour_file(int(key.split("|", 1)[0])), {})[key] = row
    os.makedirs(TRAFFIC, exist_ok=True)
    for path, rows in by_hour.items():
        try:
            with open(path, encoding="utf-8") as handle:
                old = json.load(handle)
        except (OSError, ValueError):
            old = {}
        for key, row in rows.items():
            have = old.setdefault(key, [0, 0, 0])
            for index in range(3):
                have[index] += row[index]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(old, handle, separators=(",", ":"))
        os.replace(tmp, path)


def count_file(path: str, offset: int) -> int:
    """Count the whole lines of `path` after `offset`. Returns the new offset."""
    counts: dict = {}
    with open(path, "rb") as handle:
        handle.seek(offset)
        while True:
            line = handle.readline()
            if not line.endswith(b"\n"):
                break                              # half written: read it next time
            offset += len(line)
            try:
                add_flow(counts, json.loads(line))
            except ValueError:
                continue
    if counts:
        merge_counts(counts)
    return offset


class CountLock:
    """serve and rotate both count; one at a time."""

    def __enter__(self):
        os.makedirs(STATE, exist_ok=True)
        self.handle = open(LOCK_FILE, "w", encoding="utf-8")
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.handle, fcntl.LOCK_UN)
        self.handle.close()


def count_new_flows() -> None:
    with CountLock():
        if not os.path.exists(FLOWS):
            return
        inode, offset = read_offset()
        now_inode = os.stat(FLOWS).st_ino
        if now_inode != inode or offset > os.path.getsize(FLOWS):
            offset = 0                             # a new file
        write_offset(now_inode, count_file(FLOWS, offset))


def select_traffic(since: float, until: float, nets: list) -> list[dict]:
    rows = []
    first = int(since) - int(since) % 3600
    for hour in range(first, int(until) + 1, 3600):
        try:
            with open(os.path.join(TRAFFIC, f"{hour}.json"), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        for key, (flows, nbytes, packets) in data.items():
            minute, src, dst = key.split("|")
            minute = int(minute)
            if not since - 59 <= minute <= until:
                continue
            if nets and not (_net_overlaps(src, nets) or _net_overlaps(dst, nets)):
                continue
            rows.append({"t": minute, "src": src, "dst": dst, "flows": flows, "bytes": nbytes, "pkts": packets})
    rows.sort(key=lambda row: (row["t"], row["src"], row["dst"]))
    return rows


def _net_overlaps(text: str, nets: list) -> bool:
    block = ipaddress.ip_network(text)
    return any(block.overlaps(net) for net in nets)


# ---------- capture ----------

def read_pcap_records(path: str):
    """Yield (time, record bytes with its 16-byte header) from a classic pcap.
    The first item is (None, global header, scale). Stops at a half-written packet."""
    with open(path, "rb") as handle:
        header = handle.read(24)
        if len(header) < 24:
            return
        magic = header[:4]
        formats = {b"\xd4\xc3\xb2\xa1": ("<", 1e-6), b"\xa1\xb2\xc3\xd4": (">", 1e-6),
                   b"\x4d\x3c\xb2\xa1": ("<", 1e-9), b"\xa1\xb2\x3c\x4d": (">", 1e-9)}
        if magic not in formats:
            return
        endian, scale = formats[magic]
        yield None, header, scale
        while True:
            rec = handle.read(16)
            if len(rec) < 16:
                return
            seconds, frac, captured, _ = struct.unpack(endian + "IIII", rec)
            data = handle.read(captured)
            if len(data) < captured:
                return
            yield seconds + frac * scale, rec + data, scale


def packet_addresses(frame: bytes) -> tuple[str, str] | None:
    """The IPv4 source and destination of an Ethernet frame (one or two VLAN tags allowed)."""
    offset = 12
    while len(frame) >= offset + 2:
        ethertype = struct.unpack("!H", frame[offset:offset + 2])[0]
        if ethertype in (0x8100, 0x88A8):
            offset += 4
            continue
        if ethertype != 0x0800 or len(frame) < offset + 2 + 20:
            return None
        ip = offset + 2
        return (str(ipaddress.IPv4Address(frame[ip + 12:ip + 16])),
                str(ipaddress.IPv4Address(frame[ip + 16:ip + 20])))
    return None


def capture_files(since: float, until: float) -> list[str]:
    """tcpdump starts a new file every 10 minutes, named by its start time."""
    found = []
    for path in glob.glob(os.path.join(PCAP, "*.pcap")):
        stamp = os.path.basename(path)[:-5]
        if stamp.isdigit():
            found.append((int(stamp), path))
    found.sort()
    picked = []
    for index, (start, path) in enumerate(found):
        next_start = found[index + 1][0] if index + 1 < len(found) else float("inf")
        if start <= until and next_start >= since:
            picked.append(path)
    return picked


def cut_capture(since: float, until: float, nets: list, max_bytes: int) -> tuple[bytes, int, bool]:
    out = bytearray()
    packets = 0
    truncated = False
    header_scale = None
    for path in capture_files(since, until):
        for when, record, scale in read_pcap_records(path):
            if when is None:
                if not out:
                    out += record
                    header_scale = scale
                continue
            if scale != header_scale or not since <= when <= until:
                continue
            if nets:
                pair = packet_addresses(record[16:])
                if pair is None or not (in_nets(pair[0], nets) or in_nets(pair[1], nets)):
                    continue
            if len(out) + len(record) > max_bytes:
                truncated = True
                break
            out += record
            packets += 1
        if truncated:
            break
    return bytes(out), packets, truncated


# ---------- status ----------

def status() -> dict:
    conf = read_conf()
    disk = shutil.disk_usage(STATE if os.path.isdir(STATE) else "/")
    pcaps = sorted(glob.glob(os.path.join(PCAP, "*.pcap")))
    oldest = os.path.basename(pcaps[0])[:-5] if pcaps else ""
    return {
        "ok": True, "service": "range-sensor", "version": VERSION, "now": time.time(),
        "suricata": suricata_running(), "rules": rule_count(),
        "capture": card_counters(conf["CAPTURE_IF"]),
        "disk_free_mb": disk.free // (1024 * 1024), "disk_total_mb": disk.total // (1024 * 1024),
        "oldest_capture": int(oldest) if oldest.isdigit() else None,
        "keep_days": {"alerts": int(conf["ALERT_KEEP_DAYS"]), "captures": int(conf["PCAP_KEEP_DAYS"])},
    }


# ---------- tokens ----------

def read_tokens() -> list[dict]:
    tokens = []
    for line in read_text(TOKENS).splitlines():
        parts = line.split()
        if len(parts) == 3 and not line.startswith("#"):
            tokens.append({"name": parts[0], "scope": parts[1], "sha256": parts[2]})
    return tokens


def write_tokens(tokens: list[dict]) -> None:
    os.makedirs(STATE, exist_ok=True)
    tmp = TOKENS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write("# name scope sha256-of-token   (made by: range-sensor token add)\n")
        for token in tokens:
            handle.write(f"{token['name']} {token['scope']} {token['sha256']}\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, TOKENS)


def token_scope(token: str) -> str | None:
    digest = hashlib.sha256(token.encode()).hexdigest()
    for item in read_tokens():
        if secrets.compare_digest(item["sha256"], digest):
            return item["scope"]
    return None


# ---------- the API ----------

class Handler(BaseHTTPRequestHandler):
    server_version = "range-sensor/" + VERSION

    def log_message(self, fmt, *args):   # one short line per request on stderr (the journal)
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def send_json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):   # noqa: N802 - the name http.server wants
        url = urllib.parse.urlsplit(self.path)
        path = url.path.rstrip("/")
        query = urllib.parse.parse_qs(url.query)
        if path == "/v1/health":
            self.send_json(200, {"ok": True, "service": "range-sensor", "version": VERSION})
            return
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or token_scope(auth[7:].strip()) not in ("read", "admin"):
            self.send_json(401, {"error": "a read token is needed (Authorization: Bearer ...)"})
            return
        try:
            if path == "/v1/status":
                self.send_json(200, status())
                return
            since, until, nets = window(query)
            if path == "/v1/alerts":
                alerts, more = select_alerts(since, until, nets)
                self.send_json(200, {"ok": True, "now": time.time(), "alerts": alerts, "more": more})
            elif path == "/v1/traffic":
                self.send_json(200, {"ok": True, "now": time.time(), "traffic": select_traffic(since, until, nets)})
            elif path == "/v1/capture":
                max_mb = min(int((query.get("max_mb") or ["50"])[0]), CAPTURE_MAX_MB)
                data, packets, truncated = cut_capture(since, until, nets, max_mb * 1024 * 1024)
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.tcpdump.pcap")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Packets", str(packets))
                self.send_header("X-Truncated", "1" if truncated else "0")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_json(404, {"error": "no such path"})
        except ValueError as e:
            self.send_json(400, {"error": str(e)})


def window(query: dict) -> tuple[float, float, list]:
    try:
        since = float((query.get("since") or ["0"])[0])
        until = float((query.get("until") or [str(time.time())])[0])
    except ValueError:
        raise ValueError("since and until are seconds since 1970") from None
    if until < since:
        raise ValueError("until is before since")
    return since, until, parse_nets(query.get("net") or [])


def counter_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            count_new_flows()
        except OSError as e:
            sys.stderr.write(f"counting flows failed: {e}\n")
        stop.wait(COUNT_EVERY_S)


def make_server(port: int, conf: dict) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    cert, key = conf["TLS_CERT"], conf["TLS_KEY"]
    if os.path.exists(cert) and os.path.exists(key):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    else:
        sys.stderr.write("No certificate yet: the API is plain HTTP (README step 5).\n")
    return server


# ---------- commands ----------

def suricata_config(capture_if: str) -> str:
    template = read_text(os.path.join(ETC, "suricata.yaml.in"))
    if not template:
        raise SystemExit(f"{ETC}/suricata.yaml.in is missing")
    return (template.replace("@CAPTURE_IF@", capture_if).replace("@LOG_DIR@", LOG_DIR)
            .replace("@RULES_DIR@", RULES_DIR))


def cmd_setup(_args) -> None:
    conf = read_conf()
    card = conf["CAPTURE_IF"]
    if not os.path.isdir(os.path.join(SYS_NET, card)):
        raise SystemExit(f"capture card {card} not found (CAPTURE_IF in {CONF_FILE})")
    # Listen only: no IPv6 (so no address appears), card up, takes every frame.
    try:
        with open(f"/proc/sys/net/ipv6/conf/{card}/disable_ipv6", "w", encoding="utf-8") as handle:
            handle.write("1\n")
    except OSError:
        pass
    subprocess.run(["ip", "addr", "flush", "dev", card], check=False)
    subprocess.run(["ip", "link", "set", card, "up", "promisc", "on"], check=True)
    for folder in (STATE, PCAP, TRAFFIC, LOG_DIR, RULES_DIR):
        os.makedirs(folder, exist_ok=True)
    with open(os.path.join(ETC, "suricata.yaml"), "w", encoding="utf-8") as handle:
        handle.write(suricata_config(card))
    print(json.dumps({"ok": True, "capture": card, "rules": rule_count()}))


def cmd_serve(_args) -> None:
    conf = read_conf()
    stop = threading.Event()
    threading.Thread(target=counter_loop, args=(stop,), daemon=True).start()
    server = make_server(int(conf["API_PORT"]), conf)
    try:
        server.serve_forever()
    finally:
        stop.set()


def cmd_status(_args) -> None:
    print(json.dumps(status(), indent=1))


def cmd_rotate(_args) -> None:
    """Close the logs as <name>-<now>.json and tell Suricata to start new ones.
    The flow log is counted to the end first, then deleted (the counts are kept)."""
    stamp = int(time.time())
    with CountLock():
        moved_flows = None
        if os.path.exists(FLOWS):
            inode, offset = read_offset()
            if os.stat(FLOWS).st_ino != inode:
                offset = 0
            moved_flows = os.path.join(LOG_DIR, f"flows-{stamp}.json")
            os.rename(FLOWS, moved_flows)
        if os.path.exists(ALERTS) and os.path.getsize(ALERTS) > 0:
            os.rename(ALERTS, os.path.join(LOG_DIR, f"alerts-{stamp}.json"))
        pid = read_text(PIDFILE)
        if pid.isdigit():
            try:
                os.kill(int(pid), signal.SIGHUP)     # Suricata reopens its log files
            except ProcessLookupError:
                pass
        if moved_flows:
            time.sleep(0 if ROOT else 2)             # let Suricata finish its last lines
            count_file(moved_flows, offset)
            os.remove(moved_flows)
            write_offset(0, 0)
    print(json.dumps({"ok": True}))


def cmd_clean(_args) -> None:
    conf = read_conf()
    now = time.time()
    removed = 0
    old_alerts = now - int(conf["ALERT_KEEP_DAYS"]) * 86400
    old_pcaps = now - int(conf["PCAP_KEEP_DAYS"]) * 86400
    for path in glob.glob(os.path.join(LOG_DIR, "alerts-*.json")) + glob.glob(os.path.join(TRAFFIC, "*.json")):
        if os.path.getmtime(path) < old_alerts:
            os.remove(path)
            removed += 1
    for path in glob.glob(os.path.join(PCAP, "*.pcap")):
        if os.path.getmtime(path) < old_pcaps:
            os.remove(path)
            removed += 1
    # Disk nearly full: the oldest captures go first, never the alerts.
    while True:
        disk = shutil.disk_usage(STATE)
        if disk.free > disk.total * 0.15:
            break
        captures = sorted(glob.glob(os.path.join(PCAP, "*.pcap")), key=os.path.getmtime)
        if len(captures) <= 1:
            break
        os.remove(captures[0])
        removed += 1
    print(json.dumps({"ok": True, "removed": removed}))


def cmd_token(args) -> None:
    tokens = read_tokens()
    if args.action == "list":
        for token in tokens:
            print(f"{token['name']}  {token['scope']}")
        return
    if not args.name or not args.name.replace("-", "").replace("_", "").isalnum():
        raise SystemExit("give a name: letters, digits, - and _")
    tokens = [t for t in tokens if t["name"] != args.name]
    if args.action == "add":
        token = "rs_" + secrets.token_urlsafe(32)
        tokens.append({"name": args.name, "scope": args.scope,
                       "sha256": hashlib.sha256(token.encode()).hexdigest()})
        write_tokens(tokens)
        print("Shown once. Copy it now:")
        print(token)
    else:
        write_tokens(tokens)
        print(f"removed {args.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="The range's network sensor.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func in (("setup", cmd_setup), ("serve", cmd_serve), ("status", cmd_status),
                       ("rotate", cmd_rotate), ("clean", cmd_clean)):
        sub.add_parser(name).set_defaults(func=func)
    tok = sub.add_parser("token")
    tok.add_argument("action", choices=("add", "list", "remove"))
    tok.add_argument("name", nargs="?")
    tok.add_argument("--scope", default="read", choices=("read", "admin"))
    tok.set_defaults(func=cmd_token)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
