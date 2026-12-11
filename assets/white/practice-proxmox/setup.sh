#!/usr/bin/env bash
# setup.sh - get one Proxmox server ready for ForgeRange Practice labs.
# Run it as root on each practice Proxmox server (the Shell in the web page is fine).
#
#   bash setup.sh                 test mode: shows what it would do, changes nothing
#   bash setup.sh --go            does it (safe to run again: it only adds what is missing)
#   bash setup.sh --check         shows what is set up now
#
# Options:
#   --bridges N        how many private lab bridges to make (default 20)
#   --first N          number of the first bridge (default 1001, so vmbr1001, vmbr1002, ...)
#   --storage NAME     where lab disks go (default local-lvm)
#   --new-token        delete ForgeRange's API token and make a new one (the old one stops working)
#
# What it makes:
#   - a resource pool "practice": ForgeRange may only touch VMs in it (lab templates and lab clones)
#   - private bridges vmbr1001..: no network card, no host address, so no way out and no way in
#   - a user forgerange@pve with no password, and an API token for ForgeRange
#   - a role ForgeRangePractice, given on the pool, the storage and the private bridges only
#
# The token is shown ONCE. It goes into ForgeRange's admin page, never on a VM and never in git.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

GO=0; CHECK=0; NEW_TOKEN=0
BRIDGES=20; FIRST=1001; STORAGE="local-lvm"
POOL="practice"
PVE_USER="forgerange@pve"
TOKEN_NAME="practice"
ROLE="ForgeRangePractice"
BRIDGE_NOTE="ForgeRange practice lab (private: no uplink)"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)        GO=1 ;;
        --check)     CHECK=1 ;;
        --new-token) NEW_TOKEN=1 ;;
        --bridges)   BRIDGES="${2:-}"; shift ;;
        --first)     FIRST="${2:-}"; shift ;;
        --storage)   STORAGE="${2:-}"; shift ;;
        -h|--help)   sed -n '2,23p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok: %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
run()  { if (( GO )); then printf '   + %s\n' "$*"; "$@"; else printf '   would run: %s\n' "$*"; fi; }

# ---------- checks before anything else ----------

[[ "$BRIDGES" =~ ^[0-9]+$ ]] && (( BRIDGES >= 1 && BRIDGES <= 200 )) || die "--bridges must be a number from 1 to 200."
[[ "$FIRST" =~ ^[0-9]+$ ]] && (( FIRST >= 100 && FIRST + BRIDGES - 1 <= 9999 )) || die "--first must be a number from 100, and the last bridge must be 9999 or less."
[[ "$STORAGE" =~ ^[A-Za-z0-9_.-]+$ ]] || die "--storage has odd characters: $STORAGE"
(( EUID == 0 )) || die "Run this as root (the Proxmox web Shell logs you in as root)."
command -v pveversion >/dev/null || die "This is not a Proxmox server (no pveversion)."

NODE="$(hostname -s)"
VERSION="$(pveversion | sed -n 's#^pve-manager/\([0-9][0-9]*\)\..*#\1#p')"
[[ -n "$VERSION" ]] || die "Could not read the Proxmox version from: $(pveversion)"
(( VERSION >= 8 )) || die "Proxmox $VERSION is too old. Needs 8.0 or newer (it checks who may use which bridge)."

# Proxmox 9 split the old VM.Monitor privilege into VM.GuestAgent.* ones.
# ForgeRange uses the guest agent to find a VM's address and to write each student's flag.
if (( VERSION >= 9 )); then
    AGENT_PRIVS="VM.GuestAgent.Audit VM.GuestAgent.FileRead VM.GuestAgent.FileWrite VM.GuestAgent.Unrestricted"
else
    AGENT_PRIVS="VM.Monitor"
fi
ROLE_PRIVS="VM.Allocate VM.Clone VM.Audit VM.Console VM.PowerMgmt \
VM.Config.CPU VM.Config.Memory VM.Config.Network VM.Config.Options VM.Config.Cloudinit VM.Config.Disk VM.Config.HWType \
$AGENT_PRIVS Datastore.AllocateSpace Datastore.Audit Pool.Audit VM.Backup"

bridge_name() { echo "vmbr$(( FIRST + $1 ))"; }
LAST_BRIDGE="$(bridge_name $(( BRIDGES - 1 )))"

# ---------- small readers (all read-only) ----------

pool_exists()   { pveum pool list --output-format json 2>/dev/null | grep -q "\"poolid\":\"$POOL\""; }
user_exists()   { pveum user list --output-format json 2>/dev/null | grep -q "\"userid\":\"$PVE_USER\""; }
role_exists()   { pveum role list --output-format json 2>/dev/null | grep -q "\"roleid\":\"$ROLE\""; }
token_exists()  { pveum user token list "$PVE_USER" --output-format json 2>/dev/null | grep -q "\"tokenid\":\"$TOKEN_NAME\""; }
storage_exists(){ pvesm status --storage "$STORAGE" >/dev/null 2>&1; }
# Every network interface name on this node, one per line.
all_ifaces()    { pvesh get "/nodes/$NODE/network" --output-format json 2>/dev/null | grep -o '"iface":"[^"]*"' | cut -d'"' -f4; }
# The "bridge_ports" of one bridge ("" when it has none).
bridge_ports()  { pvesh get "/nodes/$NODE/network/$1" --output-format json 2>/dev/null | grep -o '"bridge_ports":"[^"]*"' | cut -d'"' -f4 || true; }
acl_has()       { pveum acl list --output-format json 2>/dev/null | tr '{' '\n' | grep "\"path\":\"$1\"" | grep "\"roleid\":\"$2\"" | grep -q "\"ugid\":\"$3\""; }

# ---------- --check ----------

if (( CHECK )); then
    say "Practice Proxmox: $NODE (Proxmox $VERSION)"
    pool_exists    && ok "pool $POOL"            || warn "no pool $POOL"
    storage_exists && ok "storage $STORAGE"      || warn "no storage $STORAGE"
    role_exists    && ok "role $ROLE"            || warn "no role $ROLE"
    user_exists    && ok "user $PVE_USER"        || warn "no user $PVE_USER"
    token_exists   && ok "token $PVE_USER!$TOKEN_NAME (the secret is not shown again)" || warn "no token $PVE_USER!$TOKEN_NAME"
    ifaces="$(all_ifaces)"
    have=0; missing=""
    for (( i = 0; i < BRIDGES; i++ )); do
        b="$(bridge_name "$i")"
        if grep -qx "$b" <<<"$ifaces"; then have=$(( have + 1 )); else missing="$missing $b"; fi
    done
    (( have == BRIDGES )) && ok "bridges $(bridge_name 0)..$LAST_BRIDGE (all $BRIDGES)" || warn "bridges: $have of $BRIDGES, missing:$missing"
    say "VMs in the $POOL pool"
    pvesh get "/pools/$POOL" --output-format json 2>/dev/null | grep -o '"vmid":[0-9]*' | cut -d: -f2 | tr '\n' ' ' || true
    echo
    exit 0
fi

if (( GO )); then
    say "Setting up $NODE (Proxmox $VERSION) for ForgeRange Practice labs"
else
    say "TEST MODE: nothing changes. Run again with --go to do it. ($NODE, Proxmox $VERSION)"
fi

# ---------- 1. storage ----------

say "1. Storage for lab disks: $STORAGE"
storage_exists || die "There is no storage called $STORAGE. See 'pvesm status' and use --storage NAME."
ok "$STORAGE is there"

# ---------- 2. pool ----------

say "2. Pool '$POOL' (ForgeRange may only touch VMs in it)"
if pool_exists; then ok "already there"; else run pveum pool add "$POOL" --comment "ForgeRange practice labs: templates and lab clones"; fi

# ---------- 3. private bridges ----------

say "3. Private lab bridges $(bridge_name 0) to $LAST_BRIDGE (no network card, no address)"
ifaces="$(all_ifaces)"
made=0
for (( i = 0; i < BRIDGES; i++ )); do
    b="$(bridge_name "$i")"
    if grep -qx "$b" <<<"$ifaces"; then
        ports="$(bridge_ports "$b")"
        if [[ -n "$ports" ]]; then
            die "$b already exists and is connected to '$ports'. A lab bridge must have no network card. Pick other numbers with --first."
        fi
        continue
    fi
    run pvesh create "/nodes/$NODE/network" --iface "$b" --type bridge --autostart 1 --comments "$BRIDGE_NOTE"
    made=$(( made + 1 ))
done
if (( made > 0 )); then
    # Proxmox writes new bridges to a pending file; this applies them (the same as "Apply Configuration").
    run pvesh set "/nodes/$NODE/network"
else
    ok "all $BRIDGES bridges already there"
fi

# ---------- 4. role ----------

say "4. Role '$ROLE' (what ForgeRange may do)"
if role_exists; then
    # Re-set it every time, so a newer copy of this script can change the list.
    run pveum role modify "$ROLE" --privs "$ROLE_PRIVS"
else
    run pveum role add "$ROLE" --privs "$ROLE_PRIVS"
fi

# ---------- 5. user ----------

say "5. User '$PVE_USER' (no password: it can only log in with its token)"
if user_exists; then ok "already there"; else run pveum user add "$PVE_USER" --comment "ForgeRange practice labs (API token only)"; fi

# ---------- 6. permissions ----------

say "6. Permissions (only the pool, the lab storage, this node's status and the lab bridges)"
grant() {   # $1 path, $2 role, $3 propagate (1 or 0)
    if acl_has "$1" "$2" "$PVE_USER"; then printf '   ok: %s %s\n' "$2" "$1"; return; fi
    run pveum acl modify "$1" --users "$PVE_USER" --roles "$2" --propagate "$3"
}
grant "/pool/$POOL"         "$ROLE"            1
grant "/storage/$STORAGE"   "PVEDatastoreUser" 0
grant "/nodes/$NODE"        "PVEAuditor"       0
for (( i = 0; i < BRIDGES; i++ )); do
    grant "/sdn/zones/localnetwork/$(bridge_name "$i")" "PVESDNUser" 0
done

# ---------- 7. token ----------

say "7. API token '$PVE_USER!$TOKEN_NAME'"
if token_exists && (( NEW_TOKEN )); then
    run pveum user token remove "$PVE_USER" "$TOKEN_NAME"
fi
if token_exists && (( ! NEW_TOKEN )); then
    ok "already there (its secret was shown when it was made; use --new-token to make a new one)"
else
    if (( GO )); then
        echo
        # --privsep 0: the token has exactly the user's permissions above, no more.
        # JSON output, so the secret can be shown alone on its line (the table
        # output has border characters that get copied with it).
        out="$(pveum user token add "$PVE_USER" "$TOKEN_NAME" --privsep 0 --comment "ForgeRange practice labs" --output-format json)"
        secret="$(printf '%s' "$out" | grep -o '"value": *"[^"]*"' | cut -d'"' -f4)"
        if [[ -z "$secret" ]]; then
            echo "   Could not read the secret from pveum's answer. Make a new one: bash setup.sh --go --new-token" >&2
            exit 1
        fi
        echo
        echo "   ForgeRange's token for $NODE. It is shown ONLY NOW."
        echo "   In ForgeRange (Admin -> Proxmox -> Add node): username $PVE_USER!$TOKEN_NAME,"
        echo "   password = the line below (select just that line)."
        echo "   Do not save it in a file, put it on a VM, paste it in a chat or commit it."
        echo
        echo "$secret"
        echo
    else
        printf '   would run: pveum user token add %s %s --privsep 0 (and show the secret once)\n' "$PVE_USER" "$TOKEN_NAME"
    fi
fi

say "Done."
if (( GO )); then
    echo "   Check it any time:  bash setup.sh --check"
else
    echo "   Nothing changed. Run:  bash setup.sh --go"
fi
