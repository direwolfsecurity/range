# Player portal: every range site on one page (portal.lab)

Players need a lot of range sites: the certificate authority, the package mirror, the registrar,
whois, GeoIP, maps. This is one page that links to all of them, so nobody has to remember the names.

- `http://portal.lab/`: one plain web page. No internet, no CDN, no Docker. The style and the small
  script are inside the page.
- Each link shows **answers** or **no answer from here**, checked by the player's own browser.
  So a player sees at once whether their network can reach a site.
- The top line shows the player's own address and where the range map puts it (from `geoip.lab/whoami`).
- Plain HTTP on purpose: it is the page players open *before* they trust the range root (`ca.lab` is its first link).

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the scripts. Dire Wolf Security.

![The portal page (made on a test machine, so no site answers)](preview.png)

## Files

| File | What |
|---|---|
| `links.conf` | What the page lists: `group \| name \| address \| what it is for`, one per line. Edit this. |
| `portal.conf` | The name (`portal.lab`), extra names, the title, an optional ForgeRange link |
| `make-page.py` | Builds `index.html` from `links.conf` (`install.sh` runs it) |
| `install.sh` | Installs nginx if needed, the page, and its own nginx site. Dry run unless `--go`. |

## Where it runs

Any grey box with nginx. The usual home is the **connectivity-check server** (`check.lab`, 172.16.11.30):
it already runs nginx for players, and the portal adds only its own site (`direwolf-portal`, answering only
for `portal.lab`). Nothing else on that server changes. A container of its own works too
(Ubuntu 24.04, 1 CPU, 256 MB RAM, 4 GB disk, GREY VLAN 110, DNS 172.16.11.10).

## Build it

1. Get the files on the server (range DNS off while cloning, see `../README.md`):

   ```bash
   git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
   cd range
   git sparse-checkout set assets/grey/portal
   cd assets/grey/portal
   ```

2. Install it:

   ```bash
   sudo bash install.sh          # test mode: shows what it would do
   sudo bash install.sh --go
   ```

3. Register the name. `sudo bash install.sh --registrar` prints the commands. On the root primary (root-a):

   ```bash
   sudo -u www-data php /opt/registrar/cli.php add-a portal.lab 172.16.11.30
   sudo registrar-apply
   ```

   Then re-save greyctl's zero, so a reset keeps the name.

4. Check it: `sudo bash install.sh --check` (the page, the name in the range DNS, and every link from this server).

## Change what it lists

Edit `links.conf` (or `portal.conf`), then `sudo bash install.sh --go`. A web link (`http://` or `https://`)
becomes a clickable card with an answers check; anything else (like `172.16.11.10`) is shown as plain text.
When a new range site is built, add a line here.

## Range status strip

At the top of the page, students see whether the range's public services are up: every grey server, ForgeRange
and the service checker. Nothing about the white cell's tools, the red cell or other teams. It comes from the
service checker (`assets/white/checker`, `GET /v1/public`, no token needed, up or down only):

- `direwolf-portal-status.timer` fetches it once a minute into `status/status.json` next to the page, as
  `www-data`. The page reads that file, so it still works when ForgeRange is down.
- Settings in `portal.conf`: `CHECKER_URL` (empty = no strip), `CHECKER_CA` (the range root; `install.sh`
  fetches it from ca.lab if missing).
- The core has to let this server reach the checker on 8443: paste
  `network/devices/core/CHANGE-checker-public.txt` on the core once.
- `sudo bash install.sh --check` says whether the checker answers and the file is fresh. If the checker hasn't
  answered for 3 minutes, the strip says so.
