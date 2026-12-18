#!/usr/bin/env bash
# outside-nic.sh - give the mirror box (mirror.lab + git.lab, container 115) its outside network card.
#
# Run it on the Proxmox host (pve5), as root, from this folder. It reads ../git.conf.
#
# What it does:
#   - eth0 (GREY, 172.16.11.40) keeps its address but stops being the way out to the internet.
#     It gets routes for the range networks only (INSIDE_ROUTES), so answers to range boxes go
#     back the way they came.
#   - eth1 (new, OUTSIDE_IP on OUTSIDE_BRIDGE) becomes the way out to the real internet.
#   - The box never routes between the two cards: install.sh --go turns forwarding off and adds a
#     firewall. Run it right after this.
#
# Usage:
#   bash outside-nic.sh            test mode: shows what it would do, changes nothing
#   bash outside-nic.sh --go       does it (safe to run again), then checks
#   bash outside-nic.sh --undo     puts it back: no eth1, GREY gateway on eth0 again
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTINGS="$HERE/../git.conf"
DROPIN_DIR="/etc/systemd/network/eth0.network.d"
DROPIN="$DROPIN_DIR/direwolf-range-routes.conf"

GO=0
UNDO=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)      GO=1 ;;
        --undo)    UNDO=1; GO=1 ;;
        -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   OK   %s\n' "$*"; }
bad()  { printf '   FAIL %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
is_ipv4() { [[ "$1" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; }

[[ -f "$SETTINGS" ]] || die "Missing git.conf. Run this from assets/grey/git-mirror/proxmox."
# shellcheck source=../git.conf
source "$SETTINGS"
(( EUID == 0 )) || die "Run it as root on the Proxmox host."
command -v pct >/dev/null || die "No pct here. Run this on the Proxmox host (pve5), not inside the box."

[[ "$CT_ID" =~ ^[0-9]+$ ]] || die "CT_ID must be a number (got '$CT_ID')."
for v in SERVER_IP INSIDE_GW OUTSIDE_IP OUTSIDE_GW; do
    is_ipv4 "${!v}" || die "$v in git.conf is not an IPv4 address: '${!v}'."
done
[[ "$OUTSIDE_PREFIX" =~ ^[0-9]+$ ]] || die "OUTSIDE_PREFIX must be a number, like 24."
[[ "$OUTSIDE_BRIDGE" =~ ^vmbr[0-9]+$ ]] || die "OUTSIDE_BRIDGE must look like vmbr0 (got '$OUTSIDE_BRIDGE')."
[[ -z "$OUTSIDE_VLAN" || "$OUTSIDE_VLAN" =~ ^[0-9]+$ ]] || die "OUTSIDE_VLAN must be empty or a number."
for net in $INSIDE_ROUTES; do
    [[ "$net" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]+$ ]] || die "INSIDE_ROUTES takes networks like 172.16.0.0/12 (got '$net')."
done

# Run a command inside the box. Full paths: pct exec starts with almost no PATH.
in_ct() { pct exec "$CT_ID" -- /usr/bin/env PATH=/usr/sbin:/usr/bin:/sbin:/bin "$@"; }

run() {
    if (( GO )); then printf '   + %s\n' "$*"; "$@"; else printf '   would run: %s\n' "$*"; fi
}

say "Container $CT_ID"
config="$(pct config "$CT_ID" 2>/dev/null)" || die "No container $CT_ID on this host."
net0="$(sed -n 's/^net0: //p' <<<"$config")"
net1="$(sed -n 's/^net1: //p' <<<"$config")"
[[ -n "$net0" ]] || die "Container $CT_ID has no net0."
[[ "$net0" == *"ip=$SERVER_IP/"* ]] || die "net0 of $CT_ID is not $SERVER_IP ($net0). Is CT_ID right?"
echo "   net0 now: $net0"
echo "   net1 now: ${net1:-none}"
pct status "$CT_ID" | grep -q running || die "Container $CT_ID is not running. Start it first: pct start $CT_ID"
in_ct test -f /etc/systemd/network/eth0.network \
    || die "The box has no /etc/systemd/network/eth0.network. This script is for Ubuntu containers (systemd-networkd)."

# The bridge must be the network that reaches OUTSIDE_GW (pve5's own address there shows it).
ip link show "$OUTSIDE_BRIDGE" >/dev/null 2>&1 || die "No bridge $OUTSIDE_BRIDGE on this host. Set OUTSIDE_BRIDGE in git.conf."
host_addr="$(ip -4 -o addr show dev "$OUTSIDE_BRIDGE" | awk '{print $4}' | head -n 1)"
echo "   this host on $OUTSIDE_BRIDGE: ${host_addr:-no address}"
if [[ -n "$host_addr" && -z "$OUTSIDE_VLAN" && "${host_addr%.*}" != "${OUTSIDE_GW%.*}" ]]; then
    echo "   WARNING: $OUTSIDE_BRIDGE is not on the $OUTSIDE_GW network. Is it the right bridge?"
fi

net0_no_gw="$(sed -E 's/,gw=[0-9.]+//' <<<"$net0")"
net0_with_gw="$net0_no_gw,gw=$INSIDE_GW"
new_net1="name=eth1,bridge=$OUTSIDE_BRIDGE,ip=$OUTSIDE_IP/$OUTSIDE_PREFIX,gw=$OUTSIDE_GW,type=veth"
[[ -n "$OUTSIDE_VLAN" ]] && new_net1="name=eth1,bridge=$OUTSIDE_BRIDGE,tag=$OUTSIDE_VLAN,ip=$OUTSIDE_IP/$OUTSIDE_PREFIX,gw=$OUTSIDE_GW,type=veth"
# Keep the MAC address Proxmox already gave eth1, so the UDM sees the same box every time.
if [[ "$net1" =~ hwaddr=([0-9A-Fa-f:]+) ]]; then
    new_net1="$new_net1,hwaddr=${BASH_REMATCH[1]}"
fi

if (( UNDO )); then
    say "Putting it back"
    run in_ct rm -f "$DROPIN"
    run pct set "$CT_ID" --net0 "$net0_with_gw"
    [[ -n "$net1" ]] && run pct set "$CT_ID" --delete net1
    run in_ct systemctl restart systemd-networkd
    echo "   Done. The box goes out through the GREY gateway ($INSIDE_GW) again."
    exit 0
fi

say "Range routes on eth0 (inside, GREY)"
routes=""
for net in $INSIDE_ROUTES; do
    routes+=$'\n'"[Route]"$'\n'"Destination=$net"$'\n'"Gateway=$INSIDE_GW"$'\n'
    echo "   $net via $INSIDE_GW (eth0)"
done
dropin_text="# Made by assets/grey/git-mirror/proxmox/outside-nic.sh. The range networks go out eth0 (GREY).
# Everything else (the real internet) goes out eth1. Proxmox rewrites eth0.network, not this file.
$routes"
if (( GO )); then
    in_ct mkdir -p "$DROPIN_DIR"
    printf '%s' "$dropin_text" | in_ct tee "$DROPIN" >/dev/null
    echo "   wrote $DROPIN in the box"
else
    echo "   would write $DROPIN in the box"
fi

say "Network cards"
echo "   eth0: $net0_no_gw"
echo "   eth1: $new_net1"
run pct set "$CT_ID" --net0 "$net0_no_gw" --net1 "$new_net1"
run in_ct systemctl restart systemd-networkd

if (( ! GO )); then
    echo
    echo "TEST MODE: nothing changed. Add --go to do it."
    exit 0
fi

say "Check"
sleep 3
fails=0
routes_now="$(in_ct ip -4 route)"
if grep -q "^default via $OUTSIDE_GW dev eth1" <<<"$routes_now"; then ok "way out to the internet: eth1 via $OUTSIDE_GW"
else bad "no default route via $OUTSIDE_GW on eth1"; fails=1; fi
if grep -q "default via $INSIDE_GW" <<<"$routes_now"; then bad "eth0 still has a default route via $INSIDE_GW"; fails=1
else ok "no default route on eth0"; fi
for net in $INSIDE_ROUTES; do
    if grep -q "^$net via $INSIDE_GW dev eth0" <<<"$routes_now"; then ok "$net via eth0"
    else bad "no route for $net via eth0"; fails=1; fi
done
if in_ct ping -c 1 -W 2 "$INSIDE_GW" >/dev/null 2>&1; then ok "GREY gateway $INSIDE_GW answers"
else bad "GREY gateway $INSIDE_GW does not answer"; fails=1; fi
if in_ct ping -c 1 -W 2 "$OUTSIDE_GW" >/dev/null 2>&1; then ok "outside gateway $OUTSIDE_GW answers"
else bad "outside gateway $OUTSIDE_GW does not answer"; fails=1; fi
if in_ct ping -c 1 -W 3 "$UPSTREAM_DNS" >/dev/null 2>&1; then ok "the internet answers ($UPSTREAM_DNS)"
else bad "no answer from $UPSTREAM_DNS (is the UDM letting $OUTSIDE_IP out?)"; fails=1; fi

echo
if (( fails )); then
    echo "Something is wrong (see FAIL above). To put it all back: bash outside-nic.sh --undo"
    exit 1
fi
echo "All good. Next, inside the box (pct enter $CT_ID):"
echo "   cd /opt/direwolf/range/assets/grey/git-mirror && sudo bash install.sh --go"
