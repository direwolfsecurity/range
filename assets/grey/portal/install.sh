#!/usr/bin/env bash
# install.sh - Dire Wolf range player portal (portal.lab): one page that links to every
# site a player needs on the range (ca.lab, mirror.lab, nic.lab, whois.lab, geoip.lab, maps.lab ...).
# A plain web page on nginx, no internet, no Docker. It can share a grey server that already
# runs nginx (the connectivity-check server, check.lab, is the usual home) or have its own.
#
# Usage (run from this folder, on Ubuntu 24.04, a VM or a Proxmox container):
#   sudo bash install.sh                 test mode: shows what it would do, changes nothing
#   sudo bash install.sh --go            does it (or updates after a git pull or a links.conf change)
#   sudo bash install.sh --check         the page, its name in the range DNS, and every link from here
#   sudo bash install.sh --registrar     prints the commands to run on the root primary (README step 3)
#
# Other options: --ip ADDRESS (this server's address, if it guesses wrong)
#
# Safe to run again. Files it replaces are first copied to /var/backups/direwolf-portal/.
# It only adds its own nginx site (direwolf-portal) and never changes another one.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTINGS="$HERE/portal.conf"
LINKS="$HERE/links.conf"

NGINX_SITE="/etc/nginx/sites-available/direwolf-portal"
NGINX_LINK="/etc/nginx/sites-enabled/direwolf-portal"
BACKUP_DIR="/var/backups/direwolf-portal/$(date +%Y%m%d-%H%M%S)"
RESOLVER="172.16.11.10"

GO=0
CHECK=0
REGISTRAR=0
OPT_IP=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)        GO=1 ;;
        --check)     CHECK=1 ;;
        --registrar) REGISTRAR=1 ;;
        --ip)        OPT_IP="${2:-}"; shift ;;
        -h|--help)   sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }

# Run a command, or only print it in test mode.
run() {
    if (( GO )); then
        printf '   + %s\n' "$*"
        "$@"
    else
        printf '   would run: %s\n' "$*"
    fi
}

# Copy a file into place. $1 = source, $2 = destination, $3 = mode.
# Skips it if unchanged; backs up the old copy if it differs. Sets CHANGED=1 when it installs.
CHANGED=0
put() {
    local src="$1" dest="$2" mode="$3"
    if [[ -f "$dest" ]] && cmp -s "$src" "$dest"; then
        printf '   unchanged: %s\n' "$dest"
        return
    fi
    CHANGED=1
    if (( GO )); then
        if [[ -f "$dest" ]]; then
            mkdir -p "$BACKUP_DIR$(dirname "$dest")"
            cp -p "$dest" "$BACKUP_DIR$dest"
        fi
        install -D -m "$mode" -o root -g root "$src" "$dest"
        printf '   installed: %s\n' "$dest"
    else
        printf '   would install: %s\n' "$dest"
    fi
}

# ---- Settings ----
[[ -f "$SETTINGS" ]] || die "Missing portal.conf. Run this from the repo folder (assets/grey/portal)."
[[ -f "$LINKS" ]] || die "Missing links.conf. Run this from the repo folder (assets/grey/portal)."
# shellcheck source=portal.conf
source "$SETTINGS"
: "${SERVER_NAME:?SERVER_NAME is not set in portal.conf}"
: "${WEB_DIR:?WEB_DIR is not set in portal.conf}"
ALIASES="${ALIASES:-}"
TITLE="${TITLE:-Range portal}"
FORGERANGE_URL="${FORGERANGE_URL:-}"
NAMES="$SERVER_NAME"
for alias in $ALIASES; do NAMES="$NAMES $alias"; done

SERVER_IP="$OPT_IP"
if [[ -z "$SERVER_IP" ]]; then
    SERVER_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}' | head -n1)"
fi
if [[ -z "$SERVER_IP" ]]; then
    SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
fi
[[ -n "$SERVER_IP" ]] || die "Can't tell this server's address. Use --ip ADDRESS."

# ---- --registrar: the commands for the root primary ----
if (( REGISTRAR )); then
    say "Run these on the root primary (root-a)."
    echo "   sudo -u www-data php /opt/registrar/cli.php add-a $SERVER_NAME $SERVER_IP"
    for alias in $ALIASES; do
        echo "   sudo -u www-data php /opt/registrar/cli.php add-a $alias $SERVER_IP"
    done
    echo "   sudo registrar-apply"
    echo
    echo "   If a name is already taken (add-a says so), move it here first:"
    echo "   sudo -u www-data php /opt/registrar/cli.php del $SERVER_NAME"
    echo
    echo "   Then on greyctl (WHITECELL), re-save zero so a reset keeps the name."
    exit 0
fi

# ---- --check ----
if (( CHECK )); then
    fails=0
    say "Web server"
    printf '   %-22s %s\n' "nginx.service" "$(systemctl is-active nginx.service 2>/dev/null || true)"
    code="$(curl -s --noproxy '*' --max-time 5 -o /dev/null -w '%{http_code}' -H "Host: $SERVER_NAME" "http://127.0.0.1/")"
    if [[ "$code" == "200" ]] && curl -s --noproxy '*' --max-time 5 -H "Host: $SERVER_NAME" "http://127.0.0.1/" | grep -q "data-check"; then
        echo "   ok    http://$SERVER_NAME/ (the portal page)"
    else
        echo "   FAIL  http://$SERVER_NAME/ answered $code, or not with the portal page"; fails=$((fails + 1))
    fi

    if [[ -n "${CHECKER_URL:-}" ]]; then
        say "Range status strip"
        if curl -fsS --noproxy '*' --max-time 10 --cacert "$CHECKER_CA" "$CHECKER_URL/v1/public" -o /dev/null; then
            echo "   ok    the checker answers $CHECKER_URL/v1/public"
        else
            echo "   FAIL  no answer from $CHECKER_URL/v1/public (core line: network/devices/core/CHANGE-checker-public.txt)"; fails=$((fails + 1))
        fi
        if [[ -n "$(find "$WEB_DIR/status/status.json" -mmin -3 2>/dev/null)" ]]; then
            echo "   ok    status.json is fresh"
        else
            echo "   FAIL  status.json is missing or older than 3 minutes (systemctl status direwolf-portal-status)"; fails=$((fails + 1))
        fi
    fi

    say "Range DNS ($RESOLVER)"
    for name in $SERVER_NAME $ALIASES; do
        got="$(dig +short +time=2 +tries=1 @"$RESOLVER" "$name" A 2>/dev/null | tail -n1 || true)"
        if [[ "$got" == "$SERVER_IP" ]]; then
            echo "   ok    $name -> $got"
        elif [[ -z "$got" ]]; then
            echo "   FAIL  $name has no address yet. Run: sudo bash install.sh --registrar"; fails=$((fails + 1))
        else
            echo "   FAIL  $name -> $got, want $SERVER_IP"; fails=$((fails + 1))
        fi
    done

    say "Every link on the page, from this server"
    echo "   (A player's browser checks them again from the player's own network.)"
    while IFS='|' read -r _group name address _text; do
        address="$(echo "$address" | xargs)"
        name="$(echo "$name" | xargs)"
        [[ "$address" == http://* || "$address" == https://* ]] || continue
        code="$(curl -s --max-time 5 -o /dev/null -w '%{http_code}' "$address" || true)"
        if [[ "$code" =~ ^[23] ]]; then
            echo "   ok    $address ($code)  $name"
        else
            echo "   WARN  $address (${code:-no answer})  $name"
        fi
    done < <(grep -v '^[[:space:]]*#' "$LINKS" | grep '|')

    echo
    if (( fails )); then echo "   $fails check(s) failed."; exit 1; fi
    echo "   All portal checks passed."
    exit 0
fi

(( GO )) || say "TEST MODE: nothing will change. Add --go to do it."
[[ $EUID -eq 0 ]] || (( ! GO )) || die "Run with sudo."

say "This server: $SERVER_IP, names: $NAMES"

# ---- 1. nginx and python3 ----
say "1. Packages"
need=()
command -v nginx >/dev/null 2>&1 || need+=(nginx)
command -v python3 >/dev/null 2>&1 || need+=(python3)
command -v dig >/dev/null 2>&1 || need+=(bind9-dnsutils)
command -v curl >/dev/null 2>&1 || need+=(curl)
if (( ${#need[@]} )); then
    run apt-get update
    run apt-get install -y "${need[@]}"
else
    echo "   nginx, python3, dig and curl are already here."
fi

# ---- 2. The page ----
say "2. The page (from links.conf)"
tmpd="$(mktemp -d)"
trap 'rm -rf "$tmpd"' EXIT
status_flag=()
[[ -n "${CHECKER_URL:-}" ]] && status_flag=(--status)
python3 -I "$HERE/make-page.py" "$LINKS" "$tmpd/index.html" --title "$TITLE" --forgerange "$FORGERANGE_URL" "${status_flag[@]}"
echo "   $(grep -c 'class="card' "$tmpd/index.html") entries"
put "$tmpd/index.html" "$WEB_DIR/index.html" 644

# ---- 3. The nginx site ----
say "3. nginx site for $SERVER_NAME"
cat > "$tmpd/nginx" <<EOF
# Made by the Dire Wolf portal install.sh (assets/grey/portal). Edit portal.conf / links.conf and re-run instead.
# Only answers for the portal's own names; every other name keeps going to this server's other sites.
server {
    listen 80;
    server_name $NAMES;
    root $WEB_DIR;
    add_header Cache-Control "no-cache";
    location / { try_files \$uri /index.html; }
}
EOF
WEB_CHANGED=0
CHANGED=0
put "$tmpd/nginx" "$NGINX_SITE" 644
(( CHANGED )) && WEB_CHANGED=1
if [[ ! -L "$NGINX_LINK" ]]; then
    run ln -s "$NGINX_SITE" "$NGINX_LINK"
    WEB_CHANGED=1
fi

if (( GO )); then
    nginx -t
    run systemctl enable nginx.service
    if (( WEB_CHANGED )) || ! systemctl is-active -q nginx.service; then
        if systemctl is-active -q nginx.service; then
            run systemctl reload nginx.service
        else
            run systemctl restart nginx.service
        fi
    fi
fi

# ---- 4. The Range status strip (from the service checker) ----
say "4. Range status strip"
STATUS_DIR="$WEB_DIR/status"
STATUS_UNIT="/etc/systemd/system/direwolf-portal-status.service"
STATUS_TIMER="/etc/systemd/system/direwolf-portal-status.timer"
if [[ -z "${CHECKER_URL:-}" ]]; then
    echo "   off (CHECKER_URL is empty in portal.conf)"
else
    run install -d -m 755 -o www-data -g www-data "$STATUS_DIR"
    run install -d -m 755 "$(dirname "$CHECKER_CA")"
    if [[ ! -s "$CHECKER_CA" ]]; then
        run curl -fsS --max-time 10 -o "$CHECKER_CA" "$CA_ROOT_URL"
    else
        echo "   range CA root already in $CHECKER_CA"
    fi
    cat > "$tmpd/status.service" <<UNIT
# Made by the Dire Wolf portal install.sh. Fetches the checker's public status for the page.
# GET /v1/public needs no token and shows only up or down for the public range services.
[Unit]
Description=Range status for portal.lab (from the service checker)
[Service]
Type=oneshot
User=www-data
ExecStart=/bin/sh -c 'curl -fsS --noproxy "*" --max-time 15 --cacert "$CHECKER_CA" "$CHECKER_URL/v1/public" -o "$STATUS_DIR/status.json.tmp" && mv "$STATUS_DIR/status.json.tmp" "$STATUS_DIR/status.json"'
UNIT
    cat > "$tmpd/status.timer" <<UNIT
[Unit]
Description=Range status for portal.lab, every minute
[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s
[Install]
WantedBy=timers.target
UNIT
    put "$tmpd/status.service" "$STATUS_UNIT" 644
    put "$tmpd/status.timer" "$STATUS_TIMER" 644
    if (( GO )); then
        run systemctl daemon-reload
        run systemctl enable --now direwolf-portal-status.timer
        run systemctl start direwolf-portal-status.service || warn "The checker didn't answer. Is the core line in? (range repo network/devices/core/CHANGE-checker-public.txt)"
    fi
fi

say "Next"
echo "   - On the root primary, register the name: sudo bash install.sh --registrar (prints the commands)."
echo "   - Then: sudo bash install.sh --check"
echo "   - Players open http://$SERVER_NAME/"
