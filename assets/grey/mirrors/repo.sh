#!/usr/bin/env bash
# repo.sh - the range's OWN package repo on mirror.lab (http://mirror.lab/direwolf/).
#
# The mirror (install.sh) hands out other people's packages. This hands out
# ours: direwolf-register, direwolf-redcell and anything else in packages/.
# It builds each folder in packages/ into a .deb, signs the repo with a key
# made on this server (the key never leaves it), and publishes it next to
# the mirror. Works offline: it needs nothing from the internet.
#
# Usage (run from this folder, on mirror.lab, after install.sh --go):
#   sudo bash repo.sh              test mode: shows what it would do, changes nothing
#   sudo bash repo.sh --go         make the key (first time), build, sign, publish
#   sudo bash repo.sh --check      is the repo there, signed, and listing the packages?
#   sudo bash repo.sh --registrar  prints the command for the root primary (register.lab)
#
# After a "git pull" with package changes: sudo bash repo.sh --go again.
# Change a package? Raise its Version in packages/NAME/DEBIAN/control, or apt
# on the boxes won't notice.
#
# On a box (Ubuntu, Debian, Kali, Pi OS):
#   curl -fsSO http://mirror.lab/direwolf/setup.sh && sudo sh setup.sh
#   sudo apt install direwolf-register
#
# License: GPL-3.0, Dire Wolf Security.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTINGS="$HERE/repo.conf"
PACKAGES="$HERE/packages"

GO=0
CHECK=0
REGISTRAR=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --go)        GO=1 ;;
        --check)     CHECK=1 ;;
        --registrar) REGISTRAR=1 ;;
        -h|--help)   sed -n '2,25p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
die()  { printf '   ERROR: %s\n' "$*"; exit 1; }

run() {
    if (( GO )); then
        printf '   + %s\n' "$*"
        "$@"
    else
        printf '   would run: %s\n' "$*"
    fi
}

[[ -f "$SETTINGS" ]] || die "Missing repo.conf. Run this from the repo folder (assets/grey/mirrors)."
# shellcheck source=repo.conf
source "$SETTINGS"
GNUPGHOME="$KEY_DIR/gnupg"
export GNUPGHOME

# ---- --registrar: register.lab points at ForgeRange ----
if (( REGISTRAR )); then
    echo "# Run these on the ROOT PRIMARY (root-a), where the registrar is installed."
    echo "# register.lab = ForgeRange's WHITECELL address, which every range box can reach"
    echo "# (dw-register uses http://register.lab/api/enroll). To move an old record, run the del line first."
    echo
    echo "sudo -u www-data php /opt/registrar/cli.php del register.lab"
    echo "sudo -u www-data php /opt/registrar/cli.php add-a register.lab $FORGERANGE_IP"
    echo "sudo registrar-apply"
    exit 0
fi

[[ $(id -u) = 0 ]] || die "run it with sudo"

# ---- --check ----
if (( CHECK )); then
    say "Check: $REPO_URL"
    bad=0
    for f in "dists/$SUITE/InRelease" "dists/$SUITE/main/binary-all/Packages" direwolf-range.gpg setup.sh; do
        if [[ -s "$REPO_DIR/$f" ]]; then
            note "ok       $f"
        else
            note "MISSING  $f"; bad=1
        fi
    done
    if [[ -s "$REPO_DIR/dists/$SUITE/InRelease" ]]; then
        if gpgv --keyring "$REPO_DIR/direwolf-range.gpg" "$REPO_DIR/dists/$SUITE/InRelease" >/dev/null 2>&1; then
            note "ok       the signature checks out with direwolf-range.gpg"
        else
            note "BAD      the signature does not check out"; bad=1
        fi
    fi
    if curl -fsS -o /dev/null "http://127.0.0.1/direwolf/dists/$SUITE/InRelease" 2>/dev/null; then
        note "ok       nginx serves /direwolf/"
    else
        note "BAD      nginx does not serve /direwolf/ (install.sh --go adds it)"; bad=1
    fi
    echo
    note "Packages:"
    awk '/^Package:/ {p=$2} /^Version:/ {print "     " p " " $2}' "$REPO_DIR/dists/$SUITE/main/binary-all/Packages" 2>/dev/null || true
    [[ -s "$REPO_DIR/KEY-FINGERPRINT.txt" ]] && note "Key: $(cat "$REPO_DIR/KEY-FINGERPRINT.txt")"
    (( bad )) && { echo; note "Not all good."; exit 1; }
    echo; note "All good."
    exit 0
fi

# ---- Tools (all from Ubuntu's own archive, so the mirror has them) ----
say "Tools"
missing=()
command -v dpkg-deb      >/dev/null || missing+=(dpkg)
command -v apt-ftparchive >/dev/null || missing+=(apt-utils)
command -v gpg           >/dev/null || missing+=(gnupg)
command -v gpgv          >/dev/null || missing+=(gpgv)
if (( ${#missing[@]} )); then
    run apt-get update -q
    run apt-get install -y "${missing[@]}"
else
    note "dpkg-deb, apt-ftparchive, gpg: all here"
fi

# ---- The signing key: made here once, never copied anywhere ----
say "Signing key ($KEY_DIR)"
has_key() { gpg --batch --list-secret-keys --with-colons 2>/dev/null | grep -q '^sec'; }
if [[ -d "$GNUPGHOME" ]] && has_key; then
    note "have it: $(gpg --batch --list-keys --with-colons | awk -F: '/^fpr/ {print $10; exit}')"
else
    note "none yet: making an ed25519 signing key (no passphrase: repo.sh signs without a person)"
    run install -d -m 700 "$KEY_DIR" "$GNUPGHOME"
    run gpg --batch --pinentry-mode loopback --passphrase '' \
        --quick-gen-key "$KEY_NAME" ed25519 sign never
fi

# ---- Build every package folder ----
say "Packages ($PACKAGES)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
NEW="$WORK/repo"
mkdir -p "$NEW/pool/main"

# Fill in this range's addresses (repo.conf) and the package's own version.
fill_in() {
    local file="$1" version="$2"
    grep -Iq . "$file" 2>/dev/null || return 0      # skip binary files
    sed -i -e "s#@ENROLL_URL@#$ENROLL_URL#g" \
           -e "s#@BEACON_URL@#$BEACON_URL#g" \
           -e "s#@CALDERA_URL@#$CALDERA_URL#g" \
           -e "s#@CALDERA_GROUP@#$CALDERA_GROUP#g" \
           -e "s#@REPO_URL@#$REPO_URL#g" \
           -e "s#@VERSION@#$version#g" "$file"
}

count=0
for dir in "$PACKAGES"/*/; do
    control="$dir/DEBIAN/control"
    [[ -f "$control" ]] || continue
    name="$(awk '/^Package:/ {print $2}' "$control")"
    version="$(awk '/^Version:/ {print $2}' "$control")"
    arch="$(awk '/^Architecture:/ {print $2}' "$control")"
    [[ -n "$name" && -n "$version" && -n "$arch" ]] || die "$control needs Package, Version and Architecture"
    tree="$WORK/build/$name"
    mkdir -p "$tree"
    cp -a "$dir/." "$tree/"
    rm -f "$tree/README.md"
    while IFS= read -r -d '' f; do fill_in "$f" "$version"; done < <(find "$tree" -type f -print0)
    # The files belong to root on the box, whoever owns this checkout.
    deb="$NEW/pool/main/${name}_${version}_${arch}.deb"
    dpkg-deb --root-owner-group -Zxz --build "$tree" "$deb" >/dev/null
    note "built $(basename "$deb")"
    count=$((count + 1))
done
(( count )) || die "no packages found in $PACKAGES"

# ---- Index and sign ----
say "Index and signature (suite $SUITE)"
if command -v apt-ftparchive >/dev/null; then
    (
        cd "$NEW"
        for a in all amd64 arm64 armhf i386; do
            mkdir -p "dists/$SUITE/main/binary-$a"
            # One list for every architecture: our packages are "all" (scripts).
            apt-ftparchive --arch "$a" packages pool/main > "dists/$SUITE/main/binary-$a/Packages"
            gzip -9nk "dists/$SUITE/main/binary-$a/Packages"
        done
        apt-ftparchive \
            -o APT::FTPArchive::Release::Origin="Dire Wolf Range" \
            -o APT::FTPArchive::Release::Label="Dire Wolf Range" \
            -o APT::FTPArchive::Release::Suite="$SUITE" \
            -o APT::FTPArchive::Release::Codename="$SUITE" \
            -o APT::FTPArchive::Release::Architectures="all amd64 arm64 armhf i386" \
            -o APT::FTPArchive::Release::Components="main" \
            -o APT::FTPArchive::Release::Description="The Dire Wolf range's own packages" \
            release "dists/$SUITE" > "$WORK/Release"
        mv "$WORK/Release" "dists/$SUITE/Release"
    )
else
    note "would write the package lists (apt-utils is not installed yet)"
fi
if (( GO )); then
    gpg --batch --yes --clearsign -o "$NEW/dists/$SUITE/InRelease" "$NEW/dists/$SUITE/Release"
    gpg --batch --yes -abs -o "$NEW/dists/$SUITE/Release.gpg" "$NEW/dists/$SUITE/Release"
    gpg --batch --export > "$NEW/direwolf-range.gpg"
    gpg --batch --armor --export > "$NEW/direwolf-range.asc"
    gpg --batch --list-keys --with-colons | awk -F: '/^fpr/ {print $10; exit}' > "$NEW/KEY-FINGERPRINT.txt"
    note "signed with $(cat "$NEW/KEY-FINGERPRINT.txt")"
else
    note "would sign dists/$SUITE/InRelease and Release.gpg, and publish the public key"
fi

sed -e "s#@REPO_URL@#$REPO_URL#g" -e "s#@SUITE@#$SUITE#g" "$HERE/setup-client.sh" > "$NEW/setup.sh"
chmod 644 "$NEW/setup.sh"

# ---- Publish: swap the whole folder at once, so a box never sees half a repo ----
say "Publish ($REPO_DIR)"
if (( GO )); then
    chmod -R a+rX "$NEW"
    rm -rf "$REPO_DIR.new" "$REPO_DIR.old"
    cp -a "$NEW" "$REPO_DIR.new"
    [[ -d "$REPO_DIR" ]] && mv "$REPO_DIR" "$REPO_DIR.old"
    mv "$REPO_DIR.new" "$REPO_DIR"
    rm -rf "$REPO_DIR.old"
    note "published $count package(s) at $REPO_URL/"
    note "key fingerprint (show it to the class): $(cat "$REPO_DIR/KEY-FINGERPRINT.txt")"
    echo
    bash "$0" --check || true
else
    note "would publish $count package(s) to $REPO_DIR"
    echo
    note "Nothing was changed. Add --go to do it."
fi
