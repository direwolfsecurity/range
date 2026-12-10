# Ubuntu package mirror (`mirror.lab`)

Ubuntu boxes on the range run `apt update` and `apt install` with their normal settings.
Nobody edits `sources.list` or `ubuntu.sources`. It works for Ubuntu 24.04 and 26.04,
on PCs, servers and VMs (amd64) and on Raspberry Pi 4 and 5 (arm64).

| | |
|---|---|
| Name | `mirror.lab` |
| Address | `172.16.11.40` (GREY, VLAN 110) |
| Box | Proxmox container, Ubuntu 24.04, built by `core/build-core.sh` (`mirror` line in `core.conf`) |
| Disk | 200 GB, on the `rangedata` storage. The copies may use up to 170 GB (`CACHE_MAX`). |
| Ports | 80 (HTTP) only |

## How it works

1. A stock Ubuntu box asks DNS for `archive.ubuntu.com` (or `security.ubuntu.com`, `ports.ubuntu.com`,
   `us.archive.ubuntu.com` ...).
2. The range resolver asks check.lab, which answers for the whole `ubuntu.com` zone. Its `names.conf` says:
   all of those names are `172.16.11.40`.
3. The box asks the mirror for the file. If the mirror has a copy, it hands it out at once.
   If not, the mirror gets it from Ubuntu's real servers, keeps a copy, and hands it out.
4. apt checks Ubuntu's signature on the package lists, the same as on the real internet.
   The mirror never changes a file, so the signature is good and no keys change anywhere.

This is a **caching mirror**. It does not copy all of Ubuntu (that is about 625 GB for 24.04 and 150 GB
for 26.04, for PCs alone). It keeps only what the range actually uses, plus the warm-up list.

### Where the mirror finds the real Ubuntu

On the range, `archive.ubuntu.com` means this mirror. So the mirror can't ask the range for Ubuntu's real
address: it would get its own. `mirror-upstreams` asks real internet DNS (`UPSTREAM_DNS`, `1.1.1.1`) and
writes the real addresses into nginx. It runs at install time and once a day. With no internet, it keeps the
last good addresses.

### CLOSED mode (red cable pulled)

- Package lists: Ubuntu's lists have no expiry date. The mirror hands out the last copy it has, and
  `apt update` works. It just shows no updates newer than that copy.
- Packages: every package already in the copy installs. A package that is NOT in the copy fails with
  `502 Bad Gateway`. Warm the mirror before you pull the cable.
- With `OFFLINE="no"`, each package list waits a few seconds for Ubuntu before the mirror gives its copy.
  `sudo bash install.sh --offline yes --go` makes it answer at once. Put it back with `--offline no --go`.

## Build it

`core/build-core.sh` does all of this. By hand, on an Ubuntu 24.04 box at `172.16.11.40`, with internet DNS:

```bash
cd assets/grey/mirrors
sudo bash install.sh            # test mode: shows what it would do
sudo bash install.sh --go       # installs nginx, the tools and two timers, then checks
```

Then:

1. **The Ubuntu names.** They are already in `../connectivity-check/names.conf` (the "Ubuntu packages" lines).
   On check.lab: `sudo bash install.sh --go`. `ubuntu.com` is already handed to check.lab, so the registrar
   needs nothing new for these names.
2. **The name `mirror.lab`.** `sudo bash install.sh --registrar` prints the command for root-a.
3. **Fill it** while the internet is there. The first run takes a while (several GB):

   ```bash
   sudo bash install.sh --warm
   ```

   It downloads every package in `warm-packages.txt`, and everything those packages need, for each release
   (`WARM_RELEASES`) and each kind of computer (`WARM_ARCHES`). It runs again every night at 02:30
   (`WARM_NIGHTLY`), so updates that came out today are in the copy tomorrow.

## Use it

On any Ubuntu 24.04 or 26.04 box that uses the range resolver (`172.16.11.10`):

```bash
sudo apt update
sudo apt install nmap
```

Nothing else. To see that it is the mirror: `dig +short archive.ubuntu.com` gives `172.16.11.40`.

**A question for class.** DNS sent every Ubuntu box to a server that is not Ubuntu, and apt still trusted it.
Why is that safe here? (apt checks Ubuntu's signature, and the mirror can't make one.) What would an attacker
who controls DNS still be able to do? (Hold back security updates, or watch which packages each box asks for.)

## Check it

```bash
sudo bash install.sh --check
```

It shows the services, Ubuntu's real addresses, a test download whose signature it checks with Ubuntu's own
keyring, what the range resolver answers for the Ubuntu names, the disk, and how many requests came from the
copy today. The core-check board (`assets/white/core-check`) checks the mirror too.

The log is `/var/log/nginx/mirror-access.log`. The last word of each line says where the answer came from:
`HIT` the copy, `MISS` fetched from Ubuntu, `REVALIDATED` Ubuntu said the copy is still current,
`STALE` Ubuntu could not be reached so the old copy went out.

## Settings (`mirror.conf`)

| Setting | Default | What it does |
|---|---|---|
| `SERVER_NAME`, `SERVER_IP` | `mirror.lab`, `172.16.11.40` | Must match `names.conf` and `core.conf`. |
| `CACHE_DIR`, `CACHE_MAX` | `/var/cache/direwolf-mirror`, `170g` | Where the copies go and how much disk they may use. When full, the files nobody asked for in the longest time go first. |
| `INDEX_MINUTES` | `5` | How long a package list counts as fresh before the mirror asks Ubuntu again. |
| `UPSTREAM_DNS` | `1.1.1.1` | Real DNS, only for finding Ubuntu's servers. |
| `RESOLVER` | `172.16.11.10` | The range resolver, for `--check`. |
| `OFFLINE` | `no` | `yes` = never ask Ubuntu (CLOSED mode). `--offline yes|no --go` changes it and is remembered on the server. |
| `WARM_RELEASES` | `noble resolute` | 24.04 and 26.04. |
| `WARM_ARCHES` | `amd64 arm64` | PCs and Raspberry Pis. |
| `WARM_NIGHTLY` | `yes` | Warm-up every night at 02:30. |

To warm more packages, add them to `warm-packages.txt`, push the folder to the box again (or `--go` on the box)
and run `--warm`.

## If something is wrong

| Symptom | Check |
|---|---|
| apt: `Temporary failure resolving 'archive.ubuntu.com'` | The box does not use the range resolver, or check.lab is missing the Ubuntu lines. `dig archive.ubuntu.com` should give `172.16.11.40`. |
| apt: `502 Bad Gateway` for a `.deb` | That package is not in the copy and Ubuntu can't be reached. Add it to `warm-packages.txt` and run `--warm` next time the internet is there. |
| apt: `The repository ... is no longer signed` | A package list failed to download (see the line above it). On the mirror: `install.sh --check`. |
| `--check`: no answer for Ubuntu's servers | `dig @1.1.1.1 archive.ubuntu.com` from the mirror. The first `--go` needs the internet. |
| Disk filling up | `--check` shows it. Lower `CACHE_MAX` and run `--go`; nginx trims the copy within a few minutes. |
| Updates look old | Is `OFFLINE` still `yes`? `--check` shows it. |

## Not done yet

Debian, Kali and Raspberry Pi OS packages (`deb.debian.org`, `http.kali.org`, `archive.raspberrypi.com`),
PyPI, and a greyctl switch for `--offline`. Debian's security lists DO expire (about a week), so they need
a different plan for CLOSED mode.

License: GPL-3.0, Dire Wolf Security.
