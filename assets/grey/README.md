# Grey cell assets

Grey assets are the fake internet. Neither team controls them; either team may use them.
They live on VLAN 110 (GREY, 172.16.11.0/24), mostly on pve-r05.

This list was agreed on 2026-11-13. It is in rough build order. The Status column says what is built.
Addresses in use or proposed on GREY: resolver 172.16.11.10, roots 172.16.11.11 and .12, reverse DNS .13, CA .20, connectivity check .30, Ubuntu mirror and git mirror .40, whois .43, GeoIP .50, maps .60, MQTT .83, NTP .123.

## The rule that ties it together

One registry file is the single source of truth: `network\registry\registry.csv`.
One row per network: subnet, owner organization, fake ASN, country, city, latitude, longitude, domain.
See `network\registry\README.md`. Assets that read it clone `network/registry` beside their own folder.

Generators read that file and write the reverse DNS zones (`reverse-dns\`), the GeoIP database (`geoip\`) and the whois records (`whois\`).
A student who looks up an IP then gets the same answer from all three.

Exercise teams do not change that file. They go in an overlay that each generator lays over it (same columns).
The range control server, `assets/white/control/` (`greyctl`, 172.16.12.40 on WHITECELL, planned), is the one place that
changes the grey cell, by hand or from ForgeRange through its API. It also snapshots the whole fake internet and resets it
to zero (the clean core) at the end of an exercise, a semester or a year.

To put one asset on a VM, clone only its folder. See "Get one asset onto a VM" in the top `README.md`.
To build the whole core on a Proxmox host in one go (containers, installs, names, greyctl, checks, `zero`), use `core/build-core.sh`.

## Build order

| # | Asset | Folder | What it is | Status |
|---|---|---|---|---|
| 0 | Registry file | `network\registry\` | The source of truth above, and `registry.py`, which reads and checks it for every generator. | Written: 30 networks, 14 made-up owners |
| 1 | Time server | `time\` | GPS-fed NTP on the 5G Pi, which is also the range's 5G link. Build guide: `time\5g\ntp\`. | Pi set up. On the range at 172.16.11.123 (`time.lab`, `ntp.lab`); on the core-check board |
| 2 | Root DNS (two servers) | `root-dns\` | Authoritative only, recursion off. Second server pulls the zone by transfer. Includes root-hint scripts for resolvers. | Built on the range (root-a .11, root-b .12) |
| 3 | TLD and reverse DNS | `reverse-dns\` | Reverse DNS: a PTR for every registry address (`192-168-103-5.austin.bluestem.lab`), the made-up ISPs' forward zones, and `arpa` handed over by the root. The TLDs (`.com`, `.org`, `.lab` ...) stay on the roots, hosted by the registrar (#11): decided 2026-11-28. | Script written and tested on a test machine, not built on the range yet |
| 4 | Public resolver | `root-dns\` (`set-root-hints-ubuntu.sh`) | The range's "8.8.8.8" at 172.16.11.10. Unbound with our root hints. | Built on the range |
| 5 | Certificate authority | `ca\` | Root CA with ACME (step-ca): a fake Let's Encrypt. Without it nothing has working HTTPS. | Script written and tested on a test machine, not built on the range yet |
| 6 | Connectivity checks | `connectivity-check\` | Fake the URLs that Windows, Android, Apple, Firefox and Linux probe, so machines do not report "No Internet". Also serves the well-known names. | Script written and tested on a test machine, not built on the range yet |
| 7 | Registry (fake ARIN) | `whois\` | `whois.lab`: whois on port 43, RDAP over HTTP and a web lookup page. Reads the registry file; domain questions go to the registrar. Plain `whois` works once check.lab answers `whois.arin.net` and friends. | Script written and tested on a test machine, not built on the range yet |
| 8 | GeoIP database | `geoip\` | `geoip.lab`: MaxMind-format City, Country and ASN files built from the registry file, RFC 1918 ranges included. Download and update service, and a client that makes web servers geo-aware (Apache `mod_maxminddb`, nginx, PHP). | Script written and tested on a test machine (not the Apache module), not built on the range yet |
| 9 | Map tile server | `maps\` | TileServer GL with OpenStreetMap vector tiles. Serves vector and PNG tiles. Plan for embeddable map services (JS libraries, HTTPS, geocoding, tracking): `maps\docs\web-map-services.md`. | Built (Monaco test data), not yet at its GREY address |
| 10 | Package mirrors | `mirrors\` | `mirror.lab` (.40): Ubuntu 24.04/26.04 apt for PCs and Raspberry Pis, with no changes on the boxes (check.lab answers `archive.ubuntu.com` and friends). A caching mirror: it keeps every file it hands out, and keeps working in CLOSED mode. Later: Kali/Debian apt, PyPI, container registry, Windows updates. | Ubuntu part written and tested on a test machine, not built on the range yet |
| 11 | Domain registrar | `root-dns\registrar\` | Web portal where students register a domain and get a delegation. Runs on the two root servers. | Built on the range |
| 12 | Mail and Git host | `mail\`, `git\` | Internet mail and Gitea, for phishing and code-leak scenarios. | Not started |
| 13 | Update and intel feeds | `feeds\` | Suricata rules, ClamAV signatures, GeoIP update endpoint, IP reputation blocklist. | Not started |
| 14 | Offline reference | `reference\` | Kiwix, so students have documentation in CLOSED mode. | Not started |
| 15 | MQTT broker | `mqtt\` | Mosquitto for Cyber City tiles, at `mqtt.lab`. Open mode for attack labs, secure mode (logins, per-tile rights, optional TLS) for defend labs. | Script written and tested on a test machine, not built on the range yet |
| 16 | Range control (white cell) | `..\white\control\` | `greyctl` and its API: exercise teams and domains, snapshots, reset to zero. The way ForgeRange changes the grey cell. Lives on WHITECELL because grey is in scope during exercises. | Script written and tested on a test machine, not built on the range yet |
| 17 | Player portal | `portal\` | `portal.lab`: one page that links to every site a player needs (ca.lab, mirror.lab, nic.lab, whois.lab, geoip.lab, maps.lab ...), each with an "answers" check from the player's browser. Plain nginx page, usually on the check.lab server. Edit `links.conf`. | Script written and tested on a test machine, not built on the range yet |
| 18 | Git mirror | `git-mirror\` | `git.lab` (.40, on the mirror.lab box): read-only copies of our public GitHub repos, pulled every 15 minutes on a second, outside network card that never routes into the range. Boxes run `setup.sh` once, then `git clone https://github.com/...` and `git pull` come from git.lab. Not item 12 (Gitea is a target; this is plumbing). | Script written and tested on a test machine, not built on the range yet |

Two jobs are part of other builds, not assets of their own:

- **Well-known names.** Point `pool.ntp.org`, `time.windows.com` and similar at our own servers. Built into item 6: `connectivity-check\names.conf` lists every real-world name the range answers, and the registrar hands those domains to the check server.
- **Query logging.** Roots and the public resolver log queries to WHITECELL syslog (172.16.12.30) for scoring and forensics.

## DNS: internet while you build, then the range

Every grey and white box uses two DNS servers, at different times. Each build guide has a "DNS" section that says
which of its steps is which, and has a bold **Now switch ... DNS to `172.16.11.10`** line at the exact point.

| When | DNS server | Why |
|---|---|---|
| Building: `git clone`, `apt`, downloads in `install.sh` | Real internet DNS (your network's own, or `1.1.1.1`) | The range resolver knows only range names. It can't find `github.com` or Ubuntu's package servers. |
| As soon as the install step is done, and from then on | `172.16.11.10`, the range resolver | The box is part of the fake internet now, and must find `nic.lab`, `ca.lab` and the rest. |
| Later, for a `git pull` | The range resolver: once `git.lab` is built and the box ran its `setup.sh`, pulls come from git.lab | `git-mirror\` |
| Later, for a new package | The range resolver: mirror.lab hands out Ubuntu, Debian, Kali and Pi OS packages | `mirrors\` |

- **Order.** The two roots and the resolver stay on internet DNS until the resolver works (`root-dns\` step 4). Then they switch.
  Every other box switches after that, because 172.16.11.10 must answer first.
- **Re-runs need no internet.** Running a build script's `--go` again works on range DNS: its packages are already installed.
  Only `git pull` and new packages need internet DNS, and with git.lab and mirror.lab built, not even those.
- **Needs both at once?** Install the packages on internet DNS first, then switch, then do the range part. Examples: certbot
  (install it, switch, then ask `ca.lab` for a certificate), and the GeoIP web server client (use geoip.lab's address, not its name).
  The check server and geoip.lab install certbot even with HTTPS off, so turning HTTPS on later needs no internet.
- **How to switch.** Proxmox container: the container > DNS > DNS servers, then Reboot it (Proxmox writes `/etc/resolv.conf` at start).
  VM: the `nameservers:` address in `/etc/netplan/*.yaml`, then `sudo netplan apply`. Raspberry Pi OS: `nmcli con mod ... ipv4.dns`.
- **Which one is it on?** `getent hosts github.com` answers only on internet DNS. `getent hosts nic.lab` answers only on range DNS.
- **CLOSED mode** (red cable pulled) has no internet DNS at all. To update a box then, copy the folder over from a PC with `scp`.

## Things to remember when building

**Root DNS**
- Every recursive resolver built after this needs our root hints. BIND and Unbound take a hints file.
  Pod domain controllers use `Remove-DnsServerRootHint` and `Add-DnsServerRootHint`. Put this in the templates once.
- BIND and Unbound validate DNSSEC by default and will fail against an unsigned fake root.
  Either turn validation off or sign our root and ship our own trust anchor.
- BIND and Unbound answer RFC 1918 reverse lookups locally with "no such name" by default.
  Switch that off on each resolver or PTR queries never reach our servers.
- Put the second root on a Pi so DNS survives a pve-r05 reboot.

**GeoIP**
- We write the MMDB files ourselves (`geoip\tools\build-mmdb.py`, standard library only), so private ranges are included.
- The database types are `GeoLite2-City`, `GeoLite2-Country` and `GeoLite2-ASN`, so standard readers accept the files.
- Some tools skip private addresses before they open the database. Checked and fine: mmdblookup, nginx geoip2, PHP and Python readers.
  Still to check on the range: Apache `mod_maxminddb`, Wireshark, Suricata, Zeek.

**Maps**
- The full planet is on the order of 100 GB. A low-zoom world plus full detail for one state or region is far smaller.
- Fonts and icon sprites must be hosted locally too. This is the usual air-gap failure.
- Map data is not republished. A script fetches it from the source, with OpenStreetMap credit.

**Registry (whois) and reverse DNS**
- Use a made-up registry name, not ARIN's, because this is published.
- We own DNS, so the stock `whois` client finds our server with no flags: check.lab answers `whois.arin.net`,
  `whois.ripe.net`, `whois.verisign-grs.com` and the rest with whois.lab's address (in `connectivity-check\names.conf`).
- Resolvers must not answer private reverse lookups themselves (see Root DNS above). `set-root-hints-ubuntu.sh` handles it.

## Open decisions (Tim)

1. DNSSEC: sign our root, or turn validation off on resolvers? (The root DNS scripts turn it off for now.)
2. Name of the range-only TLD. The registry file uses `.lab` for now (already used for `ca.lab`, `nic.lab` ...).
3. Name of the fake registry. Working name: Grey Internet Registry (GIR).
4. Map coverage: how much of the world at full detail?
5. Addresses for each asset on 172.16.11.0/24, including confirming NTP at .123 (GeoIP .50, whois .43 and reverse DNS .13 confirmed 2026-11-28).
6. Check the Library for the old root DNS VM and the old registry code before building (skipped on 2026-11-13 to save time).
7. Where Cyber City sits on the map (its registry row has a placeholder point).

Decided 2026-11-28: the roots keep hosting the TLDs (no separate TLD servers). `dig +trace` shows the root answering for
`.com` as well; that is a known difference from the real internet.
