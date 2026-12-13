#!/usr/bin/env python3
# =============================================================================
# core-check.py  -  Is the grey core up and set up right?
#
# Run it from the Kali desktop (or any Linux box on the range). It checks every
# core grey asset from the OUTSIDE, the way a student's machine would see it:
# DNS, the roots, the registrar, reverse DNS, the CA, the connectivity checks,
# whois and GeoIP. Then it prints one status board.
#
# Usage:
#   python3 core-check.py                 the status board
#   python3 core-check.py -v              also show the detail for every check
#   python3 core-check.py --rounds 5      run everything 5 times (is it stable?)
#   python3 core-check.py --hide-ips      no IP addresses on screen (for posting)
#   python3 core-check.py --strict        an asset that does not answer is DOWN, not "pending"
#   python3 core-check.py --no-color      plain text (colors are off anyway in a pipe)
#   python3 core-check.py --color | tee board.txt    keep the colors in a file too
#
# Needs only Python 3 (no pip, no dig, no root). It reads nothing from the
# servers that is secret, and prints no passwords or keys.
#
# Exit code: 0 = everything that is built works, 1 = something is down or broken.
#
# Also checks the white cell config backup server (Oxidized). With OXIDIZED_TOKEN set in the
# shell it also shows whether every network device is backed up. And the range control server
# (greyctl): with GREYCTL_TOKEN set, whether it reaches every grey server and has a "zero" snapshot.
#
# Also the range time server (the GPS-fed NTP Pi, time.lab): does it answer NTP, and is it on GPS?
#
# License: GPL-3.0, Dire Wolf Security.
# =============================================================================
from __future__ import annotations

import argparse
import calendar
import errno
import hashlib
import json
import math
import os
import shutil
import random
import socket
import ssl
import struct
import sys
import textwrap
import time
from dataclasses import dataclass, field

# ----------------------------- EDIT THESE ------------------------------------
# The addresses come from the asset READMEs (assets/grey/*) and the registry.
RESOLVER_IP = "172.16.11.10"       # the range resolver: recursion from the range roots only, no internet
ROOT_A_IP = "172.16.11.11"         # root DNS primary (also runs the registrar web site)
ROOT_B_IP = "172.16.11.12"         # root DNS secondary
RDNS_IP = "172.16.11.13"           # reverse DNS (a.in-addr-servers.arpa)
CA_IP = "172.16.11.20"             # ca.lab
CHECK_IP = "172.16.11.30"          # check.lab
MIRROR_IP = "172.16.11.40"         # mirror.lab (Ubuntu packages, assets/grey/mirrors)
WHOIS_IP = "172.16.11.43"          # whois.lab
GEOIP_IP = "172.16.11.50"          # geoip.lab
MAPS_IP = "172.16.11.60"           # maps.lab (offline map tiles)
MQTT_IP = "172.16.11.83"           # mqtt.lab (Cyber City message broker)
NTP_IP = "172.16.11.123"           # time.lab (the GPS-fed NTP Pi, assets/grey/time/5g/ntp). A Pi, not a container.
OXIDIZED_IP = "172.16.12.50"       # config backups (white cell, assets/white/oxidized). No .lab name.
CONTROL_IP = "172.16.12.40"        # range control server, greyctl (white cell, assets/white/control). No .lab name.
SYSLOG_IP = "172.16.12.30"         # syslog.lab (white cell, assets/white/syslog)
CONTROL_PORT = 8443

ROOT_A_NAME = "a.root-servers.net"
ROOT_B_NAME = "b.root-servers.net"
RDNS_NAME = "a.in-addr-servers.arpa"
REGISTRAR_NAME = "nic.lab"
CA_NAME = "ca.lab"
CHECK_NAME = "check.lab"
WHOIS_NAME = "whois.lab"
GEOIP_NAME = "geoip.lab"
MAPS_NAME = "maps.lab"
MQTT_NAME = "mqtt.lab"
MIRROR_NAME = "mirror.lab"
SYSLOG_NAME = "syslog.lab"
NTP_NAME = "time.lab"

# The map check asks for one street-level tile over this point (TEST_LAT/TEST_LON in maps.conf).
MAP_TEST_LAT = 43.7384             # Monaco
MAP_TEST_LON = 7.4246
MAP_STYLE = "osm-bright"           # DEFAULT_STYLE in maps.conf

# Optional: an Oxidized API token with scope "read" (install.sh --token NAME read on the backup server).
# Set it in the shell, not here:  export OXIDIZED_TOKEN=oxi_...   Without it the board only checks that the
# backup server answers and asks for a login. The token is never printed.
OXIDIZED_TOKEN = os.environ.get("OXIDIZED_TOKEN", "")

# Optional: a greyctl API token with scope "read" (greyctl token add kali read, on the control server).
# Set it in the shell:  export GREYCTL_TOKEN=grey_...   Without it the board checks only that the API
# answers. With it, it also shows whether greyctl reaches every grey server. Never printed.
GREYCTL_TOKEN = os.environ.get("GREYCTL_TOKEN", "")

# TLDs the two roots host for the registrar (setup-registrar.sh --tlds).
TLDS = ["com", "net", "org", "edu", "gov", "lab"]

# Optional: the CA root fingerprint you posted in the room (SHA-256, any format).
# Empty = just show it. Set = the check fails if the CA hands out a different root.
CA_FINGERPRINT = ""

# Real internet names that check.lab answers for (from its names.conf).
WELL_KNOWN_CHECK_NAMES = [
    "www.msftconnecttest.com", "www.msftncsi.com", "connectivitycheck.gstatic.com",
    "www.google.com", "clients3.google.com", "captive.apple.com",
    "detectportal.firefox.com", "connectivity-check.ubuntu.com",
    "nmcheck.gnome.org", "network-test.debian.org", "fedoraproject.org",
]

# The "am I online?" pages each operating system asks for.
# name, path, HTTP code wanted, text the page must contain ("" = any).
CHECK_PAGES = [
    ("www.msftconnecttest.com", "/connecttest.txt", 200, "Microsoft Connect Test"),
    ("www.msftncsi.com", "/ncsi.txt", 200, "Microsoft NCSI"),
    ("connectivitycheck.gstatic.com", "/generate_204", 204, ""),
    ("www.google.com", "/gen_204", 204, ""),
    ("clients3.google.com", "/generate_204", 204, ""),
    ("captive.apple.com", "/hotspot-detect.html", 200, "Success"),
    ("detectportal.firefox.com", "/success.txt", 200, "success"),
    ("connectivity-check.ubuntu.com", "/", 204, ""),
    ("nmcheck.gnome.org", "/check_network_status.txt", 200, "NetworkManager is online"),
    ("network-test.debian.org", "/nm", 200, "NetworkManager is online"),
    ("fedoraproject.org", "/static/hotspot.txt", 200, "OK"),
]

# Real package server names that the range answers with mirror.lab (check.lab's names.conf).
# us.archive.ubuntu.com stands in for every country mirror (*.archive.ubuntu.com).
WELL_KNOWN_MIRROR_NAMES = ["archive.ubuntu.com", "security.ubuntu.com", "ports.ubuntu.com",
                           "us.archive.ubuntu.com", "deb.debian.org", "security.debian.org",
                           "http.kali.org", "archive.raspberrypi.com", "raspbian.raspberrypi.com"]

# Real whois server names that the range answers with whois.lab.
WELL_KNOWN_WHOIS_NAMES = ["whois.arin.net", "whois.ripe.net", "whois.iana.org"]

# Real time server names that the range answers with the NTP Pi (check.lab's names.conf, "ntp" lines).
WELL_KNOWN_NTP_NAMES = ["pool.ntp.org", "time.windows.com"]

TIMEOUT = 2.5          # seconds to wait for any one answer
# -----------------------------------------------------------------------------

WIDTH = 78             # the board is this many characters wide (less on a narrow terminal)


# =============================================================================
# Colors. Turned off in a pipe, with --no-color, or when NO_COLOR is set.
# =============================================================================
class Paint:
    on = True

    @staticmethod
    def rgb(text: str, r: int, g: int, b: int, bold: bool = False) -> str:
        if not Paint.on:
            return text
        start = "\033[1m" if bold else ""
        return f"{start}\033[38;2;{r};{g};{b}m{text}\033[0m"


def ok_color(text: str, bold: bool = False) -> str:
    return Paint.rgb(text, 80, 230, 140, bold)


def warn_color(text: str, bold: bool = False) -> str:
    return Paint.rgb(text, 255, 190, 60, bold)


def fail_color(text: str, bold: bool = False) -> str:
    return Paint.rgb(text, 255, 85, 85, bold)


def pending_color(text: str, bold: bool = False) -> str:
    return Paint.rgb(text, 140, 160, 255, bold)


def frame_color(text: str, bold: bool = False) -> str:
    return Paint.rgb(text, 70, 200, 230, bold)


def dim(text: str) -> str:
    return Paint.rgb(text, 125, 135, 150)


def bright(text: str) -> str:
    return Paint.rgb(text, 235, 240, 245, True)


# =============================================================================
# A small DNS client (standard library only), so we see the real flags:
# "aa" = the server is the boss of that zone, "ra" = it will look things up for us.
# =============================================================================
QTYPES = {"A": 1, "NS": 2, "CNAME": 5, "SOA": 6, "PTR": 12}
QTYPE_NAMES = {number: name for name, number in QTYPES.items()}


@dataclass
class Record:
    name: str
    rtype: str
    data: object


@dataclass
class DnsReply:
    rcode: int
    aa: bool
    ra: bool
    answers: list[Record]
    authority: list[Record]
    additional: list[Record]
    ms: float


def encode_name(name: str) -> bytes:
    """example.lab -> \\x07example\\x03lab\\x00 (the root "." is just \\x00)."""
    out = b""
    for label in name.strip(".").split("."):
        if label:
            out += bytes([len(label)]) + label.encode("ascii")
    return out + b"\x00"


def read_name(msg: bytes, pos: int) -> tuple[str, int]:
    """Read a name from a DNS message. Names can point back to earlier text (compression)."""
    labels: list[str] = []
    end = -1
    jumps = 0
    while True:
        length = msg[pos]
        if length >= 0xC0:                      # a pointer to an earlier name
            if end < 0:
                end = pos + 2
            pos = ((length & 0x3F) << 8) | msg[pos + 1]
            jumps += 1
            if jumps > 20:
                raise ValueError("DNS name loop")
            continue
        if length == 0:
            pos += 1
            break
        labels.append(msg[pos + 1:pos + 1 + length].decode("ascii", "replace"))
        pos += 1 + length
    name = ".".join(labels).lower() or "."
    return name, (end if end >= 0 else pos)


def read_records(msg: bytes, pos: int, count: int) -> tuple[list[Record], int]:
    records = []
    for _ in range(count):
        name, pos = read_name(msg, pos)
        rtype, _cls, _ttl, length = struct.unpack("!HHIH", msg[pos:pos + 10])
        pos += 10
        rdata_start = pos
        type_name = QTYPE_NAMES.get(rtype, str(rtype))
        data: object = msg[pos:pos + length]
        if rtype == 1 and length == 4:
            data = socket.inet_ntoa(msg[pos:pos + 4])
        elif rtype in (2, 5, 12):
            data, _ = read_name(msg, pos)
        elif rtype == 6:
            mname, p = read_name(msg, pos)
            rname, p = read_name(msg, p)
            serial = struct.unpack("!I", msg[p:p + 4])[0]
            data = (mname, rname, serial)
        records.append(Record(name, type_name, data))
        pos = rdata_start + length
    return records, pos


def dns_query(server: str, name: str, qtype: str, recurse: bool = True) -> DnsReply:
    """Ask one DNS server one question. Uses UDP, and TCP if the answer was too big."""
    query_id = random.randint(0, 0xFFFF)
    flags = 0x0100 if recurse else 0x0000
    packet = struct.pack("!HHHHHH", query_id, flags, 1, 0, 0, 0)
    packet += encode_name(name) + struct.pack("!HH", QTYPES[qtype], 1)
    start = time.monotonic()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(TIMEOUT)
        sock.sendto(packet, (server, 53))
        msg = b""
        while True:
            msg, _ = sock.recvfrom(4096)
            if len(msg) >= 12 and struct.unpack("!H", msg[:2])[0] == query_id:
                break
    if struct.unpack("!H", msg[2:4])[0] & 0x0200:     # truncated: ask again over TCP
        with socket.create_connection((server, 53), timeout=TIMEOUT) as sock:
            sock.sendall(struct.pack("!H", len(packet)) + packet)
            size = struct.unpack("!H", recv_exact(sock, 2))[0]
            msg = recv_exact(sock, size)
    ms = (time.monotonic() - start) * 1000
    _id, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", msg[:12])
    pos = 12
    for _ in range(qd):
        _, pos = read_name(msg, pos)
        pos += 4
    answers, pos = read_records(msg, pos, an)
    authority, pos = read_records(msg, pos, ns)
    additional, pos = read_records(msg, pos, ar)
    return DnsReply(flags & 0x000F, bool(flags & 0x0400), bool(flags & 0x0080),
                    answers, authority, additional, ms)


def recv_exact(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise OSError("connection closed early")
        data += part
    return data


def lookup_a(name: str) -> list[str]:
    """Ask the range resolver for a name's IPv4 addresses."""
    reply = dns_query(RESOLVER_IP, name, "A")
    return [r.data for r in reply.answers if r.rtype == "A"]


def reverse_name(ip: str) -> str:
    return ".".join(reversed(ip.split("."))) + ".in-addr.arpa"


# =============================================================================
# Small web and whois clients. We connect to the IP we expect and send the name
# ourselves, so the check works even if Kali uses a different DNS server.
# =============================================================================
@dataclass
class WebReply:
    status: int
    body: bytes
    cert_hours_left: float | None = None


def http_get(ip: str, host: str, path: str, port: int = 80,
             tls_root_pem: str | None = None, max_bytes: int = 2_000_000,
             headers: dict | None = None) -> WebReply:
    sock = socket.create_connection((ip, port), timeout=TIMEOUT)
    hours_left = None
    if tls_root_pem is not None:
        # Trust ONLY the range root, and check the name on the certificate.
        context = ssl.create_default_context(cadata=tls_root_pem)
        # Newer Python adds extra-strict certificate rules that some CAs do not meet.
        # The chain and the name are still checked.
        context.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
        sock = context.wrap_socket(sock, server_hostname=host)
        not_after = sock.getpeercert().get("notAfter")
        if not_after:
            hours_left = (ssl.cert_time_to_seconds(not_after) - time.time()) / 3600
    with sock:
        extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
        request = (f"GET {path} HTTP/1.0\r\nHost: {host}\r\nUser-Agent: direwolf-core-check\r\n"
                   f"{extra}Connection: close\r\n\r\n")
        sock.sendall(request.encode())
        raw = b""
        while len(raw) < max_bytes:
            part = sock.recv(65536)
            if not part:
                break
            raw += part
    head, _, body = raw.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = status_line.split()
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    return WebReply(status, body, hours_left)


def whois_query(ip: str, question: str) -> str:
    with socket.create_connection((ip, 43), timeout=TIMEOUT) as sock:
        sock.sendall((question + "\r\n").encode())
        out = b""
        while True:
            part = sock.recv(65536)
            if not part:
                break
            out += part
    return out.decode("utf-8", "replace")


# =============================================================================
# Checks. Each check returns ("ok" | "warn" | "fail", short detail).
# =============================================================================
@dataclass
class Check:
    label: str
    state: str
    detail: str


@dataclass
class Asset:
    key: str            # short name on the board
    ip: str
    role: str           # what it is, in plain words
    port: int           # the port we knock on first, to see if it is built
    tests: object       # the function that runs the checks
    status: str = ""    # ONLINE, DEGRADED, DOWN, PENDING
    checks: list[Check] = field(default_factory=list)
    ms: float | None = None
    note: str = ""


def run(label: str, func, checks: list[Check]) -> object:
    """Run one check and record it. A crash becomes a failed check, never a crash of the board."""
    try:
        state, detail, *extra = func()
    except (OSError, ValueError, ssl.SSLError, json.JSONDecodeError, IndexError, struct.error) as e:
        state, detail, extra = "fail", short_error(e), []
    checks.append(Check(label, state, detail))
    return extra[0] if extra else None


def short_error(e: Exception) -> str:
    if isinstance(e, socket.timeout):
        return "no answer (timed out)"
    if isinstance(e, ConnectionRefusedError):
        return "connection refused"
    if isinstance(e, ssl.SSLCertVerificationError):
        return "certificate not trusted: " + str(e.verify_message)
    text = str(e) or e.__class__.__name__
    return text[:60]


def name_points_to(name: str, want_ip: str):
    def test():
        got = lookup_a(name)
        if want_ip in got:
            return "ok", f"{name} -> {want_ip}"
        return "fail", f"{name} -> {', '.join(got) or 'nothing'} (want {want_ip})"
    return test


# ---- resolver ---------------------------------------------------------------
def test_resolver(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def answers():
        reply = dns_query(RESOLVER_IP, ".", "NS")
        asset.ms = reply.ms
        if reply.rcode != 0 or not reply.answers:
            return "fail", f"rcode {reply.rcode}, no answer"
        if not reply.ra:
            return "fail", "answers, but will not look things up for this machine (--serve?)"
        return "ok", f"recursion on, {reply.ms:.0f} ms"

    def range_roots():
        reply = dns_query(RESOLVER_IP, ".", "NS")
        names = sorted(r.data for r in reply.answers if r.rtype == "NS")
        if names == sorted([ROOT_A_NAME, ROOT_B_NAME]):
            return "ok", "root = " + ", ".join(names)
        if len(names) > 2:
            return "fail", f"sees {len(names)} roots: the real internet's, not ours"
        return "fail", "root = " + (", ".join(names) or "nothing")

    def root_home():
        got = lookup_a(ROOT_A_NAME)
        if got == [ROOT_A_IP]:
            return "ok", f"{ROOT_A_NAME} -> {ROOT_A_IP}"
        return "fail", f"{ROOT_A_NAME} -> {', '.join(got) or 'nothing'}"

    run("answers", answers, checks)
    run("range roots", range_roots, checks)
    run("roots point home", root_home, checks)
    return checks


# ---- root-a / root-b --------------------------------------------------------
def root_tests(ip: str):
    def tests(asset: Asset) -> list[Check]:
        checks: list[Check] = []

        def root_soa():
            reply = dns_query(ip, ".", "SOA", recurse=False)
            asset.ms = reply.ms
            soa = [r for r in reply.answers if r.rtype == "SOA"]
            if reply.aa and soa:
                return "ok", f"serial {soa[0].data[2]}", soa[0].data[2]
            return "fail", "no authoritative answer for ."

        def root_ns():
            reply = dns_query(ip, ".", "NS", recurse=False)
            names = {r.data for r in reply.answers if r.rtype == "NS"}
            if {ROOT_A_NAME, ROOT_B_NAME} <= names:
                return "ok", "lists both roots"
            return "fail", "NS = " + (", ".join(sorted(names)) or "nothing")

        def tlds():
            good = []
            for tld in TLDS:
                reply = dns_query(ip, tld, "SOA", recurse=False)
                if reply.aa and reply.answers:
                    good.append(tld)
            missing = [t for t in TLDS if t not in good]
            if not missing:
                return "ok", f"{len(good)}/{len(TLDS)}: " + " ".join("." + t for t in good)
            return "fail", "missing " + " ".join("." + t for t in missing)

        serial = run("authoritative .", root_soa, checks)
        run("both roots listed", root_ns, checks)
        run(f"{len(TLDS)} TLDs", tlds, checks)
        if ip == ROOT_B_IP:
            def in_sync():
                other = dns_query(ROOT_A_IP, ".", "SOA", recurse=False)
                soa = [r.data[2] for r in other.answers if r.rtype == "SOA"]
                if serial is None or not soa:
                    return "fail", "could not compare serials"
                if soa[0] == serial:
                    return "ok", f"same serial as root-a ({serial})"
                return "fail", f"root-a {soa[0]}, root-b {serial} (zone transfer?)"
            run("in sync with root-a", in_sync, checks)
        return checks
    return tests


# ---- registrar --------------------------------------------------------------
def test_registrar(asset: Asset) -> list[Check]:
    checks: list[Check] = []
    run("name", name_points_to(REGISTRAR_NAME, ROOT_A_IP), checks)

    def site():
        start = time.monotonic()
        reply = http_get(ROOT_A_IP, REGISTRAR_NAME, "/")
        asset.ms = (time.monotonic() - start) * 1000
        if reply.status in (200, 301, 302):
            return "ok", f"http://{REGISTRAR_NAME}/ -> {reply.status}"
        return "fail", f"http://{REGISTRAR_NAME}/ -> {reply.status}"

    run("web site", site, checks)
    return checks


# ---- reverse DNS ------------------------------------------------------------
def test_rdns(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def zone():
        reply = dns_query(RDNS_IP, "in-addr.arpa", "SOA", recurse=False)
        asset.ms = reply.ms
        if reply.aa and reply.answers:
            return "ok", "authoritative for in-addr.arpa"
        return "fail", "no authoritative answer for in-addr.arpa"

    def delegated():
        reply = dns_query(ROOT_A_IP, "in-addr.arpa", "NS", recurse=False)
        names = {r.data for r in reply.answers + reply.authority if r.rtype == "NS"}
        if RDNS_NAME in names:
            return "ok", f"arpa -> {RDNS_NAME}"
        return "fail", "the roots do not send arpa here (add-tld.sh add arpa ...)"

    def through_resolver():
        question = reverse_name(ROOT_A_IP)
        reply = dns_query(RESOLVER_IP, question, "PTR")
        names = [r.data for r in reply.answers if r.rtype == "PTR"]
        if ROOT_A_NAME in names:
            return "ok", f"{ROOT_A_IP} -> {ROOT_A_NAME}"
        # Ask reverse DNS itself, to tell which side is wrong.
        direct = dns_query(RDNS_IP, question, "PTR", recurse=False)
        direct_names = [r.data for r in direct.answers if r.rtype == "PTR"]
        got = ", ".join(names) or "nothing"
        if ROOT_A_NAME in direct_names:
            return "fail", (f"{ROOT_A_IP} -> {got} through the resolver, but reverse DNS has it: "
                            "the resolver is the problem (old config or cached answer)")
        return "fail", f"{ROOT_A_IP} -> {got}, and reverse DNS itself has no PTR for it"

    run("in-addr.arpa", zone, checks)
    run("roots delegate", delegated, checks)
    run("PTR via resolver", through_resolver, checks)
    return checks


# ---- CA ---------------------------------------------------------------------
def test_ca(asset: Asset) -> list[Check]:
    checks: list[Check] = []
    run("name", name_points_to(CA_NAME, CA_IP), checks)

    def download():
        start = time.monotonic()
        reply = http_get(CA_IP, CA_NAME, "/root_ca.crt")
        asset.ms = (time.monotonic() - start) * 1000
        pem = reply.body.decode("ascii", "replace")
        if reply.status != 200 or "BEGIN CERTIFICATE" not in pem:
            return "fail", f"http://{CA_NAME}/root_ca.crt -> {reply.status}"
        der = ssl.PEM_cert_to_DER_cert(pem[pem.index("-----BEGIN"):])
        fingerprint = hashlib.sha256(der).hexdigest()
        want = CA_FINGERPRINT.replace(":", "").replace(" ", "").lower()
        if want and want != fingerprint:
            return "fail", "root fingerprint does NOT match the posted one", pem
        short = f"SHA-256 {fingerprint[:8]}...{fingerprint[-8:]}"
        return "ok", short + (" (matches posted)" if want else ""), pem

    root_pem = run("root download", download, checks)

    def health():
        if not root_pem:
            return "fail", "skipped: no root certificate"
        reply = http_get(CA_IP, CA_NAME, "/health", port=443, tls_root_pem=root_pem)
        if b'"ok"' not in reply.body:
            return "fail", f"/health -> {reply.status}"
        hours = reply.cert_hours_left
        if hours is None:
            return "ok", "HTTPS trusted"
        # step-ca gives its own HTTPS certificate a short life (24 hours by default)
        # and renews it by itself, so a few hours left is normal.
        if hours < 1:
            return "warn", f"HTTPS trusted, but its cert ends in {hours * 60:.0f} minutes (is step-ca renewing?)"
        if hours < 48:
            return "ok", f"HTTPS trusted, short-lived cert ({hours:.0f} h left, renews itself)"
        return "ok", f"HTTPS trusted, cert good {hours / 24:.0f} more days"

    def acme():
        if not root_pem:
            return "fail", "skipped: no root certificate"
        reply = http_get(CA_IP, CA_NAME, "/acme/acme/directory", port=443, tls_root_pem=root_pem)
        if b"newOrder" in reply.body:
            return "ok", f"https://{CA_NAME}/acme/acme/directory"
        return "fail", f"ACME directory -> {reply.status}"

    run("HTTPS health", health, checks)
    run("ACME", acme, checks)
    return checks


# ---- connectivity checks ----------------------------------------------------
def test_check(asset: Asset) -> list[Check]:
    checks: list[Check] = []
    run("name", name_points_to(CHECK_NAME, CHECK_IP), checks)

    def names():
        wrong = [n for n in WELL_KNOWN_CHECK_NAMES if CHECK_IP not in lookup_a(n)]
        good = len(WELL_KNOWN_CHECK_NAMES) - len(wrong)
        if not wrong:
            return "ok", f"{good}/{len(WELL_KNOWN_CHECK_NAMES)} real names answer here"
        return "fail", f"{good}/{len(WELL_KNOWN_CHECK_NAMES)}; wrong: " + ", ".join(wrong[:3])

    def pages():
        start = time.monotonic()
        bad = []
        for host, path, code, text in CHECK_PAGES:
            try:
                reply = http_get(CHECK_IP, host, path)
                if reply.status != code or text.encode() not in reply.body:
                    bad.append(host)
            except OSError:
                bad.append(host)
        asset.ms = (time.monotonic() - start) * 1000 / len(CHECK_PAGES)
        good = len(CHECK_PAGES) - len(bad)
        if not bad:
            return "ok", f"{good}/{len(CHECK_PAGES)}: Windows, Android, Apple, Firefox, Linux"
        return "fail", f"{good}/{len(CHECK_PAGES)}; failing: " + ", ".join(bad[:3])

    run("well-known names", names, checks)
    run("OS online checks", pages, checks)
    return checks


# ---- whois ------------------------------------------------------------------
def test_whois(asset: Asset) -> list[Check]:
    checks: list[Check] = []
    run("name", name_points_to(WHOIS_NAME, WHOIS_IP), checks)

    def port43():
        start = time.monotonic()
        text = whois_query(WHOIS_IP, f"n + {RESOLVER_IP}")
        asset.ms = (time.monotonic() - start) * 1000
        for line in text.splitlines():
            if line.startswith("Organization:"):
                return "ok", f"{RESOLVER_IP} = " + line.split(":", 1)[1].strip()
        return "fail", "no Organization line in the answer"

    def rdap():
        reply = http_get(WHOIS_IP, WHOIS_NAME, f"/rdap/ip/{RESOLVER_IP}")
        obj = json.loads(reply.body)
        return "ok", f"RDAP handle {obj.get('handle', '?')}"

    def well_known():
        wrong = [n for n in WELL_KNOWN_WHOIS_NAMES if WHOIS_IP not in lookup_a(n)]
        if not wrong:
            return "ok", ", ".join(WELL_KNOWN_WHOIS_NAMES) + " -> here"
        return "warn", "not yet: " + ", ".join(wrong) + " (the registrar must hand these domains to check.lab)"

    run("whois :43", port43, checks)
    run("RDAP", rdap, checks)
    run("whois.arin.net & co", well_known, checks)
    return checks


# ---- GeoIP ------------------------------------------------------------------
def test_geoip(asset: Asset) -> list[Check]:
    checks: list[Check] = []
    run("name", name_points_to(GEOIP_NAME, GEOIP_IP), checks)

    def whoami():
        start = time.monotonic()
        reply = http_get(GEOIP_IP, GEOIP_NAME, "/whoami")
        asset.ms = (time.monotonic() - start) * 1000
        me = json.loads(reply.body)
        if not me.get("city") and not me.get("as_org"):
            return "warn", f"{me.get('ip', '?')} is not in the registry"
        place = ", ".join(p for p in (me.get("city"), me.get("country")) if p)
        return "ok", f"you are in {place} ({me.get('as_org', '?')})"

    def downloads():
        reply = http_get(GEOIP_IP, GEOIP_NAME, "/download/SHA256SUMS")
        if reply.status == 200 and b"GeoLite2-City.mmdb" in reply.body:
            return "ok", "City, Country, ASN databases"
        return "fail", f"/download/SHA256SUMS -> {reply.status}"

    def update():
        reply = http_get(GEOIP_IP, GEOIP_NAME, "/geoip/databases/GeoLite2-City/update?db_md5=0",
                         max_bytes=4096)
        if reply.status == 200:
            return "ok", "geoipupdate endpoint offers a copy"
        return "fail", f"update endpoint -> {reply.status}"

    run("where am I", whoami, checks)
    run("databases", downloads, checks)
    run("geoipupdate", update, checks)
    return checks


# ---- map tiles ----------------------------------------------------------------
def tile_for(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    """Which map tile (x, y) covers this point at this zoom (the standard web map grid)."""
    n = 2 ** zoom
    x = int((lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y


def test_maps(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def name():
        got = lookup_a(MAPS_NAME)
        if MAPS_IP in got:
            return "ok", f"{MAPS_NAME} -> {MAPS_IP}"
        if not got:
            return "warn", (f"{MAPS_NAME} is not registered yet. On root-a: cli.php add-a "
                            f"{MAPS_NAME} {MAPS_IP}, then registrar-apply")
        return "fail", f"{MAPS_NAME} -> {', '.join(got)} (want {MAPS_IP})"

    def health():
        start = time.monotonic()
        reply = http_get(MAPS_IP, MAPS_NAME, "/health")
        asset.ms = (time.monotonic() - start) * 1000
        if reply.status == 200:
            return "ok", "/health 200"
        if reply.status == 503:
            return "fail", "/health 503: still opening the tile file, wait 30 s"
        return "fail", f"/health {reply.status} (502 = TileServer GL is not answering)"

    def png(path: str, what: str):
        def test():
            reply = http_get(MAPS_IP, MAPS_NAME, path)
            if reply.status == 200 and reply.body.startswith(b"\x89PNG"):
                return "ok", f"{what}: {path} ({len(reply.body) // 1024} KB)"
            return "fail", f"{path} -> {reply.status}"
        return test

    def vector():
        x, y = tile_for(MAP_TEST_LAT, MAP_TEST_LON, 14)
        path = f"/data/openmaptiles/14/{x}/{y}.pbf"
        reply = http_get(MAPS_IP, MAPS_NAME, path)
        if reply.status == 200 and reply.body:
            return "ok", f"{path} ({len(reply.body) // 1024} KB)"
        return "fail", f"{path} -> {reply.status}"

    x, y = tile_for(MAP_TEST_LAT, MAP_TEST_LON, 14)
    run("name", name, checks)
    run("health", health, checks)
    run("world tile", png("/0/0/0.png", "the whole world"), checks)
    run("street tile", png(f"/styles/{MAP_STYLE}/14/{x}/{y}.png", "street level"), checks)
    run("vector tile", vector, checks)
    return checks


# ---- MQTT broker -----------------------------------------------------------------
def mqtt_connect_code(ip: str, port: int = 1883) -> int:
    """Send an MQTT 3.1.1 CONNECT with no login and return the broker's answer code.
    0 = accepted, 5 = not authorised (a login is needed)."""
    client_id = b"core-check-%d" % (os.getpid() % 10000)
    variable = b"\x00\x04MQTT" + bytes([4, 0x02]) + struct.pack(">H", 10)   # level 4, clean session, keepalive 10 s
    payload = struct.pack(">H", len(client_id)) + client_id
    body = variable + payload
    packet = bytes([0x10, len(body)]) + body                                  # short packet: one length byte is enough
    with socket.create_connection((ip, port), timeout=TIMEOUT) as sock:
        sock.sendall(packet)
        reply = recv_exact(sock, 4)
        if reply[0] != 0x20:
            raise ValueError("not an MQTT answer")
        if reply[3] == 0:
            sock.sendall(b"\xe0\x00")                                         # DISCONNECT, politely
        return reply[3]


def test_mqtt(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def name():
        got = lookup_a(MQTT_NAME)
        if MQTT_IP in got:
            return "ok", f"{MQTT_NAME} -> {MQTT_IP}"
        if not got:
            return "warn", (f"{MQTT_NAME} is not registered yet. On root-a: cli.php add-a "
                            f"{MQTT_NAME} {MQTT_IP}, then registrar-apply")
        return "fail", f"{MQTT_NAME} -> {', '.join(got)} (want {MQTT_IP})"

    def connect():
        start = time.monotonic()
        code = mqtt_connect_code(MQTT_IP)
        asset.ms = (time.monotonic() - start) * 1000
        if code == 0:
            return "ok", "MQTT answers; no login needed (open mode, or secure with anonymous read)"
        if code == 5:
            return "ok", "MQTT answers; a login is needed (secure mode)"
        return "fail", f"MQTT refused the connection with code {code}"

    run("name", name, checks)
    run("MQTT :1883", connect, checks)
    return checks


# ---- Package mirror (Ubuntu, Debian, Kali, Raspberry Pi OS, PyPI) ------------------
def test_mirror(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def name():
        got = lookup_a(MIRROR_NAME)
        if MIRROR_IP in got:
            return "ok", f"{MIRROR_NAME} -> {MIRROR_IP}"
        if not got:
            return "warn", (f"{MIRROR_NAME} is not registered yet. On mirror: install.sh --registrar "
                            "shows the command for root-a")
        return "fail", f"{MIRROR_NAME} -> {', '.join(got)} (want {MIRROR_IP})"

    def names():
        wrong = [n for n in WELL_KNOWN_MIRROR_NAMES if MIRROR_IP not in lookup_a(n)]
        good = len(WELL_KNOWN_MIRROR_NAMES) - len(wrong)
        if not wrong:
            return "ok", f"{good}/{len(WELL_KNOWN_MIRROR_NAMES)} package server names lead here"
        return "fail", (f"{good}/{len(WELL_KNOWN_MIRROR_NAMES)}; wrong: " + ", ".join(wrong[:2]) +
                        " (names.conf on check.lab)")

    def release(host: str, path: str, what: str, origin: bytes = b"Origin: Ubuntu"):
        def test():
            start = time.monotonic()
            reply = http_get(MIRROR_IP, host, path, max_bytes=400_000)
            if host == "archive.ubuntu.com":
                asset.ms = (time.monotonic() - start) * 1000
            signed = reply.body.startswith(b"-----BEGIN PGP SIGNED MESSAGE-----")
            if reply.status == 200 and signed and origin in reply.body:
                return "ok", f"{what}: signed package list"
            if reply.status == 502:
                return "fail", f"{what}: 502, not in the copy yet and the internet can't be reached"
            return "fail", f"{what}: {path} -> {reply.status}"
        return test

    run("name", name, checks)
    run("package names", names, checks)
    run("24.04 (PC)", release("archive.ubuntu.com", "/ubuntu/dists/noble/InRelease", "24.04"), checks)
    run("26.04 security", release("security.ubuntu.com", "/ubuntu/dists/resolute-security/InRelease",
                                  "26.04 security"), checks)
    run("Pi (arm64)", release("ports.ubuntu.com", "/ubuntu-ports/dists/noble/InRelease", "arm64"), checks)
    run("Debian 13", release("deb.debian.org", "/debian/dists/trixie/InRelease", "Debian 13",
                             b"Origin: Debian"), checks)
    run("Kali", release("http.kali.org", "/kali/dists/kali-rolling/InRelease", "Kali",
                        b"Origin: Kali"), checks)
    run("Pi OS", release("archive.raspberrypi.com", "/debian/dists/trixie/InRelease", "Pi OS",
                         b"Origin: Raspberry Pi"), checks)

    def pypi():
        reply = http_get(MIRROR_IP, MIRROR_NAME, "/pypi/simple/pip/", max_bytes=400_000)
        if reply.status == 200 and b"/pypi-files/" in reply.body:
            return "ok", "pip index answers"
        if reply.status == 502:
            return "fail", "PyPI: 502, not in the copy yet and the internet can't be reached"
        return "fail", f"PyPI: /pypi/simple/pip/ -> {reply.status}"
    run("PyPI", pypi, checks)
    return checks


# ---- config backups (Oxidized) -------------------------------------------------
def age_words(iso: str | None) -> str:
    """ "2026-11-29T23:56:42Z" -> "12 min ago" """
    if not iso:
        return "never"
    then = calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    minutes = max(0, int((time.time() - then) / 60))
    if minutes < 120:
        return f"{minutes} min ago"
    return f"{minutes // 60} h ago"


def test_oxidized(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def web():
        start = time.monotonic()
        reply = http_get(OXIDIZED_IP, OXIDIZED_IP, "/")
        asset.ms = (time.monotonic() - start) * 1000
        if reply.status == 401:
            return "ok", "web page answers and asks for a login"
        if reply.status == 403:
            return "fail", "403: this machine is not in API_ALLOW (oxidized.conf)"
        return "fail", f"web page -> {reply.status} (want 401 without a login)"

    def api():
        reply = http_get(OXIDIZED_IP, OXIDIZED_IP, "/v1/info")
        if reply.status == 401:
            return "ok", "token API answers and asks for a token"
        return "fail", f"/v1/info -> {reply.status} (502 = the API service is down)"

    def backups():
        reply = http_get(OXIDIZED_IP, OXIDIZED_IP, "/v1/status",
                         headers={"Authorization": "Bearer " + OXIDIZED_TOKEN})
        if reply.status == 401:
            return "fail", "OXIDIZED_TOKEN is not a good token"
        if reply.status != 200:
            return "fail", f"/v1/status -> {reply.status}"
        s = json.loads(reply.body)
        if s["healthy"]:
            return "ok", f"{s['ok']} of {s['devices']} devices backed up, newest {age_words(s['newest_attempt'])}"
        problems = s["failing"] + s["never"] + s["late"]
        return "fail", f"{s['ok']} of {s['devices']} backed up; not: {', '.join(problems)}"

    run("web page", web, checks)
    run("API", api, checks)
    if OXIDIZED_TOKEN:
        run("backups", backups, checks)
    return checks


# ---- range control server (greyctl) ------------------------------------------------
def control_get(path: str, root_pem: str | None, headers: dict | None = None) -> tuple[WebReply, str]:
    """HTTPS trusting only the range root, or plain HTTP while it has no certificate yet.
    Returns the reply and "https" or "http"."""
    if root_pem:
        try:
            return http_get(CONTROL_IP, CONTROL_IP, path, port=CONTROL_PORT, tls_root_pem=root_pem,
                            headers=headers), "https"
        except ssl.SSLCertVerificationError:
            raise
        except ssl.SSLError:
            pass                    # it speaks plain HTTP: no certificate installed yet
    return http_get(CONTROL_IP, CONTROL_IP, path, port=CONTROL_PORT, headers=headers), "http"


def test_control(asset: Asset) -> list[Check]:
    checks: list[Check] = []
    try:
        reply = http_get(CA_IP, CA_NAME, "/root_ca.crt")
        pem = reply.body.decode("ascii", "replace")
        root_pem = pem[pem.index("-----BEGIN"):] if reply.status == 200 and "BEGIN CERTIFICATE" in pem else None
    except (OSError, ValueError):
        root_pem = None

    def health():
        start = time.monotonic()
        reply, scheme = control_get("/v1/health", root_pem)
        asset.ms = (time.monotonic() - start) * 1000
        if reply.status != 200 or b'"ok": true' not in reply.body:
            return "fail", f"/v1/health -> {reply.status}"
        version = json.loads(reply.body).get("version", "?")
        if scheme == "http":
            return "warn", f"API {version} answers on plain HTTP: no certificate yet (control README step 4)"
        hours = reply.cert_hours_left
        if hours is not None and hours < 14 * 24:
            return "warn", f"API {version}, HTTPS trusted, but its certificate ends in {hours / 24:.0f} days"
        return "ok", f"API {version}, HTTPS trusted by the range root"

    def login():
        reply, _ = control_get("/v1/info", root_pem)
        if reply.status == 401:
            return "ok", "asks for a token"
        return "fail", f"/v1/info without a token -> {reply.status} (want 401)"

    def servers():
        reply, _ = control_get("/v1/info", root_pem, {"Authorization": "Bearer " + GREYCTL_TOKEN})
        if reply.status == 401:
            return "fail", "GREYCTL_TOKEN is not a good token"
        if reply.status != 200:
            return "fail", f"/v1/info -> {reply.status}"
        info = json.loads(reply.body)
        targets = info.get("targets", {})
        bad = [k for k, v in targets.items() if v.startswith("PROBLEM")]
        reached = [k for k, v in targets.items() if v.startswith("ok")]
        where = ", ".join(reached) if reached else "no grey server yet (set them in control.conf)"
        if bad:
            return "fail", f"can't reach: {', '.join(bad)} (on the control server: greyctl status)"
        if not info.get("zero_saved"):
            return "warn", f"reaches {where}; no 'zero' snapshot yet (greyctl snapshot save zero)"
        teams = info.get("teams", [])
        extra = f", teams: {', '.join(teams)}" if teams else ", no teams"
        return "ok", f"reaches {where}; zero saved{extra}"

    run("API health", health, checks)
    run("token", login, checks)
    if GREYCTL_TOKEN:
        run("grey servers", servers, checks)
    return checks


# ---- syslog (white cell) -----------------------------------------------------------
def test_syslog(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def name():
        got = lookup_a(SYSLOG_NAME)
        if SYSLOG_IP in got:
            return "ok", f"{SYSLOG_NAME} -> {SYSLOG_IP}"
        if not got:
            return "warn", (f"{SYSLOG_NAME} is not registered yet. On root-a: cli.php add-a "
                            f"{SYSLOG_NAME} {SYSLOG_IP}, then registrar-apply")
        return "fail", f"{SYSLOG_NAME} -> {', '.join(got)} (want {SYSLOG_IP})"

    def tcp():
        # UDP never answers, so send one line over TCP 514. It lands in /var/log/range/all.log.
        start = time.monotonic()
        stamp = time.strftime("%b %d %H:%M:%S")
        line = f"<14>{stamp} core-check: test line from core-check\n"
        with socket.create_connection((SYSLOG_IP, 514), timeout=TIMEOUT) as sock:
            sock.sendall(line.encode())
        asset.ms = (time.monotonic() - start) * 1000
        return "ok", "TCP 514 takes a test line (look for 'core-check' in /var/log/range/all.log)"

    run("name", name, checks)
    run("TCP :514", tcp, checks)
    return checks


# ---- time server (NTP) -------------------------------------------------------------
NTP_PORT = 123
NTP_EPOCH = 2208988800          # seconds from 1900 (NTP's start) to 1970 (Unix's start)


@dataclass
class NtpReply:
    leap: int           # 3 = "my clock is not synchronised"
    stratum: int        # 1 = fed by a reference clock (our GPS), 16 = not synchronised
    refid: str          # what it is synced to: "GPS", or an address
    offset: float       # the server's clock minus this machine's, in seconds
    ms: float           # round trip


def ntp_time(raw: bytes) -> float:
    seconds, fraction = struct.unpack(">II", raw)
    return seconds - NTP_EPOCH + fraction / 2**32


def ntp_query(ip: str) -> NtpReply:
    """Ask one NTP question (version 4, client mode) and read the answer.
    A closed port comes back as ConnectionRefusedError, no answer as socket.timeout."""
    sent = time.time()
    seconds = int(sent) + NTP_EPOCH
    fraction = random.getrandbits(32)          # random low bits: the answer must echo them back
    stamp = struct.pack(">II", seconds, fraction)
    packet = bytes([0x23]) + bytes(39) + stamp  # 0x23 = leap 0, version 4, mode 3 (client)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(TIMEOUT)
        sock.connect((ip, NTP_PORT))
        start = time.monotonic()
        sock.send(packet)
        reply = sock.recv(512)
        ms = (time.monotonic() - start) * 1000
    got = time.time()
    if len(reply) < 48 or (reply[0] & 0x07) != 4:
        raise ValueError("not an NTP server answer")
    if reply[24:32] != stamp:
        raise ValueError("NTP answer is not for our question")
    stratum = reply[1]
    raw_id = reply[12:16]
    if stratum <= 1:
        refid = raw_id.rstrip(b"\x00").decode("ascii", "replace")
    else:
        refid = ".".join(str(b) for b in raw_id)
    received = ntp_time(reply[32:40])
    answered = ntp_time(reply[40:48])
    offset = ((received - sent) + (answered - got)) / 2
    return NtpReply(reply[0] >> 6, stratum, refid, offset, ms)


def test_ntp(asset: Asset) -> list[Check]:
    checks: list[Check] = []

    def name():
        got = lookup_a(NTP_NAME)
        if NTP_IP in got:
            return "ok", f"{NTP_NAME} -> {NTP_IP}"
        if not got:
            return "warn", (f"{NTP_NAME} is not registered yet. On pve5: bash core/build-core.sh --go "
                            f"--from names (or on root-a: cli.php add-a {NTP_NAME} {NTP_IP}, then registrar-apply)")
        return "fail", f"{NTP_NAME} -> {', '.join(got)} (want {NTP_IP})"

    def time_answer():
        reply = ntp_query(NTP_IP)
        asset.ms = reply.ms
        if reply.leap == 3 or reply.stratum == 0 or reply.stratum >= 16:
            return "fail", "answers, but says its own clock is not synchronised (no GPS fix yet?)"
        if reply.stratum == 1 and reply.refid == "GPS":
            return "ok", "stratum 1, synced to GPS"
        if reply.refid.startswith("127.127."):
            return "warn", (f"stratum {reply.stratum}, synced to its own clock, not GPS. Lost its fix? "
                            "On the Pi: sudo bash install.sh --check")
        return "warn", (f"stratum {reply.stratum}, synced to {reply.refid} (an internet server), not GPS. "
                        "On the Pi: sudo bash install.sh --gps-only --go")

    def our_clock():
        reply = ntp_query(NTP_IP)
        off = reply.offset
        words = "ahead of" if off < 0 else "behind"      # server minus us: below 0 means we are ahead
        # Shown for information: a big number means THIS machine's clock is off, not the server.
        return "ok", f"this machine is {abs(off):.3f} s {words} the time server"

    def well_known():
        wrong = [n for n in WELL_KNOWN_NTP_NAMES if NTP_IP not in lookup_a(n)]
        if not wrong:
            return "ok", f"{', '.join(WELL_KNOWN_NTP_NAMES)} -> {NTP_IP}"
        return "warn", (f"not yet: {', '.join(wrong)}. NTP_IP in check.lab's check.conf, then on check: "
                        "sudo bash install.sh --go")

    def ptr():
        reply = dns_query(RESOLVER_IP, reverse_name(NTP_IP), "PTR")
        names = [r.data for r in reply.answers if r.rtype == "PTR"]
        if NTP_NAME in names:
            return "ok", f"{NTP_IP} -> {NTP_NAME}"
        return "warn", f"{NTP_IP} -> {', '.join(names) or 'nothing'} (want {NTP_NAME})"

    def dashboard():
        page = http_get(NTP_IP, NTP_IP, "/temp/gps.json")
        if page.status != 200:
            return "warn", f"satellite page: HTTP {page.status} (gps-snapshot.service running?)"
        data = json.loads(page.body)
        status = data.get("status")
        used = data.get("satellites_used")
        if status == "ok":
            return "ok", f"GPS fix {data.get('fix_mode')}, {used} satellites used"
        return "warn", f"GPS status '{status}' (see the Pi's README, 'If something is wrong')"

    run("name", name, checks)
    run("NTP :123", time_answer, checks)
    run("clock offset", our_clock, checks)
    run("pool.ntp.org & co", well_known, checks)
    run("PTR via resolver", ptr, checks)
    run("GPS fix", dashboard, checks)
    return checks


def all_assets() -> list[Asset]:
    return [
        Asset("resolver", RESOLVER_IP, "range DNS, air-gapped", 53, test_resolver),
        Asset("root-a", ROOT_A_IP, "root DNS, primary", 53, root_tests(ROOT_A_IP)),
        Asset("root-b", ROOT_B_IP, "root DNS, secondary", 53, root_tests(ROOT_B_IP)),
        Asset(REGISTRAR_NAME, ROOT_A_IP, "domain registrar", 80, test_registrar),
        Asset("reverse-dns", RDNS_IP, "reverse DNS (PTR)", 53, test_rdns),
        Asset(CA_NAME, CA_IP, "certificate authority", 80, test_ca),
        Asset(CHECK_NAME, CHECK_IP, "OS online checks", 80, test_check),
        Asset(WHOIS_NAME, WHOIS_IP, "whois + RDAP", 43, test_whois),
        Asset(GEOIP_NAME, GEOIP_IP, "GeoIP databases", 80, test_geoip),
        Asset(MAPS_NAME, MAPS_IP, "offline map tiles", 80, test_maps),
        Asset(MQTT_NAME, MQTT_IP, "city message broker", 1883, test_mqtt),
        Asset(MIRROR_NAME, MIRROR_IP, "Packages (apt, pip)", 80, test_mirror),
        Asset(NTP_NAME, NTP_IP, "GPS time server (NTP)", NTP_PORT, test_ntp),
        Asset("oxidized", OXIDIZED_IP, "config backups (white)", 80, test_oxidized),
        Asset("greyctl", CONTROL_IP, "range control (white)", CONTROL_PORT, test_control),
        Asset(SYSLOG_NAME, SYSLOG_IP, "log collector (white)", 514, test_syslog),
    ]


# =============================================================================
# Is it built at all? Knock on its main port first.
#   answers      -> run the checks
#   refused      -> the machine is there but the service is not: DOWN
#   no answer    -> nothing at that address yet: PENDING (DOWN with --strict)
# =============================================================================
def knock(ip: str, port: int) -> str:
    if port == NTP_PORT:
        return knock_ntp(ip)
    try:
        with socket.create_connection((ip, port), timeout=TIMEOUT):
            return "open"
    except ConnectionRefusedError:
        return "refused"
    except OSError as e:
        # "Packet filtered" / "No route to host": a router or firewall on the way said no.
        if e.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EACCES, errno.EPERM):
            return "blocked"
        return "silent"


def knock_ntp(ip: str) -> str:
    """NTP is UDP, so there is no connection to knock on. Ask it the time instead."""
    try:
        ntp_query(ip)
        return "open"
    except ConnectionRefusedError:
        return "refused"
    except (ValueError, struct.error):
        return "open"            # something answered on 123; the checks say what is wrong
    except OSError as e:
        if e.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EACCES, errno.EPERM):
            return "blocked"
        return "silent"


def check_asset(asset: Asset, strict: bool) -> None:
    door = knock(asset.ip, asset.port)
    if door == "silent":
        asset.status = "DOWN" if strict else "PENDING"
        asset.note = ("nothing answers on port %d" % asset.port) if strict else "not built yet (nothing answers on its address)"
        return
    if door == "blocked":
        asset.status = "DOWN"
        asset.note = ("a router or firewall on the way blocks it. White cell boxes only answer machines "
                      "on WHITECELL (172.16.12.x): is this machine there?")
        return
    if door == "refused":
        asset.status = "DOWN"
        asset.note = f"the machine is there, but port {asset.port} is closed"
        return
    asset.checks = asset.tests(asset)
    states = [c.state for c in asset.checks]
    if all(s == "ok" for s in states):
        asset.status = "ONLINE"
    elif all(s == "fail" for s in states):
        asset.status = "DOWN"
    else:
        asset.status = "DEGRADED"


# =============================================================================
# Live trace: walk the range's DNS tree by hand, the way a resolver does.
# =============================================================================
def trace(name: str, qtype: str) -> tuple[list[str], str, float]:
    """Start at root-a. Follow referrals until someone answers.
    Returns (hops, answer, ms). A hop is a server IP, or "[zone]" when we were sent on."""
    server_ip = ROOT_A_IP
    hops: list[str] = []
    total = 0.0
    for _ in range(8):
        reply = dns_query(server_ip, name, qtype, recurse=False)
        total += reply.ms
        hops.append(server_ip)
        found = [r.data for r in reply.answers if r.rtype == qtype]
        if found:
            return hops, str(found[0]), total
        referral = [r for r in reply.authority if r.rtype == "NS"]
        if not referral:
            return hops, "no answer", total
        next_name = referral[0].data
        glue = [r.data for r in reply.additional if r.rtype == "A" and r.name == next_name]
        next_ip = glue[0] if glue else (lookup_a(next_name) or [""])[0]
        if not next_ip:
            return hops, f"cannot find {next_name}", total
        hops.append(f"[{referral[0].name}]")
        server_ip = next_ip
    return hops, "too many hops", total


# =============================================================================
# The board
# =============================================================================
BIG_LETTERS = {
    "G": ["█▀▀▀", "█ ▀█", "▀▀▀▀"],
    "R": ["█▀▀▄", "█▀▀▄", "▀  ▀"],
    "E": ["█▀▀▀", "█▀▀ ", "▀▀▀▀"],
    "Y": ["█  █", "▀██▀", " ██ "],
    "C": ["█▀▀▀", "█   ", "▀▀▀▀"],
    "O": ["█▀▀█", "█  █", "▀▀▀▀"],
    " ": ["  ", "  ", "  "],
}


def gradient(text: str, start: tuple[int, int, int], end: tuple[int, int, int]) -> str:
    """Color each character a little further from start toward end."""
    if not Paint.on:
        return text
    out = ""
    steps = max(len(text) - 1, 1)
    for i, ch in enumerate(text):
        mix = [round(a + (b - a) * i / steps) for a, b in zip(start, end)]
        out += f"\033[1m\033[38;2;{mix[0]};{mix[1]};{mix[2]}m{ch}"
    return out + "\033[0m"


def box_line(left: str, fill: str, right: str) -> str:
    return frame_color(left + fill * (WIDTH - 2) + right)


def box_row(text: str, visible_len: int) -> str:
    pad = max(WIDTH - 4 - visible_len, 0)
    return frame_color("║") + " " + text + " " * pad + " " + frame_color("║")


def section(title: str) -> str:
    label = f"── {title} "
    return frame_color(label + "─" * (WIDTH - len(label)))


def banner(source_ip: str, when: str, hide_ips: bool) -> list[str]:
    lines = [box_line("╔", "═", "╗")]
    word = "GREY CORE"
    beside = [(bright, "DIRE WOLF SECURITY"), (frame_color, "cyber range"), (frame_color, "status board")]
    lines.append(box_row("", 0))
    for row in range(3):
        art = " " + "".join(BIG_LETTERS[ch][row] + " " for ch in word) + "   "
        paint, words = beside[row]
        lines.append(box_row(gradient(art, (90, 220, 255), (170, 120, 255)) + paint(words), len(art) + len(words)))
    lines.append(box_row("", 0))
    sub = " the range's own private internet: DNS, PKI, registry, whois, GeoIP"
    lines.append(box_row(dim(sub), len(sub)))
    lines.append(box_line("╚", "═", "╝"))
    source = "" if hide_ips else f"from {source_ip}  ·  "
    lines.append(dim(f"  checked {source}{when}"))
    return lines


STATUS_LOOK = {
    "ONLINE": ("●", ok_color),
    "DEGRADED": ("◐", warn_color),
    "DOWN": ("✖", fail_color),
    "PENDING": ("◌", pending_color),
}
CHECK_LOOK = {"ok": ("✓", ok_color), "warn": ("!", warn_color), "fail": ("✗", fail_color)}


def asset_lines(asset: Asset, verbose: bool, hide_ips: bool) -> list[str]:
    icon, paint = STATUS_LOOK[asset.status]
    ip = "" if hide_ips else asset.ip
    speed = format_ms(asset.ms)
    left = f"  {icon} {asset.status:<8}  {asset.key:<12} {ip:<14}"
    middle_room = WIDTH - len(left) - 8
    role = asset.role[:middle_room]
    lines = [paint(f"  {icon} {asset.status:<8}", bold=True)
             + "  " + bright(f"{asset.key:<12}") + " " + dim(f"{ip:<14}")
             + f"{role:<{middle_room}}" + dim(f"{speed:>8}")]
    if asset.note:
        lines.append(" " * 14 + paint(asset.note))
        return lines
    # Checks as chips, as many per line as fit. Problems always get their own line.
    chips: list[tuple[str, int]] = []
    for c in asset.checks:
        mark, color = CHECK_LOOK[c.state]
        text = f"{mark} {c.label}"
        chips.append((color(mark) + " " + c.label, len(text)))
    row, used = "", 14
    for colored, size in chips:
        if used + size + 3 > WIDTH and row:
            lines.append(" " * 14 + row.rstrip())
            row, used = "", 14
        row += colored + "   "
        used += size + 3
    if row:
        lines.append(" " * 14 + row.rstrip())
    for c in asset.checks:
        if verbose or c.state != "ok":
            mark, color = CHECK_LOOK[c.state]
            detail = c.detail
            if hide_ips:
                detail = scrub_ips(detail)
            # Wrap long details so they stay inside the board.
            first_room = WIDTH - 16 - len(c.label) - 2
            pieces = textwrap.wrap(detail, width=max(first_room, 20), break_on_hyphens=False) or [""]
            lines.append(" " * 16 + color(f"{c.label}: ") + dim(pieces[0]))
            rest = " ".join(pieces[1:])
            for piece in textwrap.wrap(rest, width=WIDTH - 18, break_on_hyphens=False):
                lines.append(" " * 18 + dim(piece))
    return lines


def format_ms(ms: float | None) -> str:
    if ms is None:
        return ""
    if ms < 1:
        return "<1 ms"
    return f"{ms:.0f} ms"


def scrub_ips(text: str) -> str:
    words = []
    for word in text.split(" "):
        parts = word.strip(",()").split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            word = word.replace(word.strip(",()"), "x.x.x.x")
        words.append(word)
    return " ".join(words)


def summary_lines(assets: list[Asset], rounds: int, elapsed: float) -> list[str]:
    counts = {s: sum(1 for a in assets if a.status == s) for s in STATUS_LOOK}
    built = [a for a in assets if a.status != "PENDING"]
    all_checks = [c for a in assets for c in a.checks]
    passed = sum(1 for c in all_checks if c.state == "ok")
    if counts["DOWN"]:
        verdict, paint = "CORE DOWN", fail_color
    elif counts["DEGRADED"]:
        verdict, paint = "CORE DEGRADED", warn_color
    elif built:
        verdict, paint = "CORE STABLE", ok_color
    else:
        verdict, paint = "NOTHING BUILT YET", pending_color
    bar_size = 24
    filled = round(bar_size * passed / len(all_checks)) if all_checks else 0
    bar = paint("█" * filled) + dim("░" * (bar_size - filled))
    tally = (f"{counts['ONLINE']} online · {counts['DEGRADED']} degraded · "
             f"{counts['DOWN']} down · {counts['PENDING']} pending")
    lines = [box_line("╔", "═", "╗")]
    head = f"{verdict}"
    lines.append(box_row(paint(head, bold=True) + "   " + tally, len(head) + 3 + len(tally)))
    pct = 100 * passed / len(all_checks) if all_checks else 0
    stat = f"  {passed}/{len(all_checks)} checks passed ({pct:.0f}%)"
    lines.append(box_row(bar + stat, bar_size + len(stat)))
    if rounds > 1:
        extra = f"{rounds} rounds back to back, every check had to pass every round"
    else:
        extra = f"{len(assets)} assets checked, finished in {elapsed:.1f} s"
    lines.append(box_row(dim(extra), len(extra)))
    lines.append(box_line("╚", "═", "╝"))
    return lines


def my_ip() -> str:
    """The address this machine uses to reach the range (no packet is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((RESOLVER_IP, 53))
            return sock.getsockname()[0]
    except OSError:
        return "?"


def merge_rounds(results: list[list[Asset]]) -> list[Asset]:
    """Several rounds -> one board. An asset is only ONLINE if it was ONLINE every round."""
    order = ["DOWN", "DEGRADED", "PENDING", "ONLINE"]
    final = results[-1]
    for i, asset in enumerate(final):
        statuses = [r[i].status for r in results]
        asset.status = min(statuses, key=order.index)
        for j, check in enumerate(asset.checks):
            for r in results:
                if j < len(r[i].checks) and r[i].checks[j].state != "ok" and check.state == "ok":
                    check.state = r[i].checks[j].state
                    check.detail = r[i].checks[j].detail + " (in an earlier round)"
        times = sorted(r[i].ms for r in results if r[i].ms is not None)
        asset.ms = times[len(times) // 2] if times else None
    return final


def main() -> int:
    parser = argparse.ArgumentParser(description="Status board for the range's grey core.")
    parser.add_argument("-v", "--verbose", action="store_true", help="show the detail of every check")
    parser.add_argument("--rounds", type=int, default=1, help="run everything N times (default 1)")
    parser.add_argument("--hide-ips", action="store_true", help="no IP addresses on screen")
    parser.add_argument("--strict", action="store_true", help="an asset that does not answer is DOWN, not pending")
    parser.add_argument("--no-color", action="store_true", help="plain text")
    parser.add_argument("--color", action="store_true", help="colors even in a pipe (| tee board.txt)")
    args = parser.parse_args()
    Paint.on = args.color or (sys.stdout.isatty() and not args.no_color and not os.environ.get("NO_COLOR"))
    rounds = max(1, args.rounds)
    global WIDTH
    columns = shutil.get_terminal_size((80, 24)).columns
    WIDTH = max(70, min(78, columns - 1))

    started = time.monotonic()
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    results = []
    for number in range(rounds):
        if Paint.on:
            print(dim(f"  checking the grey core... round {number + 1} of {rounds}"), end="\r", flush=True)
        assets = all_assets()
        for asset in assets:
            check_asset(asset, args.strict)
        results.append(assets)
    if Paint.on:
        print(" " * WIDTH, end="\r")
    assets = merge_rounds(results)

    traces = []
    if any(a.key == "root-a" and a.status != "PENDING" for a in assets):
        for name, qtype in ((WHOIS_NAME, "A"), (reverse_name(CHECK_IP), "PTR")):
            try:
                traces.append((name, *trace(name, qtype)))
            except (OSError, ValueError, struct.error) as e:
                traces.append((name, [], short_error(e), 0.0))
    elapsed = time.monotonic() - started

    out = banner(my_ip(), when, args.hide_ips)
    out.append("")
    out.append(section("ASSETS"))
    for asset in assets:
        out.extend(asset_lines(asset, args.verbose, args.hide_ips))
    if traces:
        out.append("")
        out.append(section("LIVE DNS WALK  (no cache: straight down the range's own tree)"))
        for name, hops, answer, ms in traces:
            shown_name = name
            if name.endswith(".in-addr.arpa"):
                shown_name = "x.x.x.x" if args.hide_ips else ".".join(reversed(name[:-13].split(".")))
            shown_answer = scrub_ips(answer) if args.hide_ips else answer
            names = {a.ip: a.key for a in assets if a.port == 53}
            shown_hops = [dim(h) if h.startswith("[") else names.get(h, h) for h in hops]
            path = dim(" → ").join(shown_hops) if hops else dim("no path")
            out.append(f"  {bright(f'{shown_name:<14}')}{path} {dim('→')} {ok_color(shown_answer, bold=True)}  {dim(format_ms(ms))}")
    out.append("")
    out.extend(summary_lines(assets, rounds, elapsed))
    print("\n".join(out))
    return 1 if any(a.status in ("DOWN", "DEGRADED") for a in assets) else 0


if __name__ == "__main__":
    sys.exit(main())
