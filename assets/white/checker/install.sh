#!/usr/bin/env bash
# install.sh - the range service checker: scores every team's services in rounds, at four levels
# (ping, handshake, health, integrity). Ubuntu 24.04, a VM or a Proxmox container on WHITECELL.
#
#   sudo bash install.sh            test mode: shows what it would do, changes nothing
#   sudo bash install.sh --go       does it (or updates after a git pull), then checks
#   sudo bash install.sh --check    the API, the clock, and any missing plugins
#
#   sudo bash install.sh --agent --go   an inside-check agent for ONE team instead (a small container
#                                       on that team's Proxmox). Put the central checker's URL and the
#                                       team's agent token in /etc/checker/agent.conf first (README).
#
# Safe to run again. Your services, values, rounds, tokens and your own checks are never touched.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPT="/opt/checker"
ETC="/etc/checker"
BACKUP_DIR="/var/backups/direwolf-checker/$(date +%Y%m%d-%H%M%S)"

GO=0; CHECK=0; AGENT=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)    GO=1 ;;
        --check) CHECK=1 ;;
        --agent) AGENT=1 ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
run()  { if (( GO )); then printf '   + %s\n' "$*"; "$@"; else printf '   would run: %s\n' "$*"; fi; }

# Copy a file into place (backs up a changed one). $1 source, $2 destination, $3 mode, $4 owner:group
put() {
    local src="$1" dest="$2" mode="$3" owner="${4:-root:root}"
    if [[ -f "$dest" ]] && cmp -s "$src" "$dest"; then printf '   unchanged: %s\n' "$dest"; return; fi
    if (( GO )); then
        if [[ -f "$dest" ]]; then mkdir -p "$BACKUP_DIR$(dirname "$dest")"; cp -p "$dest" "$BACKUP_DIR$dest"; fi
        install -D -m "$mode" -o "${owner%:*}" -g "${owner#*:}" "$src" "$dest"
        printf '   installed: %s\n' "$dest"
    else
        printf '   would install: %s\n' "$dest"
    fi
}

[[ -f "$HERE/checker.conf" ]] || die "Run this from the checker folder (assets/white/checker)."
[[ -f "$HERE/../core-check/core-check.py" ]] || die "core-check is missing from this clone. In the range folder run: git sparse-checkout add assets/white/core-check"
# Settings come from the installed copy if there is one (it may hold your changes), else from here.
CONF_SRC="$HERE/checker.conf"
[[ -f "$ETC/checker.conf" ]] && CONF_SRC="$ETC/checker.conf"
# shellcheck source=checker.conf
source "$CONF_SRC"

IN_CONTAINER=""
virt="$(systemd-detect-virt --container 2>/dev/null || true)"
[[ -n "$virt" && "$virt" != "none" ]] && IN_CONTAINER="$virt"
case "${FIREWALL:-auto}" in
    yes|no) ;;
    auto) if [[ -n "$IN_CONTAINER" ]]; then FIREWALL="no"; else FIREWALL="yes"; fi ;;
    *) die "FIREWALL in checker.conf must be auto, yes or no (it is '$FIREWALL')." ;;
esac
(( AGENT )) && FIREWALL="no"   # an agent only talks out

UNIT_NAME="checker"; (( AGENT )) && UNIT_NAME="checker-agent"
UNIT="/etc/systemd/system/$UNIT_NAME.service"

check() {
    local fails=0
    say "Service"
    if systemctl is-active -q "$UNIT_NAME.service"; then echo "   ok    $UNIT_NAME is running"; else echo "   FAIL  $UNIT_NAME is not running"; fails=$((fails + 1)); fi
    if (( AGENT )); then
        journalctl -u checker-agent -n 5 --no-pager || true
    else
        local scheme="http"
        [[ -f "$TLS_CERT" && -f "$TLS_KEY" ]] && scheme="https"
        local code
        code="$(curl -sk --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 5 "$scheme://127.0.0.1:$API_PORT/v1/info" || true)"
        if [[ "$code" == "401" ]]; then echo "   ok    $scheme://$CHECKER_IP:$API_PORT/ answers (and wants a token)"; else echo "   FAIL  the API answered '$code', expected 401 without a token"; fails=$((fails + 1)); fi
        [[ "$scheme" == "http" ]] && warn "No certificate yet: the API is plain HTTP (README step 4)."
        for f in "$TLS_CERT" "$TLS_KEY"; do
            if [[ -f "$f" ]] && ! runuser -u checker -- test -r "$f"; then
                echo "   FAIL  the checker user can't read $f, so the API falls back to plain HTTP"
                echo "         fix: sudo chown root:checker $f && sudo chmod 640 $f && sudo systemctl restart $UNIT_NAME"
                fails=$((fails + 1))
            fi
        done
        say "checker status"
        checker status || fails=$((fails + 1))
    fi
    say "Result"
    if (( fails )); then echo "   $fails problem(s)"; return 1; fi
    echo "   all good"
}
if (( CHECK )); then check; exit $?; fi

if (( AGENT )); then say "Service checker AGENT (inside checks for one team)"; else say "Range service checker at $CHECKER_IP"; fi
(( GO )) || echo "   TEST MODE: nothing will change. Add --go to do it."
if (( GO )) && [[ $EUID -ne 0 ]]; then die "Run with sudo."; fi
. /etc/os-release
[[ "${ID:-}" == "ubuntu" || "${ID:-}" == "debian" ]] || warn "Written for Ubuntu 24.04. This is ${PRETTY_NAME:-unknown}."

tmpd="$(mktemp -d)"; trap 'rm -rf "$tmpd"' EXIT

say "1. Packages"
pkgs=(python3 iputils-ping curl sudo)
[[ "$FIREWALL" == "yes" ]] && pkgs+=(ufw)
[[ "${NAGIOS_PLUGINS:-no}" == "yes" ]] && pkgs+=(monitoring-plugins-basic monitoring-plugins-standard)
missing=()
for p in "${pkgs[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
if (( ${#missing[@]} )); then
    run apt-get update
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}"
else
    echo "   all installed"
fi

# The service runs with NoNewPrivileges, which turns off ping's own permission (cap_net_raw).
# Plain "ping sockets" need no permission once every group may use them. A container keeps
# this setting in its own network, so it changes nothing on the Proxmox host.
PING_SYSCTL="/etc/sysctl.d/60-checker-ping.conf"
if [[ "$(cat /proc/sys/net/ipv4/ping_group_range 2>/dev/null)" == $'0\t2147483647' ]]; then
    echo "   ping sockets: allowed"
else
    if (( GO )); then
        echo "net.ipv4.ping_group_range = 0 2147483647" > "$PING_SYSCTL"
        echo "   installed: $PING_SYSCTL"
    else
        echo "   would install: $PING_SYSCTL (lets the checker ping)"
    fi
    run sysctl -p "$PING_SYSCTL"
fi

say "2. The checker user and its folders"
if id checker >/dev/null 2>&1; then echo "   user checker exists"; else run useradd --system --home-dir "$STATE_DIR" --shell /usr/sbin/nologin checker; fi
run install -d -m 750 -o checker -g checker "$STATE_DIR" "$STATE_DIR/rounds"
run install -d -m 755 "$OPT" "$OPT/checks" "$OPT/plugins" "$OPT/examples/custom" "$OPT/range" "$OPT/lib"
run install -d -m 755 "$ETC" "$ETC/checks" "$ETC/plugins" "$ETC/range"
run install -d -m 750 -o root -g checker "$ETC/tls"
# The service runs as checker, so it must be able to read the cert and key.
for f in "$TLS_CERT" "$TLS_KEY"; do
    if [[ -f "$f" ]]; then
        run chown root:checker "$f"
        run chmod 640 "$f"
    fi
done

say "3. Program, our checks and plugins"
put "$HERE/checker.py" "$OPT/checker.py" 755
put "$HERE/checker_api.py" "$OPT/checker_api.py" 644
for f in "$HERE"/checks/*.json; do put "$f" "$OPT/checks/$(basename "$f")" 644; done
# The range's own service lists (grey, white, red). Yours in /etc/checker/range win, file by file.
for f in "$HERE"/range/*.json; do put "$f" "$OPT/range/$(basename "$f")" 644; done
# core-check's tests, used by the dw_core plugin for the grey and white servers.
put "$HERE/../core-check/core-check.py" "$OPT/lib/core_check.py" 644
for f in "$HERE"/plugins/*; do put "$f" "$OPT/plugins/$(basename "$f")" 755; done
put "$HERE/examples/services.json" "$OPT/examples/services.json" 644
put "$HERE/examples/custom/wiki.json" "$OPT/examples/custom/wiki.json" 644
put "$HERE/examples/custom/check_banner" "$OPT/examples/custom/check_banner" 755
if [[ -f "$ETC/checker.conf" ]]; then
    echo "   keeping your $ETC/checker.conf (compare with $HERE/checker.conf after a git pull)"
else
    put "$HERE/checker.conf" "$ETC/checker.conf" 640 root:checker
fi
cat > "$tmpd/checker" <<WRAP
#!/bin/sh
# checker: runs as the checker user, which owns the state folder.
export CHECKER_CONF="$ETC/checker.conf"
if [ "\$(id -un)" = checker ]; then exec python3 "$OPT/checker.py" "\$@"; fi
exec sudo -u checker CHECKER_CONF="$ETC/checker.conf" python3 "$OPT/checker.py" "\$@"
WRAP
put "$tmpd/checker" /usr/local/bin/checker 755

say "4. Service"
if (( AGENT )); then
    if [[ ! -f "$ETC/agent.conf" ]]; then
        cat > "$tmpd/agent.conf" <<'CONF'
# agent.conf - where this team's agent reports. Fill in both, then: sudo bash install.sh --agent --go
# On the central checker: checker token add agent-TEAM agent:TEAM   (shown once; paste it here)
CENTRAL="https://172.16.12.60:8443"
CHECKER_TOKEN=""
# The range CA certificate, so the agent trusts the checker's HTTPS.
CA="/etc/checker/range-ca.crt"
CONF
        put "$tmpd/agent.conf" "$ETC/agent.conf" 640 root:checker
        (( GO )) && warn "Fill in $ETC/agent.conf (CENTRAL, CHECKER_TOKEN), then run --agent --go again."
    fi
    cat > "$tmpd/unit" <<UNIT
[Unit]
Description=Service checker agent (inside checks for one team)
After=network-online.target
Wants=network-online.target

[Service]
User=checker
Group=checker
Environment=CHECKER_CONF=$ETC/checker.conf
EnvironmentFile=$ETC/agent.conf
ExecStart=/bin/sh -c 'exec /usr/bin/python3 $OPT/checker.py agent --central "\$CENTRAL" --ca "\$CA"'
Restart=always
RestartSec=10
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
else
    cat > "$tmpd/unit" <<UNIT
[Unit]
Description=Range service checker (API and round clock)
After=network-online.target
Wants=network-online.target

[Service]
User=checker
Group=checker
Environment=CHECKER_CONF=$ETC/checker.conf
ExecStart=/usr/bin/python3 $OPT/checker.py serve
Restart=on-failure
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=$STATE_DIR
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
fi
put "$tmpd/unit" "$UNIT" 644
if (( GO )); then
    if (( AGENT )) && ! grep -q '^CHECKER_TOKEN=".\+"' "$ETC/agent.conf"; then
        echo "   not starting the agent yet: no CHECKER_TOKEN in $ETC/agent.conf"
    else
        systemctl daemon-reload
        systemctl enable -q "$UNIT_NAME.service"
        systemctl restart "$UNIT_NAME.service"
        echo "   + $UNIT_NAME restarted"
    fi
else
    echo "   would enable and restart $UNIT_NAME"
fi

say "5. Firewall"
if [[ "$FIREWALL" == "yes" ]]; then
    for src in $API_ALLOW; do run ufw allow from "$src" to any port "$API_PORT" proto tcp comment "checker API"; done
    run ufw allow OpenSSH
    run ufw --force enable
else
    echo "   skipped (${IN_CONTAINER:+container $IN_CONTAINER, }FIREWALL=$FIREWALL)"
fi

if (( GO )); then
    sleep 2
    check || true
    if (( ! AGENT )); then
        echo
        echo "Next: a token for ForgeRange    sudo checker token add forgerange control"
        echo "      load the services          sudo checker services load FILE   (or ForgeRange pushes them)"
        echo "      try it                     sudo checker run   then   sudo checker board"
    fi
else
    echo
    echo "That was a test. Run again with --go to do it."
fi
