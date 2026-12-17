# Grey core check (status board)

> **Now runs on the service checker** (`assets/white/checker`), every minute, with no Kali needed: its `dw_core`
> plugin runs these same tests for each server in `range/grey.json` and `range/white.json`, and ForgeRange and
> portal.lab show the result. This script still works by hand from any range box, and it is still where the
> tests live: change a test here and the checker picks it up at its next `install.sh --go`.

One command, run from the Kali desktop, that checks every core grey asset from the outside and prints a status board:
is each server up, and is it set up right? It is safe to screenshot: no passwords, keys or school names, and
`--hide-ips` takes the addresses off too.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the script. Dire Wolf Security.

## What it checks

| Asset | Address | Checks |
|---|---|---|
| resolver | 172.16.11.10 | answers DNS and recurses for this machine; the root it sees is ours (a/b.root-servers.net), not the real internet's; `a.root-servers.net` points to root-a |
| root-a | 172.16.11.11 | authoritative for `.`; lists both roots; hosts the registrar TLDs (`com net org edu gov lab`) |
| root-b | 172.16.11.12 | the same, plus the same zone serial as root-a (zone transfer works) |
| nic.lab (registrar) | 172.16.11.11 | `nic.lab` resolves to root-a; the web site answers |
| reverse-dns | 172.16.11.13 | authoritative for `in-addr.arpa`; the roots send `arpa` to it; a PTR lookup through the resolver works |
| ca.lab | 172.16.11.20 | name; root download (shows its SHA-256 fingerprint); HTTPS trusted by that root, and days left on the cert; ACME directory |
| check.lab | 172.16.11.30 | name; the real-world check names (msftconnecttest, gstatic, apple, firefox, gnome ...) resolve to it; all 11 OS "am I online?" pages answer correctly |
| whois.lab | 172.16.11.43 | name; whois on port 43; RDAP; `whois.arin.net` and friends point to it |
| geoip.lab | 172.16.11.50 | name; `/whoami` knows where you are; the databases download; the geoipupdate endpoint answers |
| maps.lab | 172.16.11.60 | name (a warning with the registrar line if `maps.lab` is not registered); `/health`; a world tile; a street-level PNG and a vector tile over the test point (Monaco) |
| time.lab | 172.16.11.123 | the GPS-fed NTP Pi (not a container). Name (a warning if `time.lab` is not registered); an NTP question on UDP 123: stratum 1 synced to `GPS` is good, its own clock means it lost its fix, "not synchronised" fails; how far this machine's clock is off (information only); `pool.ntp.org` and `time.windows.com` point to it; its PTR is `time.lab`; its satellite page says it has a GPS fix |
| mqtt.lab | 172.16.11.83 | name (a warning with the registrar line if `mqtt.lab` is not registered); an MQTT connect with no login, which shows the mode: accepted = open (or secure with anonymous read), "not authorised" = secure |
| mirror.lab | 172.16.11.40 | name; that `archive`, `security`, `ports` and `us.archive.ubuntu.com` all lead to the mirror; and a signed Ubuntu package list for 24.04 (PC), 26.04 security and arm64 (Raspberry Pi). 502 = not in the copy yet and Ubuntu can't be reached |
| oxidized (white cell) | 172.16.12.50 | the web page answers and asks for a login; the token API answers and asks for a token; with `OXIDIZED_TOKEN` set, every network device is backed up (and how long ago) |
| greyctl (white cell) | 172.16.12.40 | the range control API answers `/v1/health` over HTTPS trusted by the range root (a warning while it is still plain HTTP, or when its hand-made certificate has under 14 days left); it asks for a token; with `GREYCTL_TOKEN` set, greyctl reaches every grey server it controls and the `zero` snapshot is saved |
| syslog.lab (white cell) | 172.16.12.30 | name (a warning with the registrar line if `syslog.lab` is not registered); TCP 514 takes a test line, which shows up in `/var/log/range/all.log` as `core-check: test line from core-check` |

Then a **live DNS walk**: it asks root-a directly and follows the referrals by hand (no resolver, no cache),
once for a name (`whois.lab`) and once backwards for an address (`172.16.11.30` → `check.lab` via `arpa`).

**White cell rows** (oxidized, greyctl, syslog.lab) only answer machines on WHITECELL (172.16.12.x): the core's WHITE-PROTECT list blocks everyone else. Run the board from Kali on WHITECELL. If a white row says "a router or firewall on the way blocks it", check which network this machine is on.

### What the words mean

| Status | Meaning |
|---|---|
| **ONLINE** | Every check passed. |
| **DEGRADED** | It answers, but some checks failed. The failed ones are listed under it with the reason. |
| **DOWN** | The machine answers but its service does not (port closed), or every check failed. |
| **PENDING** | Nothing answers at its address at all, so it is treated as "not built yet". Use `--strict` once everything is built, so a dead server shows as DOWN instead. |

At the bottom: **CORE STABLE** (nothing down or degraded), **CORE DEGRADED** or **CORE DOWN**.

## Run it

On the Kali desktop (it only needs Python 3, which Kali has; no root, no pip, no Docker):

```
git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
cd range
git sparse-checkout set assets/white/core-check
cd assets/white/core-check
python3 core-check.py
```

Later, to get the newest version: `cd ~/range && git pull`.

`git clone` and `git pull` need real internet DNS on the Kali desktop. The range resolver (172.16.11.10) knows only range names,
so it can't find `github.com`. The board itself does not care which DNS Kali uses: it asks every grey server by its address.
Most of the time Kali should use `172.16.11.10`, so that `whois`, `dig` and the browser see the range the way students do.

| Option | What it does |
|---|---|
| `-v` | Show the detail line for every check (serials, fingerprint, who whois says owns the resolver ...). |
| `--rounds 5` | Run everything 5 times back to back. An asset is only ONLINE if it passed every round. Good proof of "stable". |
| `--hide-ips` | Replace every IP address with `x.x.x.x`. |
| `--strict` | No PENDING: anything that does not answer is DOWN. |
| `--color \| tee board.txt` | Keep the colors when saving to a file. |

**Backup status on the board:** make a look-only token on the backup server
(`sudo bash install.sh --token kali read`, in `assets/white/oxidized`), then on Kali `export OXIDIZED_TOKEN=oxi_...`
before running the board (or put that line in `~/.bashrc`). The token is never printed, and `--hide-ips` still works.

**greyctl on the board:** the same idea. On the control server `greyctl token add kali read`, then on Kali
`export GREYCTL_TOKEN=grey_...`. A `read` token can only look; it can't change the range.

The exit code is 0 when everything that is built works, and 1 otherwise, so it can run from cron or a script.

## For a screenshot

Use a dark theme and a terminal at least 80 columns wide (the board shrinks to fit down to 71 columns). Then:

```
clear; python3 core-check.py --rounds 3
```

## Change an address

The addresses and names are at the top of `core-check.py`, under `EDIT THESE`. If you posted the CA root fingerprint
in the room, paste it into `CA_FINGERPRINT` and the check fails if the CA ever hands out a different root.

## When something is not green

| Board says | What it means | Fix |
|---|---|---|
| reverse-dns: `PTR via resolver ... the resolver is the problem` | Reverse DNS has the answer, but the resolver does not pass it on. Its Unbound is still on an older config, or it remembers an old "no such name". | On the resolver, re-run `set-root-hints-ubuntu.sh` (it restarts Unbound and clears its memory). |
| reverse-dns: `reverse DNS itself has no PTR` | The reverse DNS server is missing that address. | On rdns: `sudo bash install.sh --check`, then `--go` again. |
| ca.lab: `short-lived cert (N h left, renews itself)` | Normal. step-ca gives its own HTTPS certificate a 24-hour life and renews it by itself. It only warns when under an hour is left. | Nothing. |
| maps.lab: `name: maps.lab is not registered yet` | The map server works by IP, but its name is not on the registrar. | On root-a: `sudo -u www-data php /opt/registrar/cli.php add-a maps.lab 172.16.11.60`, then `sudo registrar-apply`. |
| time.lab: `PENDING` or `port 123 is closed` | The NTP Pi is not on GREY yet, or chrony is not running on it. | Plug it into a GREY port on the core (Fa1/0/1-8), give it 172.16.11.123 (`assets/grey/time/5g/ntp/README.md`, "Move it onto the range"), then on the Pi: `sudo bash install.sh --check`. |
| time.lab: `synced to <address> (an internet server), not GPS` | The range can reach the internet, and chrony on the Pi prefers internet servers over GPS. | On the Pi: `sudo bash install.sh --gps-only --go` (turns off the `pool`/`server` lines). |
| time.lab: `synced to its own clock, not GPS` | chrony answers, but from the Pi's own clock (`local stratum 8`): GPS has no fix. Clients still get one shared time. | On the Pi: `sudo bash install.sh --check`, and the README's "If something is wrong". |
| oxidized: `backups: ... not: edge-2` | The backup server works, but it can't back up that device. | On the backup server: `sudo bash install.sh --check` says why (route, login, enable secret). |
| oxidized: `403: this machine is not in API_ALLOW` | The backup server only lets in WHITECELL. | Run the board from Kali (172.16.12.253), or add your network to `API_ALLOW_EXTRA` in `/etc/direwolf-oxidized/local.conf` on the backup server. |
| whois.lab: `whois.arin.net & co ... not yet` | check.lab knows the names, but the registrar does not send those domains to check.lab yet. | On check: `sudo bash install.sh --registrar`. Run the lines it prints on root-a ("already registered" lines are fine), then `sudo registrar-apply`. On the resolver: `sudo unbound-control flush_zone arin.net` (and ripe.net, iana.org), or wait 5 minutes. |
