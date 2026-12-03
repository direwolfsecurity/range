# team-proxmox

Each team has its own physical Proxmox VE server. Students build their VMs on it.
This page is the running list of how we build and lock down those servers, in order.
Add a step every time we do something to all of them.

The real addresses (management IPs, which team has which server) are in the private inventory, not here.

| Step | What | Status |
|---|---|---|
| 1 | Build the server | to write |
| 2 | Student group and users | to write |
| 3 | Lock down the server | to write |
| 4 | Network: management + student VMs on one port | written (below) |
| ... | (more to come) | |

## 1. Build the server

To write: Proxmox VE install, hostname, address on the management network, updates, time
(`172.16.11.123`, the range NTP), storage.

## 2. Student group and users

To write: the `students` group (or one group per team), users, the role on `/vms` or a pool.

## 3. Lock down the server

To write.

## 4. Network: management + student VMs on one port

Needs Proxmox VE 8.0 or newer (that's when Proxmox started checking who may use which bridge and VLAN).
Check with `pveversion`.

The server's card into the student switch carries two networks:

- **Management** (10.10.35.x), untagged. The Proxmox host's own address. Students never get this.
- **Student VMs** (10.12.12.x, internet), VLAN `<STUDENT_VLAN>`, tagged. Every student VM goes here.

The switch side is `network/devices/student-switch/`. Do the cutover in the order in its README.

### 4a. Make vmbr0 VLAN-aware

Datacenter → the node → System → Network → `vmbr0` → Edit → tick **VLAN aware** → OK. Or edit
`/etc/network/interfaces` to match [`config/interfaces.example`](config/interfaces.example) (the
`bridge-vids` line is only in the file). Then **Apply Configuration** (same as `ifreload -a`).

The host's own address doesn't change. Check the web page still loads.

### 4b. Students may only use the student VLAN

Proxmox treats each plain bridge as a "local network" and checks the `SDN.Use` permission on it:

| Permission path | Lets the user |
|---|---|
| `/sdn/zones/localnetwork/vmbr0` (no propagate) | put a VM card on `vmbr0` with **no** tag. On our port that is the management network. |
| `/sdn/zones/localnetwork/vmbr0` with propagate | any tag, or no tag. Too much. |
| `/sdn/zones/localnetwork/vmbr0/<STUDENT_VLAN>` | `vmbr0` with tag `<STUDENT_VLAN>` only. **This is the one students get.** |

In the Shell (as root), with your student group's name:

```
pveum acl modify /sdn/zones/localnetwork/vmbr0/<STUDENT_VLAN> --groups students --roles PVESDNUser --propagate 0
```

Then make sure nothing else gives them more. List every permission:

```
pveum acl list
```

Remove any line that gives the student group a role containing `SDN.Use` on `/`, `/sdn`, `/sdn/zones`,
`/sdn/zones/localnetwork` or `/sdn/zones/localnetwork/vmbr0` with propagate (for example `PVEAdmin` on `/`).
Their VM roles on `/vms/...` or a pool stay.

Check one student's real permissions on the bridge (should show nothing) and on the VLAN (should show `SDN.Use`):

```
pveum user permissions <student>@pve --path /sdn/zones/localnetwork/vmbr0
pveum user permissions <student>@pve --path /sdn/zones/localnetwork/vmbr0/<STUDENT_VLAN>
```

### 4c. Test it as a student

Log in as a test student:

1. Make a VM with its card on `vmbr0`, VLAN tag `<STUDENT_VLAN>`. It saves. The VM gets a 10.12.12.x address
   and reaches the internet.
2. Change the card to no VLAN tag. Saving must fail with a permission error.
3. Try the management VLAN number as the tag. Saving must fail.

If 2 or 3 saves, a broader permission is still there (go back to `pveum acl list`).

Tell students: **always set the VLAN tag** on a VM's network card. A permission error when saving a VM
usually means the tag is empty.
