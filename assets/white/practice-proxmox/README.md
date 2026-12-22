# practice-proxmox

Proxmox servers that run ForgeRange **Practice labs**: a student clicks Play, gets a Kali box and a target on a
private network, answers the questions, and the lab is destroyed when they stop.

This folder gets one Proxmox server ready for that. Run it on each practice server. The servers stay standalone
(no cluster): ForgeRange talks to each one by itself.

The real addresses of the practice servers are in the private inventory, not here.

| Step | What | Status |
|---|---|---|
| 1 | Install Proxmox VE 8.0 or newer (we use 9.x) | by hand |
| 2 | `setup.sh`: pool, private bridges, ForgeRange's user, role and token | written, tested on a test machine only |
| 3 | `build-templates.sh`: lab templates (Kali and an Ubuntu target) | written, tested on a test machine only |
| 4 | Add the server in ForgeRange | when ForgeRange's Practice runtime is ready |
| 5 | Optional: lab sensor (`build-templates.sh --only sensor`, then `sensor-host.sh` on each server) | written, tested on a Linux test box with pretend bridges (tests/netns-e2e.sh), not yet on Proxmox |

## What `setup.sh` makes

| Thing | Name | Why |
|---|---|---|
| Resource pool | `practice` | ForgeRange may only touch VMs in this pool: the lab templates and the labs it clones from them. Nothing else on the server. |
| Private bridges | `vmbr1001` to `vmbr1020` | One per running lab. No network card and no host address, so a lab can't reach anything outside itself, and nothing outside can reach it. Students use the lab through ForgeRange's browser console. |
| Role | `ForgeRangePractice` | Clone, start, stop, delete, change settings, open the console, and use the guest agent (to find a VM's address and write each student's flag). |
| User | `forgerange@pve` | No password. It can only log in with its API token. |
| API token | `forgerange@pve!practice` | What ForgeRange uses. Shown once. |

Permissions are given only on: the `practice` pool, the lab storage (`local-lvm`), this server's status (read-only),
and each lab bridge. The token has exactly those permissions (`--privsep 0`), no more.

20 bridges is more than one server can run at once (about 7 labs with 32 GB of RAM), so there is always a free one.

## Run it

On the practice server, in the web page: the node → **Shell** (you are root). The server needs internet for the
clone. Then:

```
git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
cd range
git sparse-checkout set assets/white/practice-proxmox
cd assets/white/practice-proxmox
bash setup.sh
```

That is **test mode**: it shows what it would do and changes nothing. Read it, then:

```
bash setup.sh --go
```

At the end it shows the token's secret **once**, alone on its own line. Copy just that line straight into ForgeRange's admin page
(Admin → Proxmox nodes) with the server's address and the token id `forgerange@pve!practice`.
Do not save it in a file, put it on a VM, paste it in a chat or commit it.
If you lose it, make a new one (the old one stops working):

```
bash setup.sh --go --new-token
```

Check what is set up at any time:

```
bash setup.sh --check
```

Safe to run again: it only adds what is missing. It refuses to use a bridge number that already exists and is
connected to a network card.

Options: `--bridges N` (how many, default 20), `--first N` (first bridge number, default 1001),
`--storage NAME` (default `local-lvm`; see `pvesm status`).

## Check it worked

In the web page:

- Datacenter → **Permissions → Pools**: `practice` is there.
- The node → **System → Network**: `vmbr1001` to `vmbr1020`, each with no ports and no address.
- Datacenter → **Permissions → Users**: `forgerange@pve`; **API Tokens**: `forgerange@pve!practice`.
- Datacenter → **Permissions**: the lines for `forgerange@pve` on `/pool/practice`, `/storage/local-lvm`,
  `/nodes/<this server>` and `/sdn/zones/localnetwork/vmbr10xx`. Nothing on `/`.

## Build the lab templates

After `setup.sh --go`, on the same server (it needs internet while it runs, about 30 minutes):

```
bash build-templates.sh          # test mode
bash build-templates.sh --go
```

| VM id | Name | What | Size |
|---|---|---|---|
| 9001 | `practice-kali` | Kali (newest QEMU image from kali.org), Xfce desktop, logs in as `kali` by itself, no screen lock, `rockyou.txt` unpacked in `/usr/share/wordlists` | 3 GB RAM, 2 cores |
| 9002 | `practice-target` | Ubuntu 24.04 server: SSH on with password logins allowed, nftables, no lab users | 1 GB RAM, 1 core, 8 GB disk |

Both are templates in the `practice` pool, with the QEMU guest agent and a cloud-init drive (ForgeRange gives
each clone its address through it). No lab user, password or flag is baked in: ForgeRange adds those to each clone
after it boots, from the lab's settings. Downloads are checked against the publisher's SHA-256 list and kept in
`/var/lib/vz/practice-build` for the next run.

`--only kali` or `--only target` builds one. `--replace` rebuilds one (it only deletes a VM that is in the
`practice` pool). Other ids: `--kali-id N`, `--target-id N`.

Run it on ONE practice server. ForgeRange copies templates to the others through the Proxmox Backup Server
(Admin > Proxmox > Lab templates, and on its own every 15 minutes). The same goes for each lab's own target
template (labs repo, `packs/lab/<id>/target/build.sh`, VM ids 9100-9999): build it once, on any practice server.
Keep `--kali-id`/`--target-id` at 9001/9002: every server uses the same number for a template.

### Try a lab by hand (before ForgeRange does it)

This is the first real test. It does by hand what ForgeRange will do: two linked clones on one private bridge.

```
qm clone 9002 9102 --name test-target --pool practice
qm set 9102 --net0 virtio,bridge=vmbr1001 --ipconfig0 ip=10.13.13.50/24
qm clone 9001 9101 --name test-kali --pool practice
qm set 9101 --net0 virtio,bridge=vmbr1001 --ipconfig0 ip=10.13.13.10/24
qm start 9102; qm start 9101
```

Wait a minute, then check:

- `qm agent 9102 ping` and `qm agent 9101 ping` return nothing (no error): the guest agent works.
- `qm guest cmd 9101 network-get-interfaces` shows `10.13.13.10` on Kali.
- In the web page, open VM 9101 → **Console**: the Kali desktop is there, already logged in.
- In a Kali terminal: `nmap -sT 10.13.13.50` shows `22/tcp open ssh`, and `ping -c1 1.1.1.1` fails (no way out).
- Note how long each one took to boot. That is the number the HDDs decide.

Clean up:

```
qm stop 9101; qm stop 9102; qm destroy 9101; qm destroy 9102
```

## Lab sensor (optional)

The sensor records how each lab was played: the traffic between Kali and the targets, and the IDS alerts it set
off. ForgeRange turns that into the student's **solve profile** after the lab (time to first packet, bytes,
flows, ports, alerts) and a capture the student can download for Wireshark. It describes the solve; it never
changes the score. Without a sensor, labs work exactly as before.

How it fits together, on each practice server:

| Piece | What it does |
|---|---|
| VM 9003 `practice-sensor` (template) | Ubuntu 24.04 + Suricata + tcpdump + `dw-sensor`, 2 GB, 2 cores, 32 GB disk, **no network cards** |
| VM 8999 (made by ForgeRange) | A clone of it, with one card on every lab bridge. MAC `02:44:57:53:` + the bridge number names the card (`lab1003` sits on `vmbr1003`). The cards never get an address and IPv6 is off, so it never sends a packet into a lab. |
| `direwolf-lab-mirror` (host service, `sensor-host.sh`) | Copies what each lab VM sends to the sensor's card on the same bridge (one `tc` rule per VM port). Every packet reaches the sensor once, and the bridge still switches normally. |
| `dw-sensor` (in the VM) | Names the cards, writes Suricata's config, keeps captures 7 days, and cuts one lab's flows, alerts or capture by bridge and time when ForgeRange asks. ForgeRange runs it through the guest agent: no login, no network path. |

Every lab uses the same 10.13.13.0/24 addresses, which is why the sensor keeps one card per bridge: the card
says which lab a packet belongs to.

### Build it

The rules are Emerging Threats Open for Suricata 7 (`emerging.rules.tar.gz`). The range has no internet, so
download it on a computer that has, and copy it to the server (for example with the web Shell's upload, or scp
to `/root/`). Then, on ONE practice server:

```
bash build-templates.sh --only sensor --rules /root/emerging.rules.tar.gz          # test mode
bash build-templates.sh --go --only sensor --rules /root/emerging.rules.tar.gz
```

ForgeRange copies the template to the other practice servers like the other templates. Then on EVERY practice
server, once:

```
bash sensor-host.sh          # test mode
bash sensor-host.sh --go
```

ForgeRange then makes VM 8999 on each server and starts it within a minute (check with `qm list`).

**New rules:** rebuild the template with `--replace`, then delete VM 8999 on each server
(`qm stop 8999; qm destroy 8999`). ForgeRange makes a new one from the new template within a minute.

### Check it

- While the service runs, VM 8999 carries the Proxmox tag `dw-mirror`. ForgeRange reads it: a server without it gets
  reports that say "this server is not copying lab traffic" instead of quiet zeros.
- `bash sensor-host.sh --check`: the service is active, and while a lab runs, its Kali and target ports show
  `-> tap8999iN`.
- `qm guest exec 8999 -- /usr/local/bin/dw-sensor status`: `"suricata": true`, `"rules"` is in the thousands,
  and the running lab's card has a growing `rx_packets`.
- Test without Proxmox, on any Linux box with Suricata and tcpdump: `sudo bash tests/netns-e2e.sh` (two pretend
  labs with the same addresses; it checks each lab's traffic lands on its own card with no copies).
  Unit tests: `python3 -m unittest discover -s tests -v`.

### Notes

- Captures and alerts are kept 7 days on the sensor, then deleted. When the disk is 85% full the oldest
  captures go first.
- A sensor clock can drift from ForgeRange's; ForgeRange reads the sensor's clock each time and corrects for it.
- `virt-customize` needs a package source for Suricata and tcpdump, like the other templates.

## Undo

In the Shell, as root (the pool must be empty first; remove any lab VMs and templates from it, for example
`qm destroy 9001` and `qm destroy 9002`):

```
pveum user delete forgerange@pve
pveum role delete ForgeRangePractice
bash sensor-host.sh --remove --go     # if the lab sensor was set up
pveum pool delete practice
for n in $(seq 1001 1020); do pvesh delete /nodes/$(hostname -s)/network/vmbr$n; done
pvesh set /nodes/$(hostname -s)/network
```

Deleting the user also deletes its token and its permissions.

## Notes

- Proxmox 9 replaced the old `VM.Monitor` permission with `VM.GuestAgent.*` ones. The script picks the right ones
  for 8.x or 9.x.
- `VM.GuestAgent.Unrestricted` lets ForgeRange run commands inside VMs **in the practice pool only**. Those are
  throwaway lab VMs. It is how the flag gets written after the target boots, so no key or token is ever put on a VM.
- The Proxmox firewall is not used. Labs are kept apart because each one has its own bridge with nothing else on it.
