# Grey cell GeoIP server (geoip.lab)

The range's own MaxMind. It turns the range registry (`network/registry/registry.csv`) into GeoIP databases in
MaxMind's format, and hands them out the way MaxMind does on the real internet. Range web servers can then be
geo-aware: Apache's `mod_maxminddb` tells every page which city, country and network a visitor comes from.

Grey asset #8. Proposed address **172.16.11.50**, name `geoip.lab`. Ubuntu 24.04, a small LXC container is plenty.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the scripts. Dire Wolf Security.

## What it makes

| File | What is in it | Same as MaxMind's |
|---|---|---|
| `GeoLite2-City.mmdb` | Country, region, city, postal code, latitude/longitude, accuracy, time zone | GeoLite2 City |
| `GeoLite2-Country.mmdb` | Country and continent | GeoLite2 Country |
| `GeoLite2-ASN.mmdb` | AS number and network owner | GeoLite2 ASN |

The files use MaxMind's names and field layout on purpose, so every normal tool opens them with no change:
Apache `mod_maxminddb`, nginx `geoip2`, PHP, Python, Node and Go readers, `mmdblookup`, Wireshark, Suricata, Zeek,
Graylog and Elastic. Range addresses are private (RFC 1918). Our builder includes them; MaxMind's own writers skip
them unless told not to.

The answers are only as true as the registry. A student who looks up `192.168.204.10` gets Kyiv, Ukraine, AS64602
Meridian Global Telecom, because the registry says so. The whois server (`../whois/`, asset #7) and reverse DNS (`../reverse-dns/`) give the same answer.

## What it serves

| URL | What |
|---|---|
| `http://geoip.lab/` | "Where this server thinks you are", plus how to use the rest |
| `http://geoip.lab/whoami` | The visitor's own GeoIP as JSON. Any range page may fetch it (CORS is open). |
| `http://geoip.lab/download/` | The three `.mmdb` files (plain and `.gz`), `SHA256SUMS`, `registry.csv`, the web server client script and its config files, and the `mod_maxminddb` source |
| `/geoip/databases/<edition>/update` | The update service the stock `geoipupdate` tool calls (needs HTTPS, see step 6) |

## Files

| File | What |
|---|---|
| `geoip.conf` | All settings: name, registry path, HTTPS, the pinned `mod_maxminddb` version |
| `install.sh` | Builds, tests and publishes the databases and sets up nginx. Test mode by default, acts with `--go`. |
| `tools/build-mmdb.py` | The database writer. Standard library only, written from MaxMind's open format spec, commented for students. |
| `tools/test-mmdb.py` | Looks up every registry network with MaxMind's own Python reader and compares. |
| `tools/geoip-apply` | Installed to `/usr/local/sbin`: the one command the range control server may run here (exercise overlay) |
| `client/range-geoip-client.sh` | Runs on a range **web server**: downloads the databases, keeps them updated, sets up Apache, nginx or PHP |
| `client/apache-maxminddb.conf` | The Apache settings: which `MM_*` variables each request gets, and a geofencing example |
| `client/nginx-geoip2.conf`, `client/geoip-demo.php`, `client/GeoIP.conf.example` | nginx settings, a "Where am I?" PHP page, settings for the stock `geoipupdate` |
| `web/index.html` | This server's home page |

## DNS: internet while you build, then the range

The range resolver (172.16.11.10) knows only range names. It can't find `github.com` or Ubuntu's package servers.
So this box uses two DNS servers, at different times:

| When | DNS server | Needed for |
|---|---|---|
| Steps 1 to 3 | Real internet DNS: the one your network normally uses, or `1.1.1.1` | `apt`, `git clone`, and the one-time `mod_maxminddb` download in step 3 |
| Right after step 3, and from then on | `172.16.11.10`, the range resolver | The name check in step 5 (`--check` looks up `geoip.lab` with this box's own DNS), and step 6 (HTTPS: the root from `ca.lab`, and certbot). |
| Later, for a `git pull` or new packages | Real internet DNS for a few minutes, then back to `172.16.11.10` | The same as building |

**How to switch on a Proxmox container:** pve5 > the container > DNS > edit **DNS servers**, then **Reboot** the container.
Proxmox writes `/etc/resolv.conf` each time the container starts.

Which one does it have now? `getent hosts github.com` answers only on internet DNS. `getent hosts nic.lab` answers only on range DNS.

## Build it

### 1. Container

On pve5: Ubuntu 24.04 template, unprivileged, 1 core, 512 MB RAM, 4 GB disk. Network: GREY bridge, VLAN 110,
static `172.16.11.50/24`, gateway `172.16.11.254`. DNS: a real internet DNS server for now, not `172.16.11.10` yet
(see the DNS section above). Start at boot. Log in as root:

```
apt update && apt install -y git sudo
```

### 2. Get the two folders

This asset needs its own folder **and** the registry folder (the registry is the one file several assets share):

```
git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
cd range
git sparse-checkout set assets/grey/geoip network/registry
cd assets/grey/geoip
```

### 3. Install

```
sudo bash install.sh          # test mode: shows the plan, changes nothing
sudo bash install.sh --go
```

Run `--go` the first time while the container still has internet DNS. It downloads the `mod_maxminddb` source once
(checked against its SHA-256) and keeps it in `/download/`, so web servers on the air-gapped range can build it later.
At the end every line of the check should say `ok`. "geoip.lab does not resolve yet" is expected until step 4.

**Now switch the container's DNS to `172.16.11.10`** (see the DNS section above). Later `--go` runs need no internet. certbot is installed already, for step 6.

### 4. Register the name

```
sudo bash install.sh --registrar
```

It prints two commands. Run them on the root primary (`ssh root-a`):

```
sudo -u www-data php /opt/registrar/cli.php add-a geoip.lab 172.16.11.50
sudo registrar-apply
```

### 5. Check it

```
sudo bash install.sh --check
```

From the Kali desktop: open `http://geoip.lab/`. It shows Exercise Control, Washington DC, because WHITECELL
(172.16.12.0/24) belongs to Exercise Control in the registry.

### 6. HTTPS (optional, for the stock `geoipupdate` tool)

`geoipupdate` only talks HTTPS. Once the CA is built: set `HTTPS="yes"` and `CA_FINGERPRINT` in `geoip.conf`, then
`sudo bash install.sh --go` again. Machines that trust the range root can then use `client/GeoIP.conf.example`
as their `/etc/GeoIP.conf` and run `sudo geoipupdate -v`, exactly as on the real internet.

## Change the registry, then rebuild

1. Edit `network/registry/registry.csv` (on your PC, in the repo) and check it: `python registry.py`.
2. Commit and push.
3. On geoip.lab, with internet DNS for a few minutes: `cd ~/range && git pull`.
   Switch back to `172.16.11.10`, then `cd assets/grey/geoip && sudo bash install.sh --go`.

Web servers pick up the new databases by themselves within a day (their cron job), or at once with
`sudo range-geoip-update`.

## Exercise teams (the overlay)

The range control server (`assets/white/control/`) can give a seat network a team's owner and place for an exercise.
It sends the teams as an overlay file and runs `geoip-apply`, which `install.sh --go` installs in `/usr/local/sbin`.
`geoip-apply` checks the overlay against `registry.csv`, saves it to `/etc/direwolf-range/overlay.csv` (`OVERLAY_FILE` in
`geoip.conf`), and rebuilds. A bad overlay changes nothing. With no overlay file, it builds from `registry.csv` alone.

The control server reaches it over SSH with a key that can run only `geoip-apply`. Its `install.sh --keys` prints the line
to add to `/root/.ssh/authorized_keys` here.

## Make a range web server geo-aware

On the web server (Ubuntu 24.04).

This script needs both kinds of DNS: Ubuntu packages (internet) and files from geoip.lab (range).
The easy way: run it while the web server still has internet DNS, and give geoip.lab's address instead of its name.
Then switch the web server to `172.16.11.10`. Its daily update keeps using the address, so it works either way.

```
curl -O http://172.16.11.50/download/range-geoip-client.sh
sudo bash range-geoip-client.sh --server 172.16.11.50 --apache --php          # test mode
sudo bash range-geoip-client.sh --server 172.16.11.50 --apache --php --go
```

A web server that already uses range DNS and has the packages it needs can use the name instead:
`curl -O http://geoip.lab/download/range-geoip-client.sh`, and no `--server`.

| Option | What it does |
|---|---|
| (always) | Downloads the three databases to `/var/lib/GeoIP`, checks their SHA-256, installs `range-geoip-update` and a daily cron job |
| `--apache` | Builds MaxMind's `mod_maxminddb` from the source on geoip.lab, turns it on, installs `apache-maxminddb.conf` |
| `--nginx` | Installs Ubuntu's `libnginx-mod-http-geoip2` and `nginx-geoip2.conf` |
| `--php` | Installs `php-maxminddb` and puts `geoip-demo.php` in `/var/www/html` |

With `--apache`, every request gets these variables. PHP reads them from `$_SERVER`, the access log with `%{MM_CITY}e`:

| Variable | Example (a visitor from seat 103) |
|---|---|
| `MM_COUNTRY_CODE`, `MM_COUNTRY_NAME`, `MM_CONTINENT` | `US`, `United States`, `NA` |
| `MM_REGION_CODE`, `MM_REGION_NAME`, `MM_CITY`, `MM_POSTAL` | `TX`, `Texas`, `Austin`, `78701` |
| `MM_LATITUDE`, `MM_LONGITUDE`, `MM_ACCURACY_KM`, `MM_TIME_ZONE` | `30.2672`, `-97.7431`, `10`, `America/Chicago` |
| `MM_ASN`, `MM_AS_ORG`, `MM_NETWORK` | `64601`, `Bluestem Broadband`, `192.168.103.0/24` |

A geofencing example (only visitors from the US and Canada) is at the bottom of `apache-maxminddb.conf`.

Ubuntu has no package for `mod_maxminddb`, which is why the client builds it. (Ubuntu's `libapache2-mod-geoip`
is MaxMind's older module for the retired `.dat` format. It can't read `.mmdb` files.)

## Where this was tested

On an Ubuntu 24.04 test machine, 2026-11-28: the builder's files were read correctly by `mmdblookup`,
MaxMind's Python reader (all three modes) and `geoip2` library, PHP's `MaxMind\Db\Reader`, nginx's geoip2 module
(with a real request from a seat-204 address answering Kyiv) and the stock `geoipupdate` 6.1 (download, then
"up to date"). `install.sh --go` ran twice: the second run changed nothing.

**Not tested yet:** building `mod_maxminddb` and the Apache `MM_*` variables (the test machine was not allowed to
compile it), the geofencing example, HTTPS with the range CA, and anything on the real range. Try Apache first on
a test web server and report what `apachectl -M | grep maxmind` says.

## Things to know

- **Students can change the answer** for their own machine: anything that reads a local `.mmdb` trusts that file.
  That is a lesson, not a bug (GeoIP is a guess, and it is easy to fool).
- **Inside a pod** every machine has the same 10.10.10.x address, so GeoIP sees the pod's outside address
  (192.168.1xx/2xx) only on servers outside the pod. That is how it works on the real internet too (NAT).
- **Proxies hide the visitor.** Behind a reverse proxy, look up the `X-Forwarded-For` address instead
  (`MMDB_ADDR` in Apache, `geoip2 ... source=` in nginx).
- MaxMind's GeoLite2 data is not used or shipped. Every record comes from our registry.
