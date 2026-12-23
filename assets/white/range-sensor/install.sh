#!/usr/bin/env bash
# install.sh - the range sensor: Suricata and a rolling capture on the core's SPAN copy, with an HTTPS API
# for ForgeRange. Ubuntu 24.04, a VM (or small box) with two network cards: one on WHITECELL, one on the
# SPAN port with no address.
#
#   sudo bash install.sh --rules /root/emerging.rules.tar.gz            test mode: shows what it would do
#   sudo bash install.sh --rules /root/emerging.rules.tar.gz --go       does it (or updates after a git pull)
#   sudo bash install.sh --go                                           update without new rules
#   sudo bash install.sh --check                                        is it listening, and seeing traffic?
#
# Safe to run again. Your settings, tokens, alerts and captures are never touched.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPT="/opt/range-sensor"
ETC="/etc/range-sensor"
STATE="/var/lib/range-sensor"
BACKUP_DIR="/var/backups/range-sensor/$(date +%Y%m%d-%H%M%S)"

GO=0; CHECK=0; RULES=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)    GO=1 ;;
        --check) CHECK=1 ;;
        --rules) RULES="${2:-}"; shift ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
run()  { if (( GO )); then printf '   + %s\n' "$*"; "$@"; else printf '   would run: %s\n' "$*"; fi; }

# Copy a file into place (backs up a changed one). $1 source, $2 destination, $3 mode
put() {
    local src="$1" dest="$2" mode="$3"
    if [[ -f "$dest" ]] && cmp -s "$src" "$dest"; then printf '   unchanged: %s\n' "$dest"; return; fi
    if (( GO )); then
        if [[ -f "$dest" ]]; then mkdir -p "$BACKUP_DIR$(dirname "$dest")"; cp -p "$dest" "$BACKUP_DIR$dest"; fi
        install -D -m "$mode" "$src" "$dest"
        printf '   installed: %s\n' "$dest"
    else
        printf '   would install: %s\n' "$dest"
    fi
}

[[ -f "$HERE/range_sensor.py" ]] || die "Run this from the range sensor folder (assets/white/range-sensor)."
[[ $EUID -eq 0 ]] || die "Run with sudo."
CONF_SRC="$HERE/range-sensor.conf"
[[ -f "$ETC/range-sensor.conf" ]] && CONF_SRC="$ETC/range-sensor.conf"
# shellcheck source=range-sensor.conf
source "$CONF_SRC"

if (( CHECK )); then
    fails=0
    say "Range sensor on $(hostname)"
    for unit in range-sensor-setup range-suricata range-capture range-sensor-api range-sensor-clean.timer; do
        state="$(systemctl is-active "$unit" 2>/dev/null || true)"
        if [[ "$state" == "active" ]]; then echo "   ok    $unit"; else echo "   FAIL  $unit is $state"; fails=$((fails + 1)); fi
    done
    if [[ -d "/sys/class/net/$CAPTURE_IF" ]]; then
        a="$(cat "/sys/class/net/$CAPTURE_IF/statistics/rx_packets")"; sleep 5
        b="$(cat "/sys/class/net/$CAPTURE_IF/statistics/rx_packets")"
        if (( b > a )); then echo "   ok    $CAPTURE_IF sees traffic ($((b - a)) packets in 5 s)"
        else echo "   FAIL  $CAPTURE_IF saw no packets in 5 s: is the SPAN session on, and the cable in?"; fails=$((fails + 1)); fi
        if ip -o addr show dev "$CAPTURE_IF" | grep -q inet; then
            echo "   FAIL  $CAPTURE_IF has an address: it must only listen"; fails=$((fails + 1))
        else echo "   ok    $CAPTURE_IF has no address"; fi
    else
        echo "   FAIL  no card $CAPTURE_IF (CAPTURE_IF in $ETC/range-sensor.conf)"; fails=$((fails + 1))
    fi
    rules="$(cat "$ETC"/rules/*.rules 2>/dev/null | grep -c '^alert' || true)"
    if (( rules > 0 )); then echo "   ok    $rules rules"; else echo "   FAIL  no rules: install.sh --rules FILE --go"; fails=$((fails + 1)); fi
    for scheme in https http; do
        code="$(curl -sk -o /dev/null -w '%{http_code}' "$scheme://127.0.0.1:$API_PORT/v1/status" || true)"
        [[ "$code" == "000" ]] && continue
        if [[ "$code" == "401" ]]; then echo "   ok    $scheme API answers (and wants a token)"; else echo "   FAIL  the API answered $code"; fails=$((fails + 1)); fi
        [[ "$scheme" == "http" ]] && warn "No certificate yet: the API is plain HTTP (README step 5)."
        break
    done
    if (( fails )); then echo; echo "$fails problem(s)."; exit 1; fi
    echo; echo "All good."
    exit 0
fi

(( GO )) || { echo "TEST MODE: nothing is changed. Add --go to do it."; }

say "1. Packages (Suricata, tcpdump; from mirror.lab on the range)"
missing=()
for pkg in suricata tcpdump python3 curl; do dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg"); done
if (( ${#missing[@]} )); then
    run apt-get update
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}"
else
    echo "   all installed"
fi
# Ubuntu's own suricata service would listen on the wrong card with the wrong config.
if systemctl is-enabled suricata >/dev/null 2>&1; then
    run systemctl disable --now suricata
fi

say "2. Program and settings"
run install -d -m 755 "$OPT" "$ETC" "$ETC/rules"
run install -d -m 750 "$ETC/tls"
run install -d -m 750 "$STATE" "$STATE/pcap" "$STATE/traffic" /var/log/range-sensor
put "$HERE/range_sensor.py" "$OPT/range_sensor.py" 755
put "$HERE/suricata.yaml.in" "$ETC/suricata.yaml.in" 644
if [[ -f "$ETC/range-sensor.conf" ]]; then
    echo "   keeping your $ETC/range-sensor.conf (compare with $HERE/range-sensor.conf after a git pull)"
else
    put "$HERE/range-sensor.conf" "$ETC/range-sensor.conf" 640
fi
tmpd="$(mktemp -d)"; trap 'rm -rf "$tmpd"' EXIT
printf '#!/bin/sh\nexec python3 %s "$@"\n' "$OPT/range_sensor.py" > "$tmpd/range-sensor"
put "$tmpd/range-sensor" /usr/local/bin/range-sensor 755
[[ -d "/sys/class/net/$CAPTURE_IF" ]] || warn "No card $CAPTURE_IF here yet. Set CAPTURE_IF in $ETC/range-sensor.conf (ip -br link)."

say "3. IDS rules"
if [[ -n "$RULES" ]]; then
    [[ -f "$RULES" ]] || die "No file $RULES"
    run rm -rf "$tmpd/rules"
    run mkdir -p "$tmpd/rules"
    run tar -xzf "$RULES" -C "$tmpd/rules"
    # The ET Open file unpacks to rules/*.rules.
    if (( GO )); then
        find "$ETC/rules" -name '*.rules' -delete
        cp "$tmpd/rules/rules/"*.rules "$ETC/rules/"
        echo "   $(cat "$ETC"/rules/*.rules | grep -c '^alert' || true) rules from $RULES"
    fi
elif ls "$ETC"/rules/*.rules >/dev/null 2>&1; then
    echo "   keeping the rules in $ETC/rules"
else
    warn "No --rules: the sensor will count traffic and capture it, but raise no IDS alerts."
fi

say "4. Services"
for unit in "$HERE"/units/*; do put "$unit" "/etc/systemd/system/$(basename "$unit")" 644; done
run systemctl daemon-reload
run systemctl enable range-sensor-setup.service range-suricata.service range-capture.service \
    range-sensor-api.service range-sensor-clean.timer
run systemctl restart range-sensor-setup.service
run systemctl restart range-suricata.service range-capture.service range-sensor-api.service
run systemctl start range-sensor-clean.timer

say "Done"
if (( GO )); then
    echo "   Check:       sudo bash install.sh --check"
    echo "   ForgeRange:  sudo range-sensor token add forgerange   (shown once)"
fi
