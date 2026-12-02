#!/usr/bin/env bash
# install.sh - Dire Wolf range changes: Ansible + rangeplay, on the Oxidized server.
# Ansible logs in to the network gear over SSH and makes config changes from playbooks.
# It uses the device list and the logins Oxidized already has, so set those up there first
# (assets/white/oxidized). No Docker: a private Python venv on Ubuntu 24.04.
#
# Usage (run from this folder, on the Oxidized server):
#   sudo bash install.sh              test mode: shows what it would do, changes nothing
#   sudo bash install.sh --go         does it (or updates after a git pull), then checks
#   sudo bash install.sh --check      versions, device list, logins, can it reach each device
#   sudo bash install.sh --test core  log in to one device with Ansible and run "show version"
#
# Safe to run again. Files it replaces are first copied to /var/backups/direwolf-ansible/.
# No passwords in this folder or in git: Ansible reads the logins from Oxidized's root-only config.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTINGS="$HERE/ansible.conf"

APP="/opt/direwolf-ansible"              # venv, collections, playbooks, ansible.cfg, inventory.py
ETC="/etc/direwolf-ansible"              # rangeplay.conf, site.yml, teams.csv (this server only)
LOG_DIR="/var/log/direwolf-ansible"
STATE="/var/lib/direwolf-ansible"        # Ansible's own home (its known_hosts, temp files)
BACKUP_DIR="/var/backups/direwolf-ansible/$(date +%Y%m%d-%H%M%S)"

GO=0
CHECK=0
TEST_DEVICE=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)       GO=1 ;;
        --check)    CHECK=1 ;;
        --test)     TEST_DEVICE="${2:-}"; shift ;;
        -h|--help)  sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }

run() {
    if (( GO )); then
        printf '   + %s\n' "$*"
        "$@"
    else
        printf '   would run: %s\n' "$*"
    fi
}

# Copy a file into place. $1 = source, $2 = destination, $3 = mode, $4 = owner:group (default root:root).
put() {
    local src="$1" dest="$2" mode="$3" owner="${4:-root:root}"
    if [[ -f "$dest" ]] && cmp -s "$src" "$dest"; then
        printf '   unchanged: %s\n' "$dest"
        return
    fi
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

[[ -f "$SETTINGS" ]] || die "Missing ansible.conf. Run this from the repo folder (assets/white/ansible)."
# shellcheck source=ansible.conf
source "$SETTINGS"

need_root() { [[ $EUID -eq 0 ]] || die "Run as root (sudo)."; }
installed() { [[ -x "$APP/venv/bin/ansible-playbook" && -x /usr/local/sbin/rangeplay ]]; }

# ---- --test: one device, with Ansible ----
if [[ -n "$TEST_DEVICE" ]]; then
    need_root
    installed || die "Run  sudo bash install.sh --go  first."
    say "Ansible test: $TEST_DEVICE (log in, run show version)"
    /usr/local/sbin/rangeplay show "$TEST_DEVICE" "show version"
    exit $?
fi

# ---- --check ----
check() {
    local fails=0
    say "Programs"
    if installed; then
        echo "   ok    $("$APP/venv/bin/ansible" --version 2>/dev/null | head -1)"
        echo "   ok    paramiko $("$APP/venv/bin/python3" -c 'import paramiko; print(paramiko.__version__)')"
        PYTHONWARNINGS=ignore ANSIBLE_CONFIG="$APP/ansible.cfg" "$APP/venv/bin/ansible-galaxy" collection list 2>/dev/null \
            | grep -E '^(cisco\.(ios|asa)|ansible\.(netcommon|utils)) ' | sed 's/^/   ok    /'
    else
        echo "   FAIL  not installed. Run: sudo bash install.sh --go"; fails=$((fails + 1))
    fi

    say "Device list and logins (from Oxidized)"
    if [[ ! -f "$OX_HOME/router.db" || ! -f "$OX_HOME/config" ]]; then
        echo "   FAIL  no Oxidized device list or config in $OX_HOME. Build assets/white/oxidized first."
        fails=$((fails + 1))
    elif installed; then
        /usr/local/sbin/rangeplay hosts all | sed 's/^/ /'
        if /usr/local/sbin/rangeplay hosts all | grep -q '(no login)'; then
            echo "   WAIT  a device has no login. Set it on Oxidized: sudo bash install.sh --login [GROUP]"
        fi
    fi

    say "Can this server reach each device on SSH?"
    local name ip port
    while IFS=, read -r name ip _ _ port; do
        port="${port:-22}"
        if timeout 4 bash -c "exec 3<>/dev/tcp/$ip/$port" 2>/dev/null; then
            echo "   ok    $name ($ip:$port)"
        else
            echo "   FAIL  $name ($ip:$port) does not answer (the Oxidized README has the fixes)"
            fails=$((fails + 1))
        fi
    done < <(grep -hv '^\s*\(#\|$\)' "$OX_HOME/router.db" 2>/dev/null || true)

    echo
    echo "   To try a login:  sudo bash install.sh --test core"
    if (( fails )); then echo "   $fails part(s) failed."; return 1; fi
    echo "   All checks passed."
}

if (( CHECK )); then
    need_root
    check
    exit $?
fi

need_root

say "Range changes (ansible-core $ANSIBLE_CORE_VERSION, paramiko $PARAMIKO_VERSION)"
echo "   Devices and logins: Oxidized ($OX_HOME)"
(( GO )) || echo "   TEST MODE: nothing is changed. Add --go to do it."
[[ -f "$OX_HOME/router.db" ]] || warn "Oxidized is not set up here yet ($OX_HOME/router.db). Build assets/white/oxidized first."

say "1. Packages (Python venv, git for the collections)"
packages=(python3 python3-venv git)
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

say "2. Ansible in its own venv ($APP/venv)"
have_core="$("$APP/venv/bin/python3" -c 'import ansible.release as r; print(r.__version__)' 2>/dev/null || true)"
have_pm="$("$APP/venv/bin/python3" -c 'import paramiko; print(paramiko.__version__)' 2>/dev/null || true)"
if [[ "$have_core" == "$ANSIBLE_CORE_VERSION" && "$have_pm" == "$PARAMIKO_VERSION" ]]; then
    echo "   ansible-core $have_core and paramiko $have_pm are installed"
else
    [[ -x "$APP/venv/bin/python3" ]] || run /usr/bin/python3 -m venv "$APP/venv"
    run "$APP/venv/bin/pip" install --quiet --disable-pip-version-check \
        "ansible-core==$ANSIBLE_CORE_VERSION" "paramiko==$PARAMIKO_VERSION"
fi

say "3. Cisco collections (pinned in requirements.yml)"
if [[ -f "$APP/requirements.yml" ]] && cmp -s "$HERE/requirements.yml" "$APP/requirements.yml" \
        && [[ -d "$APP/collections/ansible_collections/cisco/asa" ]]; then
    echo "   unchanged"
else
    run env PYTHONWARNINGS=ignore "$APP/venv/bin/ansible-galaxy" collection install --force \
        -r "$HERE/requirements.yml" -p "$APP/collections"
fi

tmpd="$(mktemp -d)"
trap 'rm -rf "$tmpd"' EXIT

say "4. Programs, playbooks and settings"
# The inventory runs with the venv's Python (it needs PyYAML to read Oxidized's config).
{ echo "#!$APP/venv/bin/python3"; tail -n +2 "$HERE/tools/inventory.py"; } > "$tmpd/inventory.py"
put "$tmpd/inventory.py" "$APP/inventory.py" 700
put "$HERE/rangeplay.py" /usr/local/sbin/rangeplay 755
put "$HERE/requirements.yml" "$APP/requirements.yml" 644
for f in "$HERE"/playbooks/*.yml; do
    put "$f" "$APP/playbooks/$(basename "$f")" 644
done
# Playbooks removed from git are removed here too.
for f in "$APP"/playbooks/*.yml; do
    [[ -e "$f" ]] || continue
    [[ -f "$HERE/playbooks/$(basename "$f")" ]] || run rm -f "$f"
done

cat > "$tmpd/ansible.cfg" <<EOF
# Made by the Dire Wolf ansible install.sh. Edit ansible.conf and re-run instead.
[defaults]
inventory = $APP/inventory.py
collections_path = $APP/collections
forks = $FORKS
timeout = $TIMEOUT
# Range gear makes new SSH keys when it is rebuilt, so keys are not pinned (the same as Oxidized).
host_key_checking = False
retry_files_enabled = False
deprecation_warnings = False
interpreter_python = auto_silent

[paramiko_connection]
record_host_keys = False

[persistent_connection]
# paramiko speaks the old SSH crypto (diffie-hellman-group1-sha1, ssh-rsa, aes128-cbc) the
# 3750 and 2811s need, as a last choice after the modern kinds.
ssh_type = paramiko
connect_timeout = $TIMEOUT
command_timeout = 60
EOF
put "$tmpd/ansible.cfg" "$APP/ansible.cfg" 644

cat > "$tmpd/rangeplay.conf" <<EOF
# Made by the Dire Wolf ansible install.sh. Edit ansible.conf and re-run instead.
APP="$APP"
ETC="$ETC"
LOG_DIR="$LOG_DIR"
STATE="$STATE"
OXIDIZED_WEB="$OXIDIZED_WEB"
EOF
put "$tmpd/rangeplay.conf" "$ETC/rangeplay.conf" 644

if [[ ! -f "$ETC/site.yml" ]]; then
    cat > "$tmpd/site.yml" <<'EOF'
---
# site.yml - values for the playbooks that are true only for THIS range. Never copy into git.
# Every rangeplay run reads it. Names start with dw_.
#
# dw_syslog_server: 172.16.12.30
EOF
    put "$tmpd/site.yml" "$ETC/site.yml" 600
fi
if [[ ! -f "$ETC/teams.csv" ]]; then
    cat > "$tmpd/teams.csv" <<'EOF'
# teams.csv - which seats each team has, for this class or exercise. Never copy into git.
# One line per seat: team,seat   (seat = the number in the device name: fp-104 -> 104)
# Each team becomes a group, so you can run:  sudo rangeplay show team_red "show route"
# ForgeRange will write this file later; until then, edit it by hand.
#
# red,101
# red,102
# blue,201
EOF
    put "$tmpd/teams.csv" "$ETC/teams.csv" 644
fi
if (( GO )); then
    mkdir -p "$LOG_DIR" "$STATE"
    chmod 750 "$LOG_DIR"
    chmod 700 "$STATE"
fi

if (( ! GO )); then
    say "Test mode: nothing was changed. Run again with --go."
    exit 0
fi

check || true
cat <<EOF

   Next:
     sudo rangeplay hosts all                         every device, group, seat and team
     sudo rangeplay show core "show ip int brief"     try a login (changes nothing)
     sudo rangeplay list                              the playbooks
EOF
