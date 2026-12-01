# EDGE-2: Cisco 2811 + NM-16ESW

Edge router for seat row 2: seat firewalls 2-01 to 2-15 (networks 192.168.201-215.0/24).
Configs: [`EDGE-2-vlan-database.txt`](EDGE-2-vlan-database.txt) (type first), then [`EDGE-2.txt`](EDGE-2.txt).
How to load them: [../README.md](../README.md#load-a-device).

Each seat has its own hardware firewall (a Firepower running ASA code). The firewall's outside port (Eth1/1)
plugs into one port on this router's switch module. That port is the seat's own VLAN and network, with this
router as the gateway (`.254`). The router tells the core about every seat network over OSPF.

Seat VLANs live only on this router. Fa1/0 is an access port, so no VLAN tags cross to the core.
Seat 2-10 uses 192.168.210.0/24, so TARGETS-B on the core moved to 192.168.220.0/24.

## Why a VLAN database file

The NM-16ESW switch module is older than the `vlan` command in config mode. It keeps VLANs in
`flash:vlan.dat`, outside the config. Type the VLAN database lines at the `EDGE-2#` prompt first. If you skip it,
`switchport access vlan` fails and the `Vlan` interfaces stay down.

## Ports

| Port | VLAN | Used for |
|---|---|---|
| Fa1/0 | 320 TRANSIT-2 | Uplink to CORE Fa1/0/48 |
| Fa1/1 | 201 | Seat 2-01 firewall, outside port (active) |
| Fa1/2 | 202 | Seat 2-02 firewall, outside port (active) |
| Fa1/3 | 203 | Seat 2-03 firewall, outside port (active) |
| Fa1/4 | 204 | Seat 2-04 firewall, outside port (active) |
| Fa1/5 | 205 | Seat 2-05 firewall, outside port (active) |
| Fa1/6 | 206 | Seat 2-06 firewall, outside port (active) |
| Fa1/7 | 207 | Seat 2-07 firewall, outside port (active) |
| Fa1/8 | 208 | Seat 2-08 firewall, outside port (active) |
| Fa1/9 | 209 | Seat 2-09 firewall, outside port (active) |
| Fa1/10 | 210 | Seat 2-10 firewall, outside port (active) |
| Fa1/11 | 211 | Seat 2-11 firewall, outside port (active) |
| Fa1/12 | 212 | Seat 2-12 firewall, outside port (active) |
| Fa1/13 | 213 | Seat 2-13 firewall, outside port (spare, no seat, port shut) |
| Fa1/14 | 214 | Seat 2-14 firewall, outside port (spare, no seat, port shut) |
| Fa1/15 | 215 | Seat 2-15 firewall, outside port (spare, no seat, port shut) |
| Fa0/0, Fa0/1 | routed | spare for router labs, shut |

## Addresses

| Network | VLAN | This router | Seat firewall outside |
|---|---|---|---|
| 192.168.32.0/24 TRANSIT-2 | 320 | 192.168.32.1 (the core is 192.168.32.254) | |
| 192.168.201.0/24 | 201 | 192.168.201.254 | for example 192.168.201.1 |
| 192.168.202.0/24 | 202 | 192.168.202.254 | for example 192.168.202.1 |
| 192.168.203.0/24 | 203 | 192.168.203.254 | for example 192.168.203.1 |
| 192.168.204.0/24 | 204 | 192.168.204.254 | for example 192.168.204.1 |
| 192.168.205.0/24 | 205 | 192.168.205.254 | for example 192.168.205.1 |
| 192.168.206.0/24 | 206 | 192.168.206.254 | for example 192.168.206.1 |
| 192.168.207.0/24 | 207 | 192.168.207.254 | for example 192.168.207.1 |
| 192.168.208.0/24 | 208 | 192.168.208.254 | for example 192.168.208.1 |
| 192.168.209.0/24 | 209 | 192.168.209.254 | for example 192.168.209.1 |
| 192.168.210.0/24 | 210 | 192.168.210.254 | for example 192.168.210.1 |
| 192.168.211.0/24 | 211 | 192.168.211.254 | for example 192.168.211.1 |
| 192.168.212.0/24 | 212 | 192.168.212.254 | for example 192.168.212.1 |
| 192.168.213.0/24 | 213 | 192.168.213.254 | for example 192.168.213.1 |
| 192.168.214.0/24 | 214 | 192.168.214.254 | for example 192.168.214.1 |
| 192.168.215.0/24 | 215 | 192.168.215.254 | for example 192.168.215.1 |

Default route: 192.168.32.254 (the core). Every seat firewall's default route points at its `.254` here.

## SSH

`ssh admin@192.168.32.1` (the user name you set). The `MGMT-ONLY` list allows the instructor laptop, WHITECELL
(172.16.12.0/24) and GREY (172.16.11.0/24). Modern OpenSSH needs the old-crypto options; see
[../README.md](../README.md).

## Placeholders

`<ENABLE_SECRET>`, `<ADMIN_SECRET>`, `<INSTRUCTOR_IP>`: same as the core. See [../README.md](../README.md#load-a-device).

## Check it

```
show vlan-switch brief         ! the NM-16ESW's own VLAN list
show ip interface brief        ! a seat Vlan is up only while its firewall is plugged in and on
show ip ospf neighbor          ! the core, FULL
show ip route                  ! S* 0.0.0.0/0 to the core, O routes for 172.16.11/12/13
```
