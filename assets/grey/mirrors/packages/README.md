# Our own packages

Each folder here becomes one `.deb` in the range's own repo, `http://mirror.lab/direwolf/`,
when `repo.sh --go` runs on mirror.lab (see `../README.md`, "Our own packages").

| Package | For | What it does |
|---|---|---|
| `direwolf-register` | every team server | `dw-register` (as root, no code: ForgeRange finds the team from the box's network) adds the box to ForgeRange's Range inventory and its team, and saves the team's marker in `/etc/direwolf/marker`. It also gets the box a key only root can read, and turns on `dw-flags`: in a defense event that service fetches the box's flags over HTTPS when the team's Proxmox server can't write them, and it is the only way for boxes that aren't on Proxmox, such as Pis. Running `dw-register` again changes the key |
| `dw-site-starter` | the team's web server (ladder Tier 3) | Starter company website with the team's name and marker (footer "Site code" line + `dw-marker.txt`). Leaves junk on purpose (`backup.zip`, `files/` with listing on) unless `DW_SITE_CLEAN=1`. `dw-site-starter marker` re-plants the marker. Installed before `dw-register`, it waits for the marker; `dw-register` then finishes the site itself |
| `dw-beacon` | any box the red cell has taken | `dw-beacon install TOKEN` calls home to ForgeRange every minute (cron) with the red player's token, the box name and whether it runs as root or a user; ForgeRange scores the red player for every round the beacon keeps calling. `dw-beacon remove` stops it |
| `direwolf-redcell` | red cell Kali boxes | `sudo dw-redcell enroll CODE` (red zone), then `sudo dw-redcell agent on` runs Caldera's agent, downloaded from caldera.lab |

## Add a package

1. Make a folder named after the package: `packages/dw-site-starter/`.
2. Put the files where they go on the box: `packages/dw-site-starter/usr/share/...`, `etc/...`.
3. Add `DEBIAN/control` (copy one from `direwolf-register`). Architecture `all` for scripts and data.
   Packages that need the team's marker: `Depends: direwolf-register`.
4. Scripts that run on install go in `DEBIAN/postinst` (mode 755). Settings files the teacher may
   edit go in `DEBIAN/conffiles`, so an upgrade does not overwrite them.
5. On mirror.lab: `git pull`, then `sudo bash repo.sh --go`.

**Change a package? Raise its `Version:`**, or apt on the boxes won't see the change.

## Rules

- **No keys, passwords or tokens in a package.** Everything here is public. A box proves who it is
  with a one-time code from ForgeRange, which is never stored.
- **The team marker is not a secret.** `/etc/direwolf/marker` is written by `dw-register`. A package
  that plants it (a web page, a seeded record) reads it from there in its `postinst`, and stops with
  "run dw-register first" when it is missing. Re-planting after a scrub = reinstall the package.
- **The flag key is a secret.** `/etc/direwolf/box-key.json` (root, 600) only opens that box's own event
  flags. It needs ForgeRange on HTTPS with a certificate that covers the name in `ENROLL_URL` (`register.lab`).
- **Placeholders** are filled in by `repo.sh` from `../repo.conf` when the package is built:
  `@ENROLL_URL@`, `@CALDERA_URL@`, `@CALDERA_GROUP@`, `@REPO_URL@`, and `@VERSION@` (the package's own).
  Other schools change `repo.conf`, not the packages.
- GPL-3.0. Stdlib Python 3.9+ or POSIX shell, so one package works on Ubuntu, Debian, Kali and Pi OS.
