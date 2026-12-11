# Team routers (Cisco 2811)

A team router sits between the edge and a seat Firepower:

```
CORE --- EDGE-1 / EDGE-2 --- RT-<seat> --- Firepower (outside, Eth1/1) --- team inside / DMZ / Proxmox
          (the backbone)      (the ISP)      (the company)
```

The team owns it only late in the year. Until then it belongs to the instructor and students can't log in.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the configs. Dire Wolf Security.

> Not certified network advice. Test on your own gear and build at your own risk.

## What changes and what doesn't

- **The Firepower doesn't change.** It keeps `192.168.<seat>.1` (or whatever it has) and its gateway `192.168.<seat>.254`.
  That .254 is now the team router instead of the edge.
- **The seat network doesn't change.** `192.168.<seat>.0/24` stays, so the registry, GeoIP, whois, reverse DNS and every lab still work.
- **The core doesn't change.** It learns the seat network from the edge by OSPF, the same as before.
- **The edge changes a little**, for that seat only: the seat VLAN interface becomes the ISP end of a /30, and a static
  route sends the seat network to the router. The switch port stays the same. See `EDGE-seat-to-router.txt`.

## Which networks get one (this classroom)

Eight 2811s: one for the instructor pod and seven team routers, enough for a full class of 25 in teams of 4.
Team routers go in front of these outside networks, four on EDGE-1 (the bigger side of the room) and three on EDGE-2:

| Router | Outside network | Uplink |
|---|---|---|
| RT-101, RT-103, RT-105, RT-107 | 192.168.101 / 103 / 105 / 107 | EDGE-1 Fa1/1, Fa1/3, Fa1/5, Fa1/7 |
| RT-201, RT-203, RT-205 | 192.168.201 / 203 / 205 | EDGE-2 Fa1/1, Fa1/3, Fa1/5 |
| RT-114 (instructor pod) | 192.168.114 | CORE Fa1/0/46 |

They are cabled and built from day 1, so the edges never change during the year. When pairs merge into teams, each
team keeps a company on one of these networks, so nothing is recabled.

## Ready-to-paste files (this classroom)

| File | What |
|---|---|
| `routers/RT-101.txt` ... `routers/RT-205.txt`, `routers/RT-114.txt` | One starting config per router, addresses filled in. Only the secrets and the instructor laptop are left to fill. |
| `../edge-1/CHANGE-team-routers.txt` | EDGE-1: Part A once, then one block per network (101, 103, 105, 107), then the 114 move |
| `../edge-2/CHANGE-team-routers.txt` | EDGE-2: Part A once, then one block per network (201, 203, 205) |
| `../core/CHANGE-instructor-router.txt` | CORE: VLAN 350, Fa1/0/46 and the route for 192.168.114.0/24 |

`EDGE-1.txt`, `EDGE-2.txt` and `CORE.txt` already show the finished state, for a rebuild from scratch.
Do one network at a time: build its router, paste its edge block, cable it, `clear arp outside` on the Firepower.

## Addresses

Every team router gets a /30 "ISP link" with the seat number in it.

| | Network | Edge (or core) end | Router Fa0/0 | Router Fa0/1 |
|---|---|---|---|---|
| Rule | `172.31.<seat>.0/30` | `.1` | `.2` | `192.168.<seat>.254/24` |
| Seat 105 (EDGE-1) | `172.31.105.0/30` | `172.31.105.1` | `172.31.105.2` | `192.168.105.254` |
| Seat 204 (EDGE-2) | `172.31.204.0/30` | `172.31.204.1` | `172.31.204.2` | `192.168.204.254` |
| Seat 114, instructor (CORE) | `172.31.114.0/30` | `172.31.114.1` (core VLAN 350) | `172.31.114.2` | `192.168.114.254` |

Why 172.31: nothing else on the range uses it, and the boxes on WHITECELL (Oxidized, ForgeRange) already route
`172.16.0.0/12` through the core, so they reach every team router with no new routes. The registry lists
`172.31.96.0/19` and `172.31.192.0/19` (all row 1 and row 2 seats) as Granite Backbone, so traceroute hops get a name.

## Why static routes, not OSPF

If a team router spoke OSPF with the edge, a team that owns its router could advertise GREY, WHITECELL or a default
route and pull the whole range's traffic toward itself. With static routes on the edge, the worst a team can do is
break its own company. (OSPF with authentication and route filters can be a later lesson, with the edge accepting
only that seat's /24.)

## Build one router

On the console (9600 8N1), on a router with no config:

1. `enable`, `erase startup-config`, `reload` (say no to saving). Skip the setup dialog.
2. Fill the placeholders in `RT-SEAT.txt` (seat, secrets, instructor laptop). Paste it in `configure terminal`.
3. `crypto key generate rsa modulus 2048`, then `write memory`.
4. Check: `show ip interface brief` (Fa0/0 and Fa0/1 up once cabled), `show ip route` (default via `172.31.<seat>.1`).
5. From the Kali desktop: `ssh dwadmin@172.31.<seat>.2` (same old-crypto options as the edges).
6. Add it to Oxidized (below) and wait for its first backup.
7. **Only after the backup is there:** `configure terminal`, `no service password-recovery`, `end`, `write memory`.
   From now on, breaking in from the console erases the config instead of exposing it. You restore it from Oxidized.

Then the edge side for that seat: `EDGE-seat-to-router.txt` (part A once per edge, part B per seat). For the
instructor pod (seat 114) use `CORE-instructor-router.txt` instead.

After recabling, on the Firepower: `clear arp outside`. An ASA can remember the old .254 for up to 4 hours.

## Keeping students out

- Only `dwadmin` exists, with secrets from your password manager.
- SSH only from WHITECELL, GREY and the instructor laptop (`MGMT-ONLY`). No telnet, no web server.
- Console needs a login. The aux port is off.
- `no service password-recovery` (step 7): a student with a console cable can't recover the password without wiping the router.
- Oxidized backs it up every run. A failed backup or a config change you didn't make is your alarm.

## Unlock day (the team gets its router)

Do it at the console, not with rangeplay, because rangeplay logs every command it sends, passwords included.

```
configure terminal
 username <team-user> privilege 15 secret <team password>
 ip access-list standard MGMT-ONLY
  remark team <team> may manage its router from its seat network
  permit 192.168.<seat>.0 0.0.0.255
end
write memory
```

The team reaches it from inside its company: the Firepower PATs inside traffic to its outside address, which is on
`192.168.<seat>.0/24`.

Rules for the team (put them in the rules of engagement): **leave `dwadmin` and the WHITECELL line alone**, and no
OSPF or other routing protocol toward the edge. If Oxidized stops backing the router up, the instructor looks.

## Lock again / reset to zero

At the end of a semester or year, push the instructor's "zero" config back from Oxidized (or paste `RT-SEAT.txt`
again), remove the team user and the seat line from `MGMT-ONLY`, then `write memory`.

## Moving a router to a different seat

1. Old seat: paste the "Undo" lines from `EDGE-seat-to-router.txt`, plug the Firepower straight into the edge port.
2. Router: paste `RT-SEAT.txt` with the new seat number.
3. New seat: part B of `EDGE-seat-to-router.txt`, then recable and `clear arp outside` on the Firepower.
4. Rename the router in Oxidized and the inventory.

## Oxidized, rangeplay and ForgeRange

- **Oxidized:** one line per router in `assets/white/oxidized/devices.csv`, group `teamrouter`
  (`rt-105,172.31.105.2,ios,teamrouter`). They use the same login as the edges unless you give the group its own
  (`install.sh --login teamrouter`). Uncomment a line only when that router is cabled and built, or the backup shows red.
- **rangeplay:** nothing to change. A name ending in the seat number (`rt-105`) puts the router in `seat_105`, so it
  joins that seat's team from `teams.csv`, and it is in the `teamrouter` group. `sudo rangeplay show rt-105 "show ip route"`.
- **ForgeRange:** add each router to the range inventory (kind router, zone seat, the seat network) and tick it for the team.

## Troubleshooting

| What you see | Check |
|---|---|
| Firepower can't reach anything | `clear arp outside` on the Firepower. On the router: `show ip interface brief`, `ping 172.31.<seat>.1`. |
| Router pings the edge but not GREY | On the edge: `show ip route 192.168.<seat>.0` must say `S ... via 172.31.<seat>.2`. On the core: `show ip route 192.168.<seat>.0` must say `O E2`. If not, part A wasn't pasted on that edge. |
| Core has a `C` or `O` route for the seat via the edge's old address | Part B wasn't pasted, or the seat VLAN interface still has `192.168.<seat>.254`. |
| Oxidized can't reach the router | From Kali: `ping 172.31.<seat>.2`. The core must have `O 172.31.<seat>.0/30` (part A's `network 172.31...` line). |
| Seat 114 unreachable | EDGE-1 `Vlan114` must be shut, and the core must have the static route in `CORE-instructor-router.txt`. |
