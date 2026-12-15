#!/usr/bin/env bash
# bundle.sh - make the offline Caldera bundle on a machine WITH internet.
#
# The range is air-gapped, so Caldera cannot clone its plugins, build its web UI, or fetch the
# Atomic Red Team library at install time. This script does all of that once, on a machine that
# still has internet (your home build host, your laptop, or the maps build VM), and packs the
# result into one tar.gz that install.sh unpacks on the offline caldera.lab container.
#
# What it needs on THIS machine (not on the range): git, Go 1.19+, Node.js + npm, python3.
#   bash bundle.sh            show what it would do
#   bash bundle.sh --go       build the bundle (clones ~130 MB, Atomic repo ~1 GB; takes a while)
#   bash bundle.sh --go --out /path/to/dir    write the tar.gz somewhere other than this folder
#
# The bundle contains: the pinned Caldera tree with all submodules, the built Magma (Vue) UI, the
# Atomic Red Team library pre-cloned into the atomic plugin, and the sandcat agent pre-compiled for
# Linux. Because the agent is pre-compiled, the offline range box needs NO Go toolchain: Caldera
# serves the ready binary. install.sh adds only the Python wheels (from the range mirror) + config.
#
# License: GPL-3.0, Dire Wolf Security.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$HERE/caldera.conf"

GO=0
OUT_DIR="$HERE"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --go)  GO=1 ;;
    --out) OUT_DIR="${2:?--out needs a directory}"; shift ;;
    -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
  esac
  shift
done

say()  { printf '\n== %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }

(( GO )) || { echo "Test mode. Nothing is built; add --go."; }

# Tools this machine needs. We check up front so you are not half way in before it fails.
say "Checking build tools on this machine"
for t in git go node npm python3 tar; do
  if command -v "$t" >/dev/null; then
    echo "   ok: $t ($("$t" --version 2>&1 | head -1))"
  else
    die "missing: $t. Install it (this machine must have internet and Node.js + Go)."
  fi
done

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
SRC="$WORK/caldera"
TARBALL="$OUT_DIR/caldera-bundle-${CALDERA_VERSION}.tar.gz"

if ! (( GO )); then
  echo
  echo "Would clone mitre/caldera @ ${CALDERA_VERSION} with submodules,"
  echo "would run npm install + npm run build in plugins/magma,"
  echo "would clone redcanaryco/atomic-red-team into plugins/atomic/data/atomic-red-team,"
  echo "would vendor Go modules for sandcat and manx,"
  echo "would write: $TARBALL"
  exit 0
fi

say "Cloning Caldera ${CALDERA_VERSION} and its plugins"
git clone --depth 1 --branch "$CALDERA_VERSION" --recursive --shallow-submodules \
  https://github.com/mitre/caldera.git "$SRC"

say "Building the Magma web UI (needs Node.js; this is the slow part)"
# server.py refuses to start in v5 without plugins/magma/dist, and building it needs npm, which the
# range does not have. We build it here so the range box never touches npm.
( cd "$SRC/plugins/magma" && npm install && npm run build )
[[ -d "$SRC/plugins/magma/dist" ]] || die "Magma dist/ was not produced; the UI build failed."

say "Pre-cloning the Atomic Red Team library"
# The atomic plugin clones this at first start (atomic_svc.clone_atomic_red_team_repo). Put it in
# place now so the offline box has every ATT&CK ability without reaching the internet.
ATOMIC_DATA="$SRC/plugins/atomic/data/atomic-red-team"
mkdir -p "$(dirname "$ATOMIC_DATA")"
git clone --depth 1 https://github.com/redcanaryco/atomic-red-team.git "$ATOMIC_DATA"

say "Pre-compiling the sandcat agent (so the offline box needs no Go)"
# Caldera compiles sandcat on demand with 'go build'. Offline, and with no Go on the range box,
# it instead serves the binary already sitting at plugins/sandcat/payloads/sandcat.go-<platform>.
# So we build that binary here and drop it in. Linux is required (the Kali phone-home agent);
# Windows and macOS are best-effort if the cross toolchain is present.
GOCAT="$SRC/plugins/sandcat/gocat"
PAYLOADS="$SRC/plugins/sandcat/payloads"
( cd "$GOCAT" && GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -ldflags="-s -w" -o "$PAYLOADS/sandcat.go-linux" . )
[[ -s "$PAYLOADS/sandcat.go-linux" ]] || die "sandcat linux build produced nothing."
file "$PAYLOADS/sandcat.go-linux" | grep -qi "ELF" || die "sandcat.go-linux is not a compiled binary."
echo "   built: sandcat.go-linux ($(du -h "$PAYLOADS/sandcat.go-linux" | cut -f1))"
# Windows (needs mingw-w64) and macOS, if we can.
if command -v x86_64-w64-mingw32-gcc >/dev/null; then
  ( cd "$GOCAT" && GOOS=windows GOARCH=amd64 CGO_ENABLED=0 go build -ldflags="-s -w" -o "$PAYLOADS/sandcat.go-windows" . ) \
    && echo "   built: sandcat.go-windows"
else
  echo "   skipped sandcat.go-windows (no x86_64-w64-mingw32-gcc; not needed for the Kali red cell)"
fi
( cd "$GOCAT" && GOOS=darwin GOARCH=amd64 CGO_ENABLED=0 go build -ldflags="-s -w" -o "$PAYLOADS/sandcat.go-darwin" . ) \
  && echo "   built: sandcat.go-darwin" || echo "   skipped sandcat.go-darwin"

say "Trimming git metadata (keeps the bundle small; the range does not need history)"
find "$SRC" -name .git -prune -exec rm -rf {} + 2>/dev/null || true
rm -rf "$SRC/plugins"/*/.git 2>/dev/null || true

say "Packing the bundle"
mkdir -p "$OUT_DIR"
( cd "$WORK" && tar czf "$TARBALL" caldera )
echo "   wrote: $TARBALL"
du -h "$TARBALL" | awk '{print "   size: "$1}'

echo
echo "Done. Copy $(basename "$TARBALL") to the caldera.lab container (README step 2),"
echo "then run install.sh --go there."
