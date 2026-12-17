#!/bin/sh
# setup.sh - trust the Dire Wolf range's own package repo on this box.
#
#   curl -fsSO @REPO_URL@/setup.sh && sudo sh setup.sh
#
# It downloads the repo's public key, shows its fingerprint (check it against
# the one your teacher shows, or @REPO_URL@/KEY-FINGERPRINT.txt), adds one
# apt line, and runs apt update. Then follow your guide: it says which
# package this box gets.
#
# Works on Ubuntu, Debian, Kali and Raspberry Pi OS.
# License: GPL-3.0, Dire Wolf Security.

set -eu

REPO_URL="@REPO_URL@"
KEYRING=/usr/share/keyrings/direwolf-range.gpg
LIST=/etc/apt/sources.list.d/direwolf-range.list

[ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo sh setup.sh"; exit 1; }

fetch() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsS -o "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$2" "$1"
    else
        python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$2"
    fi
}

tmp="$(mktemp)"
fetch "$REPO_URL/direwolf-range.gpg" "$tmp"
install -m 644 "$tmp" "$KEYRING"
rm -f "$tmp"

echo "Repo key installed: $KEYRING"
if command -v gpg >/dev/null 2>&1; then
    echo "Its fingerprint (compare it with your teacher's):"
    gpg --show-keys --with-colons "$KEYRING" 2>/dev/null | awk -F: '/^fpr/ {print "    " $10; exit}'
fi

echo "deb [signed-by=$KEYRING] $REPO_URL @SUITE@ main" > "$LIST"
echo "apt line: $LIST"
apt-get update -o Dir::Etc::sourcelist="$LIST" -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0
echo
# Show sudo only to someone who used it (containers log in as root).
SUDO=""
[ -n "${SUDO_USER:-}" ] && SUDO="sudo "
echo "Done. Next: follow your guide. It says which package this box gets, for example:"
echo "    web server (Tier 3):  ${SUDO}apt install dw-site-starter   then  ${SUDO}dw-register"
echo "    other team servers:   ${SUDO}apt install direwolf-register   then  ${SUDO}dw-register"
echo "    Kali red cell:        ${SUDO}apt install direwolf-redcell"
