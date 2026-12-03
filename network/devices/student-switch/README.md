# student-switch

The student switches: three Catalyst 2960s. Each team's Proxmox server plugs into one of them.

These used to be left out of this repo. They are part of the range now, so their configs belong here.
**The full configs are not in yet.** Paste each switch's `show running-config` (passwords and hashes removed)
into `SW-1.txt`, `SW-2.txt`, `SW-3.txt` when we have them.

| File | What |
|---|---|
| [`TRUNK-PORT.txt`](TRUNK-PORT.txt) | The port to a team Proxmox server: management untagged, student VMs tagged. |

## Why the port is a trunk now

Before: each Proxmox port was an access port on the management network, locked with port security
(a small MAC limit, `violation shutdown`). A student made a VM on `vmbr0`, the switch saw a new MAC address,
and shut the port. The whole server dropped off the network, including its management page.

Now: the port carries two VLANs.

| VLAN | Network | On the wire | Who uses it |
|---|---|---|---|
| `<MGMT_VLAN>` | Proxmox management (10.10.35.0/24) | untagged (native) | the Proxmox host only |
| `<STUDENT_VLAN>` | student VMs (10.12.12.0/24, internet) | tagged | student VMs, tag set on the VM's network card |

Three locks stop a student VM from landing on the management network. Any one of them is enough; we use all three.

1. **Proxmox permissions.** Students may only use `vmbr0` with the student VLAN tag. A VM card with no tag,
   or any other tag, is refused when they save it. (See `assets/blue/team-proxmox/`, step 4.)
2. **The Proxmox bridge.** `bridge-vids` lets only the student VLAN out of the server tagged.
3. **The switch.** Port security allows 2 MAC addresses on the management VLAN. A third is dropped and
   logged, and the port stays up (`violation restrict`).

> Why is management the untagged one? The usual rule is "native VLAN = a parked, unused VLAN" (the core does that,
> VLAN 999). Here, management untagged means the host's address doesn't move, and the cutover can't strand the
> server. Lock 1 is what keeps students off it. A later step can move management to a tagged VLAN too.

## Cut over one server (safe order)

Do one team at a time. Work **from a machine that is not behind the port you are changing** (or the switch
console). Have a keyboard and monitor ready for the Proxmox server, in case.

1. **Save what's there.** On the switch: `show running-config interface <PORT>` and `show vlan brief`.
   On Proxmox (Shell): `cp /etc/network/interfaces /root/interfaces.before-trunk`.
2. **Proxmox first.** Make `vmbr0` VLAN-aware (`assets/blue/team-proxmox/config/interfaces.example`), then
   `ifreload -a`. The port is still an access port, so management stays up. Check the web page still loads.
3. **Safety net on the switch** (only if no class is running, because it reboots the whole switch):
   `reload in 10`. If you lock yourself out, the switch goes back to its saved config in 10 minutes.
4. **Switch port.** `configure terminal`, paste the filled `TRUNK-PORT.txt` lines for that port.
5. **Check.** From your machine, ping the Proxmox address and open its web page.
   On the switch: `show interfaces <PORT> trunk` (native = `<MGMT_VLAN>`, allowed = both VLANs) and
   `show port-security interface <PORT>` (status `Secure-up`).
   Newer 2960 software (IOS 15.2+) may want `spanning-tree portfast edge trunk` instead of `spanning-tree portfast trunk`.
6. **Keep it.** `reload cancel`, then `copy running-config startup-config`.
7. **Test a VM.** Make a VM with its network card on `vmbr0`, VLAN tag `<STUDENT_VLAN>`. It should get a
   10.12.12.x address and reach the internet.

**If it goes wrong:** on the switch, put the old port lines back (from step 1). On Proxmox (keyboard and monitor),
`cp /root/interfaces.before-trunk /etc/network/interfaces` and `ifreload -a`.
