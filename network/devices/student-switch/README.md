# student-switch

The student switches: three Catalyst 2960s. Each team's Proxmox server plugs into one of them.

These used to be left out of this repo. They are part of the range now.

| File | What |
|---|---|
| [`SW-1.txt`](SW-1.txt), [`SW-2.txt`](SW-2.txt), [`SW-3.txt`](SW-3.txt) | The configs as read on 2026-12-03, before the change below. Secrets and addresses are placeholders. |
| [`CHANGE-trunk-ports.txt`](CHANGE-trunk-ports.txt) | The fix for the Proxmox ports (paste on all three). |

| Switch | Model | PoE |
|---|---|---|
| DW-STU-SW1 | Catalyst 2960X-24PS-L | yes |
| DW-STU-SW2 | Catalyst 2960X-24PS-L | yes |
| DW-STU-SW3 | Catalyst 2960X-24TS-L | no |

## Ports (same on all three)

| Ports | Mode | VLANs | For |
|---|---|---|---|
| Gi1/0/1 | trunk | 15, 35 (native 15) | uplink |
| Gi1/0/2 - 12 | access | 15 | student network (10.12.12.x) |
| Gi1/0/13 - 24 | trunk ("Infra-trunk") | 35 native (untagged), 15 tagged | team Proxmox servers. Every port on this side is a Proxmox server for now. |

| VLAN | Network | On a Proxmox port | Who uses it |
|---|---|---|---|
| 35 | Proxmox management (10.10.35.0/24) | untagged (native) | the Proxmox host only (port security: 1 MAC) |
| 15 | student network (10.12.12.0/24, internet) | tagged | managing the team firewalls. Student VMs no longer go here (see below) |

## What broke, and the fix

The Proxmox ports were already two-VLAN trunks. The problem was the port security violation mode, left at
the default `shutdown`. A student made a VM on `vmbr0`. The bridge was not VLAN-aware, so the VM's traffic left
untagged and landed on VLAN 35, the management network. That was a second MAC on VLAN 35 (the limit is 1), so
the switch shut the whole port, management included.

Three locks now keep student VMs off VLAN 35. Any one is enough; we use all three.

1. **Proxmox permissions.** Students may not use `vmbr0` at all, with or without a tag. Their VMs go on
   `vmbr1`, behind the team's own firewall (`assets/blue/team-proxmox/`, step 3).
2. **The Proxmox bridge.** `vmbr0` is VLAN-aware and only lets VLAN 15 out tagged.
3. **The switch.** Still 1 MAC on VLAN 35, but `violation restrict`: extra MACs are dropped and logged, and the
   port stays up.

Also on SW1 and SW2: `power inline never` on the Proxmox ports. SW2 was cycling power on Gi1/0/21 and Gi1/0/23
("Power Device detected: Cisco PD", then "PD removed", every few seconds). The switch's old Cisco phone detection
can mistake a server's network card for a phone. Servers don't need power from the switch.

## Do the change (safe order)

1. **Switches first.** On each switch (console or SSH), paste [`CHANGE-trunk-ports.txt`](CHANGE-trunk-ports.txt).
   It only loosens what happens on a violation, so nothing goes down. Bring back err-disabled ports as the file says.
2. **Each Proxmox server**, one at a time: make `vmbr0` VLAN-aware (`assets/blue/team-proxmox/`, step 4a).
   Management stays untagged, so the address doesn't move. Expect a blip of a second or two.
3. **Move any student VM already on `vmbr0` to `vmbr1`**, with tag 10, 50 or 100. With a VLAN-aware bridge, an
   untagged VM on `vmbr0` is on the management VLAN.
4. **Lock down** the server from ForgeRange (step 3), then the student test (step 4c).

If the Proxmox host ever loses its network after a VM got on VLAN 35 first, free the slot on the switch:
`clear port-security dynamic interface GigabitEthernet1/0/<N>`.

## Seen in the configs, not changed yet

- **The switches' own address is on the student network** (`interface Vlan15`). SSH is limited by the `MGMT`
  access list, so students can't log in, but they can reach the switch. Later: move it to VLAN 35.
- **SW3 has no `no vstack`.** Smart Install lets anyone on the network rewrite a switch's config with no password
  (CVE-2018-0171). Add `no vstack` (SW1 and SW2 have it).
- **Time.** Only SW2 has an NTP server (`pool.ntp.org`), and SW3's clock says 2002. Logs from the three can't be
  lined up. Point all three at one time source.
- **Spanning tree mode differs:** SW3 runs `rapid-pvst`, SW1 and SW2 run `pvst`. It works, but pick one.
