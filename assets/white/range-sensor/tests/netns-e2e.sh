#!/usr/bin/env bash
# netns-e2e.sh - the range sensor end to end, with no switch: a pretend "red" and two pretend
# "team" hosts in network namespaces on one bridge, and a listen-only card that gets a copy of
# everything (like the SPAN port). Real Suricata, real tcpdump, the real range_sensor.py.
# Checks: an alert for team 3 is found by team 3's network and not by team 4's; flows are counted
# per /24 pair; the capture for team 3 holds only team 3's packets.
#
#   sudo bash tests/netns-e2e.sh        (needs root, suricata, tcpdump, python3, iproute2)
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d)"
export RANGE_SENSOR_ROOT="$WORK"
export RANGE_SENSOR_SYS_NET=/sys/class/net
PIDS=()

cleanup() {
    set +e
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null; done
    for ns in rs-red rs-t3 rs-t4; do ip netns del "$ns" 2>/dev/null; done
    ip link del rs-br 2>/dev/null
    ip link del rs-span 2>/dev/null
    [[ -n "${KEEP:-}" ]] && echo "kept $WORK" || rm -rf "$WORK"
}
trap cleanup EXIT

ip link add rs-br type bridge
ip link set rs-br type bridge ageing_time 0      # floods everything, like a SPAN copy
ip link set rs-br up
add_host() {   # $1 namespace, $2 address
    ip netns add "$1"
    ip link add "$1-h" type veth peer name eth0 netns "$1"
    ip link set "$1-h" master rs-br up
    ip -n "$1" addr add "$2/16" dev eth0
    ip -n "$1" link set eth0 up
    ip -n "$1" link set lo up
    ip -n "$1" route add default dev eth0       # everyone on one wire: reach any address directly
}
add_host rs-red 172.16.13.10
add_host rs-t3 192.168.103.80
add_host rs-t4 192.168.104.80
ip link add rs-span type veth peer name rs-span-br
ip link set rs-span-br master rs-br up
ip link set rs-span up

mkdir -p "$WORK/etc/range-sensor/rules" "$WORK/var/log/range-sensor" "$WORK/var/lib/range-sensor/pcap" "$WORK/run"
echo 'alert icmp 172.16.13.0/24 any -> any any (msg:"TEST RED PING"; itype:8; sid:9000001; rev:1;)' \
    > "$WORK/etc/range-sensor/rules/test.rules"
cp "$HERE/suricata.yaml.in" "$WORK/etc/range-sensor/"
cat > "$WORK/etc/range-sensor/range-sensor.conf" <<EOF
CAPTURE_IF=rs-span
API_PORT=0
EOF
python3 "$HERE/range_sensor.py" setup >/dev/null

suricata -c "$WORK/etc/range-sensor/suricata.yaml" --af-packet --pidfile "$WORK/run/range-suricata.pid" \
    >"$WORK/suricata.out" 2>&1 &
PIDS+=($!)
tcpdump -i rs-span -n -s 0 -U -w "$WORK/var/lib/range-sensor/pcap/$(date +%s).pcap" >/dev/null 2>&1 &
PIDS+=($!)
for _ in $(seq 60); do grep -q "engine started" "$WORK/suricata.out" 2>/dev/null && break; sleep 1; done
sleep 2
start=$(date +%s)

# ping without the ping program (not every test box has it): ICMP echo from a raw socket.
icmp_ping() {   # $1 namespace, $2 address, $3 count
    ip netns exec "$1" python3 -c '
import socket, struct, sys, time
def csum(b):
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b)); s = (s >> 16) + (s & 0xffff); return ~(s + (s >> 16)) & 0xffff
sock = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
for seq in range(int(sys.argv[2])):
    body = struct.pack("!BBHHH", 8, 0, 0, 7, seq) + b"direwolf"
    body = body[:2] + struct.pack("!H", csum(body)) + body[4:]
    sock.sendto(body, (sys.argv[1], 0)); time.sleep(0.3)
' "$2" "$3"
}
icmp_ping rs-red 192.168.103.80 3
icmp_ping rs-t3 192.168.104.80 2      # team to team: no alert (not red)
sleep 2
# Suricata writes every open flow when it stops.
kill "${PIDS[0]}"
for _ in $(seq 30); do kill -0 "${PIDS[0]}" 2>/dev/null || break; sleep 1; done
end=$(( $(date +%s) + 1 ))

python3 - "$HERE" "$start" "$end" <<'PY'
import importlib.util, sys
here, start, end = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
spec = importlib.util.spec_from_file_location("rs", here + "/range_sensor.py")
rs = importlib.util.module_from_spec(spec); spec.loader.exec_module(rs)
t3, t4 = rs.parse_nets(["192.168.103.0/24"]), rs.parse_nets(["192.168.104.0/24"])
a3, _ = rs.select_alerts(start, end, t3)
red = [a for a in a3 if a["src"] == "172.16.13.10"]
assert red and all(a["sig"] == "TEST RED PING" for a in red), a3
a4, _ = rs.select_alerts(start, end, t4)
assert not [a for a in a4 if a["src"] == "172.16.13.10"], a4
rs.count_new_flows()
rows = rs.select_traffic(start, end, t3)
pairs = {(r["src"], r["dst"]) for r in rows}
assert ("172.16.13.0/24", "192.168.103.0/24") in pairs, rows
data, packets, _ = rs.cut_capture(start - 5, end, t3, 10_000_000)
assert packets >= 6, packets          # 3 red pings + replies (team 3 <-> 4 pings also touch team 3)
data4, packets4, _ = rs.cut_capture(start - 5, end, rs.parse_nets(["172.16.13.0/24"]), 10_000_000)
assert packets4 >= 6 and packets4 < packets + 1, (packets4, packets)
print(f"PASS: {len(red)} red alert(s) for team 3, none for team 4; {len(rows)} traffic row(s); "
      f"{packets} packets cut for team 3")
PY
