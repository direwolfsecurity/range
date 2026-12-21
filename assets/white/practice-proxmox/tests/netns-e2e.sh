#!/usr/bin/env bash
# netns-e2e.sh - the Practice sensor end to end on one Linux box, no Proxmox needed.
#
# Makes two pretend lab bridges (vmbr1001, vmbr1002) with the SAME addresses on both (Kali 10.13.13.10, target
# 10.13.13.50), like two real labs on one practice server. A pretend sensor (a network namespace with cards
# lab1001 and lab1002) runs Suricata and tcpdump; direwolf-lab-mirror copies each lab's traffic to it.
# Lab 1 scans ports 1-200 and loads a web page; lab 2 only loads the web page.
#
# Passes when: each lab's flows and alerts show up on its own card only, and the capture has no copies.
#
#   sudo bash tests/netns-e2e.sh        (needs root, iproute2, suricata, tcpdump, python3; about 2 minutes)
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
S="$HERE/../sensor"
R="$(mktemp -d /tmp/dw-sensor-e2e.XXXXXX)"
mkdir -p "$R/etc/dw-sensor/rules" "$R/run"
cp "$S/suricata.yaml.in" "$R/etc/dw-sensor/"
cat > "$R/etc/dw-sensor/rules/local.rules" <<'RULES'
alert tcp any any -> any 22 (msg:"TEST SSH SYN"; flags:S; sid:1000001; rev:1;)
alert http any any -> any any (msg:"TEST HTTP GET"; http.method; content:"GET"; sid:1000002; rev:1;)
RULES

cleanup() {
    set +e
    for n in k1 t1 k2 t2 sensor; do
        ip netns pids "$n" 2>/dev/null | xargs -r kill 2>/dev/null
        ip netns del "$n" 2>/dev/null
    done
    ip link del vmbr1001 2>/dev/null
    ip link del vmbr1002 2>/dev/null
}
trap cleanup EXIT
cleanup
set -e

ip netns add sensor
for b in 1001 1002; do
    ip link add "vmbr$b" type bridge
    ip link set "vmbr$b" up
    i="${b: -1}"
    for role in k t; do
        ns="$role$i"
        ip netns add "$ns"
        ip link add "${ns}h" type veth peer name eth0 netns "$ns"
        ip link set "${ns}h" master "vmbr$b" up
        addr=10.13.13.10; [[ "$role" == t ]] && addr=10.13.13.50
        ip -n "$ns" addr add "$addr/24" dev eth0
        ip -n "$ns" link set eth0 up
        ip -n "$ns" link set lo up
    done
    ip link add "s$b" type veth peer name "lab$b" netns sensor
    ip link set "s$b" master "vmbr$b" up
    ip -n sensor link set "lab$b" up
done

export SENSOR_PORT_1001=s1001 SENSOR_PORT_1002=s1002 DIREWOLF_LAB_MIRROR_CONF=/dev/null
bash "$S/direwolf-lab-mirror" --once
bash "$S/direwolf-lab-mirror" --show

export DW_SENSOR_ROOT="$R"
ip netns exec sensor python3 "$S/dw-sensor" setup --config-only
mkdir -p "$R/var/lib/dw-sensor/pcap/lab1001" "$R/var/lib/dw-sensor/pcap/lab1002"
ip netns exec sensor suricata -c "$R/etc/dw-sensor/suricata.yaml" --af-packet --pidfile "$R/run/dw-suricata.pid" -D >/dev/null 2>&1
for b in 1001 1002; do
    ip netns exec sensor tcpdump -i "lab$b" -n -s0 -U -Z root -G 600 -w "$R/var/lib/dw-sensor/pcap/lab$b/%s.pcap" >/dev/null 2>&1 &
done
sleep 12   # Suricata loads its rules

ip netns exec t1 python3 -m http.server 80 --bind 10.13.13.50 >/dev/null 2>&1 &
ip netns exec t2 python3 -m http.server 80 --bind 10.13.13.50 >/dev/null 2>&1 &
sleep 1
START=$(date +%s)
ip netns exec k1 python3 - <<'PY'
import socket, urllib.request
for port in range(1, 201):
    s = socket.socket(); s.settimeout(0.05)
    try:
        s.connect(("10.13.13.50", port))
    except OSError:
        pass
    s.close()
urllib.request.urlopen("http://10.13.13.50/").read()
PY
ip netns exec k2 python3 -c 'import urllib.request; urllib.request.urlopen("http://10.13.13.50/").read()'
END=$(date +%s)
echo "waiting 75 s for Suricata's flow timeouts..."
sleep 75

for b in 1001 1002; do
    ip netns exec sensor python3 "$S/dw-sensor" events --iface "lab$b" --since $((START - 5)) --until $((END + 5)) --out "ev$b" >/dev/null
    ip netns exec sensor python3 "$S/dw-sensor" capture --iface "lab$b" --since $((START - 5)) --until $((END + 5)) --out "cap$b" >/dev/null
done

python3 - "$R/var/lib/dw-sensor/out" <<'PY'
import base64, json, os, struct, sys
out = sys.argv[1]
def manifest(name):
    with open(os.path.join(out, name + ".json")) as f:
        return json.load(f)
def frames(name):
    data = base64.b64decode(b"".join(open(os.path.join(out, p), "rb").read() for p in manifest(name)["parts"]))
    off, found = 24, []
    while off < len(data):
        _, _, cap, _ = struct.unpack_from("<IIII", data, off); off += 16
        found.append(data[off:off + cap]); off += cap
    return found
one, two = manifest("ev1001"), manifest("ev1002")
problems = []
if one["flows"] < 200: problems.append(f"lab 1 should have 200+ flows, has {one['flows']}")
if one["alerts"] < 2: problems.append(f"lab 1 should have the SSH and HTTP alerts, has {one['alerts']}")
if two["flows"] != 1: problems.append(f"lab 2 should have exactly 1 flow, has {two['flows']}")
if two["alerts"] != 1: problems.append(f"lab 2 should have exactly 1 alert, has {two['alerts']}")
for name in ("cap1001", "cap1002"):
    f = frames(name)
    if len(f) != len(set(f)): problems.append(f"{name} has copied packets ({len(f)} frames, {len(set(f))} different)")
    if not f: problems.append(f"{name} is empty")
print(f"lab 1: {one['flows']} flows, {one['alerts']} alerts; lab 2: {two['flows']} flow, {two['alerts']} alert")
if problems:
    print("FAIL:\n  " + "\n  ".join(problems)); sys.exit(1)
print("PASS: each lab's traffic is on its own card, no copies")
PY
rm -rf "$R"
