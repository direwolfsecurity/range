#!/usr/bin/env bash
# install.sh - put MITRE Caldera on the caldera.lab container (the Dire Wolf red cell).
#
# Run this INSIDE the container (pct enter CT_ID first), from this asset folder, with the offline
# bundle next to it or in /root. The range is air-gapped: Python wheels come from the range mirror
# (mirror.lab); everything else is in the bundle, so no internet is needed. Test mode is default.
#
#   sudo bash install.sh              show what it would do, change nothing
#   sudo bash install.sh --go         install (safe to run again), then check
#   sudo bash install.sh --check      service up, HTTP answers, agent download, abilities loaded, DNS
#   sudo bash install.sh --registrar  print the command to register caldera.lab on the root primary
#
# Options:
#   --bundle PATH   the caldera-bundle-*.tar.gz, if not CALDERA_BUNDLE from caldera.conf
#
# Passwords and API tokens are generated here, shown once, and saved root-only in
# /root/caldera-secrets. Nothing secret goes in the repo.
#
# License: GPL-3.0, Dire Wolf Security.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$HERE/caldera.conf"

GO=0; CHECK=0; REGISTRAR=0; OPT_BUNDLE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --go) GO=1 ;;
    --check) CHECK=1 ;;
    --registrar) REGISTRAR=1 ;;
    --bundle) OPT_BUNDLE="${2:?--bundle needs a path}"; shift ;;
    -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
  esac
  shift
done

say()  { printf '\n== %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }
run()  { if (( GO )); then printf '   + %s\n' "$*"; "$@"; else printf '   would run: %s\n' "$*"; fi; }

APP_DIR="/opt/caldera"
APP_USER="caldera"
VENV="$APP_DIR/.venv"
UNIT="/etc/systemd/system/caldera.service"
SECRETS="/root/caldera-secrets"

[[ $EUID -eq 0 ]] || die "Run as root (sudo bash install.sh ...)."

# ---------------------------------------------------------------------------
# --registrar: the command to run on the root primary (root-a) to publish caldera.lab
# ---------------------------------------------------------------------------
if (( REGISTRAR )); then
  echo "# Run these on the ROOT PRIMARY (root-a), where the registrar lives:"
  echo "sudo -u www-data php /opt/registrar/cli.php add-a ${SERVER_NAME} ${SERVER_IP}"
  echo "sudo registrar-apply"
  echo "# REDCELL (VLAN 130) is already inside the range resolver's served nets (172.16.0.0/12)."
  exit 0
fi

# ---------------------------------------------------------------------------
# --check: look at a running install
# ---------------------------------------------------------------------------
if (( CHECK )); then
  rc=0
  say "Service"
  systemctl is-active --quiet caldera && echo "   caldera.service: active" || { echo "   caldera.service: NOT active"; rc=1; }
  say "HTTP on ${HTTP_PORT}"
  if curl -fsS -o /dev/null -w '%{http_code}' "http://127.0.0.1:${HTTP_PORT}/" | grep -q '200\|302\|401'; then
    echo "   answers on 127.0.0.1:${HTTP_PORT}"
  else echo "   NO answer on ${HTTP_PORT}"; rc=1; fi
  say "Agent download (sandcat, linux)"
  if curl -fsS -H 'file:sandcat.go' -H 'platform:linux' -o /tmp/_sc "http://127.0.0.1:${HTTP_PORT}/file/download" 2>/dev/null \
     && file /tmp/_sc | grep -qi ELF; then
    echo "   sandcat.go-linux served, $(du -h /tmp/_sc | cut -f1), is a Linux binary"; rm -f /tmp/_sc
  else echo "   sandcat agent did NOT download as a binary (is it pre-compiled in the bundle?)"; rc=1; fi
  say "Atomic abilities on disk"
  n=$(find "$APP_DIR/plugins/atomic/data/atomic-red-team/atomics" -name 'T*.yaml' 2>/dev/null | wc -l)
  [[ "$n" -gt 100 ]] && echo "   $n Atomic technique files present" || { echo "   few/no Atomic files ($n)"; rc=1; }
  say "DNS"
  getent hosts mirror.lab >/dev/null && echo "   mirror.lab resolves" || { echo "   mirror.lab does NOT resolve (range DNS set?)"; rc=1; }
  getent hosts "${SERVER_NAME}" >/dev/null && echo "   ${SERVER_NAME} resolves" || warn "${SERVER_NAME} does not resolve yet (run --registrar on root-a)"
  echo
  (( rc == 0 )) && echo "All good." || echo "Some checks failed (see above)."
  exit $rc
fi

# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------
(( GO )) || echo "Test mode. Nothing changes; add --go."

# Find the bundle.
BUNDLE="$OPT_BUNDLE"
if [[ -z "$BUNDLE" ]]; then
  for c in "$HERE/$CALDERA_BUNDLE" "/root/$CALDERA_BUNDLE" "$HERE"/caldera-bundle-*.tar.gz; do
    [[ -f "$c" ]] && { BUNDLE="$c"; break; }
  done
fi
[[ -n "$BUNDLE" && -f "$BUNDLE" ]] || die "Offline bundle not found. Make it with bundle.sh on an internet machine, copy it here, or pass --bundle PATH."
echo "   bundle: $BUNDLE"

say "Point pip at the range mirror"
if (( GO )); then
  cat > /etc/pip.conf <<EOF
[global]
index-url = ${PIP_INDEX}
[install]
trusted-host = ${PIP_HOST}
EOF
  echo "   wrote /etc/pip.conf -> ${PIP_INDEX}"
else echo "   would write /etc/pip.conf -> ${PIP_INDEX}"; fi

say "Install OS packages (from the mirror)"
# Only what Caldera's Python needs; the agent is pre-built, so NO Go, NO Node here. python3-venv is
# not in the base image. If apt cannot reach the mirror, warm these on mirror.lab or borrow DNS once.
run env DEBIAN_FRONTEND=noninteractive apt-get update
run env DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-pip ca-certificates curl

say "Create the ${APP_USER} user and ${APP_DIR}"
if ! id "$APP_USER" >/dev/null 2>&1; then
  run useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
else echo "   user ${APP_USER} already exists"; fi
run mkdir -p "$APP_DIR"

say "Unpack Caldera into ${APP_DIR}"
# The tarball holds a top 'caldera/' folder; strip it so files land directly in APP_DIR.
run tar xzf "$BUNDLE" -C "$APP_DIR" --strip-components=1
if (( GO )); then
  [[ -f "$APP_DIR/server.py" ]] || die "server.py missing after unpack; is this the right bundle?"
  [[ -d "$APP_DIR/plugins/magma/dist" ]] || die "Magma dist/ missing; the bundle was not built with the UI."
  [[ -s "$APP_DIR/plugins/sandcat/payloads/sandcat.go-linux" ]] || die "Pre-built sandcat.go-linux missing from the bundle."
fi

say "Python virtualenv and requirements (wheels from the mirror)"
run python3 -m venv "$VENV"
run "$VENV/bin/pip" install --upgrade pip
run "$VENV/bin/pip" install -r "$APP_DIR/requirements.txt"

say "Write conf/local.yml (host, port, contact, random secrets)"
# Caldera would generate this itself on first start; we generate it so we can set our host/port and
# capture the credentials in one place. Secrets are random, saved root-only in ${SECRETS}.
if (( GO )); then
  "$VENV/bin/python" -I - "$APP_DIR" "$BIND_ADDR" "$HTTP_PORT" <<'PY'
import sys, secrets, yaml, pathlib
app_dir, bind, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
cfg = yaml.safe_load(open(f"{app_dir}/conf/default.yml"))
for k in ("api_key_blue", "api_key_red", "crypt_salt", "encryption_key"):
    cfg[k] = secrets.token_urlsafe()
cfg["users"] = {"red": {"red": secrets.token_urlsafe()}, "blue": {"blue": secrets.token_urlsafe()}}
cfg["host"] = bind
cfg["port"] = port
cfg["app.contact.http"] = f"http://0.0.0.0:{port}"
local = pathlib.Path(f"{app_dir}/conf/local.yml")
local.write_text(yaml.safe_dump(cfg, default_flow_style=False))
# Save the credentials for the instructor, once, root-only.
creds = pathlib.Path("/root/caldera-secrets")
creds.write_text(
    "Caldera admin credentials (caldera.lab). Keep these safe; they are not in the repo.\n"
    f"  Red  user: red   password: {cfg['users']['red']['red']}\n"
    f"  Blue user: blue  password: {cfg['users']['blue']['blue']}\n"
    f"  Red  API token:  {cfg['api_key_red']}\n"
    f"  Blue API token:  {cfg['api_key_blue']}\n"
)
creds.chmod(0o600)
PY
  chmod 640 "$APP_DIR/conf/local.yml"
else
  echo "   would generate ${APP_DIR}/conf/local.yml and save credentials to ${SECRETS}"
fi

say "Ownership"
run chown -R "$APP_USER:$APP_USER" "$APP_DIR"

say "systemd unit"
if (( GO )); then
  sed "s|@APP_DIR@|$APP_DIR|g; s|@VENV@|$VENV|g; s|@USER@|$APP_USER|g" "$HERE/systemd/caldera.service" > "$UNIT"
  echo "   wrote $UNIT"
  run systemctl daemon-reload
  run systemctl enable --now caldera.service
else
  echo "   would install $UNIT from systemd/caldera.service and start it"
fi

if (( GO )); then
  echo
  echo "Installed. Credentials are in ${SECRETS} (shown once; read it now):"
  echo "   sudo cat ${SECRETS}"
  echo
  echo "Next:"
  echo "   1. Register the name on root-a:  sudo bash install.sh --registrar"
  echo "   2. Wait ~20 s for first start, then:  sudo bash install.sh --check"
  echo "   3. Open ${CALDERA_URL} from WHITECELL/REDCELL and log in as 'red'."
fi
