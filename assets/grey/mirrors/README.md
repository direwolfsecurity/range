# Package mirror (`mirror.lab`): Ubuntu, Debian, Kali, Raspberry Pi OS, PyPI

Boxes on the range run `apt update` and `apt install` with their normal settings. Nobody edits `sources.list`.
It works for:

| Family | Versions | Names it answers for |
|---|---|---|
| Ubuntu | 24.04, 26.04 (PC and Raspberry Pi) | `archive.ubuntu.com`, `*.archive.ubuntu.com`, `security.ubuntu.com`, `ports.ubuntu.com` |
| Debian | 13 trixie, 12 bookworm | `deb.debian.org`, `security.debian.org`, `ftp.debian.org`, `ftp.us.debian.org`, `httpredir.debian.org` |
| Kali | kali-rolling | `http.kali.org` |
| Raspberry Pi OS | trixie, bookworm (and older, by name) | `archive.raspberrypi.com`, `raspbian.raspberrypi.com`, and the old `.org` names |
| PyPI (pip) | any | none: pip needs one setting (see "PyPI") |

| | |
|---|---|
| Name | `mirror.lab` |
| Address | `172.16.11.40` (GREY, VLAN 110) |
| Box | Proxmox container, Ubuntu 24.04, built by `core/build-core.sh` (`mirror` line in `core.conf`) |
| Disk | 200 GB, on the `rangedata` storage. The copies may use up to 170 GB (`CACHE_MAX`). |
| Ports | 80 (HTTP) only |

This box is also `git.lab`, the range's git mirror (`../git-mirror/`). That build gives it a second, outside network
card (`10.10.35.10`, never routed into the range), so the mirror reaches the real package servers with the core's
internet uplink shut.

## How it works

1. A stock box asks DNS for `archive.ubuntu.com` (or `deb.debian.org`, `http.kali.org` ...).
2. The range resolver asks check.lab, which answers for those whole zones. Its `names.conf` says:
   all of those names are `172.16.11.40`.
3. The box asks the mirror for the file. If the mirror has a copy, it hands it out at once.
   If not, the mirror gets it from the real server, keeps a copy, and hands it out.
4. apt checks the signature on the package lists, the same as on the real internet.
   The mirror never changes a file, so the signature is good and no keys change anywhere.

This is a **caching mirror**. It does not copy all of Ubuntu or Debian (hundreds of GB each). It keeps only what
the range actually uses, plus the warm-up lists.

Each family has its own copy (`proxy_cache_key`), so `/debian/` from Debian and `/debian/` from Raspberry Pi
never mix.

### Where the mirror finds the real servers

On the range, `archive.ubuntu.com` means this mirror. So the mirror can't ask the range for the real address: it
would get its own. `mirror-upstreams` asks real internet DNS (`UPSTREAM_DNS`, `1.1.1.1`) and writes the real
addresses into nginx. It runs at install time and once a day. With no internet, each server keeps its last good
addresses.

**Kali is different.** `http.kali.org` does not hand out files. It sends apt on to a mirror near you, by name, and
that name would not work on the range. So the mirror always gets Kali's files from `KALI_UPSTREAM`
(`kali.download`, Kali's own mirror).

### CLOSED mode (red cable pulled)

- **Ubuntu and Raspberry Pi package lists** have no expiry date. The mirror hands out the last copy it has, and
  `apt update` works. It just shows no updates newer than that copy.
- **Debian security and Kali lists DO expire** (about a week after the last warm-up). After that, apt says
  `Release file ... is expired`. On those boxes, turn the check off for CLOSED mode:

  ```bash
  sudo curl -o /etc/apt/apt.conf.d/99range-closed http://mirror.lab/closed-mode.conf
  ```

  Take it away when the internet is back: `sudo rm /etc/apt/apt.conf.d/99range-closed`.
  Signatures are still checked. (Ansible can push the file to every box at once.)
- **Packages**: every package already in the copy installs. A package that is NOT in the copy fails with
  `502 Bad Gateway`. Warm the mirror before you pull the cable.
- With `OFFLINE="no"`, each package list waits a few seconds for the real server before the mirror gives its
  copy. Switch the mirror to answer at once:

  ```bash
  greyctl mirror offline yes                 # from the control server (or ForgeRange, through greyctl)
  sudo bash install.sh --offline yes --go    # or on the mirror itself
  ```

  Put it back with `greyctl mirror offline no` (or `--offline no --go`). Both ways save the same setting.

## PyPI (pip)

`pypi.org` only speaks HTTPS, so DNS can't send pip to the mirror the way it sends apt (the certificate would be
wrong). Instead each box gets one file:

```bash
sudo curl -o /etc/pip.conf http://mirror.lab/pip.conf
```

It says `index-url = http://mirror.lab/pypi/simple/`. Then `pip install requests` (in a venv) works with or without
the internet, for every package already in the copy. The mirror fetches the PyPI pages over HTTPS, checks PyPI's
certificate, and changes the file links in them to point at itself (`/pypi-files/`). pip still checks each file's
hash from the page.

**A question for class.** Why does this need a setting on each box when apt didn't? What would it take to make
pip work with no setting? (A certificate for `pypi.org` that the boxes trust: that is exactly what a TLS
interception proxy does, and why companies install their own root certificate on every laptop.)

## Build it

`core/build-core.sh` does all of this. By hand, on an Ubuntu 24.04 box at `172.16.11.40`, with internet DNS:

```bash
cd assets/grey/mirrors
sudo bash install.sh            # test mode: shows what it would do
sudo bash install.sh --go       # installs nginx, the tools and two timers, then checks
```

Then:

1. **The package names.** They are already in `../connectivity-check/names.conf` (the "packages" lines). On
   check.lab: `sudo bash install.sh --go`. Debian, Kali and Raspberry Pi add new zones (`kali.org`,
   `raspberrypi.com`, `raspberrypi.org`), so also run the lines that `sudo bash install.sh --registrar` prints
   there, on root-a. (`ubuntu.com` and `debian.org` were already handed to check.lab.)
2. **The name `mirror.lab`.** `sudo bash install.sh --registrar` (here) prints the command for root-a.
3. **greyctl** (optional, for `greyctl mirror offline`): on the control server `sudo bash install.sh --keys`
   prints a line for mirror.lab. Run it on the mirror, set `MIRROR="ssh:root@172.16.11.40"` in
   `control.conf` there, and run its `--go`.
4. **Fill it** while the internet is there. The first run takes a long time (tens of GB with Kali):

   ```bash
   sudo bash install.sh --warm
   sudo mirror-warm kali           # or one family: ubuntu, debian, kali, pios
   ```

   It downloads every package on the warm-up lists, and everything those packages need, for each family,
   release and kind of computer in `mirror.conf`. It runs again every night at 02:30 (`WARM_NIGHTLY`), so
   updates that came out today are in the copy tomorrow.

| List | Used for |
|---|---|
| `warm-packages.txt` | Every family: everyday tools, lab tools, the servers students build |
| `warm-kali.txt` | Kali, on top: the default Kali tools and desktop (big) |
| `warm-pi.txt` | Raspberry Pi OS, on top: kernels, firmware, GPIO and camera tools for the city tiles |

A name a release doesn't have is skipped with a note.

## Use it

On any box that uses the range resolver (`172.16.11.10`):

```bash
sudo apt update
sudo apt install nmap
```

Nothing else. To see that it is the mirror: `dig +short deb.debian.org` gives `172.16.11.40`.

**A question for class.** DNS sent every box to a server that is not Ubuntu (or Debian, or Kali), and apt still
trusted it. Why is that safe here? (apt checks the signature, and the mirror can't make one.) What would an
attacker who controls DNS still be able to do? (Hold back security updates, or watch which packages each box
asks for. Debian's expiry dates are there to stop the first one: what did we have to turn off in CLOSED mode?)

## Our own packages (`repo.sh`)

The mirror hands out other people's packages. `repo.sh` hands out ours, from the same server at
`http://mirror.lab/direwolf/`: `direwolf-register` (team servers add themselves to ForgeRange),
`direwolf-redcell` (red cell Kali boxes phone home to ForgeRange and Caldera) and `dw-beacon` (a red
player drops it on a box they have taken; it phones ForgeRange over HTTPS so the token is encrypted).
The package sources are the folders in `packages/` (see `packages/README.md`).

- **Signed.** `repo.sh` makes an ed25519 signing key on mirror.lab the first time (in
  `/etc/direwolf-repo`, root only). The key never leaves the server. Back that folder up: a new key
  means every box runs `setup.sh` again.
- **Offline.** Building needs only `dpkg-deb`, `apt-ftparchive` and `gpg`, which come from the mirror.
- **Settings** are in `repo.conf`: the repo address, ForgeRange's registration address (`ENROLL_URL`,
  default `http://register.lab`, ForgeRange on plain port 80), the red beacon's call-home address
  (`BEACON_URL`, default `https://register.lab`, encrypted) and Caldera (`CALDERA_URL`,
  `CALDERA_GROUP`). They are written into the packages when they are built. For `dw-beacon`'s
  certificate check to pass, ForgeRange's certificate must be valid for `register.lab` (add it as a
  subject name when you issue the cert from ca.lab, or install the beacon with `--insecure` to encrypt
  without checking who answers).

On mirror.lab (`pct enter 115` first), after `install.sh --go` (it adds the `/direwolf/` location):

```bash
cd /opt/direwolf/range/assets/grey/mirrors
sudo bash repo.sh          # test mode: shows what it would do
sudo bash repo.sh --go     # key (first time), build, sign, publish, check
sudo bash repo.sh --check  # later: is it all there?
```

`--go` ends with the key's fingerprint. Write it on the board: students compare it with what
`setup.sh` prints.

`register.lab` must point at ForgeRange's WHITECELL address, `172.16.12.20`. Team and game boxes
can reach it, because the core's WHITE-PROTECT list allows tcp 80 and 443 to it. They can't reach its
10.10.35.x card. `sudo bash repo.sh --registrar` prints the commands for the root primary. Save
greyctl's `zero` snapshot again afterwards, or a reset brings back the old record.

On a box (Ubuntu, Debian, Kali, Pi OS):

```bash
curl -fsSO http://mirror.lab/direwolf/setup.sh && sudo sh setup.sh
sudo apt install direwolf-register      # Kali red cell: direwolf-redcell
sudo dw-register                        # no code: ForgeRange finds the team from the box's network
```

## Check it

```bash
sudo bash install.sh --check
```

It shows the services, the real servers' addresses, a test download for each family (signatures checked with the
stock Ubuntu and Debian keyrings), a PyPI page, what the range resolver answers for the package names, the disk,
and how many requests came from the copy. The core-check board (`assets/white/core-check`) checks the mirror too.

The log is `/var/log/nginx/mirror-access.log`. The last word of each line says where the answer came from:
`HIT` the copy, `MISS` fetched from the internet, `REVALIDATED` the real server said the copy is still current,
`STALE` the real server could not be reached so the old copy went out.

## Settings (`mirror.conf`)

| Setting | Default | What it does |
|---|---|---|
| `SERVER_NAME`, `SERVER_IP` | `mirror.lab`, `172.16.11.40` | Must match `names.conf` and `core.conf`. |
| `CACHE_DIR`, `CACHE_MAX` | `/var/cache/direwolf-mirror`, `170g` | Where the copies go and how much disk they may use. When full, the files nobody asked for in the longest time go first. |
| `INDEX_MINUTES` | `5` | How long a package list counts as fresh before the mirror asks again. |
| `UPSTREAM_DNS` | `1.1.1.1` | Real DNS, only for finding the real servers. |
| `KALI_UPSTREAM` | `kali.download` | Where Kali's files really come from. |
| `RESOLVER` | `172.16.11.10` | The range resolver, for `--check`. |
| `OFFLINE` | `no` | `yes` = never ask the internet (CLOSED mode). `--offline yes\|no --go` or `greyctl mirror offline` changes it and is remembered on the server. |
| `WARM_RELEASES`, `WARM_ARCHES` | `noble resolute`, `amd64 arm64` | Ubuntu 24.04 and 26.04, PCs and Raspberry Pis. |
| `WARM_DEBIAN_RELEASES`, `WARM_DEBIAN_ARCHES` | `trixie bookworm`, `amd64` | Debian 13 and 12. |
| `WARM_KALI_ARCHES` | `amd64` | kali-rolling. Empty = no Kali warm-up. |
| `WARM_PIOS_RELEASES`, `WARM_PIOS_ARCHES` | `trixie bookworm`, `arm64 armhf` | Raspberry Pi OS, 64-bit and 32-bit. Add `bullseye` for old city Pis. |
| `WARM_NIGHTLY` | `yes` | Warm-up every night at 02:30. |

Leave a `WARM_` line empty (`""`) to skip that family. To warm more packages, add them to a list, push the folder
to the box again (or `--go` on the box) and run `--warm`.

## If something is wrong

| Symptom | Check |
|---|---|
| apt: `Temporary failure resolving 'deb.debian.org'` | The box does not use the range resolver, or check.lab is missing the lines (or its new zones are not on the registrar yet). `dig deb.debian.org` should give `172.16.11.40`. |
| apt: `502 Bad Gateway` for a `.deb` | That package is not in the copy and the internet can't be reached. Add it to a warm-up list and run `--warm` next time the internet is there. |
| apt: `Release file ... is expired` | Debian security or Kali, in CLOSED mode. Put `closed-mode.conf` on the box (see CLOSED mode). |
| apt: `The repository ... is no longer signed` | A package list failed to download (see the line above it). On the mirror: `install.sh --check`. |
| apt on Kali: `404` | `http.kali.org` answered by an old mirror build. Run `install.sh --go` on the mirror. |
| pip: `Could not find a version` / `connection refused` | The box has no `/etc/pip.conf` from the mirror, or pip runs outside a venv and ignores it. `pip config list` shows the index. |
| `--check`: no answer for the real servers | `dig @1.1.1.1 deb.debian.org` from the mirror. Each new server needs the internet once. |
| Disk filling up | `--check` shows it. Lower `CACHE_MAX` (or take Kali off) and run `--go`; nginx trims the copy within a few minutes. |
| Updates look old | Is `OFFLINE` still `yes`? `--check` and `greyctl mirror status` show it. |

## Not done yet

Other package systems (npm, Docker images, Windows updates), and an HTTPS copy of the mirror.

License: GPL-3.0, Dire Wolf Security.
