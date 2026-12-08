# Grey cell map tile server

The range's own world map. It works with the internet unplugged.

It builds vector map tiles for the whole planet from OpenStreetMap, then serves them with TileServer GL.
It lives on GREY (VLAN 110) at **172.16.11.60**, host name `maps`. Grey asset #9 in `GREY-CELL-ASSETS.md`.

| Piece | What it is |
|---|---|
| Planetiler 0.10.2 | Turns the OpenStreetMap planet file into OpenMapTiles vector tiles (one `.mbtiles` file). A Java program. |
| TileServer GL 5.6.0 | Serves the vector tiles, and draws PNG tiles from them on request. Installed from npm, runs on Node.js 22. |
| nginx | Port 80 in front. Caches drawn tiles (40 GB). Adds the short `/{z}/{x}/{y}.png` path. |
| Styles | OSM Bright (default), Positron, Dark Matter, Basic. Sprites and fonts stored locally. |

**No Docker.** Planetiler runs as a plain Java program and TileServer GL is installed from npm. Each runs as a
systemd service (`direwolf-planetiler` for the build, `direwolf-tileserver` for the server), as a locked-down
`dwmaps` user. Every version is pinned in `maps.conf`, and downloads are checked against their SHA-256, so every
build is the same.

**It needs Ubuntu Server 24.04.** TileServer GL's map-drawing library is built for Ubuntu 24.04's system libraries,
so Debian and other Ubuntu releases do not work. `install.sh` checks this first.

## Credit and licensing

- Map data © OpenStreetMap contributors, under the [ODbL](https://www.openstreetmap.org/copyright).
  Every map page must show this credit. The tiles are **not** republished here. `install.sh` fetches the data from source.
- Tile schema and styles © [OpenMapTiles](https://openmaptiles.org/) (CC BY 4.0 design, BSD 3-Clause code). Credit "© OpenMapTiles".
- Fonts: Noto Sans, Metropolis, Open Sans (SIL Open Font License). Fetched from `openmaptiles/fonts`.
- Historical map data (optional, see "Historical map"): [OpenHistoricalMap](https://www.openhistoricalmap.org/copyright),
  CC0 (public domain). No credit is required, but the map shows one anyway.
- Planetiler: Apache 2.0. TileServer GL: BSD 2-Clause.
- This folder: scripts under GPL-3.0, this guide under CC BY-SA 4.0. Dire Wolf Security.

The attribution text the server sends with every style is set in `maps.conf` (`ATTRIBUTION`).

## Files

| File | What |
|---|---|
| `maps.conf` | All settings: address, disks, versions, area, zoom, styles. Change things here. |
| `install.sh` | Runs inside the VM. Test mode by default, acts with `--go`. Safe to run again at any time. |
| `tools/make-styles.py` | Points the styles at the local tiles, sprites and fonts, then checks nothing points at the internet. |
| `ohm/ohm.yml` | Planetiler schema: turns the OpenHistoricalMap planet into `ohm.mbtiles`, keeping each feature's years. |
| `ohm/ohm.spec.yml` | Test cases for the schema. `install.sh` runs them before every OHM build. |
| `ohm/style.json` | The `ohm-historical` style (parchment look). Edit it in Maputnik if you like. |
| `ohm/index.html` | The year-slider page, served at `/ohm/`. |
| `laser/index.html`, `laser/laser.js` | The laser SVG export page, served at `/laser/`. `laser.js` does the work, in the browser. |
| `laser/test-laser.mjs` | Builds test SVGs from the server's tiles. `install.sh --check` runs it. |
| `proxmox/create-vm.sh` | Runs on the Proxmox host. Creates the VM, later moves it to GREY and shrinks it. |

## Sizes and time

Numbers from Planetiler's planet guide, 2026 planet file. Your times will differ.

| Thing | Size |
|---|---|
| Planet download (`planet.osm.pbf`) | about 92 GB |
| Scratch space during the build | about 10 times the download: **~1 TB**. Use the 1.2 TB build disk. |
| Finished tiles (`planet.mbtiles`, zoom 0-14) | about 80-100 GB |
| Build time, 24 cores, 50 GB RAM | roughly 3-6 hours after the download |
| Download time | depends on the school link. 92 GB at 200 Mb/s is about 1 hour. |

### How much RAM

`install.sh` picks the Java settings from the VM's RAM (`JAVA_HEAP="auto"`).

| VM RAM | What it does |
|---|---|
| 150 GB or more | Keeps node positions in RAM. Fastest. |
| 46-149 GB | Memory-maps node positions to the build disk, 20 GB Java heap. **The plan: 48 GB on pve18.** |
| 30-45 GB | Same, 12 GB heap. Slow. Needs `--force`. |
| under 30 GB | Stops. Give the VM more RAM for the build. |

After the build the server needs only 8 GB and 4 cores.

### How much detail

Zoom 14 (the default) is the most detailed level of the OpenMapTiles schema. Every road, building, path and
house number in OpenStreetMap is in the zoom-14 tiles. The server draws zoom 15 to 20 from them, so you can zoom in to
street level anywhere in the world.

`MAXZOOM="16"` keeps more shape detail on zoom 15-16 (building corners, coastlines). It needs roughly
1.5 TB of scratch space and 350 GB for the tiles. We have not tried it. Start with 14.

## Build it

The build happens on **pve18 at home**, then the finished VM is carried to school on a USB drive.

Why pve18: 16-core Ryzen 9 9955HX, 92 GiB RAM and a 4 TB Samsung 990 PRO NVMe, plus home internet for the 92 GB download.
The school's pve5 has the cores but only 62.78 GiB RAM and no 1.2 TB of free fast disk.

### 1. Create the VM (on pve18)

Before you start, check free space on pve18's shell:

```
pvesm status       # "local-lvm" must have about 1.6 TB available
lvs                # Data% of the "data" thin pool: keep the real free space above 1.6 TB
```

`local-lvm` is a thin pool. Its disks only take space as they fill, so `pvesm` can look fine while the
pool is nearly full. **If a thin pool fills up, every VM on it stops working.** Make sure the real free space
(pool size × (100 − Data%)) is at least 1.6 TB, counting what the other VMs will grow into.

Free some RAM too: pve18 already uses about 37 GiB. The build VM takes 48 GB with no ballooning.

Edit the top of `proxmox/create-vm.sh`: `VMID` (one not used at home or on pve5), `ISO`, the three storage names
and `BUILD_BRIDGE` (the home LAN bridge).

Upload the Ubuntu Server 24.04 LTS ISO to the host's ISO storage first. (TileServer GL lists Ubuntu 24.04 as supported.)

```
bash create-vm.sh          # test mode: shows free space and the qm command
bash create-vm.sh --go
```

The VM gets 24 cores, 48 GB RAM (no ballooning) and three disks:

| Disk | Size | In the VM | Kept? |
|---|---|---|---|
| scsi0 | 64 GB | Ubuntu | yes |
| scsi1 | 300 GB | `/dev/sdb` -> `/srv/maps` (tiles, styles, fonts, cache) | yes, in backups |
| scsi2 | 1200 GB | `/dev/sdc` -> `/build` (scratch) | no. Deleted after the build. Not in backups. |

The 1.2 TB build disk is only needed for one day.

### 2. Install Ubuntu

1. Start the VM and open its console.
2. Install Ubuntu Server 24.04. Install it on the **64 GB disk only**. Leave the 300 GB and 1.2 TB disks alone.
3. Use DHCP on the home LAN for now.
4. Tick "Install OpenSSH server". Skip all the snaps.
5. Reboot, log in, then: `sudo apt update && sudo apt -y full-upgrade && sudo apt -y install qemu-guest-agent`

### 3. Get this folder onto the VM

On the VM (it needs the internet for this):

```
git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
cd range
git sparse-checkout set assets/grey/maps
cd assets/grey/maps
```

This downloads only the maps folder (plus the license and README files above it), not the whole range repo.
Keep the folder on the VM: `install.sh` uses it again for re-runs and the status check. To get updates later: `cd ~/range && git pull`
(it needs internet DNS; once the VM is on GREY, see "Updating the map").

Already cloned the whole repo? Trim it in place: `cd ~/range && git sparse-checkout set assets/grey/maps`.

No internet on the VM yet? Copy the folder from a PC instead: `scp -r maps <user>@<vm-ip>:~/` and then `cd ~/maps`.

### 4. Test build: a small area (recommended, about 10 minutes)

This proves every step works before you spend hours on the planet. It is one command:

```
sudo bash install.sh --area monaco --go
```

It works through these steps and prints what it is doing as it goes:

| Step | What happens |
|---|---|
| disks | Formats the 300 GB and 1.2 TB disks, but **only if they are completely blank**, labels them `DWMAPS` and `DWBUILD`, and mounts them at `/srv/maps` and `/build`. A disk that is missing or not blank is left alone. |
| packages | Installs Java 21, nginx, Xvfb and the drawing libraries from Ubuntu. |
| programs | Downloads Node.js, TileServer GL (npm) and Planetiler at the pinned versions, and checks them. |
| assets | Fetches the map styles, icons and fonts. |
| tiles | Starts Planetiler as a service and shows its progress. Monaco takes a minute or two. |
| config | Makes the styles work offline and writes the TileServer GL settings. |
| service | Starts TileServer GL and nginx, then runs the checks in step 6. |

When it finishes, every line under "Live tests" should say `ok`.
Open `http://<vm-ip>/` in a browser and zoom to Monaco. You should see streets and labels.
Outside the test area the map is blank. That is expected for the test.

Want to see the plan first? Run it without `--go`: `sudo bash install.sh --area monaco`. Nothing changes in that mode.

To test a bigger area, use any Geofabrik region name (for example `--area rhode-island`) and set the test point
(`TEST_LAT`, `TEST_LON` in `maps.conf`) inside it.

### 5. Build the planet

```
sudo bash install.sh --go
```

That is all. `AREA="planet"` is already set in `maps.conf`. The script sees that the tiles in place are only Monaco and
builds the planet. The pre-flight must show no `FAIL` lines first (RAM, disk space); it stops if it finds one.

- Planetiler runs as a service, so **you can close the SSH window**. The build keeps going.
- To watch it again, or to finish once it is done, run the **same command again**: `sudo bash install.sh --go`.
  It picks up wherever things are. It never starts a second build while one is running.
- A quick status check any time: `sudo bash install.sh --check`. The full log: `sudo tail -f /build/planetiler/planetiler.log`.

When Planetiler finishes, the script moves `planet.mbtiles` to `/srv/maps/data`, keeps the Monaco file as
`planet.mbtiles.previous` (delete it to save space), clears the tile cache and restarts the server.

If Planetiler fails, the script shows the last 30 lines of its log and why. Fix the cause (usually disk space or RAM),
then run `sudo bash install.sh --go` again. Downloaded files stay on `/build`, so a restart does not download the planet again.

### 6. Check it

```
sudo bash install.sh --check
```

Every line should say `ok`. It checks:

- the services (`direwolf-tileserver` and nginx), and whether a Planetiler build is still running;
- that every style uses only local tiles, sprites and fonts, with no `http://` or `https://` left in it;
- that every font a style asks for is on disk;
- live requests through nginx: `/health`, world tiles at zoom 0 and 5, a zoom-14 tile over the test point in `maps.conf`
  (PNG, PNG @2x, and vector), and a font file.

Missing fonts or sprites are the usual reason an offline map shows shapes but no labels or icons.
`--check` catches both.

### 7. Drop the build disk and shrink the VM

```
sudo bash install.sh --drop-build-disk --go     # in the VM: unmounts /build, removes it from fstab
sudo shutdown -h now
```

On pve18:

```
bash create-vm.sh --slim --go     # 4 cores, 8 GB RAM, deletes the 1.2 TB disk and the CD drive
```

### 8. Set the GREY address (still at home)

Start the VM again on pve18, then:

```
sudo bash install.sh --grey       # test mode
sudo bash install.sh --grey --go
sudo shutdown -h now
```

This writes the static address 172.16.11.60/24, gateway 172.16.11.254, DNS 172.16.11.10, NTP 172.16.11.123,
and sets the host name to `maps`. It does not apply the change while you are connected, so you are not cut off.
This is the DNS switch for this VM: steps 1 to 7 use your home network's DNS (DHCP), and from here on it uses the
range resolver 172.16.11.10, which knows range names but not the internet.
The old DHCP settings are kept in `/var/backups/direwolf-maps/netplan/`.

From here the VM has no working network at home. That is expected.

### 9. Carry it to school and put it on GREY

The VM now holds about 10 GB of Ubuntu plus about 100 GB of map. Back it up to a USB drive (exFAT or ext4, 256 GB or more).

On pve18, with the USB drive mounted at `/mnt/usb`:

```
vzdump <VMID> --mode stop --compress zstd --dumpdir /mnt/usb
```

The backup is a single `vzdump-qemu-<VMID>-....vma.zst` file of roughly 100 GB.

At school, plug the drive into pve5, mount it at `/mnt/usb`, then:

```
pvesm status                                         # pick a storage with 400 GB free
qmrestore /mnt/usb/vzdump-qemu-<VMID>-*.vma.zst <VMID> --storage <storage>
bash create-vm.sh --to-grey --go                     # NIC to GREY, VLAN 110; start at boot
qm start <VMID>
```

Set `GREY_BRIDGE` at the top of `create-vm.sh` to pve5's bridge first. The VM was built on AMD and now runs on Intel;
that is fine because it uses CPU type `host` and starts from a normal boot.

The 400 GB on pve5 is the open question: pve5's root disk is only 94 GiB. Check `pvesm status` there before the trip.

#### No USB drive: copy it over the network (VPN)

If the build host can reach pve5 over a VPN, send the backup across instead. It can be stopped and picked up again,
which matters for 100 GB over a VPN (at 100 Mb/s it takes about 2.5 hours).

On pve18 (the VM must be shut down, after steps 7 and 8):

```
ssh root@<pve5-ip> 'pvesm status; qm list'          # does the VPN work? pick free space and an unused VMID
vzdump <VMID> --mode stop --compress zstd --dumpdir /var/lib/vz/dump
rsync -av --partial --progress /var/lib/vz/dump/vzdump-qemu-<VMID>-*.vma.zst root@<pve5-ip>:/var/lib/vz/dump/
```

If the VPN drops, run the same `rsync` line again. It carries on where it stopped.
Then on pve5, carry on with `qmrestore` as above, using `/var/lib/vz/dump/` instead of `/mnt/usb/`.
Once the map works on GREY, delete the backup file on both hosts to get the 100 GB back.

### 10. Test from GREY

From any machine that can reach GREY:

```
curl -I http://172.16.11.60/health
curl -o test-tile.png http://172.16.11.60/14/8529/5974.png     # Monaco; any tile works
```

Then browse to `http://172.16.11.60/`. Pull the red cable (CLOSED mode) and try again. It must still work.

## Using the map

| What | URL |
|---|---|
| Viewer and list of styles | `http://172.16.11.60/` |
| PNG tiles, default style (Leaflet, OSM-style path) | `http://172.16.11.60/{z}/{x}/{y}.png` |
| PNG tiles, any style | `http://172.16.11.60/styles/<style>/{z}/{x}/{y}.png` (add `@2x` for high-DPI) |
| 512-pixel PNG tiles | `http://172.16.11.60/styles/<style>/512/{z}/{x}/{y}.png` |
| Style for MapLibre GL JS (vector) | `http://172.16.11.60/styles/<style>/style.json` |
| Vector tiles | `http://172.16.11.60/data/openmaptiles/{z}/{x}/{y}.pbf` |
| TileJSON | `http://172.16.11.60/styles/<style>.json` |
| WMTS (QGIS, ArcGIS) | `http://172.16.11.60/styles/<style>/wmts.xml` |
| Static image | `http://172.16.11.60/styles/osm-bright/static/7.4246,43.7384,12/800x600.png` |

Styles: `osm-bright`, `positron`, `dark-matter`, `basic`.

### The GPS dashboard on the NTP Pi

The first user. At the top of the script in `assets/grey/time/5g/ntp/html/index.html`, set:

```js
const TILE_URL = 'http://172.16.11.60/{z}/{x}/{y}.png';
const TILE_ATTRIBUTION = '&copy; <a href="https://openmaptiles.org/">OpenMapTiles</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>';
```

The links in the credit do not need to work offline. The words must be on the map.

Zoom 0 to 5 shows the whole world for the satellite ground tracks. Zoom 14 and up shows street detail anywhere in the built area.
The first time a tile is drawn it takes up to a second. After that nginx serves it from the cache.

### Later: make it look like the real thing

When the grey DNS and CA are built, point `tile.openstreetmap.org` at 172.16.11.60. The short path is already the same
layout as the real OpenStreetMap tile server, so ordinary Leaflet pages and apps will work with no change.
They use HTTPS, so this needs a certificate from the range CA (grey asset #5) and an HTTPS server block in nginx.

## Historical map (OpenHistoricalMap)

Optional. A second map that shows a place **as it was in any year**, from 4000 BC to today: streets that were
built and torn down, railways, buildings, county and country borders. The data comes from
[OpenHistoricalMap](https://www.openhistoricalmap.org) (OHM), a sister project of OpenStreetMap where every feature
has a `start_date` and an `end_date`. It is CC0 (public domain), so anything made from it can be used or sold freely.

It needs no new software: the same Planetiler builds it with its own schema (`ohm/ohm.yml`), and TileServer GL serves
it as a second data source. The OHM planet is small next to the OSM planet, so the build takes minutes.

### Turn it on

In `maps.conf` set `OHM="yes"`, then, with the VM on the internet (like an update):

```
sudo bash install.sh --step ohm            # test mode: shows what it would do
sudo bash install.sh --step ohm --go
```

It checks the schema against its test cases, downloads the newest OHM planet file, builds `/srv/maps/data/ohm.mbtiles`,
adds the `ohm-historical` style and the `/ohm/` page, and restarts the server. `sudo bash install.sh --check` then
tests the historical map too. On a new VM, `OHM="yes"` before the first `--go` builds it along with everything else.

To update it later (OHM changes daily; once a term is plenty): `sudo bash install.sh --step ohm --rebuild-tiles --go`.

If it cannot find a planet file, pick one at <https://planet.openhistoricalmap.org/> (files named
`planet/planet-YYMMDD_0000.osm.pbf`) and set `OHM_PLANET_URL` in `maps.conf`.

### Using it

| What | URL |
|---|---|
| Year-slider page | `http://172.16.11.60/ohm/` (link to a year: `/ohm/#year=1850&map=14/40.0379/-76.3055`) |
| Style for MapLibre (vector) | `http://172.16.11.60/styles/ohm-historical/style.json` |
| PNG tiles (Leaflet, QGIS) | `http://172.16.11.60/styles/ohm-historical/{z}/{x}/{y}.png`, showing the year `OHM_YEAR` in `maps.conf` |
| Vector tiles | `http://172.16.11.60/data/ohm/{z}/{x}/{y}.pbf` |

The vector tiles have the layers `water`, `waterway`, `landuse`, `building`, `transportation`, `boundary`, `historic`
and `label`. Every feature carries `start_year` and `end_year` as numbers, plus the original `start_date` and
`end_date` text. A feature exists in year Y when `start_year <= Y < end_year`; a missing start means "since always",
a missing end means "still there". Years are astronomical, as OHM writes them: 0 is 1 BC, -430 is 431 BC.
Seas come from the OpenStreetMap tiles, because OHM does not map coastlines.

In `ohm/style.json`, every layer with `"metadata": {"dw:date-filter": true}` has a filter that starts
`["all", start test, end test, ...]`. `make-styles.py` writes `OHM_YEAR` into those two tests; the `/ohm/` page
changes them as the slider moves. Keep that shape if you edit the style.

OHM is mapped by volunteers. Some places are mapped through many years, others not at all. Students can add to it
at openhistoricalmap.org, for example by tracing the county's old georeferenced maps, and the next rebuild shows their work.

## Laser export (SVG for laser cutters)

`http://172.16.11.60/laser/` turns any part of the map into an SVG for a laser cutter or engraver, at real size in
millimetres. Everything runs in the browser from the server's own vector tiles, so it works offline and needs no extra
software on the server.

1. Pick the board: a size preset (12 × 16 in poster, A3, 100 mm coaster, ...) or your own width and height,
   rectangle or circle, and a margin.
2. Move and zoom the map until the red frame shows what you want. The panel shows the scale (1:N) and the distance across.
3. Tick the layers you want and give each a colour. **Each colour becomes its own layer in LightBurn** (and in most laser
   software), where you set cut, score or engrave. The defaults: main roads black, streets blue, railways orange,
   water cyan, fills (water, parks, buildings) for raster engraving, and the board edge as a red cut line.
4. Optional: a title, subtitle and coordinates in a band under the map, like a city poster.
5. **Preview**, then **Download SVG**.

What it does to make the file laser-friendly:

- Tiles cut long roads into pieces and overlap a little at their edges. The export throws away each tile's overlap and
  joins the pieces again, so every road is one path and no line is drawn twice.
- Lines are smoothed to 0.05 mm (change it under "Lines") and bits shorter than 0.5 mm are dropped.
- Roads in tunnels are left out.
- Everything is clipped to the frame: a rectangle, or a circle with an optional round cut for coasters.
- Layers are named, so Inkscape shows them as layers too.

Things to know:

- **Text** is ordinary SVG text in a serif font. LightBurn and other programs read SVG text differently. If yours shows
  no text, open the file in Inkscape and use Path › Object to Path first.
- Line widths in the file are for the look on screen only; the laser ignores them. Engraving a road at a set
  width (or cutting a lattice where the streets are the solid part) needs the lines turned into outlines; that is not
  in this version.
- **Credit:** OpenStreetMap data needs a credit on things made from it. The "Map data © OpenStreetMap contributors" line
  is on by default; engrave it on the back if you prefer. OpenHistoricalMap data (CC0) needs none.
- With the historical map built, pick "Any year" and a year: the export holds only what existed that year. The
  `/ohm/` page has a "Laser export of this view" link.

On a server built before this was added, install the page once:

```
cd ~/range && git pull
cd assets/grey/maps
sudo bash install.sh --step config --go     # copies the page to /srv/maps/www/laser
sudo bash install.sh --step service --go    # adds /laser/ to nginx
sudo bash install.sh --check                # "laser export" lines should say ok
```

`--check` builds two small SVGs from the real tiles at the test point in `maps.conf`. By hand, from any machine with Node.js 18+:
`node laser/test-laser.mjs http://172.16.11.60 7.4246 43.7384` (add `--historical` for the OHM tiles).

## Updating the map

OpenStreetMap changes every day. Once a year (summer) is plenty.

1. Add a new 1.2 TB build disk (scsi2) in Proxmox, raise the VM to 16 cores and 64 GB RAM.
2. Move it back to the classroom LAN, or give it a second NIC there. It needs internet DNS again: the step 8 settings point it
   at 172.16.11.10, which can't find the download sites. Put the DHCP settings back: move the files in
   `/var/backups/direwolf-maps/netplan/` back to `/etc/netplan/`, move `60-direwolf-grey.yaml` out, then `sudo netplan apply`.
3. In the VM: `sudo bash install.sh --rebuild-tiles --go`. It formats the new blank disk, then builds.
4. Repeat steps 6 to 8.

To move to newer Planetiler, TileServer GL or Node.js versions, change the version and SHA-256 lines in `maps.conf`
and run `sudo bash install.sh --go` while the VM has internet DNS (as in step 2 above). The programs step notices the new version and installs it; then run
`sudo bash install.sh --step service --go` to restart the server on it. Do the small test build first.

## Troubleshooting

| What you see | Why, and the fix |
|---|---|
| `/health` gives 503 | The server is still starting. Opening the 90 GB tile file takes a moment. Wait 30 seconds. |
| `/health` or every tile gives 502 | nginx cannot reach TileServer GL yet. Right after a restart it takes a few seconds, longer with the planet. Run `sudo bash install.sh --check`: it now waits up to 5 minutes, and if it still fails it shows whether TileServer GL keeps restarting and its last log lines. |
| Shapes but no labels | A font is missing. `sudo bash install.sh --check` names it. Re-run `--step assets --go` and `--step config --go` while on the internet. |
| No icons | Sprite files missing. Same fix as above. |
| Map is blank outside the test area | The test build is still in place. Do step 5. |
| Grey squares, server log shows timeouts | Too many first-time tiles at once. Raise cores, or wait: the cache fills up. |
| "This needs Ubuntu Server 24.04" | The VM runs Debian or another Ubuntu. Reinstall it with Ubuntu Server 24.04 (step 2). |
| Docker is on the VM from an older version of this guide | Not used and harmless. Starting from a fresh VM is cleanest. |
| TileServer GL log warns about "Host header poisoning" | Safe to ignore on the range. nginx is the only thing that talks to it. |
| Time is wrong after the move | The NTP Pi (172.16.11.123) is not on GREY yet. `timedatectl` shows the state. |

Logs: `journalctl -u direwolf-tileserver`, `/var/log/nginx/`, the running build's log in `/build/planetiler/planetiler.log`,
and a copy of each finished build's log next to the tiles in `/srv/maps/data/planetiler-YYYYMMDD-HHMM.log`.

## Status

Rewritten 2026-11-25 to drop Docker. Scripts pass `bash -n` and `shellcheck`. The full one-command Monaco run
(`--area monaco --go`) was tested on a clean Ubuntu 24.04 machine: packages, Node.js, TileServer GL from npm, Planetiler,
styles and fonts, nginx, and every `--check` line `ok`, with labels and icons drawn. Running it a second time changed
nothing. The planet build has not been run yet.
