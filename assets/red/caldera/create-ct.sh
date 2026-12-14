#!/usr/bin/env bash
# create-ct.sh - make the Caldera container on pve5, on the REDCELL network (VLAN 130).
#
# Run this ON pve5 as root. It only creates the empty container and starts it; the software
# goes on afterwards with install.sh (see README.md). Test mode is the default.
#
#   bash create-ct.sh            show what it would do, change nothing
#   bash create-ct.sh --go       create and start the container
#
# Settings come from caldera.conf next to this script.
#
# License: GPL-3.0, Dire Wolf Security.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$HERE/caldera.conf"

GO=0
for a in "$@"; do
  case "$a" in
    --go) GO=1 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $a (try --help)"; exit 1 ;;
  esac
done

command -v pct >/dev/null || { echo "pct not found. Run this on the Proxmox host (pve5)."; exit 1; }
run() { if (( GO )); then echo "+ $*"; "$@"; else echo "would run: $*"; fi; }

(( GO )) || echo "Test mode. Nothing changes; add --go."

# Refuse to touch an ID that already holds something, so we never clobber another box.
if pct status "$CT_ID" >/dev/null 2>&1; then
  echo "Container $CT_ID already exists. Pick a free CT_ID in caldera.conf, or install into it by hand."
  exit 1
fi
if qm status "$CT_ID" >/dev/null 2>&1; then
  echo "ID $CT_ID is a VM, not a container. Pick another CT_ID."
  exit 1
fi

# The template must be present; build-core downloads it for the grey core, so it usually is.
if ! pveam list "${TEMPLATE%%:*}" 2>/dev/null | grep -q "${TEMPLATE##*/}"; then
  echo "Template ${TEMPLATE} not found. Download it with:"
  echo "  pveam update && pveam download ${TEMPLATE%%:*} ${TEMPLATE##*/}"
  exit 1
fi

echo "Creating $CT_NAME (CT $CT_ID) at $CT_IP on REDCELL (VLAN $REDCELL_VLAN, gw $REDCELL_GW)."

# unprivileged, nesting on (the grey core uses the same; Caldera itself does not need it, but it
# keeps the box consistent with the rest and lets you run containers for tests later).
run pct create "$CT_ID" "$TEMPLATE" \
  --hostname "$CT_NAME" \
  --cores "$CT_CORES" --memory "$CT_MEM" \
  --rootfs "${CT_STORAGE}:${CT_DISK}" \
  --net0 "name=eth0,bridge=${BRIDGE},tag=${REDCELL_VLAN},ip=${CT_IP}/${CT_PREFIX},gw=${REDCELL_GW}" \
  --nameserver "$RANGE_DNS" \
  --onboot 1 --unprivileged 1 --features nesting=1

# Start it. The box runs on the range resolver ($RANGE_DNS): apt and pip go to mirror.lab through
# it, so the install needs no internet. (If a package is ever missing from the mirror, borrow DNS
# for a minute as in the mirror guide: that is the only time BUILD_DNS is used. README covers it.)
run pct start "$CT_ID"

echo
echo "Done (or would be). Next:"
echo "  1. Put the offline bundle and this asset folder inside the container (README step 2)."
echo "  2. pct enter $CT_ID"
echo "  3. cd into the caldera asset folder and run: bash install.sh --go"
