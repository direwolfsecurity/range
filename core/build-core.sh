#!/usr/bin/env bash
# shellcheck disable=SC2016  # the single-quoted scripts run inside the box, with their own $1 $2
# build-core.sh - build the whole grey core on one Proxmox host, from nothing, in the right order.
#
# Run it on the Proxmox host (pve5) as root, from a clone of the range repo:
#   bash build-core.sh                         test mode: shows the plan, changes nothing
#   bash build-core.sh --go                    build (or rebuild) every box in core.conf
#   bash build-core.sh --go --only whois,geoip only these boxes (for example after a git pull)
#   bash build-core.sh --go --from names       start at a later step (see --steps)
#   bash build-core.sh --check                 checks only: each box, greyctl, core-check
#   bash build-core.sh --steps                 list the steps
# Options:
#   --conf FILE        another settings file (default: core.conf next to this script)
#   --replace-zero     save greyctl's "zero" snapshot again even if it exists
#   --no-zero          do not save the "zero" snapshot
#   --storage ID       put every NEW container's disk on this storage (ignores the 8th BOXES field)
#   --disks            show this server's drives and which one could hold the big disks, then stop
#   --data-disk DEV    make the "rangedata" storage on this spare drive (like /dev/sdb), if this
#                      server does not have it yet. Never the drive Proxmox runs from.
#   --erase-disk SERIAL  needed as well when that drive is not empty: EVERYTHING ON IT IS ERASED.
#                      SERIAL is the drive's serial number, as --disks shows it
#   --skip BOX,BOX     leave these out (for example mirror on a small server). Also takes the
#                      extras that live on a box: packages, git (on mirror), portal (on check)
#   --unattended       no questions (for ForgeRange or a script): no tmux question, and the root
#                      password for new containers comes from the file in CORE_ROOT_PASSWORD_FILE
#                      (read once, then deleted) or is not set at all
#
# Safe to run again: every step checks what is there first, and every install script it calls
# is itself safe to run again. It never deletes a container.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="$HERE/core.conf"
GO=0
CHECK_ONLY=0
ONLY=""
FROM=""
REPLACE_ZERO=0
NO_ZERO=0
STORAGE_ALL=""
SHOW_DISKS=0
DATA_DISK=""
ERASE_DISK=""
SKIP=""
UNATTENDED=0

# The steps, in order. Each one is a function below called step_<name>.
STEPS=(preflight create push roots resolver servers names keys tls check zero)

usage() { sed -n '3,31p' "$0" | sed 's/^# \{0,1\}//'; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)           GO=1 ;;
        --check)        CHECK_ONLY=1 ;;
        --only)         ONLY="${2:-}"; shift ;;
        --from)         FROM="${2:-}"; shift ;;
        --conf)         CONF="${2:-}"; shift ;;
        --replace-zero) REPLACE_ZERO=1 ;;
        --no-zero)      NO_ZERO=1 ;;
        --storage)      STORAGE_ALL="${2:-}"; shift ;;
        --disks)        SHOW_DISKS=1 ;;
        --data-disk)    DATA_DISK="${2:-}"; shift ;;
        --erase-disk)   ERASE_DISK="${2:-}"; shift ;;
        --skip)         SKIP="${2:-}"; shift ;;
        --unattended)   UNATTENDED=1 ;;
        --steps)        printf '%s\n' "${STEPS[@]}"; exit 0 ;;
        -h|--help)      usage; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n\e[1m== %s\e[0m\n' "$*"; }
# With --unattended, one plain line per step ("@@step NAME") so a program (ForgeRange) can follow along,
# and one "@@asset NAME CTID IP NET" per box, which ForgeRange adds to its Range inventory.
mark() { (( UNATTENDED )) && printf '@@%s\n' "$*"; return 0; }
info() { printf '   %s\n' "$*"; }
ok()   { printf '   \e[32mok\e[0m    %s\n' "$*"; }
warn() { printf '   \e[33mWARN\e[0m  %s\n' "$*"; }
die()  { printf '\n   \e[31mERROR\e[0m %s\n' "$*" >&2; exit 1; }

[[ -f "$CONF" ]] || die "No settings file: $CONF"
# shellcheck source=core.conf
source "$CONF"
DATA_STORAGE="${DATA_STORAGE:-rangedata}"
REPO_DIR="${REPO_DIR:-$(cd "$HERE/.." && pwd)}"

# ---------------------------------------------------------------------------
# The boxes: read the BOXES lines from core.conf into small tables.
# ---------------------------------------------------------------------------
# Every job this script knows. The order here is the build order.
KNOWN=(root-a root-b resolver rdns ca check whois geoip mqtt mirror syslog control checker)
# The boxes with an install.sh (the root and resolver boxes have their own steps).
SERVERS=(rdns ca check whois geoip mqtt mirror syslog control checker)

declare -A ID IP NET CORES MEM DISK STORE
NAMES=()
for line in "${BOXES[@]}"; do
    read -r name id ip net cores mem disk store extra <<< "$line"
    [[ -n "${disk:-}" && -z "${extra:-}" ]] || die "core.conf: this BOXES line needs 7 fields (8 with a storage): $line"
    [[ " ${KNOWN[*]} " == *" $name "* ]] || die "core.conf: '$name' is not a job I know. Use one of: ${KNOWN[*]}"
    [[ "$id" =~ ^[0-9]+$ ]] || die "core.conf: '$id' is not a container ID ($name)"
    [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "core.conf: '$ip' is not an address ($name)"
    [[ "$net" == grey || "$net" == white ]] || die "core.conf: network must be grey or white ($name)"
    [[ -z "${ID[$name]:-}" ]] || die "core.conf: '$name' is listed twice"
    [[ ",$SKIP," == *",$name,"* ]] && continue     # --skip: as if its line had a # in front
    ID[$name]="$id"; IP[$name]="$ip"; NET[$name]="$net"
    CORES[$name]="$cores"; MEM[$name]="$mem"; DISK[$name]="$disk"
    STORE[$name]="${store:-$STORAGE}"      # an 8th field puts this box's disk somewhere else
    [[ -n "$STORAGE_ALL" ]] && STORE[$name]="$STORAGE_ALL"   # --storage wins over both
done
for name in "${KNOWN[@]}"; do
    [[ -n "${ID[$name]:-}" ]] && NAMES+=("$name")
done
for need in root-a root-b resolver; do
    [[ -n "${ID[$need]:-}" ]] || die "core.conf: '$need' is required"
done

has() { [[ -n "${ID[$1]:-}" ]]; }

# --only: the boxes to work on. The other boxes are still read (their addresses are needed).
declare -A WANT
if [[ -n "$ONLY" ]]; then
    IFS=',' read -r -a only_list <<< "$ONLY"
    for n in "${only_list[@]}"; do
        has "$n" || die "--only: '$n' is not in core.conf"
        WANT[$n]=1
    done
else
    for n in "${NAMES[@]}"; do WANT[$n]=1; done
fi
wanted() { has "$1" && [[ -n "${WANT[$1]:-}" ]]; }

# Extras: more services that live on a box of the list above. Each has its own folder and script,
# and runs right after its box's install.sh. --skip leaves one out by name.
#   packages = the range's own signed package repo (dw-register and friends) and register.lab
#   git      = git.lab, read-only copies of the GitHub repos
#   portal   = portal.lab, the students' start page
extras_on() {   # $1 box name: its extras, in order
    local extra list=""
    case "$1" in
        mirror) list="packages git" ;;
        check)  list="portal" ;;
    esac
    for extra in $list; do
        [[ ",$SKIP," == *",$extra,"* ]] || echo "$extra"
    done
}
extra_dir() {   # the extra's folder in the repo
    case "$1" in
        packages) echo "assets/grey/mirrors" ;;
        git)      echo "assets/grey/git-mirror" ;;
        portal)   echo "assets/grey/portal" ;;
    esac
}
extra_script() { if [[ "$1" == packages ]]; then echo repo.sh; else echo install.sh; fi; }

# Each box's folders from the repo (paths inside REPO_DIR), with its extras' folders.
folders_for() {
    local extra
    box_folders "$1"
    for extra in $(extras_on "$1"); do
        [[ "$extra" == packages ]] || extra_dir "$extra"     # packages is in the mirror's own folder
    done
}
box_folders() {
    case "$1" in
        root-a|root-b|resolver) echo "assets/grey/root-dns" ;;
        rdns)    echo "assets/grey/reverse-dns network/registry" ;;
        ca)      echo "assets/grey/ca" ;;
        check)   echo "assets/grey/connectivity-check" ;;
        whois)   echo "assets/grey/whois network/registry" ;;
        geoip)   echo "assets/grey/geoip network/registry" ;;
        mqtt)    echo "assets/grey/mqtt" ;;
        mirror)  echo "assets/grey/mirrors" ;;
        syslog)  echo "assets/white/syslog" ;;
        control) echo "assets/white/control network/registry assets/white/core-check" ;;
        checker) echo "assets/white/checker assets/white/core-check" ;;
    esac
}

# The folder inside the box where its install.sh lives.
asset_dir() {
    case "$1" in
        rdns)    echo "$DEST_DIR/assets/grey/reverse-dns" ;;
        ca)      echo "$DEST_DIR/assets/grey/ca" ;;
        check)   echo "$DEST_DIR/assets/grey/connectivity-check" ;;
        whois)   echo "$DEST_DIR/assets/grey/whois" ;;
        geoip)   echo "$DEST_DIR/assets/grey/geoip" ;;
        mqtt)    echo "$DEST_DIR/assets/grey/mqtt" ;;
        mirror)  echo "$DEST_DIR/assets/grey/mirrors" ;;
        syslog)  echo "$DEST_DIR/assets/white/syslog" ;;
        control) echo "$DEST_DIR/assets/white/control" ;;
        checker) echo "$DEST_DIR/assets/white/checker" ;;
        *)       echo "$DEST_DIR/assets/grey/root-dns" ;;
    esac
}

# The range DNS a box uses: the resolver asks itself.
range_dns_for() { if [[ "$1" == resolver ]]; then echo "127.0.0.1"; else echo "$RANGE_DNS"; fi; }

# ---------------------------------------------------------------------------
# Running things inside a box
# ---------------------------------------------------------------------------
# pct exec starts with almost no PATH (that is why greyctl needs its full path there), so every
# command runs through bash with a normal PATH. pct exec passes our input on to the box, so
# in_ct and in_dir give it none (otherwise it would eat the lines of a loop around it).
# Data goes INTO a box only as a file, with put_in_box (pct push), never through a pipe into
# pct exec: on pve5 that pipe sometimes broke half way (exit codes 141 and 129, 2026-12-01).
# A pipe AFTER pct exec runs here on the Proxmox host, not in the box.
BOX_ENV='export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive'

in_ct() {   # $1 box name, then the command and its arguments
    local name="$1"; shift
    pct exec "${ID[$name]}" -- bash -c "$BOX_ENV; \"\$@\"" _ "$@" < /dev/null
}

# Our own folder on this host for files on their way into a box. Root only; emptied at the end.
WORK_DIR="$(mktemp -d /root/.build-core.XXXXXX)"
chmod 700 "$WORK_DIR"

put_in_box() {   # $1 box name, $2 file on this host, $3 path in the box (made mode 600)
    pct push "${ID[$1]}" "$2" "$3" --perms 0600
}

in_dir() {  # $1 box name, $2 folder, then the command
    local name="$1" dir="$2"; shift 2
    pct exec "${ID[$name]}" -- bash -c "$BOX_ENV; cd \"\$1\" && shift && \"\$@\"" _ "$dir" "$@" < /dev/null
}

# Logs: one file per box, root-only. Passwords that the install scripts show once stay on the
# screen but are hidden in the log files.
LOG_DIR="/root/core-build-logs/$(date +%Y%m%d-%H%M%S)"
redact() {
    awk '
        /pass: / { sub(/pass: [^ ]+/, "pass: (hidden in this log)") }
        hide && (/^ *$/ || /^== / || /^   You only need/ || /^   Lost one/) { hide = 0 }
        hide { print "   (hidden in this log)"; fflush(); next }
        /ADMIN PROVISIONER PASSWORD|NEW PASSWORDS/ { hide = 1 }
        { print; fflush() }'
}

# Run a command in a box, show it on screen and keep a copy in the box's log.
LOGGED_SOFT=0
logged() {  # $1 box name, then what to run (in_ct or in_dir arguments)
    local name="$1"; shift
    if (( ! GO )); then
        info "would run in $name: ${*:3}"
        return 0
    fi
    install -d -m 700 "$LOG_DIR"
    printf '\n----- %s: %s\n' "$(date '+%H:%M:%S')" "${*:2}" | tee -a "$LOG_DIR/$name.log" >/dev/null
    local rc=0
    "$@" 2>&1 | tee >(sed 's/\x1b\[[0-9;]*m//g' | redact >> "$LOG_DIR/$name.log") || rc=$?
    chmod 600 "$LOG_DIR/$name.log"
    (( LOGGED_SOFT )) && return "$rc"
    if (( rc != 0 )); then
        die "That failed in $name (exit code $rc). Fix it, then run again with --from $CURRENT_STEP --only $name.
         The log is $LOG_DIR/$name.log"
    fi
}

# ---------------------------------------------------------------------------
# Internet DNS, only while a box installs packages
# ---------------------------------------------------------------------------
# Proxmox writes the container's DNS setting (the range resolver) into /etc/resolv.conf at every
# start. While a box installs packages, we put internet DNS there for a few minutes and then put
# the range resolver back. If the script is stopped half way, rebooting the box also puts it back.
write_resolv() {   # $1 box name, $2 DNS server
    in_ct "$1" bash -c 'rm -f /etc/resolv.conf; printf "# written by build-core.sh\nnameserver %s\n" "$1" > /etc/resolv.conf' _ "$2"
}
INTERNET_ON=()
internet_dns_on() {
    (( GO )) || return 0
    write_resolv "$1" "$BUILD_DNS"
    INTERNET_ON+=("$1")
}
internet_dns_off() {
    (( GO )) || return 0
    write_resolv "$1" "$(range_dns_for "$1")" || true
    local keep=() n
    for n in "${INTERNET_ON[@]}"; do [[ "$n" != "$1" ]] && keep+=("$n"); done
    INTERNET_ON=("${keep[@]}")
}
put_dns_back() {
    local n
    for n in "${INTERNET_ON[@]}"; do internet_dns_off "$n" || true; done
    rm -rf "${WORK_DIR:?}"
}
trap put_dns_back EXIT
# If anything stops the script without its own message, say where.
set -o errtrace
trap 'printf "\n   \e[31mSTOPPED\e[0m at build-core.sh line %s: %s (exit code %s)\n" "$LINENO" "$BASH_COMMAND" "$?" >&2' ERR

# ---------------------------------------------------------------------------
# Proxmox helpers
# ---------------------------------------------------------------------------
ct_exists() { [[ -f "/etc/pve/lxc/$1.conf" ]]; }

ct_ip() {   # the address on net0 of container $1 (empty if none)
    { pct config "$1" 2>/dev/null || true; } | sed -n 's/^net0:.*[,]ip=\([0-9.]*\)\/.*/\1/p'
}

id_in_use_elsewhere() {   # true if ID $1 is a VM, or a container on another node
    [[ -f "/etc/pve/qemu-server/$1.conf" ]] && return 0
    ct_exists "$1" && return 1
    compgen -G "/etc/pve/nodes/*/qemu-server/$1.conf" >/dev/null || compgen -G "/etc/pve/nodes/*/lxc/$1.conf" >/dev/null
}

who_has_ip() {  # the container ID on this host that already uses address $1, if any
    { grep -l "ip=$1/" /etc/pve/lxc/*.conf 2>/dev/null || true; } | head -n1 | sed 's#.*/##; s#\.conf$##'
}

wait_for_box() {  # wait until box $1 runs and has its address
    local name="$1"
    for _ in $(seq 1 60); do
        if pct exec "${ID[$name]}" -- ip -4 -o addr show < /dev/null 2>/dev/null | grep -q " ${IP[$name]}/"; then
            return 0
        fi
        sleep 2
    done
    die "$name (${ID[$name]}) did not come up with ${IP[$name]} within 2 minutes."
}

# ---------------------------------------------------------------------------
# Drives: the big storage (DATA_STORAGE, "rangedata") on a spare drive
# ---------------------------------------------------------------------------
# A new Proxmox server has only the storage its installer made. The mirror's 200 GB disk goes on
# rangedata, so on a new server this script can make it: a thin pool on a whole spare drive, with
# Proxmox's own commands (the same as Disks > LVM-Thin > Create on its web page).
# Nothing is erased unless the drive was named with --data-disk AND its serial with --erase-disk.

disk_devices() {   # the whole drives of this server (no CD drives, USB card readers, zvols ...)
    lsblk -dnpro NAME | grep -E '^/dev/(sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+)$' || true
}

vm_using_disk() {   # the config of a VM that was given drive $1 itself, if any
    local link conf names=("$1")
    for link in /dev/disk/by-id/*; do
        [[ -e "$link" && "$(readlink -f "$link")" == "$1" ]] && names+=("$link")
    done
    for conf in /etc/pve/qemu-server/*.conf; do
        [[ -f "$conf" ]] || continue
        for link in "${names[@]}"; do
            if grep -qE -- "${link//./\\.}([,[:space:]]|\$)" "$conf"; then echo "$conf"; return 0; fi
        done
    done
}

# Look at drive $1. Sets:
#   D_STATE   empty (nothing on it) | old (something on it, nothing uses it) | used (hands off)
#   D_NOTE    what is on it, or why it is off limits
#   D_BYTES, D_SERIAL (the /dev name when it has no serial number), D_MODEL
disk_look() {
    local dev="$1" kinds mounts formats marks way vm
    D_BYTES="$(lsblk -bdnro SIZE "$dev" | tr -cd '0-9')"
    D_SERIAL="$(lsblk -dno SERIAL "$dev" | tr -cd 'A-Za-z0-9._:-')"
    D_SERIAL="${D_SERIAL:-$dev}"
    D_MODEL="$(lsblk -dno MODEL "$dev" | tr -d '|' | sed 's/^ *//; s/ *$//')"
    way="$(lsblk -dnro TRAN "$dev")"
    kinds="$(lsblk -nro TYPE "$dev" | { grep -vxE 'disk|part' || true; } | sort -u | paste -sd' ')"
    mounts="$(lsblk -nro MOUNTPOINTS "$dev" | { grep -v '^[[:space:]]*$' || true; } | paste -sd' ')"
    formats="$(lsblk -nro FSTYPE "$dev" | { grep -v '^[[:space:]]*$' || true; } | sort -u | paste -sd' ')"
    vm="$(vm_using_disk "$dev")"
    D_STATE=used
    if   [[ -n "$mounts" ]];  then D_NOTE="this server is using it (mounted)"
    elif [[ -n "$kinds" ]];   then D_NOTE="this server is using it ($kinds)"
    elif [[ -n "$vm" ]];      then D_NOTE="a VM uses this drive ($(basename "$vm" .conf))"
    elif [[ "$formats" =~ LVM2_member|zfs_member|ceph_bluestore ]]; then
        D_NOTE="it holds a storage pool ($formats)"
    elif [[ ! "$way" =~ ^(sata|ata|sas|spi|nvme|virtio|)$ ]]; then
        D_NOTE="not an internal drive ($way)"
    else
        # wipefs without --all only reads: it lists every label it knows (file systems, RAID, partitions).
        marks="$(wipefs --noheadings --output TYPE "$dev" 2>/dev/null | sort -u | paste -sd' ')" \
            || { D_NOTE="could not read what is on it"; return 0; }
        if [[ -n "$marks$formats" || "$(lsblk -nro NAME "$dev" | wc -l)" -gt 1 ]]; then
            D_STATE=old; D_NOTE="not empty: ${marks:-$formats}"
            [[ "$marks $formats" == *raid_member* ]] && D_NOTE="$D_NOTE (part of an old RAID set)"
        else
            D_STATE=empty; D_NOTE="empty"
        fi
    fi
    return 0
}

show_disks() {   # a table for a person, and "@@disk" lines for ForgeRange
    local dev
    printf '   %-14s %8s  %-22s %-24s %s\n' drive size serial model "what is on it"
    for dev in $(disk_devices); do
        disk_look "$dev"
        printf '   %-14s %5s GB  %-22s %-24s %s\n' "$dev" "$(( D_BYTES / 1000000000 ))" "$D_SERIAL" "$D_MODEL" "$D_NOTE"
        mark "disk $dev|$D_BYTES|$D_STATE|$D_SERIAL|$D_MODEL|$D_NOTE"
    done
}

store_exists() { pvesm status --storage "$1" >/dev/null 2>&1; }

check_data_disk() {   # is DATA_DISK safe to use, and at least $1 GB?
    [[ $'\n'"$(disk_devices)"$'\n' == *$'\n'"$DATA_DISK"$'\n'* ]] \
        || die "--data-disk: '$DATA_DISK' is not a whole drive of this server. See: bash build-core.sh --disks"
    disk_look "$DATA_DISK"
    [[ "$D_STATE" != used ]] || die "--data-disk: hands off $DATA_DISK: $D_NOTE. Pick another drive (--disks shows them)."
    (( D_BYTES / 1024 / 1024 / 1024 > $1 )) || die "--data-disk: $DATA_DISK is too small. The build needs $1 GB on it."
    [[ "$D_STATE" == empty || "$ERASE_DISK" == "$D_SERIAL" ]] \
        || die "$DATA_DISK ($D_MODEL) is $D_NOTE. Nothing was changed.
         If you need nothing on it, run again with:  --erase-disk $D_SERIAL"
}

# Every storage a NEW container will go on must exist on this host (Datacenter > Storage, the ID
# column). Only DATA_STORAGE can be made by this script.
MAKE_DATA=0
DATA_GB=0
check_storages() {
    local name store status data_boxes=() total=0 dev spare=""
    for name in "${NAMES[@]}"; do
        wanted "$name" || continue
        ct_exists "${ID[$name]}" && continue
        store="${STORE[$name]}"
        [[ "$store" == "$STORAGE" ]] && total=$(( total + DISK[$name] ))
        store_exists "$store" && continue
        [[ "$store" == "$DATA_STORAGE" ]] \
            || die "$name: no storage called '$store' on this host. 'pvesm status' lists them. Fix it in core.conf."
        data_boxes+=("$name"); DATA_GB=$(( DATA_GB + DISK[$name] ))
    done
    if (( ${#data_boxes[@]} == 0 )); then
        [[ -z "$DATA_DISK" ]] || info "--data-disk is not needed: this server has the storages it needs. $DATA_DISK is left alone."
        return 0
    fi

    say "This server has no storage called $DATA_STORAGE (for: ${data_boxes[*]}, $DATA_GB GB)"
    show_disks
    if [[ -n "$DATA_DISK" ]]; then
        check_data_disk "$DATA_GB"
        MAKE_DATA=1
        ok "$DATA_STORAGE goes on $DATA_DISK ($D_MODEL, $D_NOTE)"
        return 0
    fi
    for dev in $(disk_devices); do
        disk_look "$dev"
        [[ "$D_STATE" != used ]] && (( D_BYTES / 1024 / 1024 / 1024 > DATA_GB )) && spare="${spare:-$dev}"
    done
    if [[ -n "$spare" ]]; then
        local how="Pick a spare drive for it: --data-disk $spare (or put every disk on one storage: --storage $STORAGE)"
        (( GO )) && die "$how"
        warn "$how. The real build stops here without that."
        return 0
    fi
    # One drive only: use the installer's storage, if it has the room.
    status="$(pvesm status --storage "$STORAGE" 2>/dev/null | awk 'NR > 1 {print int($6 / 1024 / 1024)}')"
    (( ${status:-0} > total + DATA_GB )) \
        || die "No spare drive, and $STORAGE has ${status:-0} GB free of the $(( total + DATA_GB )) GB this build needs.
         Leave the big one out: --skip mirror"
    for name in "${data_boxes[@]}"; do STORE[$name]="$STORAGE"; done
    ok "no spare drive, so ${data_boxes[*]} goes on $STORAGE too ($status GB free)"
}

make_data_storage() {
    (( MAKE_DATA )) || return 0
    say "The $DATA_STORAGE storage on $DATA_DISK"
    local node; node="$(hostname -s)"
    if (( ! GO )); then
        [[ "$D_STATE" == empty ]] || info "would ERASE $DATA_DISK ($D_MODEL, serial $D_SERIAL)"
        info "would make a thin pool called $DATA_STORAGE on it and add it to Proxmox"
        return 0
    fi
    check_data_disk "$DATA_GB"        # look once more, right before touching it
    if [[ "$D_STATE" != empty ]]; then
        info "erasing $DATA_DISK ($D_MODEL, serial $D_SERIAL)"
        pvesh set "/nodes/$node/disks/wipedisk" --disk "$DATA_DISK"
        udevadm settle || true
        disk_look "$DATA_DISK"
        [[ "$D_STATE" == empty ]] || die "$DATA_DISK is still $D_NOTE after erasing it. Wipe it by hand (Disks > Wipe Disk)."
    fi
    pvesh create "/nodes/$node/disks/lvmthin" --name "$DATA_STORAGE" --device "$DATA_DISK" --add_storage 1
    grep -qw active <<< "$(pvesm status --storage "$DATA_STORAGE" 2>/dev/null)" \
        || die "Proxmox did not make $DATA_STORAGE. The lines above say why."
    ok "$DATA_STORAGE is ready on $DATA_DISK"
}

# ---------------------------------------------------------------------------
# The steps
# ---------------------------------------------------------------------------

step_preflight() {
    say "Preflight"
    [[ $EUID -eq 0 ]] || die "Run as root on the Proxmox host."
    command -v pct >/dev/null || die "No 'pct' here. Run this on the Proxmox host (pve5), not inside a container."
    [[ -d "$REPO_DIR/assets/grey" && -d "$REPO_DIR/network/registry" ]] || die "No range repo at $REPO_DIR. Clone it first (see README)."
    info "Repo:     $REPO_DIR ($(git -C "$REPO_DIR" log -1 --format='%h %cs %s' 2>/dev/null || echo 'not a git clone'))"
    info "Settings: $CONF"
    [[ "$DEST_DIR" =~ ^/[a-z0-9_-]+/[a-z0-9_/-]+$ && "$DEST_DIR" != *..* ]] || die "DEST_DIR must be a folder two or more levels deep, like /opt/direwolf/range"
    info "Files go: $DEST_DIR in each box"
    # The bridge must be there before a container can use it. On a host with no core switch,
    # standalone-gateway.sh makes it (and the gateways).
    if [[ -d "/sys/class/net/$BRIDGE/bridge" ]]; then
        ok "bridge $BRIDGE"
    elif (( ! GO )); then
        # A test run changes nothing, so on a new server the bridge is not there yet. Say so and go on.
        warn "No bridge called $BRIDGE yet. The real build needs it: standalone-gateway.sh --go makes it on a server with no core switch"
    else
        die "This host has no bridge called $BRIDGE (BRIDGE in core.conf). On the range it is the trunk to the core switch.
         On a server with no core switch, run first:  bash standalone-gateway.sh --go"
    fi
    [[ -z "$SKIP" ]] || info "Left out (--skip): $SKIP"
    [[ -z "$STORAGE_ALL" ]] || info "New disks go on: $STORAGE_ALL (--storage)"
    (( GO )) || info "TEST MODE: nothing is changed. Add --go to do it."

    say "The boxes, in build order"
    local name id where
    printf '   %-9s %-5s %-15s %-6s %s\n' box ID address net "what happens"
    for name in "${NAMES[@]}"; do
        id="${ID[$name]}"
        if ! wanted "$name"; then
            where="skipped (not in --only)"
        elif ct_exists "$id"; then
            local have; have="$(ct_ip "$id")"
            [[ "$have" == "${IP[$name]}" ]] \
                || die "Container $id exists with address '${have:-none}', not ${IP[$name]}. Fix its ID in core.conf."
            where="exists: reuse it, refresh files, run its install again"
        elif id_in_use_elsewhere "$id"; then
            die "ID $id ($name) is already used by a VM or a container on another node. This script builds containers only:
         leave VMs out of BOXES (for mqtt, use MQTT_VM). Otherwise pick a free ID in core.conf."
        else
            local other; other="$(who_has_ip "${IP[$name]}")"
            [[ -z "$other" ]] || die "Container $other already uses ${IP[$name]}. Put $other as $name's ID in core.conf."
            where="new container"
        fi
        printf '   %-9s %-5s %-15s %-6s %s\n' "$name" "$id" "${IP[$name]}" "${NET[$name]}" "$where"
    done

    check_storages
}

ensure_template() {
    if pveam list "$TEMPLATE_STORE" 2>/dev/null | awk '{print $1}' | grep -qxF "$TEMPLATE"; then
        ok "template $TEMPLATE"
        return
    fi
    if (( ! GO )); then
        info "would download the newest ubuntu-24.04-standard template with pveam"
        return
    fi
    pveam update >/dev/null
    local t
    t="$(pveam available --section system | awk '{print $2}' | grep '^ubuntu-24\.04-standard_' | sort -V | tail -n1)"
    [[ -n "$t" ]] || die "pveam has no ubuntu-24.04-standard template. Set TEMPLATE in core.conf."
    pveam download "$TEMPLATE_STORE" "$t"
    TEMPLATE="$TEMPLATE_STORE:vztmpl/$t"
    ok "downloaded $TEMPLATE"
}

ROOT_PW=""
ask_root_password() {
    [[ "$ROOT_PASSWORD" == ask ]] || return 0
    if (( UNATTENDED )); then
        root_password_from_file
        return 0
    fi
    (( GO )) || { info "would ask once for a root password for the new containers"; return 0; }
    local again
    while true; do
        read -rsp "   Root password for the NEW containers (not shown): " ROOT_PW; echo
        read -rsp "   Again: " again; echo
        [[ -n "$ROOT_PW" && "$ROOT_PW" == "$again" ]] && break
        echo "   Empty or not the same. Try again."
    done
}

# --unattended: the password comes from a root-only file that is read once and deleted, never
# from the command line (which every user on the host can see in ps).
root_password_from_file() {
    local f="${CORE_ROOT_PASSWORD_FILE:-}"
    if [[ -z "$f" ]]; then
        info "unattended: no root password for the new containers (use 'pct enter ID' from this host)"
        return 0
    fi
    [[ -f "$f" ]] || die "CORE_ROOT_PASSWORD_FILE is set, but there is no file $f"
    (( GO )) || { info "would set the root password of the new containers from $f"; return 0; }
    ROOT_PW="$(head -n1 "$f")"
    rm -f "$f"
    [[ -n "$ROOT_PW" ]] || die "The root password file was empty."
    ok "root password for the new containers read (and its file deleted)"
}

# Firewall modules. A container can't load kernel modules, so ufw inside one needs the Proxmox host
# to have loaded them. This file loads them at every boot of the host; modprobe loads them now.
# NOT A CONFIRMED FIX (2026-11-30): on the range, ufw in control still failed with
# "No chain/target/match by name" after loading all of these. Until the cause is found, control
# runs without ufw (CONTROL_FIREWALL="auto" in core.conf). Loading them does no harm.
UFW_MODULES=(nf_conntrack nft_ct nft_log nft_reject_inet nft_reject_ipv4 nft_reject_ipv6
             xt_conntrack xt_limit xt_LOG nf_log_syslog xt_addrtype xt_recent xt_comment
             xt_multiport xt_tcpudp ipt_REJECT ip6t_REJECT xt_hl ip6t_rt)
MODULES_FILE="/etc/modules-load.d/lxc-ufw.conf"

host_modules() {
    say "Proxmox host: firewall modules for ufw in the containers (may not be enough, see core.conf)"
    local want
    want="$(printf '# Kernel modules that ufw inside the range containers needs (written by build-core.sh).\n'; printf '%s\n' "${UFW_MODULES[@]}")"
    if [[ -f "$MODULES_FILE" ]] && [[ "$(cat "$MODULES_FILE")" == "$want" ]]; then
        ok "$MODULES_FILE is in place"
    elif (( GO )); then
        printf '%s\n' "$want" > "$MODULES_FILE"
        ok "wrote $MODULES_FILE (loaded at every boot of this host)"
    else
        info "would write $MODULES_FILE: ${UFW_MODULES[*]}"
    fi
    (( GO )) || return 0
    local m missing=()
    for m in "${UFW_MODULES[@]}"; do
        modprobe "$m" 2>/dev/null || missing+=("$m")
    done
    if (( ${#missing[@]} )); then
        warn "could not load: ${missing[*]} (ufw in a container may fail on rules that use them)"
    else
        ok "all ${#UFW_MODULES[@]} modules loaded"
    fi
}

# For ForgeRange: one "@@asset NAME CTID IP NET" line per box that exists, so it can add
# them to its Range inventory. Real runs only (in test mode nothing was made).
mark_assets() {
    (( GO )) || return 0
    local name
    for name in "${NAMES[@]}"; do
        wanted "$name" || continue
        ct_exists "${ID[$name]}" || continue
        mark "asset $name ${ID[$name]} ${IP[$name]} ${NET[$name]}"
    done
}

step_create() {
    host_modules
    make_data_storage
    say "Create the containers"
    local new=() name
    for name in "${NAMES[@]}"; do
        wanted "$name" || continue
        ct_exists "${ID[$name]}" || new+=("$name")
    done
    if (( ${#new[@]} == 0 )); then
        info "none to create"
    else
        ensure_template
        ask_root_password
    fi
    for name in "${new[@]}"; do
        local id="${ID[$name]}" vlan gw prefix
        if [[ "${NET[$name]}" == grey ]]; then vlan="$GREY_VLAN"; gw="$GREY_GW"; prefix="$GREY_PREFIX"
        else vlan="$WHITE_VLAN"; gw="$WHITE_GW"; prefix="$WHITE_PREFIX"; fi
        local args=("$id" "$TEMPLATE"
            --hostname "$name" --unprivileged 1 --features nesting=1 --onboot 1
            --cores "${CORES[$name]}" --memory "${MEM[$name]}" --swap 512
            --rootfs "${STORE[$name]}:${DISK[$name]}"
            --net0 "name=eth0,bridge=$BRIDGE,tag=$vlan,ip=${IP[$name]}/$prefix,gw=$gw"
            --nameserver "$(range_dns_for "$name")")
        [[ -n "$ADMIN_KEYS" ]] && args+=(--ssh-public-keys "$ADMIN_KEYS")
        if (( ! GO )); then
            info "would run: pct create ${args[*]}"
            continue
        fi
        info "creating $name ($id)"
        pct create "${args[@]}" >/dev/null
        pct start "$id"
        wait_for_box "$name"
        if [[ -n "$ROOT_PW" ]]; then
            ( umask 077; printf 'root:%s\n' "$ROOT_PW" > "$WORK_DIR/pw" )
            put_in_box "$name" "$WORK_DIR/pw" /root/.build-core-pw
            rm -f "$WORK_DIR/pw"
            in_ct "$name" bash -c 'chpasswd < /root/.build-core-pw; rc=$?; rm -f /root/.build-core-pw; exit $rc'
        fi
        ok "$name is up at ${IP[$name]}"
    done
    # Every box we work on must be running, start when the host starts, and have the range resolver
    # in its Proxmox DNS setting. (Boxes built by hand may still have internet DNS there.)
    for name in "${NAMES[@]}"; do
        wanted "$name" || continue
        local want have
        want="$(range_dns_for "$name")"
        have="$({ pct config "${ID[$name]}" 2>/dev/null || true; } | sed -n 's/^nameserver: //p')"
        if ct_exists "${ID[$name]}" && [[ "$have" != "$want" ]]; then
            if (( GO )); then
                pct set "${ID[$name]}" --nameserver "$want"
                ok "$name: Proxmox DNS setting is now $want (was '${have:-none}')"
            else
                info "would set $name's Proxmox DNS setting to $want (now '${have:-none}')"
            fi
        fi
        if ct_exists "${ID[$name]}" && ! pct config "${ID[$name]}" 2>/dev/null | grep -q '^onboot: 1'; then
            if (( GO )); then
                pct set "${ID[$name]}" --onboot 1
                ok "$name: starts when the host starts"
            else
                info "would set $name to start when the host starts (onboot)"
            fi
        fi
        (( GO )) || continue
        if ! pct status "${ID[$name]}" | grep -q running; then
            pct start "${ID[$name]}"
            wait_for_box "$name"
        fi
    done
    ROOT_PW=""
    mark_assets
}

step_push() {
    say "Copy each box's files from $REPO_DIR"
    local name
    for name in "${NAMES[@]}"; do
        wanted "$name" || continue
        local folders; read -r -a folders <<< "$(folders_for "$name" | tr '\n' ' ')"
        if (( ! GO )); then
            info "would copy to $name: ${folders[*]}"
            continue
        fi
        # tar on this host | tar inside the box. Each asset folder is replaced whole, so files
        # deleted in the repo go away in the box too. The settings files come from the repo:
        # edit them here, not in the box.
        # The archive goes in as a file (pct push), then is unpacked in the box.
        local archive="$WORK_DIR/files.tar" rc=0
        tar -C "$REPO_DIR" -cf "$archive" --exclude=.git --exclude='*.local.*' --exclude=__pycache__ \
                LICENSE LICENSE-CODE README.md "${folders[@]}" || die "could not pack the files for $name"
        put_in_box "$name" "$archive" /root/.build-core-files.tar || die "could not send the files to $name (${ID[$name]})"
        rm -f "$archive"
        in_ct "$name" bash -c '
                set -e; dest="$1"; shift
                mkdir -p "${dest:?}"
                for f in "$@"; do
                    [[ "$f" =~ ^[a-z0-9/-]+$ && "$f" != *..* ]] || { echo "bad folder name: $f" >&2; exit 3; }
                    rm -rf "${dest:?}/${f:?}"
                done
                tar -C "$dest" -xf /root/.build-core-files.tar
                rm -f /root/.build-core-files.tar' _ "$DEST_DIR" "${folders[@]}" || rc=$?
        (( rc == 0 )) || die "unpacking the files in $name (${ID[$name]}) failed (exit code $rc)."
        ok "$name: ${folders[*]}"
    done
}

# Runs inside a new box: the package lists, then the first packages. A download that fails now and
# then must not stop a build of 13 boxes, so it tries four times.
# Error-Mode=any: without it, "apt-get update" says all is well when a list did not download. The
# box then keeps the old list of its template, which names packages Ubuntu has removed (404).
FIRST_PACKAGES='
printf "// written by build-core.sh\nAcquire::Retries \"5\";\n" > /etc/apt/apt.conf.d/80-range-retries
fresh=""
for try in 1 2 3 4; do
    apt-get -q -o APT::Update::Error-Mode=any $fresh update && apt-get install -y -q sudo curl ca-certificates tar && exit 0
    [ "$try" = 4 ] && break
    echo "Try $try did not work. Waiting 20 seconds, then trying again."
    sleep 20
    fresh="-o Acquire::http::No-Cache=true"    # do not take a stale copy from a web cache on the way
done
echo "The packages could not be downloaded. Can this server reach http://archive.ubuntu.com ?"
exit 100'

# The packages every box needs before its own install script runs.
base_packages() {
    local name="$1"
    if (( GO )) && in_ct "$name" bash -c 'command -v sudo && command -v tar && command -v curl' >/dev/null 2>&1; then
        return 0
    fi
    logged "$name" in_ct "$name" bash -c "$FIRST_PACKAGES"
}

step_roots() {
    say "Root DNS (root-a, then root-b) and the registrar"
    local r1="${IP[root-a]}" r2="${IP[root-b]}" name
    for name in root-a root-b; do
        wanted "$name" || continue
        internet_dns_on "$name"
        base_packages "$name"
        logged "$name" in_dir "$name" "$(asset_dir "$name")" bash setup-root-dns.sh --root1-ip "$r1" --root2-ip "$r2"
        logged "$name" in_dir "$name" "$(asset_dir "$name")/registrar" bash setup-registrar.sh --root1-ip "$r1" --root2-ip "$r2"
        internet_dns_off "$name"
    done
    if wanted root-a; then
        info "The registrar admin password is in /root/registrar-admin.txt on root-a (shown above too)."
    fi
}

step_resolver() {
    say "The range resolver"
    wanted resolver || { info "skipped"; return; }
    internet_dns_on resolver
    base_packages resolver
    logged resolver in_dir resolver "$(asset_dir resolver)" bash set-root-hints-ubuntu.sh \
        --root1-ip "${IP[root-a]}" --root2-ip "${IP[root-b]}" \
        --install unbound --serve 172.16.0.0/12,10.0.0.0/8,192.168.0.0/16
    internet_dns_off resolver
}

# Tell control.conf where each grey server is, from core.conf. Runs inside the control box.
set_control_targets() {
    (( GO )) || { info "would set REGISTRAR, GEOIP, WHOIS, DNS, MQTT, FIREWALL and CONTROL_IP in control.conf from core.conf"; return; }
    local t_reg="" t_geo="" t_who="" t_dns="" t_mqtt=""
    has root-a && t_reg="ssh:root@${IP[root-a]}"
    has geoip  && t_geo="ssh:root@${IP[geoip]}"
    has whois  && t_who="ssh:root@${IP[whois]}"
    has rdns   && t_dns="ssh:root@${IP[rdns]}"
    if has mqtt; then t_mqtt="ssh:root@${IP[mqtt]}"
    elif [[ -n "${MQTT_VM:-}" ]]; then t_mqtt="ssh:root@$MQTT_VM"; fi
    in_ct control bash -c '
        f="$1/control.conf"
        sed -i -e "s|^CONTROL_IP=.*|CONTROL_IP=\"$2\"|" \
               -e "s|^REGISTRAR=\"[^\"]*\"|REGISTRAR=\"$3\"|" \
               -e "s|^GEOIP=\"[^\"]*\"|GEOIP=\"$4\"|" \
               -e "s|^WHOIS=\"[^\"]*\"|WHOIS=\"$5\"|" \
               -e "s|^DNS=\"[^\"]*\"|DNS=\"$6\"|" \
               -e "s|^MQTT=\"[^\"]*\"|MQTT=\"$7\"|" \
               -e "s|^FIREWALL=\"[^\"]*\"|FIREWALL=\"$8\"|" "$f"
        grep -E "^(CONTROL_IP|REGISTRAR|GEOIP|WHOIS|DNS|MQTT|FIREWALL)=" "$f" | sed "s/^/   /"' \
        _ "$(asset_dir control)" "${IP[control]}" "$t_reg" "$t_geo" "$t_who" "$t_dns" "$t_mqtt" "${CONTROL_FIREWALL:-auto}"
}

# git.lab wants a second network card of its own for the real internet, with an address on your
# building's network (assets/grey/git-mirror/proxmox/outside-nic.sh). When the mirror box has none,
# git.lab uses the box's one card: nothing to set up, and it can't take the live git.lab's address.
set_git_cards() {
    (( GO )) || { info "would let git.lab use one network card, unless the mirror box has a second one"; return; }
    local config; config="$(pct config "${ID[mirror]}")" || die "could not read the mirror box's settings"
    if grep -q '^net1:' <<<"$config"; then
        info "git.lab: the mirror box has its own card for the internet (git.conf OUTSIDE_IP)"
        return
    fi
    in_ct mirror sed -i 's|^OUTSIDE_IP=.*|OUTSIDE_IP=""|' "$DEST_DIR/$(extra_dir git)/git.conf"
    info "git.lab: one network card. For a second one: assets/grey/git-mirror/README.md"
}

# Without a checker, the portal has no Range status strip.
set_portal_checker() {
    local url=""
    (( GO )) || { info "would set CHECKER_URL in portal.conf from core.conf"; return; }
    has checker && url="https://${IP[checker]}:8443"
    in_ct check sed -i "s|^CHECKER_URL=.*|CHECKER_URL=\"$url\"|" "$DEST_DIR/$(extra_dir portal)/portal.conf"
}

install_extras() {   # $1 box name
    local extra
    for extra in $(extras_on "$1"); do
        info "--- $1: $extra"
        [[ "$extra" == git ]] && set_git_cards
        [[ "$extra" == portal ]] && set_portal_checker
        logged "$1" in_dir "$1" "$DEST_DIR/$(extra_dir "$extra")" bash "$(extra_script "$extra")" --go
    done
}

step_servers() {
    say "The other servers: each one's install.sh --go"
    local name
    for name in "${SERVERS[@]}"; do
        wanted "$name" || continue
        info "--- $name"
        internet_dns_on "$name"
        base_packages "$name"
        [[ "$name" == control ]] && set_control_targets
        logged "$name" in_dir "$name" "$(asset_dir "$name")" bash install.sh --go
        install_extras "$name"
        internet_dns_off "$name"
    done
}

# --- names: tell the registrar on root-a about every server ---

reg_cli() { in_ct root-a runuser -u www-data -- php /opt/registrar/cli.php "$@"; }

# Register a name, replacing whatever the registrar had for it. These are the core's own names,
# so the core wins over an old test or a student who took one.
register() {   # add-a NAME IP   or   add-ns NAME NS [NS-IP]
    local name="$2"
    if (( ! GO )); then info "would register: $*"; return; fi
    reg_cli del "$name" >/dev/null 2>&1 || true
    if reg_cli "$@" >/dev/null 2>&1; then ok "$*"; else warn "the registrar refused: $* (try it by hand on root-a)"; NAME_FAILS=$((NAME_FAILS + 1)); fi
}

# Run the registrar lines an asset's  install.sh --registrar  (or repo.sh --registrar)  prints. Only two shapes are taken:
# "cli.php add-a|add-ns ..." and "add-tld.sh add ...". Every word is checked before it is used.
run_printed_registrar_lines() {   # $1 box name, $2 folder in the box, $3 script (both optional)
    local name="$1" dir="${2:-$(asset_dir "$1")}" script="${3:-install.sh}" out line words
    if (( ! GO )); then info "would run what '$name: ${dir##*/}/$script --registrar' prints, on root-a"; return; fi
    out="$(in_dir "$name" "$dir" bash "$script" --registrar)" || die "$name: ${dir##*/}/$script --registrar failed"
    while IFS= read -r line; do
        if [[ "$line" =~ cli\.php[[:space:]]+(add-a|add-ns)[[:space:]]+([A-Za-z0-9.[:space:]-]+)$ ]]; then
            read -r -a words <<< "${BASH_REMATCH[1]} ${BASH_REMATCH[2]}"
            register "${words[@]}"
        elif [[ "$line" =~ add-tld\.sh[[:space:]]+add[[:space:]]+([A-Za-z0-9.[:space:]-]+)$ ]]; then
            read -r -a words <<< "${BASH_REMATCH[1]}"
            if in_ct root-a bash "$DEST_DIR/assets/grey/root-dns/add-tld.sh" add "${words[@]}" >/dev/null; then
                ok "TLD ${words[0]} -> ${words[1]}"
            else
                warn "add-tld.sh add ${words[*]} failed on root-a"; NAME_FAILS=$((NAME_FAILS + 1))
            fi
        fi
    done <<< "$out"
}

# Runs on root-a: print the registrar's zones (and the root zone) that root-b has an old copy of.
ZONES_BEHIND='
serial() { dig +short +norec +time=2 +tries=1 @"$1" "$2" SOA 2>/dev/null | awk "NR == 1 {print \$3}"; }
for zone in . $(sed -n "s/^zone \"\([a-z0-9-]*\)\" .*/\1/p" /etc/bind/named.conf.registrar 2>/dev/null); do
    [[ "$(serial "$1" "$zone")" == "$(serial "$2" "$zone")" ]] || echo "$zone"
done'

# While the boxes install, they look names up that are not registered yet. The resolver remembers
# those early answers ("no such name", or the wrong address) for up to an hour, and the checks
# would then see old answers. So: wait until root-b has the new names too, then restart the
# resolver, which makes it forget. A restart takes a second and changes no settings.
forget_old_answers() {
    has resolver || return 0
    if (( ! GO )); then info "would wait for root-b to get the names, then make the resolver forget old answers"; return; fi
    if has root-a && has root-b; then
        local try behind="" zone
        for try in 1 2 3 4 5 6; do
            behind="$(in_ct root-a bash -c "$ZONES_BEHIND" _ "${IP[root-a]}" "${IP[root-b]}")" || behind=""
            [[ -n "$behind" ]] || break
            for zone in $behind; do in_ct root-b rndc retransfer "$zone" >/dev/null 2>&1 || true; done
            sleep 3
        done
        [[ -z "$behind" ]] || warn "root-b still has old copies of: ${behind//$'\n'/ }"
    fi
    if in_ct resolver bash -c '
        for unit in unbound named; do
            if systemctl is-active --quiet "$unit"; then systemctl restart "$unit"; exit; fi
        done
        exit 1'; then
        ok "the resolver forgot its old answers"
    else
        warn "could not restart the resolver. Old answers can stay for up to an hour."
    fi
}

NAME_FAILS=0
step_names() {
    say "Names on the registrar (root-a)"
    has root-a || die "root-a is needed for names"
    local name extra
    for name in rdns check whois geoip mirror; do
        wanted "$name" || continue
        run_printed_registrar_lines "$name"
        for extra in $(extras_on "$name"); do
            run_printed_registrar_lines "$name" "$DEST_DIR/$(extra_dir "$extra")" "$(extra_script "$extra")"
        done
    done
    wanted ca     && register add-a ca.lab "${IP[ca]}"
    wanted mqtt   && register add-a mqtt.lab "${IP[mqtt]}"
    if ! has mqtt && [[ -n "${MQTT_VM:-}" ]] && { [[ -z "$ONLY" ]] || wanted root-a; }; then
        register add-a mqtt.lab "$MQTT_VM"
    fi
    wanted syslog && register add-a syslog.lab "${IP[syslog]}"
    if [[ -z "$ONLY" ]] || wanted root-a; then
        local extra n a
        for extra in "${EXTRA_NAMES[@]}"; do
            read -r n a _ <<< "$extra"
            register add-a "$n" "$a"
        done
    fi
    logged root-a in_ct root-a registrar-apply
    (( NAME_FAILS == 0 )) || warn "$NAME_FAILS name(s) failed. See above."
    forget_old_answers    # the tls step asks the resolver for these names
}

# --- keys: greyctl's key on each grey server, locked to one command ---

# On each server greyctl's key may run ONE command, only from the control server's address.
# This is why the key is NOT given to pct create: that would be full root on every box.
add_locked_key() {   # $1 box name, $2 the one command, $3 the public key
    local name="$1" cmd="$2" pub="$3"
    local line="from=\"${IP[control]}\",restrict,command=\"/usr/local/sbin/$cmd\" $pub"
    # Old greyctl lines for this command are taken out first, so a rebuilt control box does not
    # leave its old key behind.
    printf '%s\n' "$line" > "$WORK_DIR/keyline"
    put_in_box "$name" "$WORK_DIR/keyline" /root/.build-core-keyline
    rm -f "$WORK_DIR/keyline"
    # On pve5, pct exec on geoip ended with exit code 129 (a hangup) AFTER the key was written
    # (2026-12-01; cause not found). So the result is checked in the box, not the exit code.
    local rc=0
    in_ct "$name" bash -c '
        set -e
        install -d -m 700 /root/.ssh
        f=/root/.ssh/authorized_keys
        touch "$f"
        awk -v c="command=\"/usr/local/sbin/$1\"" "index(\$0, c) && / greyctl@/ { next } { print }" "$f" > "$f.new"
        cat /root/.build-core-keyline >> "$f.new"
        rm -f /root/.build-core-keyline
        chmod 600 "$f.new"
        mv "$f.new" "$f"' _ "$cmd" || rc=$?
    local tries
    for tries in 1 2 3; do
        if in_ct "$name" grep -qxF "$line" /root/.ssh/authorized_keys; then
            (( rc == 0 )) || info "$name: pct exec ended with exit code $rc, but the key line is in place"
            ok "$name: greyctl may run $cmd"
            return 0
        fi
        sleep 1
    done
    die "$name: greyctl's key line is not in /root/.ssh/authorized_keys (pct exec exit code $rc)"
}

step_keys() {
    say "greyctl's SSH key on each grey server"
    has control || { info "no control box in core.conf"; return; }
    if (( ! GO )); then
        info "would read greyctl's public key on control and add one locked line on root-a, rdns, whois, geoip, mqtt"
        return
    fi
    local pub
    pub="$(in_ct control cat /var/lib/greyctl/.ssh/id_ed25519.pub)" || die "control has no greyctl key yet. Run the servers step for control."
    [[ "$pub" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+\ greyctl@[0-9.]+$ ]] || die "greyctl's public key looks wrong: $pub"
    # With --only, only the boxes named (all of them when control is named: it may have a new key).
    key_target() { has "$1" && { wanted control || wanted "$1"; }; }
    key_target root-a && add_locked_key root-a registrar-remote "$pub"
    key_target rdns   && add_locked_key rdns   dns-apply        "$pub"
    key_target whois  && add_locked_key whois  whois-apply      "$pub"
    key_target geoip  && add_locked_key geoip  geoip-apply      "$pub"
    key_target mqtt   && add_locked_key mqtt   mqtt-apply       "$pub"
    if ! has mqtt && [[ -n "${MQTT_VM:-}" ]] && wanted control; then
        # A VM: pct exec can't reach inside it, so this line is pasted by hand (once).
        info "mqtt.lab is a VM: log in there as root and paste this ONE line (once; it is safe to paste again):"
        echo "   install -d -m 700 /root/.ssh && grep -qxF '$(printf 'from="%s",restrict,command="/usr/local/sbin/mqtt-apply" %s' "${IP[control]}" "$pub")' /root/.ssh/authorized_keys 2>/dev/null || echo '$(printf 'from="%s",restrict,command="/usr/local/sbin/mqtt-apply" %s' "${IP[control]}" "$pub")' >> /root/.ssh/authorized_keys; chmod 600 /root/.ssh/authorized_keys"
    fi
    logged control in_ct control /usr/local/bin/greyctl status
}

# --- tls: certificates for greyctl's and the checker's APIs, from ca.lab ---

step_tls() {
    say "HTTPS certificates for greyctl's and the checker's APIs (from ca.lab)"
    api_cert control "$CONTROL_CERT_NAME" /etc/greyctl/tls greyctl greyctl-api
    api_cert checker "${CHECKER_CERT_NAME:-checker.white.lab}" /etc/checker/tls checker checker
    # The checker also needs the range CA itself, to test the teams' HTTPS sites.
    if has ca && wanted checker; then
        if (( ! GO )); then info "would put the range CA in /etc/checker/range-ca.crt on checker"; return; fi
        in_ct checker curl -fsS --noproxy '*' --max-time 10 -o /etc/checker/range-ca.crt "http://${IP[ca]}/root_ca.crt" \
            || warn "checker could not get the range CA from ca.lab (README step 4 of assets/white/checker)"
    fi
}

api_cert() {   # $1 box, $2 name on the certificate, $3 its folder in the box, $4 the group that reads it, $5 the service
    local name="$1" cert="$2" tls="$3" group="$4" service="$5"
    if ! has "$name" || ! has ca; then info "$name: needs both $name and ca in core.conf"; return; fi
    if [[ -n "$ONLY" ]] && ! wanted "$name" && ! wanted ca; then info "$name: skipped"; return; fi
    if (( ! GO )); then info "would issue $cert on ca.lab and install it on $name"; return; fi
    if in_ct "$name" test -s "$tls/server.crt"; then
        ok "$name already has a certificate (delete $tls/server.* in $name to get a new one)"
        return
    fi
    local dir="/root/direwolf-ca-issued/$cert"
    if ! in_ct ca test -s "$dir/$cert.key"; then
        logged ca in_dir ca "$(asset_dir ca)" bash install.sh --issue "$cert" --san "${IP[$name]}" --go
    fi
    # ca -> this host (a root-only folder, deleted right after) -> the box.
    local ext
    for ext in crt key; do
        pct pull "${ID[ca]}" "$dir/$cert.$ext" "$WORK_DIR/server.$ext"
        put_in_box "$name" "$WORK_DIR/server.$ext" "$tls/server.$ext.tmp"
        rm -f "$WORK_DIR/server.$ext"
        in_ct "$name" bash -c 'chown "root:$2" "$1.tmp" && chmod 640 "$1.tmp" && mv "$1.tmp" "$1"' _ "$tls/server.$ext" "$group"
    done
    in_ct ca rm -rf "$dir"
    in_ct "$name" systemctl restart "$service"
    local end
    end="$(in_ct "$name" openssl x509 -in "$tls/server.crt" -noout -enddate | cut -d= -f2)"
    ok "$name's API uses HTTPS now. The certificate ends $end: put that date in your calendar."
}

# --- check ---

CHECK_FAILS=0
step_check() {
    say "Checks"
    local name dns want
    (( CHECK_ONLY )) || forget_old_answers    # --check only looks
    if (( ! GO )); then info "would run each box's install.sh --check, greyctl status and core-check"; return; fi
    for name in "${NAMES[@]}"; do
        wanted "$name" || continue
        want="$(range_dns_for "$name")"
        dns="$(in_ct "$name" awk '/^nameserver/ {print $2; exit}' /etc/resolv.conf)"
        if [[ "$dns" == "$want" ]] && in_ct "$name" getent hosts nic.lab >/dev/null; then
            ok "$name uses the range resolver and finds nic.lab"
        else
            warn "$name: DNS is '${dns:-none}' (should be $want), or nic.lab does not answer"
            CHECK_FAILS=$((CHECK_FAILS + 1))
        fi
    done
    local extra
    for name in "${SERVERS[@]}"; do
        wanted "$name" || continue
        LOGGED_SOFT=1
        logged "$name" in_dir "$name" "$(asset_dir "$name")" bash install.sh --check || {
            warn "$name: install.sh --check found a problem"; CHECK_FAILS=$((CHECK_FAILS + 1)); }
        for extra in $(extras_on "$name"); do
            # The portal asks the checker once a minute. Ask now: the checker may have just started.
            [[ "$extra" == portal ]] && has checker && { in_ct check systemctl start direwolf-portal-status.service || true; }
            logged "$name" in_dir "$name" "$DEST_DIR/$(extra_dir "$extra")" bash "$(extra_script "$extra")" --check || {
                warn "$name: $extra has a problem"; CHECK_FAILS=$((CHECK_FAILS + 1)); }
        done
        LOGGED_SOFT=0
    done
    if has control; then
        say "core-check (run from the control box: it sees the core the way a range machine does)"
        if in_ct control python3 "$DEST_DIR/assets/white/core-check/core-check.py" --color; then
            ok "core-check: everything that is built works"
        else
            warn "core-check found a problem (see the board above)"
            CHECK_FAILS=$((CHECK_FAILS + 1))
        fi
    fi
}

# --- zero ---

step_zero() {
    say "greyctl's clean-core snapshot (zero)"
    if (( NO_ZERO )) || ! has control; then info "skipped"; return; fi
    if (( ! GO )); then info "would save the 'zero' snapshot if the checks pass and it does not exist yet"; return; fi
    if (( CHECK_FAILS > 0 )); then
        warn "Not saved: the checks found $CHECK_FAILS problem(s). Fix them, then: bash build-core.sh --go --from check"
        return
    fi
    local args=(snapshot save zero --note "clean core, build-core.sh $(date +%F)")
    (( REPLACE_ZERO )) && args+=(--replace)
    local out
    if out="$(in_ct control /usr/local/bin/greyctl "${args[@]}" 2>&1)"; then
        ok "saved: $out"
    elif [[ "$out" == *"already exists"* || "$out" == *"only be replaced"* ]]; then
        ok "zero already exists (kept). To save the core as it is now: --go --from check --replace-zero"
    else
        warn "greyctl could not save zero: $out"
    fi
}

# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
if (( SHOW_DISKS )); then
    [[ $EUID -eq 0 ]] || die "Run as root on the Proxmox host."
    say "The drives of this server"
    show_disks
    if store_exists "$DATA_STORAGE"; then
        info "$DATA_STORAGE is already there, so no drive is needed."
        mark "data-storage $DATA_STORAGE yes"
    else
        mark "data-storage $DATA_STORAGE no"
    fi
    exit 0
fi

if (( CHECK_ONLY )); then
    GO=1
    CURRENT_STEP=check
    mark "step check"
    step_check
    mark "done checks=${CHECK_FAILS:-0}"
    exit 0
fi

# The Proxmox web page's Shell can drop its connection during a long run. The script then gets a
# hangup signal (exit code 129) and stops half way. tmux keeps the run going if the page closes.
if (( GO && ! UNATTENDED )) && [[ -z "${TMUX:-}" && -z "${STY:-}" ]]; then
    echo
    echo "   You are not inside tmux. If this shell's connection drops (the Proxmox web Shell does that),"
    echo "   the build stops half way with exit code 129. Safer:"
    echo "       apt-get install -y tmux     (once)"
    echo "       tmux new -s core            then run this command again inside it"
    echo "       (if the page closes: open Shell again and run  tmux attach -t core)"
    read -rp "   Carry on without tmux anyway? [y/N] " answer
    [[ "$answer" == [yY]* ]] || die "Stopped before changing anything. Start tmux, then run this again."
fi

if [[ -n "$FROM" ]]; then
    [[ " ${STEPS[*]} " == *" $FROM "* ]] || die "--from: no step '$FROM'. Steps: ${STEPS[*]}"
fi

started=0
[[ -z "$FROM" ]] && started=1
for CURRENT_STEP in "${STEPS[@]}"; do
    # preflight always runs: it stops the script before a wrong ID or address is touched.
    if [[ "$CURRENT_STEP" == preflight ]]; then mark "step preflight"; step_preflight; continue; fi
    [[ "$CURRENT_STEP" == "$FROM" ]] && started=1
    (( started )) || continue
    mark "step $CURRENT_STEP"
    "step_$CURRENT_STEP"
done

say "Done"
if (( GO )); then
    info "Logs (passwords hidden): $LOG_DIR"
    info "Passwords shown once above: the CA admin provisioner (new CA only) and MQTT logins (new names only)."
    info "Put them in your password manager now. Lost an MQTT one: install.sh --new-password NAME --go on mqtt."
    info "Next by hand: tokens (greyctl token add ...), the range root on clients, and the physical gear."
else
    info "Test mode: nothing was changed. Run again with --go."
fi
mark_assets
if (( GO )); then mark "done checks=${CHECK_FAILS:-0}"; else mark "done test"; fi
