#!/usr/bin/env bash
# install.sh - Dire Wolf range git mirror (git.lab), on the package mirror's box (mirror.lab).
#
# git.lab keeps read-only copies of the GitHub repos in repos.txt. It pulls them from GitHub every
# SYNC_MINUTES on its outside network card, and hands them out on the inside (GREY) card at
# http://git.lab/OWNER/REPO.git. Range boxes run setup.sh once; after that "git clone
# https://github.com/OWNER/REPO" and "git pull" in old clones come from git.lab. No DNS switching.
#
# Before the first --go, give the box its outside card: proxmox/outside-nic.sh --go on pve5.
#
# Usage (run from this folder, inside the mirror box, Ubuntu 24.04):
#   sudo bash install.sh                 test mode: shows what it would do, changes nothing
#   sudo bash install.sh --go            does it (safe to run again), pulls every repo, then checks
#   sudo bash install.sh --check         network cards, firewall, GitHub, every repo, a test clone and push
#   sudo bash install.sh --sync          pulls every repo now (the timer does this every SYNC_MINUTES)
#   sudo bash install.sh --registrar     prints the command for the root primary (registers git.lab)
#
# Safe to run again. Files it replaces are first copied to /var/backups/direwolf-git/.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTINGS="$HERE/git.conf"
TOOLS="$HERE/tools"

ETC_DIR="/etc/direwolf-git"
STATE_DIR="/var/lib/direwolf-git"
WEB_DIR="/var/www/direwolf-git"
NGINX_SITE="/etc/nginx/sites-available/direwolf-git"
NGINX_LINK="/etc/nginx/sites-enabled/direwolf-git"
UNIT_DIR="/etc/systemd/system"
SYSCTL_FILE="/etc/sysctl.d/90-direwolf-no-forward.conf"
FIREWALL_FILE="$ETC_DIR/firewall.nft"
BACKUP_DIR="/var/backups/direwolf-git/$(date +%Y%m%d-%H%M%S)"
SYNC_USER="gitmirror"
OUTSIDE_DEV="eth1"
INSIDE_DEV="eth0"

GO=0
CHECK=0
SYNC=0
REGISTRAR=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)        GO=1 ;;
        --check)     CHECK=1 ;;
        --sync)      SYNC=1 ;;
        --registrar) REGISTRAR=1 ;;
        -h|--help)   sed -n '2,19p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
ok()   { printf '   OK   %s\n' "$*"; }
bad()  { printf '   FAIL %s\n' "$*"; FAILS=$((FAILS + 1)); }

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

# ---- Settings ----
[[ -f "$SETTINGS" ]] || die "Missing git.conf. Run this from the repo folder (assets/grey/git-mirror)."
# shellcheck source=git.conf
source "$SETTINGS"
REPO_FILE="$HERE/$REPO_LIST"
[[ -f "$REPO_FILE" ]] || die "Missing $REPO_LIST. Run this from the repo folder (assets/grey/git-mirror)."

[[ "$SERVER_NAME" =~ ^[a-z0-9.-]+$ ]] || die "SERVER_NAME must be a name like git.lab (got '$SERVER_NAME')."
is_ipv4 "$SERVER_IP"    || die "SERVER_IP is not an IPv4 address: '$SERVER_IP'."
is_ipv4 "$UPSTREAM_DNS" || die "UPSTREAM_DNS is not an IPv4 address: '$UPSTREAM_DNS'."
# Empty OUTSIDE_IP = one network card: GitHub is reached the same way as everything else.
[[ -z "$OUTSIDE_IP" ]] || is_ipv4 "$OUTSIDE_IP" || die "OUTSIDE_IP is not an IPv4 address: '$OUTSIDE_IP'."
[[ "$GIT_DIR" == /* && "$GIT_DIR" != "/" && "$GIT_DIR" =~ ^[A-Za-z0-9/_.-]+$ ]] || die "GIT_DIR must be a plain full path (got '$GIT_DIR')."
[[ "$SYNC_MINUTES" =~ ^[0-9]+$ && "$SYNC_MINUTES" -ge 5 ]] || die "SYNC_MINUTES must be a whole number, 5 or more."

# The repos, without notes and empty lines. Refuse anything that is not OWNER/REPO.
repos=()
while read -r line; do
    line="${line%%#*}"
    line="${line//[[:space:]]/}"
    [[ -n "$line" ]] || continue
    [[ "$line" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$line" != *..* ]] || die "$REPO_LIST: '$line' is not OWNER/REPO."
    repos+=("$line")
done < "$REPO_FILE"
(( ${#repos[@]} > 0 )) || die "$REPO_LIST lists no repos."

# ---------------------------------------------------------------------------
# --registrar: the command for the root primary
# ---------------------------------------------------------------------------
if (( REGISTRAR )); then
    echo "# Run these on the ROOT PRIMARY (root-a), where the registrar is installed."
    echo "# git.lab is the same box as mirror.lab, so it gets the same address."
    echo "# Then re-save zero on the control server (greyctl zero), so a reset keeps git.lab."
    echo
    echo "sudo -u www-data php /opt/registrar/cli.php add-a $SERVER_NAME $SERVER_IP"
    echo "sudo registrar-apply"
    exit 0
fi

(( EUID == 0 )) || die "Run it with sudo."

# ---------------------------------------------------------------------------
# --check
# ---------------------------------------------------------------------------
FAILS=0
check() {
    FAILS=0
    say "Check: network cards, no routing between them"
    local routes net
    routes="$(ip -4 route)"
    if ip -4 -o addr show dev "$INSIDE_DEV" 2>/dev/null | grep -q " $SERVER_IP/"; then ok "$INSIDE_DEV has $SERVER_IP (inside, GREY)"
    else bad "$INSIDE_DEV does not have $SERVER_IP"; fi
    if [[ -z "$OUTSIDE_IP" ]]; then
        ok "one card (OUTSIDE_IP in git.conf is empty)"
    else
        if ip -4 -o addr show dev "$OUTSIDE_DEV" 2>/dev/null | grep -q " $OUTSIDE_IP/"; then ok "$OUTSIDE_DEV has $OUTSIDE_IP (outside)"
        else bad "$OUTSIDE_DEV does not have $OUTSIDE_IP. Run proxmox/outside-nic.sh --go on pve5."; fi
        if grep -q "^default via .* dev $OUTSIDE_DEV" <<<"$routes"; then ok "the internet is out $OUTSIDE_DEV"
        else bad "no default route on $OUTSIDE_DEV"; fi
        for net in $INSIDE_ROUTES; do
            if grep -q "^$net via .* dev $INSIDE_DEV" <<<"$routes"; then ok "range network $net is out $INSIDE_DEV"
            else bad "no route for $net on $INSIDE_DEV (answers to range boxes would go out the wrong card)"; fi
        done
    fi
    if [[ "$(cat /proc/sys/net/ipv4/ip_forward)" == "0" ]]; then ok "forwarding is off (ip_forward = 0)"
    else bad "forwarding is ON: this box would route between the cards"; fi
    if nft list table inet direwolf_git >/dev/null 2>&1; then ok "firewall loaded (outside: only answers come in; nothing is forwarded)"
    else bad "firewall table inet direwolf_git is not loaded"; fi

    say "Check: GitHub (on real internet DNS, $UPSTREAM_DNS)"
    local gh_ip
    gh_ip="$(dig +short +time=3 +tries=2 @"$UPSTREAM_DNS" github.com A 2>/dev/null | grep -E '^[0-9.]+$' | head -n 1 || true)"
    if [[ -n "$gh_ip" ]]; then
        ok "github.com is $gh_ip"
        if timeout 10 bash -c "exec 3<>/dev/tcp/$gh_ip/443" 2>/dev/null; then ok "github.com answers on 443"
        else bad "github.com does not answer on 443"; fi
    else
        bad "could not look up github.com (no internet? the copies stay as they are)"
    fi

    say "Check: the copies"
    local repo line
    for repo in "${repos[@]}"; do
        line="$(grep -F "$repo|" "$STATE_DIR/status" 2>/dev/null | head -n 1 || true)"
        if [[ -z "$line" ]]; then bad "$repo: not pulled yet"
        elif [[ "$(cut -d'|' -f2 <<<"$line")" == "ok" ]]; then ok "$repo: pulled $(cut -d'|' -f3 <<<"$line") ($(cut -d'|' -f5 <<<"$line"))"
        elif [[ "$(cut -d'|' -f3 <<<"$line")" != "never" ]]; then
            warn "$repo: last pull failed ($(cut -d'|' -f6 <<<"$line")). Handing out the copy from $(cut -d'|' -f3 <<<"$line")."
        else bad "$repo: never pulled ($(cut -d'|' -f6 <<<"$line"))"; fi
    done

    say "Check: clone, pull and push through $SERVER_NAME (on this box)"
    local tmp first
    tmp="$(mktemp -d)"
    first="${repos[0]}"
    # Ask nginx on this box directly, by the name git.lab, so the check does not need range DNS.
    local -a local_git=(-c "http.curloptResolve=$SERVER_NAME:80:127.0.0.1" -c credential.helper= -c core.askPass=true)
    if GIT_TERMINAL_PROMPT=0 git "${local_git[@]}" clone --quiet --depth 1 "http://$SERVER_NAME/$first.git" "$tmp/clone" 2>/dev/null; then
        ok "clone of http://$SERVER_NAME/$first.git works"
        if GIT_TERMINAL_PROMPT=0 git "${local_git[@]}" -C "$tmp/clone" push --quiet origin HEAD:refs/heads/direwolf-push-test 2>/dev/null; then
            bad "a push to $SERVER_NAME WORKED. It must be read-only!"
        else
            ok "push is refused (read-only)"
        fi
    else
        bad "clone of http://$SERVER_NAME/$first.git failed"
    fi
    rm -rf "$tmp"
    if git config --system --get "url.http://$SERVER_NAME/.insteadof" >/dev/null 2>&1; then
        ok "this box's own git uses $SERVER_NAME for github.com"
    else
        warn "this box's own git still goes to github.com (setup.sh not applied here)"
    fi

    say "Check: range DNS"
    local answer
    answer="$(dig +short +time=2 +tries=1 "$SERVER_NAME" A 2>/dev/null | head -n 1 || true)"
    if [[ "$answer" == "$SERVER_IP" ]]; then ok "$SERVER_NAME is $SERVER_IP on the range resolver"
    else warn "$SERVER_NAME is '${answer:-not found}' on the range resolver. Register it: sudo bash install.sh --registrar"; fi

    echo
    if (( FAILS )); then echo "$FAILS problem(s). See FAIL above."; return 1; fi
    echo "All good."
}

if (( CHECK )); then
    check
    exit $?
fi

if (( SYNC )); then
    [[ -x /usr/local/sbin/git-mirror-sync ]] || die "Not installed yet. Run: sudo bash install.sh --go"
    exec runuser -u "$SYNC_USER" -- /usr/local/sbin/git-mirror-sync
fi

# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------
(( GO )) || echo "TEST MODE: nothing will change. Add --go to do it."

say "Settings"
outside="no card of its own"
[[ -n "$OUTSIDE_IP" ]] && outside="$OUTSIDE_IP ($OUTSIDE_DEV)"
echo "   name: $SERVER_NAME  inside: $SERVER_IP ($INSIDE_DEV)  outside: $outside"
echo "   copies: $GIT_DIR, pulled every $SYNC_MINUTES min   real DNS for github.com: $UPSTREAM_DNS"
echo "   repos (${#repos[@]}): ${repos[*]}"
if [[ -n "$OUTSIDE_IP" ]] && ! ip -4 -o addr show dev "$OUTSIDE_DEV" 2>/dev/null | grep -q " $OUTSIDE_IP/"; then
    warn "$OUTSIDE_DEV does not have $OUTSIDE_IP yet. Run proxmox/outside-nic.sh --go on pve5 first."
fi

say "Packages"
need=()
for p in git nginx fcgiwrap nftables bind9-dnsutils ca-certificates; do
    dpkg -s "$p" >/dev/null 2>&1 || need+=("$p")
done
if (( ${#need[@]} == 0 )); then
    echo "   all there"
else
    run apt-get update -q
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${need[@]}"
fi

say "No routing between the cards"
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT
cat > "$tmp_dir/sysctl" <<EOF
# Made by assets/grey/git-mirror/install.sh. This box has a card on the range and a card on the real
# internet. It must never pass packets between them.
net.ipv4.ip_forward = 0
net.ipv6.conf.all.forwarding = 0
EOF
put "$tmp_dir/sysctl" "$SYSCTL_FILE" 644
if (( GO )); then
    sysctl -q -p "$SYSCTL_FILE" || warn "could not set forwarding with sysctl here. --check shows what the box has."
fi

# The firewall: nothing new comes in on the outside card, and nothing is ever forwarded.
# Its own table, so it does not touch any other rules on the box.
cat > "$tmp_dir/firewall.nft" <<EOF
# Made by assets/grey/git-mirror/install.sh. Loaded by direwolf-git-firewall.service.
table inet direwolf_git
delete table inet direwolf_git
table inet direwolf_git {
    chain input {
        type filter hook input priority 0; policy accept;
        # Outside card: only answers to what this box asked for (GitHub, the package servers).
        iifname "$OUTSIDE_DEV" ct state established,related accept
        iifname "$OUTSIDE_DEV" drop
    }
    chain forward {
        # Never pass packets between the range and the real internet.
        type filter hook forward priority 0; policy drop;
    }
}
EOF
put "$tmp_dir/firewall.nft" "$FIREWALL_FILE" 644
cat > "$tmp_dir/firewall.service" <<EOF
[Unit]
Description=Dire Wolf git.lab firewall: no forwarding, outside card answers only
Before=network-pre.target
Wants=network-pre.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f $FIREWALL_FILE
ExecStop=/usr/sbin/nft delete table inet direwolf_git

[Install]
WantedBy=multi-user.target
EOF
put "$tmp_dir/firewall.service" "$UNIT_DIR/direwolf-git-firewall.service" 644

say "The copy user and folders"
if id "$SYNC_USER" >/dev/null 2>&1; then
    echo "   user $SYNC_USER is there"
else
    run useradd --system --home-dir "$STATE_DIR" --shell /usr/sbin/nologin "$SYNC_USER"
fi
if (( GO )); then
    install -d -m 755 -o "$SYNC_USER" -g "$SYNC_USER" "$GIT_DIR" "$STATE_DIR" "$WEB_DIR"
    echo "   $GIT_DIR, $STATE_DIR, $WEB_DIR owned by $SYNC_USER"
else
    echo "   would make $GIT_DIR, $STATE_DIR, $WEB_DIR owned by $SYNC_USER"
fi

say "Settings and repo list saved on this server ($ETC_DIR)"
cat > "$tmp_dir/settings" <<EOF
SERVER_NAME=$SERVER_NAME
UPSTREAM_DNS=$UPSTREAM_DNS
GIT_DIR=$GIT_DIR
SYNC_MINUTES=$SYNC_MINUTES
EOF
put "$tmp_dir/settings" "$ETC_DIR/settings" 644
put "$REPO_FILE" "$ETC_DIR/repos.txt" 644

say "Tools"
put "$TOOLS/git-mirror-sync" /usr/local/sbin/git-mirror-sync 755

say "setup.sh for range boxes (http://$SERVER_NAME/setup.sh)"
cat > "$tmp_dir/setup.sh" <<EOF
#!/bin/sh
# setup.sh - send this box's git to the range git mirror ($SERVER_NAME) for github.com.
# Get it with:  curl -fsS http://$SERVER_NAME/setup.sh | sudo sh
# After this, "git clone https://github.com/OWNER/REPO" and "git pull" in old clones use
# $SERVER_NAME. Only repos on http://$SERVER_NAME/ work. Pushing is not possible.
# Undo:  sudo git config --system --unset-all url.http://$SERVER_NAME/.insteadOf
#        sudo git config --system --unset-all url.https://github.com/.pushInsteadOf
set -e
if ! command -v git >/dev/null 2>&1; then
    echo "git is not installed. Install it first: sudo apt install git"
    exit 1
fi
git config --system --unset-all url.http://$SERVER_NAME/.insteadOf 2>/dev/null || true
git config --system --add url.http://$SERVER_NAME/.insteadOf https://github.com/
git config --system --add url.http://$SERVER_NAME/.insteadOf http://github.com/
# Pushes still go to the real GitHub (git.lab refuses them anyway).
git config --system --unset-all url.https://github.com/.pushInsteadOf 2>/dev/null || true
git config --system --add url.https://github.com/.pushInsteadOf https://github.com/
echo "git on this box now gets github.com repos from http://$SERVER_NAME/ (read-only)."
EOF
put "$tmp_dir/setup.sh" "$WEB_DIR/setup.sh" 644

say "The web server (nginx)"
# git-http-backend is git's own web program. It only hands out repos (upload-pack): pushing
# (receive-pack) is refused here by nginx, and by git itself (http.receivepack false).
cat > "$tmp_dir/site" <<EOF
# Made by assets/grey/git-mirror/install.sh: git.lab, read-only copies of GitHub repos.
server {
    listen 80;                       # IPv4 only: the range has no IPv6
    server_name $SERVER_NAME;
    root $WEB_DIR;
    access_log /var/log/nginx/git-access.log;

    location = / {
        try_files /index.html =404;
    }
    location = /setup.sh {
        default_type text/plain;
        try_files /setup.sh =404;
    }

    # Pushing: never.
    location ~ /git-receive-pack\$ {
        return 403 "$SERVER_NAME is read-only. Push to GitHub, not here.\n";
    }

    # Clone and pull: /OWNER/REPO(.git)/info/refs and /OWNER/REPO(.git)/git-upload-pack
    location ~ "^/(?<gitrepo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/(?<gitpath>info/refs|git-upload-pack)\$" {
        if (\$arg_service = "git-receive-pack") {
            return 403 "$SERVER_NAME is read-only. Push to GitHub, not here.\n";
        }
        client_max_body_size 50m;
        fastcgi_read_timeout 600s;
        fastcgi_buffering off;
        include fastcgi_params;
        fastcgi_pass unix:/run/fcgiwrap.socket;
        fastcgi_param SCRIPT_FILENAME /usr/lib/git-core/git-http-backend;
        fastcgi_param GIT_PROJECT_ROOT $GIT_DIR;
        fastcgi_param GIT_HTTP_EXPORT_ALL 1;
        fastcgi_param PATH_INFO /\$gitrepo.git/\$gitpath;
        # The copies belong to $SYNC_USER, the web server runs as www-data. Tell git that is fine.
        # Also allow partial clones (--filter=blob:none --sparse, how range boxes get one folder),
        # and the later "give me this one missing file" requests they make, like GitHub does.
        fastcgi_param GIT_CONFIG_COUNT 3;
        fastcgi_param GIT_CONFIG_KEY_0 safe.directory;
        fastcgi_param GIT_CONFIG_VALUE_0 *;
        fastcgi_param GIT_CONFIG_KEY_1 uploadpack.allowFilter;
        fastcgi_param GIT_CONFIG_VALUE_1 true;
        fastcgi_param GIT_CONFIG_KEY_2 uploadpack.allowAnySHA1InWant;
        fastcgi_param GIT_CONFIG_VALUE_2 true;
    }

    location / {
        return 404 "Not on $SERVER_NAME. The list of repos is at http://$SERVER_NAME/\n";
    }
}
EOF
put "$tmp_dir/site" "$NGINX_SITE" 644
if [[ ! -L "$NGINX_LINK" ]]; then
    run ln -s "$NGINX_SITE" "$NGINX_LINK"
    CHANGED=1
fi

say "Timer (pull every $SYNC_MINUTES minutes)"
cat > "$tmp_dir/sync.service" <<EOF
[Unit]
Description=Dire Wolf git.lab: pull the repos in repos.txt from GitHub
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$SYNC_USER
Group=$SYNC_USER
Nice=10
IOSchedulingClass=idle
ExecStart=/usr/local/sbin/git-mirror-sync
EOF
cat > "$tmp_dir/sync.timer" <<EOF
[Unit]
Description=Dire Wolf git.lab: pull from GitHub every $SYNC_MINUTES minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=${SYNC_MINUTES}min

[Install]
WantedBy=timers.target
EOF
put "$tmp_dir/sync.service" "$UNIT_DIR/direwolf-git-sync.service" 644
put "$tmp_dir/sync.timer"   "$UNIT_DIR/direwolf-git-sync.timer" 644

say "Start"
if (( GO )); then
    systemctl daemon-reload
    systemctl enable --now direwolf-git-firewall.service >/dev/null 2>&1 \
        && systemctl restart direwolf-git-firewall.service \
        || warn "the firewall did not load (see: journalctl -u direwolf-git-firewall)"
    systemctl enable --now fcgiwrap.socket >/dev/null 2>&1 || warn "could not start fcgiwrap.socket"
    nginx -t || die "nginx does not accept the new settings (see above). The old files are in $BACKUP_DIR."
    systemctl enable --now nginx >/dev/null 2>&1 || true
    systemctl reload nginx || systemctl restart nginx
    echo "   nginx reloaded"
    say "Pulling every repo now (the first time copies them whole)"
    # The pull program takes a lock, so this waits if the timer's pull is already running.
    runuser -u "$SYNC_USER" -- /usr/local/sbin/git-mirror-sync || warn "some repos did not pull (see above)"
    # Turn the timer on after the first pull, so the two do not start together.
    systemctl enable --now direwolf-git-sync.timer >/dev/null
    echo "   timer on (every $SYNC_MINUTES minutes)"
    say "This box's own git uses $SERVER_NAME too"
    sh "$WEB_DIR/setup.sh"
else
    echo "   would load the firewall, start fcgiwrap and the timer, reload nginx, pull every repo"
    echo "   and point this box's own git at $SERVER_NAME"
fi

if (( GO )); then
    check || true
    say "Next"
    echo "   1. Register $SERVER_NAME: sudo bash install.sh --registrar shows the command for root-a,"
    echo "      then re-save zero on the control server (greyctl zero)."
    echo "   2. On each range box (once):  curl -fsS http://$SERVER_NAME/setup.sh | sudo sh"
    echo "      README step 4 has a loop for every grey and white box."
else
    echo
    echo "TEST MODE: nothing changed. Add --go to do it."
fi
