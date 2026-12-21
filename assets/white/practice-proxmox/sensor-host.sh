#!/usr/bin/env bash
# sensor-host.sh - get a practice Proxmox server ready for the lab sensor. Run it as root ON the server, once.
#
#   bash sensor-host.sh            test mode: shows what it would do, changes nothing
#   bash sensor-host.sh --go       installs and starts the traffic copy (direwolf-lab-mirror)
#   bash sensor-host.sh --check    shows whether it runs, and which lab ports are copied now
#   bash sensor-host.sh --remove --go   stops it and removes every copy rule
#
# Options: --sensor-vmid N (default 8999), --first N (first lab bridge, default 1001), --count N (default 20).
#
# Why this is a host step: Proxmox has no "port mirror" setting, and its API cannot add one. So a small
# service on the server copies every lab VM's traffic to the sensor VM's card on the same bridge (tc mirred).
# It only reads and adds rules on the lab bridges vmbr1001.., nothing else. ForgeRange makes and starts the
# sensor VM itself (from the practice-sensor template, build-templates.sh --only sensor).
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

GO=0; MODE="install"; SENSOR_VMID=8999; FIRST=1001; COUNT=20
HERE="$(cd "$(dirname "$0")" && pwd)"
BIN=/usr/local/sbin/direwolf-lab-mirror
CONF=/etc/default/direwolf-lab-mirror
UNIT=/etc/systemd/system/direwolf-lab-mirror.service

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)          GO=1 ;;
        --check)       MODE="check" ;;
        --remove)      MODE="remove" ;;
        --sensor-vmid) SENSOR_VMID="${2:-}"; shift ;;
        --first)       FIRST="${2:-}"; shift ;;
        --count)       COUNT="${2:-}"; shift ;;
        -h|--help)     sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
run()  { if (( GO )); then printf '   + %s\n' "$*"; "$@"; else printf '   would run: %s\n' "$*"; fi; }

for n in "$SENSOR_VMID" "$FIRST" "$COUNT"; do [[ "$n" =~ ^[0-9]+$ ]] || die "Numbers only: $n"; done
(( EUID == 0 )) || die "Run this as root (the Proxmox web Shell logs you in as root)."
command -v tc >/dev/null || die "No tc command (package iproute2)."
command -v bridge >/dev/null || die "No bridge command (package iproute2)."

if [[ "$MODE" == "check" ]]; then
    say "direwolf-lab-mirror on $(hostname -s)"
    systemctl is-active direwolf-lab-mirror.service || true
    [[ -x "$BIN" ]] && "$BIN" --show || echo "   not installed"
    exit 0
fi

if [[ "$MODE" == "remove" ]]; then
    say "Removing direwolf-lab-mirror"
    run systemctl disable --now direwolf-lab-mirror.service
    if [[ -x "$BIN" ]]; then run "$BIN" --off; fi
    run rm -f "$BIN" "$CONF" "$UNIT"
    run systemctl daemon-reload
    (( GO )) || echo "   Nothing changed. Run again with --go."
    exit 0
fi

(( GO )) && say "Installing the lab traffic copy on $(hostname -s)" \
         || say "TEST MODE: nothing changes. Run again with --go to do it."
[[ -f "$HERE/sensor/direwolf-lab-mirror" ]] || die "Missing $HERE/sensor/direwolf-lab-mirror."
ok "sensor VM $SENSOR_VMID, lab bridges vmbr$FIRST to vmbr$((FIRST + COUNT - 1))"
run install -m 0755 "$HERE/sensor/direwolf-lab-mirror" "$BIN"
if (( GO )); then
    cat > "$CONF" <<CONF
# direwolf-lab-mirror settings (sensor-host.sh). The sensor VM's card i sits on bridge FIRST+i.
SENSOR_VMID=$SENSOR_VMID
FIRST=$FIRST
COUNT=$COUNT
CONF
    cat > "$UNIT" <<UNIT
# Copies every Practice lab VM's traffic to the lab sensor VM (range assets/white/practice-proxmox).
[Unit]
Description=Copy Practice lab traffic to the lab sensor
After=network-online.target pve-guests.service

[Service]
ExecStart=$BIN
ExecStopPost=$BIN --off
Restart=always
RestartSec=5
Nice=10

[Install]
WantedBy=multi-user.target
UNIT
    printf '   + wrote %s and %s\n' "$CONF" "$UNIT"
else
    printf '   would write: %s (SENSOR_VMID=%s FIRST=%s COUNT=%s)\n' "$CONF" "$SENSOR_VMID" "$FIRST" "$COUNT"
    printf '   would write: %s\n' "$UNIT"
fi
run systemctl daemon-reload
run systemctl enable --now direwolf-lab-mirror.service

say "Done."
if (( GO )); then
    echo "   Check any time:  bash sensor-host.sh --check"
    echo "   ForgeRange starts the sensor VM ($SENSOR_VMID) once the practice-sensor template is on this server."
else
    echo "   Nothing changed. Run:  bash sensor-host.sh --go"
fi
