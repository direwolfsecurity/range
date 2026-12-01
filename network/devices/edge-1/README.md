# EDGE-1: Cisco 2811 + NM-16ESW

Edge router for seat row 1: seat firewalls 1-01 to 1-15 (networks 192.168.101-115.0/24).
Configs: [`EDGE-1-vlan-database.txt`](EDGE-1-vlan-database.txt) (type first), then [`EDGE-1.txt`](EDGE-1.txt).
How to load them: [../README.md](../README.md#load-a-device).

Each seat has its own hardware firewall (a Firepower running ASA code). The firewall's outside port (Eth1/1)
plugs into one port on this router's switch module. That port is the seat's own VLAN and network, with this
router as the gateway (`.254`). The router tells the core about every seat network over OSPF.

Seat VLANs live only on this router. Fa1/0 is an access port, so no VLAN tags cross to the core.
That is why seat VLAN 110 here does not clash with the core's GREY VLAN 110.

## Why a VLAN database file

The NM-16ESW switch module is older than the `vlan` command in config mode. It keeps VLANs in
`flash:vlan.dat`, outside the config. Type the VLAN database lines at the `EDGE-1#` prompt first. If you skip it,
`switchport access vlan` fails and the `Vlan` interfaces stay down.

## Ports

| Port | VLAN | Used for |
|---|---|---|
| Fa1/0 | 310 TRANSIT-1 | Uplink to CORE Fa1/0/47 |
| Fa1/1 | 101 | Seat 1-01 firewall, outside port (active) |
| Fa1/2 | 102 | Seat 1-02 firewall, outside port (active) |
| Fa1/3 | 103 | Seat 1-03 firewall, outside port (active) |
| Fa1/4 | 104 | Seat 1-04 firewall, outside port (active) |
| Fa1/5 | 105 | Seat 1-05 firewall, outside port (active) |
| Fa1/6 | 106 | Seat 1-06 firewall, outside port (active) |
| Fa1/7 | 107 | Seat 1-07 firewall, outside port (active) |
| Fa1/8 | 108 | Seat 1-08 firewall, outside port (active) |
| Fa1/9 | 109 | Seat 1-09 firewall, outside port (active) |
| Fa1/10 | 110 | Seat 1-10 firewall, outside port (active) |
| Fa1/11 | 111 | Seat 1-11 firewall, outside port (active) |
| Fa1/12 | 112 | Seat 1-12 firewall, outside port (active) |
| Fa1/13 | 113 | Seat 1-13 firewall, outside port (active) |
| Fa1/14 | 114 | Seat 1-14 firewall, outside port (instructor demo pod) |
| Fa1/15 | 115 | Seat 1-15 firewall, outside port (spare, no seat, port shut) |
| Fa0/0, Fa0/1 | routed | spare for router labs, shut |

## Addresses

| Network | VLAN | This router | Seat firewall outside |
|---|---|---|---|
| 192.168.31.0/24 TRANSIT-1 | 310 | 192.168.31.1 (the core is 192.168.31.254) | |
| 192.168.101.0/24 | 101 | 192.168.101.254 | for example 192.168.101.1 |
| 192.168.102.0/24 | 102 | 192.168.102.254 | for example 192.168.102.1 |
| 192.168.103.0/24 | 103 | 192.168.103.254 | for example 192.168.103.1 |
| 192.168.104.0/24 | 104 | 192.168.104.254 | for example 192.168.104.1 |
| 192.168.105.0/24 | 105 | 192.168.105.254 | for example 192.168.105.1 |
| 192.168.106.0/24 | 106 | 192.168.106.254 | for example 192.168.106.1 |
| 192.168.107.0/24 | 107 | 192.168.107.254 | for example 192.168.107.1 |
| 192.168.108.0/24 | 108 | 192.168.108.254 | for example 192.168.108.1 |
| 192.168.109.0/24 | 109 | 192.168.109.254 | for example 192.168.109.1 |
| 192.168.110.0/24 | 110 | 192.168.110.254 | for example 192.168.110.1 |
| 192.168.111.0/24 | 111 | 192.168.111.254 | for example 192.168.111.1 |
| 192.168.112.0/24 | 112 | 192.168.112.254 | for example 192.168.112.1 |
| 192.168.113.0/24 | 113 | 192.168.113.254 | for example 192.168.113.1 |
| 192.168.114.0/24 | 114 | 192.168.114.254 | for example 192.168.114.1 |
| 192.168.115.0/24 | 115 | 192.168.115.254 | for example 192.168.115.1 |

Default route: 192.168.31.254 (the core). Every seat firewall's default route points at its `.254` here.

## SSH

`ssh admin@192.168.31.1` (the user name you set). The `MGMT-ONLY` list allows the instructor laptop, WHITECELL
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
