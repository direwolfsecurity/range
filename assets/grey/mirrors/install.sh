#!/usr/bin/env bash
# install.sh - Dire Wolf range package mirror (mirror.lab): Ubuntu, Debian, Kali, Raspberry Pi OS, PyPI.
#
# Ubuntu, Debian, Kali and Raspberry Pi OS boxes on the range run "apt update" and "apt install"
# with their normal, unchanged settings. check.lab answers the package server names
# (archive.ubuntu.com, deb.debian.org, http.kali.org, archive.raspberrypi.com ...) with this server's
# address, and this server hands out the real files. It keeps a copy of every file, so the second
# box (and every box when the red cable is pulled) gets the copy. The signatures pass through
# untouched: no keys change on any box. pip uses http://mirror.lab/pypi/simple/ (a pip.conf).
#
# Usage (run from this folder, on Ubuntu Server 24.04, a VM or a Proxmox container):
#   sudo bash install.sh                 test mode: shows what it would do, changes nothing
#   sudo bash install.sh --go            does it (safe to run again), then checks
#   sudo bash install.sh --check         services, Ubuntu's servers, a signed test download, DNS, disk
#   sudo bash install.sh --warm          fills the mirror now (WARM_RELEASES in mirror.conf); takes a while
#   sudo bash install.sh --registrar     prints the command for the root primary (registers mirror.lab)
#
# Other options:
#   --offline yes|no   yes = never ask the internet, hand out only what is here (CLOSED mode). Remembered.
#   --ip ADDRESS       this server's address, if it is not SERVER_IP in mirror.conf
#
# Safe to run again. Files it replaces are first copied to /var/backups/direwolf-mirror/.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTINGS="$HERE/mirror.conf"
WARM_LIST="$HERE/warm-packages.txt"
WARM_KALI_LIST="$HERE/warm-kali.txt"
WARM_PI_LIST="$HERE/warm-pi.txt"
TOOLS="$HERE/tools"

ETC_DIR="/etc/direwolf-mirror"
SAVED_FILE="$ETC_DIR/settings"
WEB_DIR="/var/www/direwolf-mirror"
NGINX_SITE="/etc/nginx/sites-available/direwolf-mirror"
NGINX_LINK="/etc/nginx/sites-enabled/direwolf-mirror"
UPSTREAMS_FILE="/etc/nginx/direwolf-mirror-upstreams.conf"
ACCESS_LOG="/var/log/nginx/mirror-access.log"
UNIT_DIR="/etc/systemd/system"
BACKUP_DIR="/var/backups/direwolf-mirror/$(date +%Y%m%d-%H%M%S)"
KEYRING="/usr/share/keyrings/ubuntu-archive-keyring.gpg"
DEBIAN_KEYRING="/usr/share/keyrings/debian-archive-keyring.gpg"

GO=0
CHECK=0
WARM=0
REGISTRAR=0
OPT_OFFLINE=""
OPT_IP=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)        GO=1 ;;
        --check)     CHECK=1 ;;
        --warm)      WARM=1 ;;
        --registrar) REGISTRAR=1 ;;
        --offline)   OPT_OFFLINE="${2:-}"; shift ;;
        --ip)        OPT_IP="${2:-}"; shift ;;
        -h|--help)   sed -n '2,22p' "$0"; exit 0 ;;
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
            printf '   backed up: %s\n' "$dest"
        fi
        install -D -m "$mode" "$src" "$dest"
        printf '   installed: %s\n' "$dest"
    else
        printf '   would install: %s\n' "$dest"
    fi
}

is_ipv4() { [[ "$1" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; }

# ---- Settings: mirror.conf, then what --offline saved on this server, then this run's options ----
[[ -f "$SETTINGS" ]]  || die "Missing mirror.conf. Run this from the repo folder (assets/grey/mirrors)."
for f in "$WARM_LIST" "$WARM_KALI_LIST" "$WARM_PI_LIST"; do
    [[ -f "$f" ]] || die "Missing $(basename "$f"). Run this from the repo folder (assets/grey/mirrors)."
done
# shellcheck source=mirror.conf
source "$SETTINGS"

if [[ -f "$SAVED_FILE" ]]; then
    saved="$(awk -F= '$1 == "OFFLINE" {print $2}' "$SAVED_FILE")"
    [[ -n "$saved" ]] && OFFLINE="$saved"
fi
[[ -n "$OPT_OFFLINE" ]] && OFFLINE="$OPT_OFFLINE"
[[ -n "$OPT_IP" ]] && SERVER_IP="$OPT_IP"

[[ "$OFFLINE" == "yes" || "$OFFLINE" == "no" ]] || die "OFFLINE must be yes or no (got '$OFFLINE')."
[[ "$WARM_NIGHTLY" == "yes" || "$WARM_NIGHTLY" == "no" ]] || die "WARM_NIGHTLY must be yes or no (got '$WARM_NIGHTLY')."
is_ipv4 "$SERVER_IP"    || die "SERVER_IP is not an IPv4 address: '$SERVER_IP'."
is_ipv4 "$UPSTREAM_DNS" || die "UPSTREAM_DNS is not an IPv4 address: '$UPSTREAM_DNS'."
[[ "$INDEX_MINUTES" =~ ^[0-9]+$ && "$INDEX_MINUTES" -ge 1 ]] || die "INDEX_MINUTES must be a whole number, 1 or more."
[[ "$CACHE_MAX" =~ ^[0-9]+[mgMG]$ ]] || die "CACHE_MAX must look like 170g or 500m (got '$CACHE_MAX')."
[[ "$CACHE_DIR" == /* && "$CACHE_DIR" != "/" ]] || die "CACHE_DIR must be a full path (got '$CACHE_DIR')."
[[ "$KALI_UPSTREAM" =~ ^[a-z0-9.-]+$ ]] || die "KALI_UPSTREAM must be a server name, like kali.download (got '$KALI_UPSTREAM')."
for word in $WARM_RELEASES $WARM_DEBIAN_RELEASES $WARM_PIOS_RELEASES $WARM_ARCHES $WARM_DEBIAN_ARCHES $WARM_KALI_ARCHES $WARM_PIOS_ARCHES; do
    [[ "$word" =~ ^[a-z0-9]+$ ]] || die "the WARM_ settings take plain names like noble, trixie or arm64 (got '$word')."
done

# ---------------------------------------------------------------------------
# --registrar: the command for the root primary
# ---------------------------------------------------------------------------
if (( REGISTRAR )); then
    echo "# Run these on the ROOT PRIMARY (root-a), where the registrar is installed."
    echo "# The real package names (archive.ubuntu.com, deb.debian.org, http.kali.org ...) are NOT registered"
    echo "# here: they are lines in assets/grey/connectivity-check/names.conf, answered by check.lab."
    echo "# New zones there (kali.org, raspberrypi.com, raspberrypi.org) need check.lab's own --registrar lines."
    echo
    echo "sudo -u www-data php /opt/registrar/cli.php add-a $SERVER_NAME $SERVER_IP"
    echo "sudo registrar-apply"
    exit 0
fi

(( EUID == 0 )) || die "Run it with sudo."

# ---------------------------------------------------------------------------
# --warm
# ---------------------------------------------------------------------------
if (( WARM )); then
    # Full path: "pct exec" from the Proxmox host may run with a short PATH.
    [[ -x /usr/local/sbin/mirror-warm ]] || die "Not installed yet (no /usr/local/sbin/mirror-warm). Run: sudo bash install.sh --go"
    say "Warm-up: $WARM_RELEASES ($WARM_ARCHES). The first run downloads several GB; later runs only what is new."
    exec /usr/local/sbin/mirror-warm
fi

# ---------------------------------------------------------------------------
# --check
# ---------------------------------------------------------------------------
# Is at least one signature on a package list good with this keyring? Debian signs with two keys
# (this release's and the next one's); an older keyring may know only one. plain gpgv calls that
# a failure, apt does not. So ask gpgv for its details and look for one VALIDSIG.
good_signature() {   # $1 keyring, $2 file
    local status
    status="$(gpgv --status-fd 1 --keyring "$1" "$2" 2>/dev/null || true)"
    grep -q '^\[GNUPG:\] VALIDSIG' <<< "$status"
}

check() {
    local problems=0 code tmp hits misses stale

    say "Services"
    printf '   %-40s %s\n' "nginx.service" "$(systemctl is-active nginx.service 2>/dev/null || true)"
    printf '   %-40s %s\n' "direwolf-mirror-upstreams.timer" "$(systemctl is-active direwolf-mirror-upstreams.timer 2>/dev/null || true)"
    printf '   %-40s %s\n' "direwolf-mirror-warm.timer" "$(systemctl is-active direwolf-mirror-warm.timer 2>/dev/null || true)"
    if ! systemctl is-active --quiet nginx.service; then
        warn "nginx is not running: sudo systemctl status nginx"
        problems=$((problems + 1))
    fi

    say "Listening (want port 80)"
    ss -lntH 2>/dev/null | awk '$4 ~ /:80$/ {print "   " $4}' | sort -u

    say "The real package servers (OFFLINE=$OFFLINE)"
    if [[ -f "$UPSTREAMS_FILE" ]]; then
        grep -E '^upstream|server |^# The real|^# OFFLINE' "$UPSTREAMS_FILE" | sed 's/^/   /'
    else
        warn "no $UPSTREAMS_FILE yet: sudo mirror-upstreams"
        problems=$((problems + 1))
    fi

    say "Test downloads, the way a box asks for them (signed lists are checked with the stock keyring)"
    # host, path, keyring to check the signature with ("-" = only check for HTTP 200)
    local tests=(
        "archive.ubuntu.com        /ubuntu/dists/noble/InRelease                     $KEYRING"
        "ports.ubuntu.com          /ubuntu-ports/dists/noble/InRelease               $KEYRING"
        "deb.debian.org            /debian/dists/trixie/InRelease                    $DEBIAN_KEYRING"
        "security.debian.org       /debian-security/dists/trixie-security/InRelease  $DEBIAN_KEYRING"
        "http.kali.org             /kali/dists/kali-rolling/InRelease                -"
        "archive.raspberrypi.com   /debian/dists/trixie/InRelease                    -"
        "raspbian.raspberrypi.com  /raspbian/dists/trixie/InRelease                  -"
        "$SERVER_NAME              /pypi/simple/pip/                                 -"
    )
    local line host path ring
    for line in "${tests[@]}"; do
        read -r host path ring <<< "$line"
        tmp="$(mktemp)"
        code="$(curl -s -o "$tmp" -w '%{http_code}' --max-time 30 -H "Host: $host" "http://127.0.0.1$path" || true)"
        if [[ "$code" != 200 ]]; then
            printf '   CHECK  %-25s %s: HTTP %s (502 = not in the copy yet, and the internet is not there)\n' "$host" "$path" "$code"
            problems=$((problems + 1))
        elif [[ "$ring" != "-" ]] && ! good_signature "$ring" "$tmp"; then
            printf '   CHECK  %-25s %s: 200, but the signature did NOT check out\n' "$host" "$path"
            problems=$((problems + 1))
        elif [[ "$path" == /pypi/* ]] && ! grep -q "/pypi-files/" "$tmp"; then
            printf '   CHECK  %-25s %s: 200, but the file links were not changed to /pypi-files/\n' "$host" "$path"
            problems=$((problems + 1))
        elif [[ "$ring" != "-" ]]; then
            printf '   ok     %-25s %s (signature good)\n' "$host" "$path"
        else
            printf '   ok     %-25s %s\n' "$host" "$path"
        fi
        rm -f "$tmp"
    done

    say "DNS: what range boxes get (resolver $RESOLVER)"
    local name got
    for name in archive.ubuntu.com security.ubuntu.com ports.ubuntu.com us.archive.ubuntu.com \
                deb.debian.org security.debian.org http.kali.org \
                archive.raspberrypi.com raspbian.raspberrypi.com archive.raspberrypi.org "$SERVER_NAME"; do
        got="$(dig +short +time=2 +tries=1 @"$RESOLVER" "$name" A 2>/dev/null | tail -n1 || true)"
        if [[ "$got" == "$SERVER_IP" ]]; then
            printf '   ok     %-28s %s\n' "$name" "$got"
        else
            printf '   CHECK  %-28s want %s, got %s\n' "$name" "$SERVER_IP" "${got:-nothing}"
            problems=$((problems + 1))
        fi
    done

    say "Disk"
    printf '   copies kept in %s: %s (most allowed: %s)\n' "$CACHE_DIR" "$(du -sh "$CACHE_DIR" 2>/dev/null | cut -f1)" "$CACHE_MAX"
    df -h "$CACHE_DIR" 2>/dev/null | tail -n1 | awk '{print "   disk: " $3 " used, " $4 " free (" $5 ")"}'

    say "Today's requests (from $ACCESS_LOG)"
    if [[ -f "$ACCESS_LOG" ]]; then
        hits="$(grep -c 'cache=HIT' "$ACCESS_LOG" || true)"
        misses="$(grep -c 'cache=MISS' "$ACCESS_LOG" || true)"
        stale="$(grep -c 'cache=STALE' "$ACCESS_LOG" || true)"
        echo "   from the copy: $hits   fetched from the internet: $misses   old copy (internet not reachable): $stale"
        echo "   boxes that used the mirror: $(awk '{print $1}' "$ACCESS_LOG" | sort -u | grep -vc '^127\.' || true)"
    else
        echo "   no requests yet"
    fi

    echo
    if (( problems == 0 )); then
        echo "   All good."
    else
        echo "   $problems thing(s) to check. See README.md, 'If something is wrong'."
    fi
    return "$problems"
}

if (( CHECK )); then
    (( EUID == 0 )) || die "Run it with sudo."
    if check; then exit 0; else exit 1; fi
fi

# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------
(( GO )) || echo "TEST MODE: nothing will change. Add --go to do it."

say "Settings"
echo "   name: $SERVER_NAME  address: $SERVER_IP"
echo "   copies: $CACHE_DIR (up to $CACHE_MAX)   lists fresh for: $INDEX_MINUTES min   offline: $OFFLINE"
echo "   real DNS for the package servers: $UPSTREAM_DNS   Kali files from: $KALI_UPSTREAM"
echo "   warm-up, nightly: $WARM_NIGHTLY"
echo "     Ubuntu:  ${WARM_RELEASES:-off} (${WARM_ARCHES:-off})"
echo "     Debian:  ${WARM_DEBIAN_RELEASES:-off} (${WARM_DEBIAN_ARCHES:-off})"
echo "     Kali:    kali-rolling (${WARM_KALI_ARCHES:-off})"
echo "     Pi OS:   ${WARM_PIOS_RELEASES:-off} (${WARM_PIOS_ARCHES:-off})"
if ! ip -4 -o addr show 2>/dev/null | grep -q " $SERVER_IP/"; then
    warn "this machine does not have $SERVER_IP. Range boxes will look for the mirror there (names.conf)."
fi

say "Packages"
need=()
for p in nginx bind9-dnsutils curl gpgv ubuntu-keyring debian-archive-keyring ca-certificates; do
    dpkg -s "$p" >/dev/null 2>&1 || need+=("$p")
done
if (( ${#need[@]} == 0 )); then
    echo "   all there"
else
    run apt-get update -q
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${need[@]}"
fi

say "Settings saved on this server ($SAVED_FILE)"
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT
cat > "$tmp_dir/settings" <<EOF
OFFLINE=$OFFLINE
UPSTREAM_DNS=$UPSTREAM_DNS
WARM_RELEASES=$WARM_RELEASES
WARM_ARCHES=$WARM_ARCHES
KALI_UPSTREAM=$KALI_UPSTREAM
WARM_DEBIAN_RELEASES=$WARM_DEBIAN_RELEASES
WARM_DEBIAN_ARCHES=$WARM_DEBIAN_ARCHES
WARM_KALI_ARCHES=$WARM_KALI_ARCHES
WARM_PIOS_RELEASES=$WARM_PIOS_RELEASES
WARM_PIOS_ARCHES=$WARM_PIOS_ARCHES
EOF
put "$tmp_dir/settings" "$SAVED_FILE" 644
put "$WARM_LIST" "$ETC_DIR/warm-packages.txt" 644
put "$WARM_KALI_LIST" "$ETC_DIR/warm-kali.txt" 644
put "$WARM_PI_LIST" "$ETC_DIR/warm-pi.txt" 644

say "Tools"
put "$TOOLS/mirror-upstreams" /usr/local/sbin/mirror-upstreams 755
put "$TOOLS/mirror-warm" /usr/local/sbin/mirror-warm 755
put "$TOOLS/mirror-apply" /usr/local/sbin/mirror-apply 755

say "The real servers' addresses (asked from $UPSTREAM_DNS, not the range resolver)"
if (( GO )); then
    /usr/local/sbin/mirror-upstreams || die "Could not look up the real package servers. The first --go needs the internet."
else
    echo "   would run: mirror-upstreams"
fi

say "The web server (nginx)"
# One nginx server per family (Ubuntu, Debian, Kali, Raspberry Pi OS). The name a box asks for
# picks the server, and the path picks the real upstream.

# The cache settings every server shares.
common_block() {
    cat <<EOF
    access_log $ACCESS_LOG direwolf_mirror;
    root $WEB_DIR;

    proxy_cache direwolf_apt;
    proxy_cache_lock on;                  # 20 boxes ask for the same file: fetch it once
    proxy_cache_lock_timeout 15m;
    proxy_cache_lock_age 15m;
    proxy_cache_revalidate on;            # old copy? ask "changed since?" instead of downloading again
    proxy_cache_use_stale error timeout invalid_header updating http_403 http_429 http_500 http_502 http_503 http_504;
    proxy_ignore_headers Cache-Control Expires Set-Cookie;   # this file says how long copies last
    proxy_http_version 1.1;
    proxy_connect_timeout 4s;
    proxy_next_upstream error timeout;
    proxy_next_upstream_timeout 6s;
    proxy_read_timeout 120s;
    add_header X-Mirror-Cache \$upstream_cache_status always;

    # Some package servers (Raspbian, for one) send apt on to another mirror with a redirect.
    # A box on the range can't reach that mirror, so the mirror follows the redirect itself,
    # keeps the file under the name the box asked for, and hands it out.
    location @direwolf_follow {
        resolver $UPSTREAM_DNS valid=300s ipv6=off;
        resolver_timeout 5s;
        set \$direwolf_next \$upstream_http_location;
        proxy_pass \$direwolf_next;
        proxy_set_header Host \$proxy_host;
        proxy_set_header Connection "";
        proxy_cache_valid 200 1d;
        proxy_cache_valid 404 1m;
    }
EOF
}

# One apt repository under a path. $1 path (/debian/), $2 nginx upstream, $3 Host header to send.
# dists/ = package lists (fresh for INDEX_MINUTES), pool/ and by-hash/ = files that never change.
repo_block() {
    local path="$1" up="$2" host="$3"
    cat <<EOF
    location $path {
        proxy_set_header Host $host;
        proxy_set_header Connection "";
        proxy_intercept_errors on;            # a redirect to another mirror: follow it here
        error_page 301 302 303 307 308 = @direwolf_follow;

        # Package lists: fresh for $INDEX_MINUTES minutes, then ask the real server again.
        location ${path}dists/ {
            proxy_cache_valid 200 ${INDEX_MINUTES}m;
            proxy_cache_valid 404 1m;
            proxy_pass http://$up;

            # .../by-hash/SHA256/<hash>: the name IS the content, so it never changes.
            location ~ /by-hash/ {
                proxy_cache_valid 200 3650d;
                proxy_cache_valid 404 1m;
                proxy_pass http://$up;
            }
        }
        # Package files (.deb): a version never changes once it is published.
        location ${path}pool/ {
            proxy_cache_valid 200 3650d;
            proxy_cache_valid 404 1m;
            proxy_pass http://$up;
        }
        proxy_cache_valid 200 1h;
        proxy_cache_valid 404 1m;
        proxy_pass http://$up;
    }

EOF
}

# HTTPS to a real server by its address (PyPI). $1 the real name.
tls_block() {
    cat <<EOF
        proxy_ssl_server_name on;
        proxy_ssl_name $1;
        proxy_ssl_verify on;
        proxy_ssl_verify_depth 4;
        proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
EOF
}

cat > "$tmp_dir/site" <<EOF
# $NGINX_SITE - Dire Wolf range package mirror ($SERVER_NAME). Made by install.sh; edit mirror.conf instead.
#
# Every Ubuntu, Debian, Kali and Raspberry Pi OS package name on the range points here
# (check.lab's names.conf). PyPI is at http://$SERVER_NAME/pypi/simple/ (boxes get a pip.conf).
# A file asked for once is kept in $CACHE_DIR and handed out from there after that.

proxy_cache_path $CACHE_DIR levels=1:2 keys_zone=direwolf_apt:100m max_size=$CACHE_MAX
                 inactive=3650d use_temp_path=off;

# The real servers, by address (written by mirror-upstreams).
include $UPSTREAMS_FILE;

# security.ubuntu.com has the newest security fixes first. Every other name is the main archive.
map \$host \$direwolf_ubuntu_upstream {
    default              ubuntu_archive;
    security.ubuntu.com  ubuntu_security;
}
map \$host \$direwolf_ubuntu_host {
    default              archive.ubuntu.com;
    security.ubuntu.com  security.ubuntu.com;
}

# cache= says where each answer came from: HIT (the copy), MISS (fetched from the real server),
# REVALIDATED (the real server said the copy is still current), STALE (not reachable: the old copy).
log_format direwolf_mirror '\$remote_addr [\$time_local] "\$host" "\$request" \$status \$body_bytes_sent cache=\$upstream_cache_status';

# ---- Ubuntu (and mirror.lab itself: PyPI, pip.conf, the CLOSED-mode file) ----
server {
    listen 80 default_server;        # IPv4 only: the range has no IPv6
    server_name $SERVER_NAME archive.ubuntu.com *.archive.ubuntu.com security.ubuntu.com ports.ubuntu.com _;
$(common_block)
    # Keyed by the path only, so archive.ubuntu.com and security.ubuntu.com share files.
    proxy_cache_key \$uri;

    location = / {
        try_files /index.html =404;
    }
    # Files for range boxes: pip settings, and the apt setting for CLOSED mode (README).
    location = /pip.conf {
        default_type text/plain;
        try_files /pip.conf =404;
    }
    location = /closed-mode.conf {
        default_type text/plain;
        try_files /closed-mode.conf =404;
    }
    # The range's own packages (repo.sh): direwolf-register, direwolf-redcell ... Signed with
    # a key made on this server. Not proxied, not cached: plain files from the web folder.
    location /direwolf/ {
        proxy_cache off;
        autoindex on;
        types {
            text/plain  sh txt asc conf;
            application/vnd.debian.binary-package  deb;
        }
        default_type application/octet-stream;
        try_files \$uri \$uri/ =404;
    }

$(repo_block /ubuntu/ "\$direwolf_ubuntu_upstream" "\$direwolf_ubuntu_host")
    # arm64 and other non-PC architectures (Ubuntu on a Raspberry Pi, for example).
$(repo_block /ubuntu-ports/ ubuntu_ports ports.ubuntu.com)
    # PyPI (pip). pypi.org only speaks HTTPS, so DNS can't send pip here the way it sends apt:
    # boxes use http://$SERVER_NAME/pypi/simple/ (the pip.conf above). The package pages link to
    # files.pythonhosted.org; the mirror rewrites those links to its own /pypi-files/.
    location /pypi/simple/ {
        proxy_cache_key "pypi\$uri";
        proxy_pass https://pypi_simple/simple/;
        proxy_set_header Host pypi.org;
        proxy_set_header Connection "";
        proxy_set_header Accept "text/html";      # one kind of page for every pip version: one copy
        proxy_set_header Accept-Encoding "";      # plain text, so the links can be rewritten
$(tls_block pypi.org)
        proxy_redirect https://pypi.org/simple/ /pypi/simple/;
        proxy_cache_valid 200 ${INDEX_MINUTES}m;
        proxy_cache_valid 301 302 1h;
        proxy_cache_valid 404 1m;
        sub_filter "https://files.pythonhosted.org/" "http://\$host/pypi-files/";
        sub_filter_once off;
    }
    # The package files themselves (.whl, .tar.gz). Each path holds the file's hash: never changes.
    location /pypi-files/ {
        proxy_cache_key "pypi\$uri";
        proxy_pass https://pypi_files/;
        proxy_set_header Host files.pythonhosted.org;
        proxy_set_header Connection "";
$(tls_block files.pythonhosted.org)
        proxy_cache_valid 200 3650d;
        proxy_cache_valid 404 1m;
    }

    # Anything else: this is not an open proxy.
    location / {
        return 404 "Only /ubuntu/, /ubuntu-ports/, /pypi/ and /direwolf/ live here.\n";
    }
}

# ---- Debian (and the Debian half of Raspberry Pi OS 64-bit) ----
server {
    listen 80;
    server_name deb.debian.org security.debian.org ftp.debian.org httpredir.debian.org ~^ftp\.[a-z]+\.debian\.org\$;
$(common_block)
    proxy_cache_key "debian\$uri";

$(repo_block /debian/ debian_archive deb.debian.org)
$(repo_block /debian-security/ debian_security security.debian.org)
    location / {
        return 404 "Only /debian/ and /debian-security/ live here.\n";
    }
}

# ---- Kali (http.kali.org sends apt to a nearby mirror; here that is always $KALI_UPSTREAM) ----
server {
    listen 80;
    server_name http.kali.org kali.download;
$(common_block)
    proxy_cache_key "kali\$uri";

$(repo_block /kali/ kali_archive "$KALI_UPSTREAM")
    location / {
        return 404 "Only /kali/ lives here.\n";
    }
}

# ---- Raspberry Pi OS: the Raspberry Pi repo (all Pis) and Raspbian (32-bit Pi OS) ----
# The .org names are what older Pi OS (Buster, Bullseye) uses. They get the same files.
server {
    listen 80;
    server_name archive.raspberrypi.com archive.raspberrypi.org raspbian.raspberrypi.com raspbian.raspberrypi.org;
$(common_block)
    proxy_cache_key "rpi\$uri";

$(repo_block /debian/ rpi_archive archive.raspberrypi.com)
$(repo_block /raspbian/ rpi_raspbian raspbian.raspberrypi.com)
    location / {
        return 404 "Only /debian/ and /raspbian/ live here.\n";
    }
}
EOF

cat > "$tmp_dir/pip.conf" <<EOF
# /etc/pip.conf for range boxes: pip gets packages from the range mirror ($SERVER_NAME).
# Get it with: sudo curl -o /etc/pip.conf http://$SERVER_NAME/pip.conf
[global]
index-url = http://$SERVER_NAME/pypi/simple/
trusted-host = $SERVER_NAME
EOF

cat > "$tmp_dir/closed-mode.conf" <<EOF
// CLOSED mode (red cable pulled) for Debian, Kali and Raspberry Pi OS boxes.
// Some package lists (Debian security, Kali) carry an expiry date. Once it passes, apt refuses
// them. This tells apt to keep using them. The signatures are still checked.
// Put it in place:  sudo curl -o /etc/apt/apt.conf.d/99range-closed http://$SERVER_NAME/closed-mode.conf
// Take it away when the internet is back:  sudo rm /etc/apt/apt.conf.d/99range-closed
Acquire::Check-Valid-Until "false";
EOF

cat > "$tmp_dir/index.html" <<EOF
<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>$SERVER_NAME - range package mirror</title>
<style>body{font-family:sans-serif;max-width:46em;margin:2em auto;padding:0 1em;line-height:1.5}code{background:#eee;padding:0 .3em}</style>
</head>
<body>
<h1>$SERVER_NAME</h1>
<p>This is the range's package mirror for Ubuntu, Debian, Kali, Raspberry Pi OS and PyPI.
On the range, <code>archive.ubuntu.com</code>, <code>deb.debian.org</code>, <code>http.kali.org</code>,
<code>archive.raspberrypi.com</code> and the other package names all lead here.</p>
<p>For apt you do not need to change anything. Just run:</p>
<pre>sudo apt update
sudo apt install &lt;package&gt;</pre>
<p>For pip, get the range settings once:</p>
<pre>sudo curl -o /etc/pip.conf http://$SERVER_NAME/pip.conf</pre>
<p>The files are the real ones, with their own signatures. apt checks them the same way it does
on the real internet.</p>
<p>Try it: <code>dig archive.ubuntu.com</code> gives $SERVER_IP. Who answered that question, and why
does your computer believe it? (Hint: look at <code>/etc/resolv.conf</code>.) Why does the same
trick not work for pip?</p>
</body>
</html>
EOF

put "$tmp_dir/site" "$NGINX_SITE" 644
put "$tmp_dir/index.html" "$WEB_DIR/index.html" 644
put "$tmp_dir/pip.conf" "$WEB_DIR/pip.conf" 644
put "$tmp_dir/closed-mode.conf" "$WEB_DIR/closed-mode.conf" 644
if [[ ! -L "$NGINX_LINK" ]]; then
    run ln -s "$NGINX_SITE" "$NGINX_LINK"
    CHANGED=1
fi
# The stock "Welcome to nginx" site also wants to be the default on port 80.
if [[ -L /etc/nginx/sites-enabled/default ]]; then
    run rm /etc/nginx/sites-enabled/default
    CHANGED=1
fi
if (( GO )); then
    install -d -m 700 -o www-data -g www-data "$CACHE_DIR"
fi

say "Timers"
cat > "$tmp_dir/upstreams.service" <<EOF
[Unit]
Description=Dire Wolf mirror: look up Ubuntu's real server addresses
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/mirror-upstreams
EOF
cat > "$tmp_dir/upstreams.timer" <<EOF
[Unit]
Description=Dire Wolf mirror: look up Ubuntu's real server addresses once a day

[Timer]
OnCalendar=daily
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
cat > "$tmp_dir/warm.service" <<EOF
[Unit]
Description=Dire Wolf mirror: download the warm-up packages (warm-packages.txt)
After=network-online.target nginx.service
Wants=network-online.target

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
ExecStart=/usr/local/sbin/mirror-warm
EOF
cat > "$tmp_dir/warm.timer" <<EOF
[Unit]
Description=Dire Wolf mirror: warm-up every night

[Timer]
OnCalendar=*-*-* 02:30
Persistent=false

[Install]
WantedBy=timers.target
EOF
UNITS_BEFORE="$CHANGED"
CHANGED=0
put "$tmp_dir/upstreams.service" "$UNIT_DIR/direwolf-mirror-upstreams.service" 644
put "$tmp_dir/upstreams.timer"   "$UNIT_DIR/direwolf-mirror-upstreams.timer" 644
put "$tmp_dir/warm.service"      "$UNIT_DIR/direwolf-mirror-warm.service" 644
put "$tmp_dir/warm.timer"        "$UNIT_DIR/direwolf-mirror-warm.timer" 644
(( CHANGED )) && run systemctl daemon-reload
(( CHANGED || UNITS_BEFORE )) && CHANGED=1
run systemctl enable --now direwolf-mirror-upstreams.timer
if [[ "$WARM_NIGHTLY" == "yes" ]]; then
    run systemctl enable --now direwolf-mirror-warm.timer
elif systemctl is-enabled --quiet direwolf-mirror-warm.timer 2>/dev/null; then
    run systemctl disable --now direwolf-mirror-warm.timer
fi

say "Start"
if (( GO )); then
    nginx -t || die "nginx does not accept the new settings (see above). The old files are in $BACKUP_DIR."
    systemctl enable --now nginx >/dev/null 2>&1 || true
    systemctl reload nginx || systemctl restart nginx
    echo "   nginx reloaded"
else
    echo "   would test the nginx settings and reload nginx"
fi

if (( GO )); then
    check || true
    say "Next"
    echo "   1. check.lab must answer the package names with $SERVER_IP: the mirror lines in"
    echo "      assets/grey/connectivity-check/names.conf, then install.sh --go on check, and its"
    echo "      --registrar lines on root-a for the new zones (README step 1)."
    echo "   2. Register $SERVER_NAME: sudo bash install.sh --registrar shows the command for root-a."
    echo "   3. Fill it while the internet is there: sudo bash install.sh --warm"
else
    echo
    echo "TEST MODE: nothing changed. Add --go to do it."
fi
