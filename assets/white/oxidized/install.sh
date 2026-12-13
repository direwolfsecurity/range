#!/usr/bin/env bash
# install.sh - Dire Wolf range config backups: Oxidized + oxidized-web + a token API for ForgeRange.
# Oxidized logs in to the network gear over SSH, saves each running config in a local git repo,
# and keeps a version every time a config changes. No Docker: Ruby gems on Ubuntu 24.04.
#
# Usage (run from this folder, on Ubuntu 24.04):
#   sudo bash install.sh                     test mode: shows what it would do, changes nothing
#   sudo bash install.sh --go                does it (or updates after a git pull), then checks
#   sudo bash install.sh --login             asks for the device login (user, password, enable secret)
#   sudo bash install.sh --login firepower   a different login for one group of devices
#   sudo bash install.sh --web-user tim      a login for the web page (password shown once)
#   sudo bash install.sh --token forgerange control   an API token (shown once; scopes: read, config, control).
#                                                     ForgeRange needs control: it sends the device and team
#                                                     list and starts rangeplay changes
#   sudo bash install.sh --check             services, logins, can it reach each device, backups, API
#   sudo bash install.sh --test core         log in to one device the way Oxidized does; prints the real error
#
# Safe to run again. Files it replaces are first copied to /var/backups/direwolf-oxidized/.
# Passwords never go in this folder or in git. They are asked for here and kept only on the server.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTINGS="$HERE/oxidized.conf"

OX_HOME="/var/lib/oxidized"              # Oxidized's config, device list and the git repo of configs
APP="/opt/direwolf-oxidized"
ETC="/etc/direwolf-oxidized"             # local settings, extra devices, API tokens, web logins
LOCAL_CONF="$ETC/local.conf"
LOCAL_DEVICES="$ETC/devices.local.csv"
WEB_USERS="$ETC/web-users"
TOKENS="$ETC/tokens.json"
SERVICE_USER="oxidized"
API_USER="oxapi"
OX_UNIT="/etc/systemd/system/oxidized.service"
API_UNIT="/etc/systemd/system/direwolf-oxidized-api.service"
WORK_UNIT="/etc/systemd/system/direwolf-oxapi-work.service"   # root: does what ForgeRange asked
WORK_PATH="/etc/systemd/system/direwolf-oxapi-work.path"      # starts it when a request arrives
SPOOL="/var/spool/direwolf-oxapi"        # requests from the API (the API user writes here)
RESULTS="/var/lib/direwolf-oxapi"        # results (root writes, the API reads)
SITE="/etc/nginx/sites-available/direwolf-oxidized"
BACKUP_DIR="/var/backups/direwolf-oxidized/$(date +%Y%m%d-%H%M%S)"
API_LOCAL_PORT="8890"

GO=0
CHECK=0
LOGIN=0
LOGIN_GROUP=""
WEB_USER=""
TOKEN_NAME=""
TOKEN_SCOPE=""
TEST_DEVICE=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)       GO=1 ;;
        --check)    CHECK=1 ;;
        --login)    LOGIN=1
                    if [[ -n "${2:-}" && "${2:0:2}" != "--" ]]; then LOGIN_GROUP="$2"; shift; fi ;;
        --web-user) WEB_USER="${2:-}"; shift ;;
        --test)     TEST_DEVICE="${2:-}"; shift ;;
        --token)    TOKEN_NAME="${2:-}"; TOKEN_SCOPE="${3:-}"; shift 2 || true ;;
        -h|--help)  sed -n '2,20p' "$0"; exit 0 ;;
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

# Copy a file into place. $1 = source, $2 = destination, $3 = mode, $4 = owner:group (default root:root).
# Skips it if unchanged; backs up the old copy if it differs. Sets CHANGED=1 when it installs.
CHANGED=0
put() {
    local src="$1" dest="$2" mode="$3" owner="${4:-root:root}"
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
        install -D -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$src" "$dest"
        printf '   installed: %s\n' "$dest"
    else
        printf '   would install: %s\n' "$dest"
    fi
}

# ---- Settings ----
[[ -f "$SETTINGS" ]] || die "Missing oxidized.conf. Run this from the repo folder (assets/white/oxidized)."
# shellcheck source=oxidized.conf
source "$SETTINGS"
API_ALLOW_EXTRA=""
# Private, this server only: extra networks for the API (API_ALLOW_EXTRA). Never in git.
if [[ -f "$LOCAL_CONF" ]]; then
    # shellcheck disable=SC1090
    source "$LOCAL_CONF"
fi
ALLOW_LIST="$API_ALLOW $API_ALLOW_EXTRA"

# The settings make-config.rb needs.
ox_env() {
    env OX_HOME="$OX_HOME" OX_USER="$DEVICE_USER" OX_INTERVAL="$INTERVAL" \
        OX_REMOVE_SECRETS="$REMOVE_SECRETS" OX_WEB_PORT="$WEB_LOCAL_PORT" \
        OX_GIT_NAME="$GIT_NAME" OX_GIT_EMAIL="$GIT_EMAIL" "$@"
}

need_root() { [[ $EUID -eq 0 ]] || die "Run as root (sudo)."; }
installed() { [[ -f "$OX_HOME/config" && -x /usr/local/sbin/oxidized-api ]]; }

# ---- --login: the device login, kept only in $OX_HOME/config (mode 600) ----
if (( LOGIN )); then
    need_root
    installed || die "Run  sudo bash install.sh --go  first."
    if [[ -n "$LOGIN_GROUP" ]]; then
        [[ "$LOGIN_GROUP" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "A group name is lowercase letters, numbers, - and _."
        say "Login for the devices in group \"$LOGIN_GROUP\" (the 4th column of the device list)"
    else
        say "Login for every device (a group can get its own later: --login GROUP)"
    fi
    read -rp "   Username [$DEVICE_USER]: " new_user
    new_user="${new_user:-$DEVICE_USER}"
    read -rsp "   Password (not shown): " new_pass; echo
    read -rsp "   Password again: " new_pass2; echo
    [[ "$new_pass" == "$new_pass2" ]] || die "The two passwords are not the same. Nothing changed."
    [[ -n "$new_pass" ]] || die "Empty password. Nothing changed."
    read -rsp "   Enable secret (Enter if the login lands at # already): " new_enable; echo
    ox_env OX_LOGIN_GROUP="$LOGIN_GROUP" OX_NEW_USER="$new_user" OX_NEW_PASSWORD="$new_pass" \
        OX_NEW_ENABLE="$new_enable" /usr/bin/ruby "$APP/make-config.rb" | sed 's/^/   /'
    unset new_pass new_pass2 new_enable
    chown "$SERVICE_USER:$SERVICE_USER" "$OX_HOME/config"
    chmod 600 "$OX_HOME/config"
    systemctl restart oxidized.service
    echo "   Saved, and Oxidized restarted. The first backups take a minute: sudo bash install.sh --check"
    exit 0
fi

# ---- --web-user: a login for the web page (nginx, hashed with SHA-512 crypt) ----
if [[ -n "$WEB_USER" ]]; then
    need_root
    [[ "$WEB_USER" =~ ^[a-z0-9][a-z0-9_-]{0,31}$ ]] || die "A user name is lowercase letters, numbers, - and _."
    [[ -f "$WEB_USERS" ]] || die "Run  sudo bash install.sh --go  first."
    password="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-20)"
    hash="$(openssl passwd -6 "$password")"
    tmp="$(mktemp)"
    grep -v "^$WEB_USER:" "$WEB_USERS" > "$tmp" || true
    echo "$WEB_USER:$hash" >> "$tmp"
    install -m 640 -o root -g www-data "$tmp" "$WEB_USERS"
    rm -f "$tmp"
    say "Web page login for $WEB_USER. The password is shown only this once:"
    echo
    echo "   $password"
    echo
    echo "   Keep it in your password manager. Run this again to make a new one."
    exit 0
fi

# ---- --token: an API token (the same idea as greyctl's tokens) ----
if [[ -n "$TOKEN_NAME" ]]; then
    need_root
    installed || die "Run  sudo bash install.sh --go  first."
    [[ -n "$TOKEN_SCOPE" ]] || die "Give a scope too:  --token NAME read|config|control"
    /usr/local/sbin/oxidized-api token add "$TOKEN_NAME" "$TOKEN_SCOPE"
    exit $?
fi

# ---- --test: one device, the real reason it fails ----
if [[ -n "$TEST_DEVICE" ]]; then
    need_root
    installed || die "Run  sudo bash install.sh --go  first."
    say "SSH test: $TEST_DEVICE (the same library and settings Oxidized uses)"
    OX_HOME="$OX_HOME" /usr/bin/ruby "$APP/ssh-test.rb" "$TEST_DEVICE"
    exit $?
fi

# ---- --check ----
check() {
    local fails=0 name ip port
    say "Services"
    for unit in oxidized.service direwolf-oxidized-api.service nginx.service direwolf-oxapi-work.path; do
        if systemctl is-active -q "$unit"; then
            echo "   ok    $unit is running"
        else
            echo "   FAIL  $unit is not running (journalctl -u $unit)"; fails=$((fails + 1))
        fi
    done

    say "Device logins (names only)"
    if [[ -f "$OX_HOME/config" ]]; then
        local logins
        logins="$(ox_env OX_REPORT_ONLY=1 /usr/bin/ruby "$APP/make-config.rb")"
        if grep -q "login: none" <<<"$logins"; then
            echo "   WAIT  no device login yet. Run: sudo bash install.sh --login"
        else
            sed 's/^/   ok    /' <<<"$logins"
        fi
    else
        echo "   FAIL  no Oxidized config. Run --go."; fails=$((fails + 1))
    fi

    say "Can this server reach each device on SSH?"
    while IFS=, read -r name ip _ _ port; do
        port="${port:-22}"
        if timeout 4 bash -c "exec 3<>/dev/tcp/$ip/$port" 2>/dev/null; then
            echo "   ok    $name ($ip:$port)"
        else
            echo "   FAIL  $name ($ip:$port) does not answer. Check the routes (README, step 1) and the device's MGMT-ONLY list."
            fails=$((fails + 1))
        fi
    done < <(grep -hv '^\s*\(#\|$\)' "$OX_HOME/router.db" 2>/dev/null || true)

    say "Backups"
    if [[ -x /usr/local/sbin/oxidized-api ]]; then
        local rc=0
        /usr/local/sbin/oxidized-api status || rc=$?
        if (( rc == 1 )); then
            fails=$((fails + 1))
            echo "   To see why one fails:  sudo bash install.sh --test <device name>"
        fi
    else
        echo "   FAIL  oxidized-api is not installed. Run --go."; fails=$((fails + 1))
    fi

    say "API and web page (nginx, port $HTTP_PORT)"
    local code
    code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$HTTP_PORT/v1/info" || true)"
    if [[ "$code" == "401" ]]; then
        echo "   ok    /v1/ answers and asks for a token"
    else
        echo "   FAIL  /v1/info gave $code (want 401 without a token)"; fails=$((fails + 1))
    fi
    code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$HTTP_PORT/" || true)"
    if [[ "$code" == "401" ]]; then
        echo "   ok    the web page answers and asks for a login"
    else
        echo "   FAIL  the web page gave $code (want 401 without a login)"; fails=$((fails + 1))
    fi
    if [[ -s "$TOKENS" ]] && grep -q '"name"' "$TOKENS"; then
        echo "   ok    tokens: $(grep -o '"name": "[^"]*"' "$TOKENS" | cut -d'"' -f4 | paste -sd, -)"
    else
        echo "   WAIT  no API token yet. For ForgeRange: sudo bash install.sh --token forgerange config"
    fi
    if [[ -s "$WEB_USERS" ]]; then
        echo "   ok    web logins: $(cut -d: -f1 "$WEB_USERS" | paste -sd, -)"
    else
        echo "   WAIT  no web login yet: sudo bash install.sh --web-user tim"
    fi
    echo "   Allowed in: $ALLOW_LIST (and this machine)"

    echo
    if (( fails )); then echo "   $fails part(s) failed."; return 1; fi
    echo "   All checks passed."
}

if (( CHECK )); then
    check
    exit $?
fi

need_root

say "Range config backups (Oxidized $OXIDIZED_VERSION, oxidized-web $OXIDIZED_WEB_VERSION)"
echo "   Devices: $HERE/$DEVICES_FILE$([[ -f "$LOCAL_DEVICES" ]] && echo " + $LOCAL_DEVICES")"
echo "   Every $INTERVAL seconds. Secrets hidden in saved configs: $REMOVE_SECRETS"
echo "   API and web page allowed from: $ALLOW_LIST"
(( GO )) || echo "   TEST MODE: nothing is changed. Add --go to do it."

say "1. Packages (Ruby and what the gems need to build, nginx, git)"
packages=(ruby ruby-dev make g++ cmake pkg-config libssl-dev libssh2-1-dev libicu-dev zlib1g-dev
          libyaml-dev libsqlite3-dev git nginx python3 openssl curl)
missing=()
for p in "${packages[@]}"; do
    dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p")
done
if (( ${#missing[@]} )); then
    run apt-get update
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}"
else
    echo "   all installed"
fi

say "2. Oxidized gems (pinned versions from oxidized.conf; the first time takes a few minutes)"
if [[ -x /usr/bin/gem ]] && /usr/bin/gem list -i -e oxidized -v "$OXIDIZED_VERSION" >/dev/null 2>&1 \
        && /usr/bin/gem list -i -e oxidized-web -v "$OXIDIZED_WEB_VERSION" >/dev/null 2>&1; then
    echo "   oxidized $OXIDIZED_VERSION and oxidized-web $OXIDIZED_WEB_VERSION are installed"
else
    run /usr/bin/gem install --no-document "oxidized:$OXIDIZED_VERSION" "oxidized-web:$OXIDIZED_WEB_VERSION"
fi

say "3. Service users"
if id "$SERVICE_USER" >/dev/null 2>&1; then
    echo "   $SERVICE_USER exists"
else
    run useradd --system --home-dir "$OX_HOME" --create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi
if id "$API_USER" >/dev/null 2>&1; then
    echo "   $API_USER exists"
else
    # The API only reads the git repo, so it is in the oxidized group, not the oxidized user.
    run useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin \
        --groups "$SERVICE_USER" "$API_USER"
fi

tmpd="$(mktemp -d)"
trap 'rm -rf "$tmpd"' EXIT

say "4. Programs and settings"
put "$HERE/tools/make-config.rb" "$APP/make-config.rb" 644
put "$HERE/tools/ssh-test.rb" "$APP/ssh-test.rb" 644
put "$HERE/oxidized-api.py" /usr/local/sbin/oxidized-api 755
cat > "$tmpd/api.conf" <<EOF
# Made by the Dire Wolf oxidized install.sh. Edit oxidized.conf and re-run instead.
OXIDIZED_URL="http://127.0.0.1:$WEB_LOCAL_PORT"
REPO="$OX_HOME/configs.git"
TOKENS="$TOKENS"
LISTEN="127.0.0.1"
PORT="$API_LOCAL_PORT"
INTERVAL="$INTERVAL"
REMOVE_SECRETS="$REMOVE_SECRETS"
OXIDIZED_VERSION="$OXIDIZED_VERSION"
OXIDIZED_WEB_VERSION="$OXIDIZED_WEB_VERSION"
SPOOL="$SPOOL"
RESULTS="$RESULTS"
ETC="$ETC"
ROUTER_DB="$OX_HOME/router.db"
SERVICE_USER="$SERVICE_USER"
EOF
put "$tmpd/api.conf" "$ETC/api.conf" 640 "root:$API_USER"
# Requests from ForgeRange wait in SPOOL/queue (the API user writes them). Results go to RESULTS:
# only root writes there, and the setgid bit gives every new file the API's group, so it can read them.
if (( GO )); then
    install -d -m 750 -o "$API_USER" -g "$API_USER" "$SPOOL" "$SPOOL/queue"
    install -d -m 2750 -o root -g "$API_USER" "$RESULTS" "$RESULTS/runs"
else
    echo "   would make: $SPOOL/queue (owner $API_USER) and $RESULTS (root, group $API_USER)"
fi
if [[ ! -f "$LOCAL_CONF" ]]; then
    cat > "$tmpd/local.conf" <<'EOF'
# local.conf - settings for THIS server only. Never copy this into git.
# More networks that may reach the API and web page, spaces between them
# (for example your building's management network):
API_ALLOW_EXTRA=""
EOF
    put "$tmpd/local.conf" "$LOCAL_CONF" 644
fi
if [[ ! -f "$LOCAL_DEVICES" ]]; then
    cat > "$tmpd/devices.local.csv" <<'EOF'
# devices.local.csv - devices only THIS server knows about (addresses you don't publish).
# Same columns as devices.csv: name,address,model,group[,ssh port]
# Example, a Firepower running FTD (model firelinuxos) or ASA code (model asa):
# fp-1,<FIREPOWER_MGMT_IP>,firelinuxos,firepower
EOF
    put "$tmpd/devices.local.csv" "$LOCAL_DEVICES" 644
fi
if [[ ! -f "$TOKENS" ]]; then
    echo "[]" > "$tmpd/tokens.json"
    put "$tmpd/tokens.json" "$TOKENS" 640 "root:$API_USER"
fi
if [[ ! -f "$WEB_USERS" ]]; then
    : > "$tmpd/web-users"
    put "$tmpd/web-users" "$WEB_USERS" 640 "root:www-data"
fi

say "5. Device list (router.db)"
# Three lists, made into one by oxidized-api (the same code that takes ForgeRange's changes):
#   devices.csv (this folder, copied to $ETC/devices.repo.csv), $LOCAL_DEVICES,
#   and $ETC/devices.forgerange.csv (sent by ForgeRange). ForgeRange's entry wins for a name.
mkdir -p "$tmpd/etc"
tr -d '\r' < "$HERE/$DEVICES_FILE" > "$tmpd/etc/devices.repo.csv"
for f in devices.local.csv devices.forgerange.csv; do
    if [[ -f "$ETC/$f" ]]; then cp "$ETC/$f" "$tmpd/etc/$f"; fi
done
printf 'ETC="%s"\n' "$tmpd/etc" > "$tmpd/listing.conf"
/usr/bin/python3 "$HERE/oxidized-api.py" --conf "$tmpd/listing.conf" router-db > "$tmpd/router.db"
grep -v '^#' "$tmpd/router.db" | awk -F, '{printf "   %-12s %-16s %-12s %s\n", $1, $2, $3, $4}'
put "$tmpd/etc/devices.repo.csv" "$ETC/devices.repo.csv" 644
put "$tmpd/router.db" "$OX_HOME/router.db" 640 "$SERVICE_USER:$SERVICE_USER"

say "6. Oxidized's config ($OX_HOME/config, keeps the login you set with --login)"
if (( GO )); then
    chown "$SERVICE_USER:$SERVICE_USER" "$OX_HOME"
    chmod 750 "$OX_HOME"
    old_sum="$(sha256sum "$OX_HOME/config" 2>/dev/null || true)"
    ox_env /usr/bin/ruby "$APP/make-config.rb" | sed 's/^/   /'
    chown "$SERVICE_USER:$SERVICE_USER" "$OX_HOME/config"
    chmod 600 "$OX_HOME/config"
    [[ "$old_sum" == "$(sha256sum "$OX_HOME/config")" ]] || CHANGED=1
else
    echo "   would write: $OX_HOME/config"
fi

say "7. systemd services"
cat > "$tmpd/oxidized.service" <<EOF
# Made by the Dire Wolf oxidized install.sh. Edit oxidized.conf and re-run instead.
[Unit]
Description=Oxidized network config backups (Dire Wolf range)
After=network-online.target
Wants=network-online.target

[Service]
User=$SERVICE_USER
Group=$SERVICE_USER
Environment=OXIDIZED_HOME=$OX_HOME
ExecStart=/usr/local/bin/oxidized
# systemctl reload oxidized = read the device list again
ExecReload=/bin/kill -HUP \$MAINPID
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
put "$tmpd/oxidized.service" "$OX_UNIT" 644
cat > "$tmpd/api.service" <<EOF
# Made by the Dire Wolf oxidized install.sh. Edit oxidized.conf and re-run instead.
[Unit]
Description=Dire Wolf config backup API (token API in front of Oxidized)
After=oxidized.service

[Service]
User=$API_USER
Group=$API_USER
SupplementaryGroups=$SERVICE_USER
ExecStart=/usr/bin/python3 /usr/local/sbin/oxidized-api serve
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
# The only place it may write: the queue of requests for the root worker.
ReadWritePaths=$SPOOL
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
put "$tmpd/api.service" "$API_UNIT" 644
cat > "$tmpd/work.service" <<EOF
# Made by the Dire Wolf oxidized install.sh. Edit oxidized.conf and re-run instead.
# Does what ForgeRange asked through the API: write its device and team list (router.db,
# teams.csv) or run a rangeplay change. Root, because both need the device logins.
# The path unit below starts it whenever a request is waiting in $SPOOL/queue.
[Unit]
Description=Dire Wolf config backup API: do queued requests (device list, rangeplay runs)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/sbin/oxidized-api work
EOF
put "$tmpd/work.service" "$WORK_UNIT" 644
cat > "$tmpd/work.path" <<EOF
# Made by the Dire Wolf oxidized install.sh. Starts direwolf-oxapi-work.service when a request is queued.
[Unit]
Description=Dire Wolf config backup API: watch for queued requests

[Path]
DirectoryNotEmpty=$SPOOL/queue

[Install]
WantedBy=paths.target
EOF
put "$tmpd/work.path" "$WORK_PATH" 644

say "8. nginx: the only door in (port $HTTP_PORT)"
{
    echo "# Made by the Dire Wolf oxidized install.sh. Edit oxidized.conf (or $LOCAL_CONF) and re-run instead."
    echo "server {"
    echo "    listen $HTTP_PORT default_server;"
    echo "    server_name _;"
    echo "    server_tokens off;"
    echo ""
    echo "    # Who may come in at all."
    echo "    allow 127.0.0.1;"
    for net in $ALLOW_LIST; do echo "    allow $net;"; done
    echo "    deny all;"
    echo ""
    echo "    # A refused address gets a plain sentence that says why, instead of a bare 403 page."
    echo "    error_page 403 @refused;"
    echo "    location @refused {"
    echo "        allow all;"
    echo "        default_type text/plain;"
    echo "        return 403 \"403: your address (\$remote_addr) may not use this server. Allowed: $(echo $ALLOW_LIST). Add a network with API_ALLOW_EXTRA in $LOCAL_CONF, then install.sh --go.\\n\";"
    echo "    }"
    echo ""
    echo "    # The token API for ForgeRange and scripts. It checks the token itself."
    echo "    location /v1/ {"
    echo "        proxy_pass http://127.0.0.1:$API_LOCAL_PORT;"
    echo "        proxy_set_header X-Real-IP \$remote_addr;"
    echo "    }"
    echo ""
    echo "    # The Oxidized web page (and its own API), for people. Login: install.sh --web-user"
    echo "    location / {"
    echo "        auth_basic \"Range config backups\";"
    echo "        auth_basic_user_file $WEB_USERS;"
    echo "        proxy_pass http://127.0.0.1:$WEB_LOCAL_PORT;"
    echo "        proxy_set_header Host \$host;"
    echo "        proxy_set_header X-Real-IP \$remote_addr;"
    echo "    }"
    echo "}"
} > "$tmpd/site"
put "$tmpd/site" "$SITE" 644

if (( ! GO )); then
    say "Test mode: nothing was changed. Run again with --go."
    exit 0
fi

say "9. Start"
ln -sf "$SITE" /etc/nginx/sites-enabled/direwolf-oxidized
rm -f /etc/nginx/sites-enabled/default
nginx -t 2>&1 | sed 's/^/   /'
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
    for net in $ALLOW_LIST; do
        ufw allow from "$net" to any port "$HTTP_PORT" proto tcp >/dev/null
    done
    echo "   opened $HTTP_PORT/tcp in ufw for: $ALLOW_LIST"
fi
systemctl daemon-reload
systemctl enable oxidized.service direwolf-oxidized-api.service nginx.service direwolf-oxapi-work.path >/dev/null 2>&1 || true
run systemctl restart direwolf-oxapi-work.path
if (( CHANGED )) || ! systemctl is-active -q oxidized.service; then
    run systemctl restart oxidized.service
fi
run systemctl restart direwolf-oxidized-api.service
run systemctl reload-or-restart nginx.service
echo "   waiting 60 seconds for Oxidized to start and try the devices ..."
sleep 60

check || true
cat <<EOF

   Next, if not done yet:
     1. sudo bash install.sh --login                    the device login (asked, never saved in git)
     2. sudo bash install.sh --web-user tim             a login for http://<this server>/
     3. sudo bash install.sh --token forgerange control the token for ForgeRange. It sends the device
                                                       list and starts rangeplay changes. It goes in
                                                       FORGERANGE_OXIDIZED_TOKEN in ForgeRange's .env
EOF
