# team-proxmox

Each team has its own physical Proxmox VE server. Students build their VMs on it.
This page is the running list of how we build and lock down those servers, in order.
Add a step every time we do something to all of them.

The real addresses (management IPs, which team has which server) are in the private inventory, not here.

| Step | What | Status |
|---|---|---|
| 1 | Build the server | to write |
| 2 | Student group and users | done by ForgeRange in step 3 |
| 3 | Lock down the server | written (below) |
| 4 | Network: the management port | written (below) |
| ... | (more to come) | |

## 1. Build the server

To write: Proxmox VE install, hostname, address on the management network, updates, time
(`172.16.11.123`, the range NTP), storage.

## 2. Student group and users

ForgeRange does this as part of step 3: the `students` group, the roles, the `team` pool and one account
for each player on the team.

## 3. Lock down the server

In ForgeRange, **Admin > Proxmox > Team servers**:

1. **One login** (optional): students get in through ForgeRange, with no Proxmox password. If the server
   doesn't trust the range certificate yet, the page gives you the command to run once as root.
2. **Check permissions**: shows how the server differs from lockdown. It changes nothing.
3. **Lock down**: lists every change, then makes them. It is safe to run again.

Students get `vmbr1` only, the bridge behind their own firewall. They get nothing on `vmbr0`.
A VM that is already on `vmbr0` stays there until you move its card to `vmbr1` with tag `10` (inside),
`50` (DMZ) or `100` (outside the firewall).

## 4. Network: the management port

Needs Proxmox VE 8.0 or newer (that's when Proxmox started checking who may use which bridge and VLAN).
Check with `pveversion`.

The server's card into the student switch carries two networks:

- **Management** (10.10.35.x), VLAN 35, untagged (native on the switch port). The Proxmox host's own address. Students never get this.
- **VLAN `15`** (10.12.12.x), tagged. The firewalls are managed from this network. Student VMs used to go
  here. They don't any more: it skips the team's firewall.

The switch side is `network/devices/student-switch/`. Do the cutover in the order in its README.

### 4a. Make vmbr0 VLAN-aware

Datacenter → the node → System → Network → `vmbr0` → Edit → tick **VLAN aware** → OK. Or edit
`/etc/network/interfaces` to match [`config/interfaces.example`](config/interfaces.example) (the
`bridge-vids` line is only in the file). Then **Apply Configuration** (same as `ifreload -a`).

The host's own address doesn't change. Check the web page still loads.

### 4b. Students get nothing on vmbr0

Proxmox treats each plain bridge as a "local network" and checks the `SDN.Use` permission on it.
**Lock down** (step 3) takes away every student permission on `vmbr0`, tag 15 included, and gives them `vmbr1`.

To check one student by hand, in the Shell as root. With one login on, the account ends in `@forgerange`,
otherwise in `@pve`. The first must show nothing, the second must show `SDN.Use`:

```
pveum user permissions <student>@pve --path /sdn/zones/localnetwork/vmbr0/15
pveum user permissions <student>@pve --path /sdn/zones/localnetwork/vmbr1
```

### 4c. Test it as a student

1. Make a VM with its card on `vmbr1`, VLAN tag `10`. It saves.
2. Change the card to `vmbr0`, with no tag and then with tag `15`. Saving must fail both times.

If 2 saves, run **Check permissions** again: a broader permission is still there.
