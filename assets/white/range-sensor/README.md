# Range sensor

The range's own network sensor. It watches everything that crosses the core between the team seats and
the rest of the range (red, the service checker, grey), raises IDS alerts, counts the traffic per minute,
and keeps a rolling capture. ForgeRange reads it to show a **timeline per team** during an event, and the
white cell can link an alert to a team's incident report as proof.

It only listens. Nobody on the range can see it or reach it from the capture side.

| Piece | What it does |
|---|---|
| Core SPAN session | Copies both edge uplinks (Fa1/0/47 EDGE-1, Fa1/0/48 EDGE-2) to one free port. [`network/devices/core/CHANGE-range-sensor-span.txt`](../../../network/devices/core/CHANGE-range-sensor-span.txt) |
| Capture card | Plugged into that port. No address, IPv6 off, promiscuous. |
| Suricata | Alerts to `/var/log/range-sensor/alerts.json` (kept 30 days), flows to `flows.json` (counted, then thrown away each hour). |
| tcpdump | A new capture file every 10 minutes in `/var/lib/range-sensor/pcap/`, kept 3 days (sooner if the disk fills). |
| `range-sensor` | The API on 8443 for ForgeRange, the per-minute traffic counter, rotate and clean. |

What it can't see: traffic inside a team, behind its firewall. That is where blue's own logging belongs.
Team traffic shows up under the team's **seat network** (192.168.1XX or 2XX), because the firewall
translates the inside addresses.

## Where it runs

Ubuntu 24.04 with two network cards, 2 cores, 4 GB, and 100 GB or more for captures:

- **A VM on pve5.** Give pve5 a bridge on a free physical port that goes to the SPAN port, with no
  address and no learning, so every frame reaches the VM. In `/etc/network/interfaces` on pve5
  (`enoX` = the free port):
  ```
  auto vmbr9
  iface vmbr9 inet manual
      bridge-ports enoX
      bridge-stp off
      bridge-fd 0
      bridge-ageing 0
  ```
  `ifreload -a`, then give the VM two cards: `vmbr1` tag 120 (WHITECELL) and `vmbr9` (no tag).
- **Or a spare box** (an OptiPlex): one card on a WHITECELL port, one on the SPAN port.

Address: `172.16.12.70` on WHITECELL (gateway `172.16.12.254`). ForgeRange (`172.16.12.20`) is on the
same network, so no ACL change is needed.

## Install

1. Core: paste [`CHANGE-range-sensor-span.txt`](../../../network/devices/core/CHANGE-range-sensor-span.txt)
   with your free port in place of `<SPAN_PORT>`. Cable that port to the sensor's capture card.
2. Rules: the range has no internet. On a computer that has, download
   <https://rules.emergingthreats.net/open/suricata-7.0.3/emerging.rules.tar.gz> and copy it to the box
   (`/root/emerging.rules.tar.gz`), the same file as the Practice sensor uses.
3. On the box, get this folder:
   ```
   git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
   cd range && git sparse-checkout set assets/white/range-sensor
   cd assets/white/range-sensor
   ```
   Find the capture card's name with `ip -br link` (the one with no address) and set `CAPTURE_IF` in
   `range-sensor.conf` if it isn't `ens19`.
4. `sudo bash install.sh --rules /root/emerging.rules.tar.gz` (test), then the same with `--go`.
5. HTTPS: get a certificate for `172.16.12.70` (and `sensor.lab` if you register the name) from `ca.lab`
   (`install.sh --issue ... --san 172.16.12.70 --go` on the CA box). Put it in
   `/etc/range-sensor/tls/sensor.crt` and `sensor.key`, then `sudo systemctl restart range-sensor-api`.
6. A token for ForgeRange (shown once): `sudo range-sensor token add forgerange`.
   On the ForgeRange server, in `/opt/forgerange/.env`:
   ```
   FORGERANGE_RANGE_SENSOR_URL=https://172.16.12.70:8443
   FORGERANGE_RANGE_SENSOR_TOKEN=rs_...
   FORGERANGE_RANGE_SENSOR_CA=/etc/forgerange/range-ca.crt
   ```
   then `sudo systemctl restart forgerange`. Never put the token in a file in git.
7. `sudo bash install.sh --check`: services up, the capture card sees traffic and has no address, rules
   loaded, the API answers.

**New rules:** download again, `sudo bash install.sh --rules FILE --go`.

## API

Every call but health needs `Authorization: Bearer rs_...` (scope `read`). Times are seconds since 1970.
`net` may be given more than once; without it, everything.

| Call | Answer |
|---|---|
| `GET /v1/health` | `{"ok": true, "service": "range-sensor", "version"}` (no token) |
| `GET /v1/status` | the sensor's clock (`now`), Suricata running, rule count, capture card counters, disk |
| `GET /v1/alerts?since=T&until=T&net=CIDR` | `{"alerts": [{ts, sid, sig, cat, sev, src, sport, dst, dport, proto}], "more"}` (at most 20,000) |
| `GET /v1/traffic?since=T&until=T&net=CIDR` | `{"traffic": [{t, src, dst, flows, bytes, pkts}]}`: per minute, per /24 pair |
| `GET /v1/capture?since=T&until=T&net=CIDR&max_mb=50` | a `.pcap` of the packets to or from those networks (at most 200 MB) |

## Tests

- `python3 -m unittest discover -s tests -v`: alerts by network and time, counting across a rotation,
  the capture cut, the token check. No root.
- `sudo bash tests/netns-e2e.sh`: a pretend red host and two pretend teams on one wire, with real
  Suricata and tcpdump. Red's ping to team 3 must show up for team 3 only.

## Undo

```
sudo systemctl disable --now range-sensor-api range-capture range-suricata range-sensor-setup range-sensor-clean.timer
sudo rm -rf /opt/range-sensor /etc/systemd/system/range-sensor* /etc/systemd/system/range-suricata.service \
    /etc/systemd/system/range-capture.service /usr/local/bin/range-sensor
```
Alerts, counts and captures stay in `/var/lib/range-sensor` and `/var/log/range-sensor` until you delete
them. On the core: the Undo lines at the end of the CHANGE file.
