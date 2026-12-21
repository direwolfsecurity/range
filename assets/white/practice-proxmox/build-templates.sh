#!/usr/bin/env bash
# build-templates.sh - build the two lab templates ForgeRange clones for Practice labs.
# Run it as root on a practice Proxmox server, AFTER setup.sh --go. The server needs internet while it runs.
#
#   bash build-templates.sh                 test mode: shows what it would do, changes nothing
#   bash build-templates.sh --go            builds both templates (about 30 minutes, mostly the Kali download)
#   bash build-templates.sh --go --only target     just the Ubuntu target (or --only kali)
#   bash build-templates.sh --go --only sensor --rules emerging.rules.tar.gz
#                                           just the lab sensor (Suricata), with these IDS rules
#
# Options:
#   --kali-id N        VM id for the Kali template (default 9001)
#   --target-id N      VM id for the Ubuntu target template (default 9002)
#   --storage NAME     where the template disks go (default local-lvm)
#   --replace          delete a template with that id first (only if it is in the practice pool)
#   --kali-url URL     use this Kali QEMU image (.7z) instead of the newest one
#   --sensor-id N      VM id for the lab sensor template (default 9003)
#   --rules FILE       IDS rules for the sensor: Emerging Threats Open for Suricata 7 (emerging.rules.tar.gz),
#                      brought in by hand. Without it the sensor still records traffic, but raises no alerts.
#
# What it builds (both in the "practice" pool, both with the QEMU guest agent and a cloud-init drive):
#   9001 practice-kali     Kali desktop (Xfce) that logs in by itself, 3 GB, 2 cores; wordlists unpacked
#   9002 practice-target   Ubuntu 24.04 server, 1 GB, 1 core; SSH on, password logins allowed, no lab users yet
#   9003 practice-sensor   Ubuntu 24.04 + Suricata + tcpdump, 2 GB, 2 cores, 32 GB disk, NO network cards.
#                          Only built with --only sensor (it is optional). ForgeRange clones it to VM 8999 and
#                          gives it one listen-only card per lab bridge. See README "Lab sensor".
#
# No lab user, password or flag is baked in: ForgeRange adds those to each clone after it boots.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

GO=0; ONLY=""; REPLACE=0
KALI_ID=9001; TARGET_ID=9002; SENSOR_ID=9003; STORAGE="local-lvm"; KALI_URL=""; RULES=""
HERE="$(cd "$(dirname "$0")" && pwd)"
POOL="practice"
BUILD_BRIDGE="vmbr1001"      # any lab bridge; ForgeRange moves each clone to its own bridge
WORK="/var/lib/vz/practice-build"
UBUNTU_BASE="https://cloud-images.ubuntu.com/noble/current"
UBUNTU_IMG="noble-server-cloudimg-amd64.img"
KALI_BASE="https://cdimage.kali.org/current"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)        GO=1 ;;
        --only)      ONLY="${2:-}"; shift ;;
        --kali-id)   KALI_ID="${2:-}"; shift ;;
        --target-id) TARGET_ID="${2:-}"; shift ;;
        --storage)   STORAGE="${2:-}"; shift ;;
        --replace)   REPLACE=1 ;;
        --kali-url)  KALI_URL="${2:-}"; shift ;;
        --sensor-id) SENSOR_ID="${2:-}"; shift ;;
        --rules)     RULES="${2:-}"; shift ;;
        -h|--help)   sed -n '2,31p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok: %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
run()  { if (( GO )); then printf '   + %s\n' "$*"; "$@"; else printf '   would run: %s\n' "$*"; fi; }

# ---------- checks ----------

case "$ONLY" in ""|kali|target|sensor) ;; *) die "--only must be kali, target or sensor." ;; esac
[[ "$KALI_ID" =~ ^[0-9]+$ && "$TARGET_ID" =~ ^[0-9]+$ && "$SENSOR_ID" =~ ^[0-9]+$ ]] || die "VM ids must be numbers."
[[ "$KALI_ID" != "$TARGET_ID" && "$SENSOR_ID" != "$KALI_ID" && "$SENSOR_ID" != "$TARGET_ID" ]] \
    || die "The templates need different VM ids."
if [[ -n "$RULES" ]]; then
    [[ -f "$RULES" ]] || die "No rules file at $RULES."
    [[ "$ONLY" == sensor ]] || die "--rules goes with --only sensor."
fi
[[ "$STORAGE" =~ ^[A-Za-z0-9_.-]+$ ]] || die "--storage has odd characters: $STORAGE"
(( EUID == 0 )) || die "Run this as root (the Proxmox web Shell logs you in as root)."
command -v qm >/dev/null || die "This is not a Proxmox server (no qm)."
pveum pool list --output-format json 2>/dev/null | grep -q "\"poolid\":\"$POOL\"" \
    || die "No '$POOL' pool. Run setup.sh --go first."
pvesm status --storage "$STORAGE" >/dev/null 2>&1 || die "There is no storage called $STORAGE (see 'pvesm status')."
ip link show "$BUILD_BRIDGE" >/dev/null 2>&1 || die "No bridge $BUILD_BRIDGE. Run setup.sh --go first."

# The sensor is optional, so it is built only when asked for by name.
want() { [[ "$ONLY" == "$1" || ( -z "$ONLY" && "$1" != sensor ) ]]; }

# Is this VM id free? If it is a template in our pool and --replace was given, delete it.
free_id() {   # $1 id, $2 name for messages
    local id="$1" name="$2"
    if ! qm status "$id" >/dev/null 2>&1; then ok "VM id $id is free for $name"; return; fi
    if (( ! REPLACE )); then
        die "VM id $id is already used. Pick another id, or use --replace to rebuild $name."
    fi
    pvesh get "/pools/$POOL" --output-format json 2>/dev/null | grep -q "\"vmid\":$id[,}]" \
        || die "VM id $id is not in the $POOL pool, so this script will not delete it."
    run qm destroy "$id" --purge 1
}

# Download a file once (kept in $WORK), then check its SHA-256.   $1 url, $2 file name, $3 sha256
fetch() {
    local url="$1" file="$2" sum="$3"
    if (( ! GO )); then printf '   would download: %s\n' "$url"; return; fi
    mkdir -p "$WORK"
    if [[ -f "$WORK/$file" ]] && echo "$sum  $WORK/$file" | sha256sum -c --status; then
        ok "already downloaded: $file"
        return
    fi
    printf '   downloading %s\n' "$url"
    curl -fL --progress-bar -o "$WORK/$file.part" "$url"
    mv "$WORK/$file.part" "$WORK/$file"
    echo "$sum  $WORK/$file" | sha256sum -c --status || die "Checksum does not match for $file. Delete it and try again."
    ok "checksum matches: $file"
}

# The sha256 of one file, from a SHA256SUMS list.   $1 list url, $2 file name
sum_from_list() {
    curl -fsSL "$1" | grep -E "[ *]$2\$" | head -1 | cut -d' ' -f1
}

# Make a VM from a disk image and turn it into a template.   $1 id, $2 name, $3 image, $4 MB RAM, $5 cores, $6 disk size ("" = leave it)
make_template() {
    local id="$1" name="$2" img="$3" mem="$4" cores="$5" size="$6"
    run qm create "$id" --name "$name" --pool "$POOL" --memory "$mem" --cores "$cores" --cpu host \
        --ostype l26 --scsihw virtio-scsi-pci --vga std --agent enabled=1 \
        --net0 "virtio,bridge=$BUILD_BRIDGE" --description "ForgeRange practice lab template. Built by range assets/white/practice-proxmox/build-templates.sh."
    run qm set "$id" --scsi0 "$STORAGE:0,import-from=$img,discard=on"
    # Only the small Ubuntu disk is grown; Kali's disk is already big (a disk can't be made smaller).
    if [[ -n "$size" ]]; then run qm disk resize "$id" scsi0 "$size"; fi
    # Cloud-init drive: ForgeRange gives each clone its address through it. No package upgrades (labs have no internet).
    run qm set "$id" --ide2 "$STORAGE:cloudinit" --boot order=scsi0 --ciupgrade 0
    run qm template "$id"
}

if (( GO )); then
    say "Building Practice lab templates on $(hostname -s)"
else
    say "TEST MODE: nothing changes and nothing is downloaded. Run again with --go to do it."
fi

# ---------- tools ----------

say "Tools on this server: virt-customize (changes a disk image without booting it) and 7-Zip"
need=""
command -v virt-customize >/dev/null || need="$need libguestfs-tools"
command -v 7z >/dev/null || command -v 7zz >/dev/null || need="$need p7zip-full"
if [[ -n "$need" ]]; then
    run apt-get update
    # shellcheck disable=SC2086
    run apt-get install -y $need
else
    ok "already installed"
fi
SEVENZIP="7z"; command -v 7z >/dev/null || SEVENZIP="7zz"

# ---------- Ubuntu target ----------

if want target; then
    say "Ubuntu 24.04 target template: VM $TARGET_ID practice-target"
    free_id "$TARGET_ID" "practice-target"
    sum=""
    (( GO )) && { sum="$(sum_from_list "$UBUNTU_BASE/SHA256SUMS" "$UBUNTU_IMG")"; [[ -n "$sum" ]] || die "Could not read Ubuntu's checksum list."; }
    fetch "$UBUNTU_BASE/$UBUNTU_IMG" "$UBUNTU_IMG" "$sum"
    img="$WORK/practice-target.img"
    run cp "$WORK/$UBUNTU_IMG" "$img"
    # 50- comes before Ubuntu's own 60-cloudimg-settings.conf, and sshd keeps the FIRST value it reads.
    run virt-customize -a "$img" \
        --install qemu-guest-agent,openssh-server,nftables \
        --write "/etc/ssh/sshd_config.d/50-forgerange.conf:# ForgeRange practice target: labs log in with passwords
PasswordAuthentication yes
KbdInteractiveAuthentication yes
" \
        --run-command "systemctl enable qemu-guest-agent ssh" \
        --run-command "apt-get clean" \
        --truncate /etc/machine-id
    make_template "$TARGET_ID" "practice-target" "$img" 1024 1 8G
    run rm -f "$img"
fi

# ---------- Kali ----------

if want kali; then
    say "Kali template: VM $KALI_ID practice-kali"
    free_id "$KALI_ID" "practice-kali"
    sum=""
    if [[ -z "$KALI_URL" ]]; then
        if (( GO )); then
            kfile="$(curl -fsSL "$KALI_BASE/SHA256SUMS" | grep -oE 'kali-linux-[0-9.]+-qemu-amd64\.7z' | head -1)"
            [[ -n "$kfile" ]] || die "Could not find the Kali QEMU image in $KALI_BASE/SHA256SUMS. Use --kali-url."
            KALI_URL="$KALI_BASE/$kfile"
            sum="$(sum_from_list "$KALI_BASE/SHA256SUMS" "$kfile")"
        else
            KALI_URL="$KALI_BASE/kali-linux-<newest>-qemu-amd64.7z"
        fi
    fi
    kfile="$(basename "$KALI_URL")"
    if (( GO )) && [[ -z "$sum" ]]; then
        sum="$(sum_from_list "$(dirname "$KALI_URL")/SHA256SUMS" "$kfile" || true)"
        [[ -n "$sum" ]] || die "No checksum found next to $KALI_URL."
    fi
    fetch "$KALI_URL" "$kfile" "$sum"
    kdir="$WORK/kali-extract"
    run rm -rf "$kdir"
    run "$SEVENZIP" x -y -o"$kdir" "$WORK/$kfile"
    kimg="$kdir/*.qcow2"
    if (( GO )); then
        kimg="$(find "$kdir" -name '*.qcow2' | head -1)"
        [[ -n "$kimg" ]] || die "No .qcow2 disk inside $kfile."
    fi
    # Lab settings for Kali:
    #   - log in as kali by itself (like the TryHackMe AttackBox), no screen lock
    #   - cloud-init only for the network: keep the kali user and its password as they are
    #   - rockyou.txt unpacked, so password labs can use it straight away
    run virt-customize -a "$kimg" \
        --install qemu-guest-agent,cloud-init,wordlists \
        --run-command "groupadd -rf autologin && gpasswd -a kali autologin" \
        --write "/etc/lightdm/lightdm.conf.d/50-forgerange-autologin.conf:[Seat:*]
autologin-user=kali
autologin-user-timeout=0
" \
        --run-command "apt-get -y remove xfce4-screensaver light-locker || true" \
        --write "/etc/cloud/cloud.cfg.d/99-forgerange.cfg:# ForgeRange practice Kali: cloud-init sets the network only.
datasource_list: [NoCloud, ConfigDrive, None]
users: []
ssh_pwauth: false
" \
        --run-command "if [ -f /usr/share/wordlists/rockyou.txt.gz ]; then gunzip -kf /usr/share/wordlists/rockyou.txt.gz; fi" \
        --run-command "systemctl enable qemu-guest-agent" \
        --run-command "apt-get clean" \
        --truncate /etc/machine-id
    make_template "$KALI_ID" "practice-kali" "$kimg" 3072 2 ""
    run rm -rf "$kdir"
fi

# ---------- lab sensor ----------

if want sensor; then
    say "Lab sensor template: VM $SENSOR_ID practice-sensor (Suricata + tcpdump, listen only)"
    for f in dw-sensor suricata.yaml.in units/dw-sensor-setup.service units/dw-suricata.service \
             units/dw-capture@.service units/dw-capture-all.service units/dw-sensor-clean.service \
             units/dw-sensor-clean.timer; do
        [[ -f "$HERE/sensor/$f" ]] || die "Missing $HERE/sensor/$f (run this from the range repo folder)."
    done
    free_id "$SENSOR_ID" "practice-sensor"
    sum=""
    (( GO )) && { sum="$(sum_from_list "$UBUNTU_BASE/SHA256SUMS" "$UBUNTU_IMG")"; [[ -n "$sum" ]] || die "Could not read Ubuntu's checksum list."; }
    fetch "$UBUNTU_BASE/$UBUNTU_IMG" "$UBUNTU_IMG" "$sum"
    img="$WORK/practice-sensor.img"
    rules_dir="$WORK/sensor-rules"
    rules_args=()
    if [[ -n "$RULES" ]]; then
        run rm -rf "$rules_dir"
        run mkdir -p "$rules_dir"
        run tar -xzf "$RULES" -C "$rules_dir"
        # The ET Open file unpacks to rules/*.rules: those go to /etc/dw-sensor/rules/.
        rules_args=(--copy-in "$rules_dir/rules:/etc/dw-sensor")
        ok "rules from $RULES"
    else
        warn "No --rules: the sensor will record flows and captures, but raise no IDS alerts."
    fi
    run cp "$WORK/$UBUNTU_IMG" "$img"
    # Listen only: cloud-init sets up no network, netplan has nothing, IPv6 is off. The cards never get an
    # address, so the sensor never sends a packet into a lab. ForgeRange reaches it only through the guest agent.
    units=(dw-sensor-setup.service dw-suricata.service dw-capture@.service dw-capture-all.service
           dw-sensor-clean.service dw-sensor-clean.timer)
    upload_args=()
    for u in "${units[@]}"; do upload_args+=(--upload "$HERE/sensor/units/$u:/etc/systemd/system/$u"); done
    run virt-customize -a "$img" \
        --install qemu-guest-agent,suricata,tcpdump,python3,iproute2 \
        --mkdir /etc/dw-sensor/rules \
        --upload "$HERE/sensor/dw-sensor:/usr/local/bin/dw-sensor" --chmod 0755:/usr/local/bin/dw-sensor \
        --upload "$HERE/sensor/suricata.yaml.in:/etc/dw-sensor/suricata.yaml.in" \
        "${upload_args[@]}" "${rules_args[@]}" \
        --write "/etc/sysctl.d/90-dw-sensor.conf:# Practice lab sensor: listen only, never send.
net.ipv6.conf.all.disable_ipv6 = 1
net.ipv6.conf.default.disable_ipv6 = 1
" \
        --write "/etc/cloud/cloud.cfg.d/99-dw-sensor.cfg:# Practice lab sensor: no network setup at all (the disk still grows).
network: {config: disabled}
" \
        --run-command "rm -f /etc/netplan/*.yaml" \
        --run-command "systemctl disable suricata.service || true" \
        --run-command "systemctl enable qemu-guest-agent dw-sensor-setup.service dw-suricata.service dw-capture-all.service dw-sensor-clean.timer" \
        --run-command "apt-get clean" \
        --truncate /etc/machine-id
    run qm create "$SENSOR_ID" --name practice-sensor --pool "$POOL" --memory 2048 --cores 2 --cpu host \
        --ostype l26 --scsihw virtio-scsi-pci --vga std --agent enabled=1 --onboot 1 \
        --description "ForgeRange practice lab sensor template (listen only, no network cards). Built by range assets/white/practice-proxmox/build-templates.sh --only sensor."
    run qm set "$SENSOR_ID" --scsi0 "$STORAGE:0,import-from=$img,discard=on"
    run qm disk resize "$SENSOR_ID" scsi0 32G
    run qm set "$SENSOR_ID" --ide2 "$STORAGE:cloudinit" --boot order=scsi0 --ciupgrade 0
    run qm template "$SENSOR_ID"
    run rm -f "$img"
    run rm -rf "$rules_dir"
    echo "   Next, once on this server (and on every practice server): bash sensor-host.sh --go"
fi

say "Done."
if (( GO )); then
    echo "   The downloads stay in $WORK for the next run. Delete that folder to free the space."
    echo "   Check:  qm list    (both templates show, in the $POOL pool)"
else
    echo "   Nothing changed. Run:  bash build-templates.sh --go"
fi
