# Build the whole grey core with one command

`build-core.sh` builds the grey core (the range's own internet) and its control server on one Proxmox host, from nothing,
in the right order. It makes the containers, copies each one its files, runs each asset's own install script,
registers every name, connects greyctl, checks everything and saves the clean core as greyctl's `zero` snapshot.

It does not replace the build guides. Each asset folder still has its README and its `install.sh`, and you can still
build any box by hand to learn how it works. This script just runs those same steps for you, in order.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the scripts. Dire Wolf Security.

## What it does, step by step

| Step | What happens |
|---|---|
| `preflight` | Checks every container ID and address in `core.conf`. Stops before changing anything if an ID or an address is already used by something else. |
| `create` | On the Proxmox host first: loads the firewall modules ufw inside a container should need (listed in `/etc/modules-load.d/lxc-ufw.conf` so they load at every boot). Not a confirmed fix: ufw in control still failed on the range, so control runs without ufw (`CONTROL_FIREWALL="auto"` in `core.conf`). No core container turns ufw on. Then makes each missing container (Ubuntu 24.04, unprivileged, start at boot) with its address and VLAN, and the range resolver as its DNS. |
| `push` | Copies each box's folders from the repo on the Proxmox host into the box (`/opt/direwolf/range`). No `git clone` in the boxes. |
| `roots` | root-a, then root-b: `setup-root-dns.sh`, then the registrar. |
| `resolver` | The range resolver (Unbound, our root hints, answers the range networks). |
| `servers` | reverse DNS, ca, check, whois, geoip, mqtt, mirror, syslog, control, checker: each one's `install.sh --go`. The extras go on right after their box: the range's own package repo and `git.lab` on mirror, `portal.lab` on check. |
| `names` | Registers every name on the registrar on root-a (`ca.lab`, `check.lab`, `whois.lab`, `mirror.lab`, the `arpa` hand-off, the made-up ISPs, the real-world names check.lab answers, `maps.lab`, `time.lab` ...). Then it restarts the resolver, so it forgets answers from before the names existed. |
| `keys` | Adds greyctl's SSH key on root-a, rdns, whois, geoip and mqtt, locked to one command each. |
| `tls` | Makes HTTPS certificates on ca.lab for greyctl and the service checker, and puts them on control and checker. |
| `check` | Each box: DNS and its `install.sh --check`. Then `greyctl status` and `core-check` (run from control). |
| `zero` | If every check passed and there is no `zero` yet: `greyctl snapshot save zero`. |

### No more switching DNS by hand

Every box gets the range resolver (`172.16.11.10`) as its DNS from the moment it is made. Only while a box installs
packages does the script put internet DNS (`BUILD_DNS`, `1.1.1.1`) in it, and it puts the range resolver back right after,
even if something fails. If the script is stopped half way, rebooting the box also puts it back
(Proxmox rewrites `/etc/resolv.conf` at every start).

The boxes never run `git` any more. The repo lives once, on the Proxmox host, and the script copies each box its files.
Only the Proxmox host needs internet for `git pull`.

### Why greyctl's key is not in "pct create"

Proxmox can put an SSH key in a new container (`--ssh-public-keys`, the "SSH public key" box in the web page).
That key logs in as root and can do anything. greyctl must not have that. So the `keys` step adds greyctl's key on
each grey server with a lock: it works only from the control server's address and can run one command
(`registrar-remote`, `dns-apply` ...). That is the same line `install.sh --keys` prints, added for you.
`ADMIN_KEYS` in `core.conf` is for your own key (from Kali), which should be able to do anything.

## What stays a job for you

- **Passwords shown once.** The CA's admin provisioner password (only when a new CA is made) and MQTT logins (only for
  new names) appear on the screen during the run. Put them in your password manager. The log files on the Proxmox host
  hide them. The registrar admin password is saved in `/root/registrar-admin.txt` on root-a.
- **Tokens.** `greyctl token add kali read`, `greyctl token add forgerange exercise`, and on the checker
  `sudo checker token add forgerange control`. Shown once.
- **Clients.** Trusting the new range root CA on Kali and Windows (`assets/grey/ca/` README step 4).
  A new CA means a new root: clients must trust it again.
- **The physical gear**: the core switch, the edges and the 5G NTP Pi. The Pi is set up by hand from
  `assets/grey/time/5g/ntp/` (it needs its GPS antenna and a GREY port, Fa1/0/1-8 on the core). `EXTRA_NAMES`
  registers `time.lab` and `ntp.lab` for it, and the `check` step's core-check board shows whether it is on GPS.
  It has no exercise data, so greyctl does not snapshot or reset it.
- **Time on pve5.** Containers have no clock of their own: every core container reads pve5's clock. So point pve5
  at the range time server (the GPS NTP Pi) once, and the whole core follows it. On pve5:
  `echo 'server 172.16.11.123 iburst prefer' > /etc/chrony/sources.d/range.sources`, then `chronyc reload sources`.
  After 30 seconds `chronyc sources` should show `^* 172.16.11.123`. pve5's internet servers stay as a backup.
  VMs (maps, Oxidized, Kali) have their own clocks: each guide has its own time step.
- **VMs.** The script builds containers only. The map server and Oxidized are VMs built by hand from their own
  guides. `EXTRA_NAMES` registers `maps.lab`. If you build the MQTT broker as a VM instead of a container, leave its
  `BOXES` line out and set `MQTT_VM` to its address: the script registers `mqtt.lab`, tells greyctl where it is, and
  prints greyctl's locked key line for you to paste on the VM once (`pct exec` can't reach inside a VM). An ID in `BOXES` that belongs to a VM
  stops the script before it changes anything.

## First time: put the repo on the Proxmox host

On pve5, as root (pve5 has internet DNS, so this just works):

```bash
apt-get install -y git
git clone https://github.com/direwolfsecurity/range.git /root/range
cd /root/range/core
```

## Run it

```bash
bash build-core.sh            # test mode: shows every box and every step, changes nothing
bash build-core.sh --go       # does it
```

Run `--go` inside tmux. The Proxmox web page's Shell can drop its connection during a long run, and the script
then stops half way with exit code 129 (a hangup). In tmux the run carries on even if the page closes:

```bash
apt-get install -y tmux       # once
tmux new -s core              # then run build-core.sh inside it
tmux attach -t core           # after reopening the Shell, to see the run again
```

The script warns and asks before a `--go` run outside tmux (or screen).

Read the test mode table first. For each box it says `new container` or `exists: reuse it`.
At the start of `--go` it asks once for a root password for the new containers (for the Proxmox console).

A full build takes a while: most of it is `apt` in each box. Everything is logged in `/root/core-build-logs/`
on the Proxmox host (root only).

If a step fails, the script stops and says how to carry on, for example:

```bash
bash build-core.sh --go --from servers --only whois
```

## A server with no core switch (rehearsal, new server, one-server school)

On the range the Cisco core switch gives GREY and WHITECELL their gateways (`.254`) and the way to the internet.
A Proxmox server on its own has no core switch. `standalone-gateway.sh` makes the host do that job:

- a VLAN-aware bridge (`BRIDGE`, `vmbr1`) with **no network card**, so this grey never leaves the host and can't
  clash with the real grey on the same building network (same addresses, different box);
- the host takes `172.16.11.254` (GREY, VLAN 110) and `172.16.12.254` (WHITECELL, VLAN 120) on that bridge;
- the host forwards and NATs those two networks out its own uplink, so the boxes can install packages.

```bash
bash standalone-gateway.sh            # test mode
bash standalone-gateway.sh --go       # do it, then it checks itself
bash build-core.sh                    # then the normal build
bash standalone-gateway.sh --remove --go   # take the gateway away again (the containers stay)
```

It refuses a bridge that already has a network card in it (that is a trunk to a real switch, like pve5's).
To reach the boxes, use a VM or container on the same host on `vmbr1` VLAN 120 (WHITECELL), or the Proxmox console.

### The big drive (`rangedata`)

The mirror's 200 GB disk goes on a storage called `rangedata`. A new Proxmox server doesn't have it, so the script can
make it on a spare drive:

```bash
bash build-core.sh --disks                                          # the drives, and what is on each one
bash build-core.sh --data-disk /dev/sdb                             # test mode, with that drive
bash build-core.sh --go --data-disk /dev/sdb --erase-disk SERIAL    # when the drive is not empty: ERASES IT
```

- It never picks a drive by itself, and it never erases one unless you give that drive's serial number.
- It refuses the drive Proxmox runs from, a drive with a storage pool on it (LVM, ZFS, Ceph), a drive a VM uses, and
  USB or network drives.
- With no spare drive, the mirror goes on `STORAGE` (`local-lvm`) if there is enough free space.
- If `rangedata` is already there, the script uses it and leaves the drives alone.

New options for a different server: `--storage ID` puts every new disk on one storage, and `--skip mirror` leaves a box out (the mirror wants 200 GB). `--skip git,portal,packages` leaves out
an extra but keeps its box.

`git.lab` works here with nothing to set up: when the mirror box has no second network card, it uses its one card.
On the real range it has a card of its own (`assets/grey/git-mirror/`), and this script leaves that card alone.

This is also how to test a change to the grey: build it on a spare server this way, next to the live one.

## Run by a program: `--unattended`

ForgeRange runs this script for you (Admin, Proxmox, an infrastructure server, "Build the grey core"). With
`--unattended` the script asks nothing: no tmux question, and the root password for new containers comes from a
root-only file named in `CORE_ROOT_PASSWORD_FILE` (read once, then deleted) or is not set (use `pct enter ID`).
It also prints one plain line per step, `@@step NAME`, and `@@asset NAME CTID IP NET` for each box that exists (real runs only: ForgeRange adds these to its Range
inventory), and `@@done checks=N` (or `@@done test`) at the end, so the
program can show where it is.

## Settings: `core.conf`

One line per box: name, container ID, address, network, cores, memory, disk, and an optional storage. The defaults
are the range plan (root-a 100, ca 101, check 103, root-b 104, resolver 105, rdns 106, whois 107, geoip 108,
control 110, mqtt 111, mirror 115). The storage puts one box's disk somewhere other than `STORAGE`: the mirror's
200 GB disk goes on `rangedata`, the big thin pool (`pvesm status` lists the storage names on the host).
Put a `#` in front of a line to leave a box out. Also there: the template, the storage, the bridge, the VLANs and
gateways, and the two DNS servers.

Each asset's own settings (`check.conf`, `geoip.conf`, `users.conf` ...) are edited in the repo on the Proxmox host,
then sent with `--only`. Edits made inside a box are overwritten the next time the script copies its files.
One exception: control's `control.conf` gets the grey server addresses from `core.conf` automatically.

## Everyday jobs

| Job | Command |
|---|---|
| Update after a change in the repo | `git -C /root/range pull`, then `bash build-core.sh --go --only whois` (the boxes that changed) |
| Add a new box | Add its line in `core.conf` (a free ID), then `bash build-core.sh --go --only NAME,control` |
| Check everything | `bash build-core.sh --check` |
| Save the clean core again after adding a box | `bash build-core.sh --go --from check --replace-zero` (checks first; saves only if all green) |
| See the steps | `bash build-core.sh --steps` |

Add `control` to `--only` whenever greyctl should learn about a new grey server.

## The core that is already built

Containers built by hand are reused when their ID and address match `core.conf`. Nothing is deleted. For each one the
script sets its Proxmox DNS to the range resolver, makes it start when pve5 starts, copies its files to `/opt/direwolf/range`, and runs its install script
again (every install script is safe to run again; the registrar now keeps its admin password on a re-run).
The old `~/range` clones in those boxes are no longer used. You can delete them.

To build a brand-new core somewhere else, or start again from nothing, delete the old containers yourself first.
The script never deletes a container.

## Status

Written 2026-11-30. Tested in the cloud with a stand-in for Proxmox's `pct` (every step, a fresh build and a re-run over
an existing box, a failure half way, the real `--registrar` output of reverse DNS, check, whois and geoip, the locked key
lines and the file copy). Each install script it calls was tested on its own, and most are running on the range.
Not yet run on pve5 itself.
