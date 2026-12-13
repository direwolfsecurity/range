#!/usr/bin/env bash
# standalone-gateway.sh - let ONE Proxmox host stand in for the core switch, so the grey core can be
# built on a box that has no Cisco core: a spare server for a rehearsal, a new server on its own,
# or a school that has only one Proxmox server.
#
# The core switch normally gives GREY and WHITECELL their gateways (.254) and the way out to the
# internet. This script makes the Proxmox host do that job instead:
#   - a VLAN-aware bridge (BRIDGE in core.conf, vmbr1) with NO network card: nothing leaves it
#     except through the host, so this grey can't clash with a real grey on the same building network
#   - the host takes the gateway addresses on that bridge (GREY_GW on VLAN GREY_VLAN, WHITE_GW on WHITE_VLAN)
#   - the host forwards and NATs those networks out its own uplink, so build-core.sh can install packages
#
# Run it on the Proxmox host as root, BEFORE build-core.sh:
#   bash standalone-gateway.sh                 test mode: shows what it would do, changes nothing
#   bash standalone-gateway.sh --go            do it (safe to run again)
#   bash standalone-gateway.sh --check         is it in place and working?
#   bash standalone-gateway.sh --remove --go   take it all away again (the containers stay)
# Options:
#   --conf FILE      another settings file (default: core.conf next to this script)
#   --uplink IFACE   the host's way out (default: the interface of its default route, usually vmbr0)
#
# Do NOT use it on a host whose bridge is the trunk to a real core switch (pve5): the core already
# owns the .254 addresses there. The script stops if the bridge has a network card in it.
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="$HERE/core.conf"
GO=0
CHECK=0
REMOVE=0
UPLINK=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)     GO=1 ;;
        --check)  CHECK=1 ;;
        --remove) REMOVE=1 ;;
        --conf)   CONF="${2:-}"; shift ;;
        --uplink) UPLINK="${2:-}"; shift ;;
        -h|--help) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n\e[1m== %s\e[0m\n' "$*"; }
info() { printf '   %s\n' "$*"; }
ok()   { printf '   \e[32mok\e[0m    %s\n' "$*"; }
bad()  { printf '   \e[31mFAIL\e[0m  %s\n' "$*"; }
die()  { printf '\n   \e[31mERROR\e[0m %s\n' "$*" >&2; exit 1; }

[[ -f "$CONF" ]] || die "No settings file: $CONF"
# shellcheck source=core.conf
source "$CONF"

# These paths can be moved for the tests (tests/test_standalone_gateway.sh). Leave them alone on a real host.
ETC="${DW_ETC:-/etc}"
SBIN="${DW_SBIN:-/usr/local/sbin}"
IFACES="$ETC/network/interfaces"
IFACES_FILE="$ETC/network/interfaces.d/direwolf-standalone"
SYSCTL_FILE="$ETC/sysctl.d/90-direwolf-standalone.conf"
NAT_SCRIPT="$SBIN/direwolf-standalone-nat"
UNIT="direwolf-standalone-nat.service"
UNIT_FILE="$ETC/systemd/system/$UNIT"

# A network address from a gateway and a prefix length: 172.16.11.254 + 24 -> 172.16.11.0/24.
network_of() {
    local ip="$1" prefix="$2" a b c d n mask
    IFS=. read -r a b c d <<< "$ip"
    n=$(( (a << 24) | (b << 16) | (c << 8) | d ))
    mask=$(( prefix == 0 ? 0 : (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF ))
    n=$(( n & mask ))
    printf '%d.%d.%d.%d/%d\n' $(( (n >> 24) & 255 )) $(( (n >> 16) & 255 )) $(( (n >> 8) & 255 )) $(( n & 255 )) "$prefix"
}

GREY_NET="$(network_of "$GREY_GW" "$GREY_PREFIX")"
WHITE_NET="$(network_of "$WHITE_GW" "$WHITE_PREFIX")"

default_uplink() { ip -4 route show default 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}'; }

# The bridge stanza in the main interfaces file, if Proxmox already has this bridge.
bridge_ports_in_main() {
    [[ -f "$IFACES" ]] || return 0
    awk -v br="$BRIDGE" '
        $1 == "iface" { inside = ($2 == br) }
        inside && $1 == "bridge-ports" { $1 = ""; sub(/^ /, ""); print; exit }
        inside && $1 == "bridge_ports" { $1 = ""; sub(/^ /, ""); print; exit }' "$IFACES"
}
bridge_in_main() { [[ -f "$IFACES" ]] && grep -Eq "^iface[[:space:]]+${BRIDGE}[[:space:]]" "$IFACES"; }

# ---------------------------------------------------------------------------
# What the files should say
# ---------------------------------------------------------------------------
want_ifaces() {
    echo "# Written by Dire Wolf standalone-gateway.sh. This host stands in for the core switch."
    echo "# Remove with: bash standalone-gateway.sh --remove --go"
    if ! bridge_in_main; then
        echo
        echo "# The range trunk, with no network card: GREY and WHITECELL never leave this host."
        echo "auto $BRIDGE"
        echo "iface $BRIDGE inet manual"
        echo "    bridge-ports none"
        echo "    bridge-stp off"
        echo "    bridge-fd 0"
        echo "    bridge-vlan-aware yes"
        echo "    bridge-vids 2-4094"
    fi
    echo
    echo "# GREY's gateway (the core switch's job on the real range)"
    echo "auto $BRIDGE.$GREY_VLAN"
    echo "iface $BRIDGE.$GREY_VLAN inet static"
    echo "    address $GREY_GW/$GREY_PREFIX"
    echo
    echo "# WHITECELL's gateway"
    echo "auto $BRIDGE.$WHITE_VLAN"
    echo "iface $BRIDGE.$WHITE_VLAN inet static"
    echo "    address $WHITE_GW/$WHITE_PREFIX"
}

want_nat_script() {
    cat <<EOF
#!/bin/sh
# Written by Dire Wolf standalone-gateway.sh: NAT for the grey core on this host.
# start adds the rules (only the ones missing), stop takes them away.
set -e
UPLINK="$UPLINK"
for net in $GREY_NET $WHITE_NET; do
    case "\$1" in
        start) iptables -t nat -C POSTROUTING -s "\$net" -o "\$UPLINK" -j MASQUERADE 2>/dev/null \\
                   || iptables -t nat -A POSTROUTING -s "\$net" -o "\$UPLINK" -j MASQUERADE ;;
        stop)  iptables -t nat -D POSTROUTING -s "\$net" -o "\$UPLINK" -j MASQUERADE 2>/dev/null || true ;;
        *)     echo "usage: \$0 start|stop"; exit 1 ;;
    esac
done
EOF
}

want_unit() {
    cat <<EOF
[Unit]
Description=Dire Wolf standalone gateway: NAT for the grey core
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$NAT_SCRIPT start
ExecStop=$NAT_SCRIPT stop

[Install]
WantedBy=multi-user.target
EOF
}

# Write a file only if it should say something else. $1 path, $2 mode, then the text on stdin.
put() {
    local path="$1" mode="$2" text
    text="$(cat)"
    if [[ -f "$path" ]] && [[ "$(cat "$path")" == "$text" ]]; then
        ok "$path is in place"
        return 1
    fi
    if (( GO )); then
        install -d "$(dirname "$path")"
        printf '%s\n' "$text" > "$path"
        chmod "$mode" "$path"
        ok "wrote $path"
    else
        info "would write $path"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# --check
# ---------------------------------------------------------------------------
do_check() {
    say "Standalone gateway on this host"
    local fails=0
    [[ -f "$IFACES_FILE" ]] && ok "$IFACES_FILE" || { bad "no $IFACES_FILE (run --go)"; fails=$((fails + 1)); }
    local gw
    for gw in "$GREY_GW" "$WHITE_GW"; do
        if ip -4 -o addr show 2>/dev/null | grep -q " $gw/"; then ok "this host has $gw"
        else bad "this host does not have $gw (ifreload -a, or run --go)"; fails=$((fails + 1)); fi
    done
    if [[ "$(cat /proc/sys/net/ipv4/ip_forward 2>/dev/null)" == 1 ]]; then ok "forwarding is on"
    else bad "forwarding is off"; fails=$((fails + 1)); fi
    local net
    for net in "$GREY_NET" "$WHITE_NET"; do
        if iptables -t nat -S POSTROUTING 2>/dev/null | grep -q -- "-s $net .*MASQUERADE"; then ok "NAT for $net"
        else bad "no NAT for $net (systemctl restart $UNIT)"; fails=$((fails + 1)); fi
    done
    (( fails == 0 )) || exit 1
}

# ---------------------------------------------------------------------------
# --remove
# ---------------------------------------------------------------------------
do_remove() {
    say "Remove the standalone gateway"
    (( GO )) || info "TEST MODE: nothing is changed. Add --go to do it."
    local f
    if (( GO )); then
        systemctl disable --now "$UNIT" >/dev/null 2>&1 || true
        for f in "$UNIT_FILE" "$NAT_SCRIPT" "$SYSCTL_FILE" "$IFACES_FILE"; do
            [[ -e "$f" ]] && rm -f "$f" && ok "removed $f"
        done
        systemctl daemon-reload || true
        ifreload -a || true
        info "Forwarding stays on until the next reboot (sysctl -w net.ipv4.ip_forward=0 to turn it off now)."
    else
        for f in "$UNIT_FILE" "$NAT_SCRIPT" "$SYSCTL_FILE" "$IFACES_FILE"; do
            [[ -e "$f" ]] && info "would remove $f"
        done
        info "would stop $UNIT and run ifreload -a"
    fi
}

# ---------------------------------------------------------------------------
# --go (or the test run)
# ---------------------------------------------------------------------------
do_setup() {
    say "Standalone gateway: this host stands in for the core switch"
    [[ $EUID -eq 0 || -n "${DW_ETC:-}" ]] || die "Run as root on the Proxmox host."
    command -v pct >/dev/null || die "No 'pct' here. Run this on the Proxmox host."
    [[ -n "$UPLINK" ]] || UPLINK="$(default_uplink)"
    [[ -n "$UPLINK" ]] || die "No default route on this host, so no way out. Give one with --uplink IFACE."
    [[ "$UPLINK" != "$BRIDGE" ]] || die "The uplink ($UPLINK) is the range bridge itself. Set another BRIDGE in core.conf."
    (( GO )) || info "TEST MODE: nothing is changed. Add --go to do it."

    local ports
    ports="$(bridge_ports_in_main)"
    if bridge_in_main; then
        [[ -z "$ports" || "$ports" == none ]] \
            || die "$BRIDGE has a network card in it ($ports): it is a trunk to a real switch, which owns the .254 addresses.
         This script is for a host with no core switch. Use another BRIDGE (a new name) in core.conf for a rehearsal."
        info "$BRIDGE exists with no network card: keeping it (make sure it is VLAN aware)"
    else
        info "$BRIDGE: new, VLAN aware, no network card"
    fi
    info "GREY      $GREY_NET  VLAN $GREY_VLAN  gateway $GREY_GW (this host)"
    info "WHITECELL $WHITE_NET  VLAN $WHITE_VLAN  gateway $WHITE_GW (this host)"
    info "Way out:  NAT through $UPLINK"

    # Proxmox's interfaces file reads interfaces.d only if it says so (it does on a fresh install).
    if [[ -f "$IFACES" ]] && ! grep -Eq '^source[[:space:]]+/etc/network/interfaces\.d/\*' "$IFACES"; then
        if (( GO )); then
            printf '\nsource /etc/network/interfaces.d/*\n' >> "$IFACES"
            ok "added 'source /etc/network/interfaces.d/*' to $IFACES"
        else
            info "would add 'source /etc/network/interfaces.d/*' to $IFACES"
        fi
    fi

    local net_changed=0
    want_ifaces | put "$IFACES_FILE" 644 && net_changed=1
    echo "net.ipv4.ip_forward = 1" | put "$SYSCTL_FILE" 644 || true
    want_nat_script | put "$NAT_SCRIPT" 755 || true
    want_unit | put "$UNIT_FILE" 644 || true

    if (( GO )); then
        (( net_changed )) && { ifreload -a; ok "network reloaded"; }
        sysctl -q -p "$SYSCTL_FILE"
        systemctl daemon-reload
        systemctl enable "$UNIT" >/dev/null 2>&1
        systemctl restart "$UNIT"
        ok "$UNIT running"
        do_check
        say "Done"
        info "Next: bash build-core.sh (test run), then bash build-core.sh --go"
    else
        info "would run: ifreload -a, sysctl, systemctl enable --now $UNIT"
        say "Test mode: nothing was changed. Run again with --go."
    fi
}

if (( CHECK )); then do_check
elif (( REMOVE )); then do_remove
else do_setup
fi
