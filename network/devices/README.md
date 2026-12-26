# devices

The real Cisco gear in the classroom range, as built, cleaned up and ready to load again.

`gencfg.py` (one folder up) builds configs for a range of any size. These files are the other half:
the exact configs running on our boxes today. Use them to rebuild our range, or as a worked example
for your own.

| Folder | Device | Job |
|---|---|---|
| [`core/`](core/) | Catalyst 3750v2-48PS (48-port layer 3 switch) | The middle of the range. Gateway for every shared network, DHCP for the city, the one cable to the outside world. |
| [`edge-1/`](edge-1/) | Cisco 2811 + NM-16ESW (16-port switch module) | Seat row 1: firewalls 1-01 to 1-15 (192.168.101-115). |
| [`edge-2/`](edge-2/) | Cisco 2811 + NM-16ESW | Seat row 2: firewalls 2-01 to 2-15 (192.168.201-215). |
| [`student-switch/`](student-switch/) | Catalyst 2960 (three of them) | Team Proxmox servers: management and student VM networks. Configs as of 2026-12-03 and the Proxmox port fix. |
| [`team-router/`](team-router/) | Cisco 2811 (8 of them) | Team routers between the edge and a seat Firepower (`172.31.<seat>.0/30` ISP links), locked until the team tier. Instructor pod RT-114 on the core. |


## How it fits together

```
                 outside gateway (192.168.33.1)
                          |
                 red cable, Fa1/0/30, VLAN 330
                          |
   GREY, WHITE, RED --- CORE --- Fa1/0/45 trunk --- Proxmox host (grey/white VMs)
   TARGETS, CITY          |
             Fa1/0/47     |     Fa1/0/48
            VLAN 310      |     VLAN 320
                |                   |
             EDGE-1              EDGE-2
          seats 101-115       seats 201-215
```

## Address plan

Every shared network's gateway is `.254` on the core.

| VLAN | Name | Network | Gateway | What lives there |
|---|---|---|---|---|
| 110 | GREY | 172.16.11.0/24 | CORE .254 | The range's own internet: DNS .10, NTP .123, MQTT .83 (planned) |
| 120 | WHITECELL | 172.16.12.0/24 | CORE .254 | Scoring .20, syslog .30. Guarded by `WHITE-PROTECT`. |
| 130 | REDCELL | 172.16.13.0/24 | CORE .254 | Attackers |
| 310 | TRANSIT-1 | 192.168.31.0/24 | CORE .254, EDGE-1 .1 | Core to EDGE-1 |
| 320 | TRANSIT-2 | 192.168.32.0/24 | CORE .254, EDGE-2 .1 | Core to EDGE-2 |
| 330 | UPLINK | 192.168.33.0/24 | CORE .254, outside gateway .1 | The one way out |
| 340 | CITY | 192.168.34.0/24 | CORE .254 | Cyber City tiles. DHCP .100-.150. |
| 410 | TARGETS-A | 192.168.200.0/24 | CORE .254 | Physical targets |
| 420 | TARGETS-B | 192.168.220.0/24 | CORE .254 | Target VMs on the Proxmox host (trunk only, no access ports) |
| 999 | PARKED | none | none | Unused ports and the trunk's native VLAN |
| 101-115 | SEAT-1-01 ... | 192.168.101.0/24 ... 192.168.115.0/24 | EDGE-1 .254 | Seat row 1 firewall outside networks (VLANs local to EDGE-1). 1-14 is the instructor demo pod, 1-15 spare. |
| 201-215 | SEAT-2-01 ... | 192.168.201.0/24 ... 192.168.215.0/24 | EDGE-2 .254 | Seat row 2 firewall outside networks (VLANs local to EDGE-2). 2-13 to 2-15 spare. |

Seat VLANs live only on their edge router. The core learns the seat networks from the edges over OSPF.

## Load a device

1. Copy the config to your computer and rename it, for example `CORE-ready.txt`. Never commit the filled copy.
2. Open it in Notepad. Use Replace to fill in:
   - `<ENABLE_SECRET>`: the enable password.
   - `<ADMIN_SECRET>`: the password for the local `admin` user.
   - `<INSTRUCTOR_IP>`: your computer's address. It is allowed to SSH to the gear.

   At least 8 characters. No spaces, `?` or quotes. Use different passwords from any other network.
3. Connect the console cable. In PuTTY: serial, 9600 baud.
4. Wipe the old config: `write erase`, then `reload`. Say `no` to the setup dialog.
5. On the 2811s only: type the lines in `EDGE-n-vlan-database.txt` first.
6. `enable`, `configure terminal`, then paste the config.
7. Make the SSH key: `crypto key generate rsa modulus 2048`. SSH does not work until you do.
8. Save: `end`, then `copy running-config startup-config`.
9. Delete your filled copy.

## Can't reach the seat networks

From a grey or white machine, `ping 192.168.101.254` (or any seat network) fails. Work outward one hop at a time.
The first hop that fails is the problem.

**1. From your machine** (Kali or any Linux box on GREY or WHITECELL):

```
ip route                          # default route must be the .254 of your own network
ping -c 2 172.16.12.254           # your gateway (use 172.16.11.254 on GREY)
ping -c 2 192.168.31.1            # EDGE-1, one hop past the core (EDGE-2 is 192.168.32.1)
ping -c 2 192.168.101.254         # EDGE-1's gateway for seat 1-01
traceroute -n 192.168.101.254     # shows the last router that answered
```

**2. On the core** (`ssh core`):

```
show ip route 192.168.101.0       ! must say "via 192.168.31.1" (201-215: via 192.168.32.1). "Subnet not in table" = the core never learned it.
show ip ospf neighbor             ! two neighbors, 192.168.31.1 and 192.168.32.1, both FULL
show ip interface brief | include Vlan3
show running-config | section router
```

- Only one neighbor: look at `show interfaces status` on the core. `notconnect` on Fa1/0/47 or Fa1/0/48 means a
  cable is out or that edge is off. (In our room a student had unplugged EDGE-1.)
- No `router ospf` in the running config, or no neighbors at all: the configs may not be loaded yet, or the
  switch refused `router ospf` (some 3750 software images can't do OSPF). Use the static routes below.
- Neighbor stuck in `INIT` or `EXSTART`: check the transit VLAN on both ends (core Fa1/0/48 and EDGE-2 Fa1/0 in VLAN 320).

**3. On the edge** (`ssh edge-2` or `ssh edge-1`):

```
show ip interface brief | include Vlan   ! every seat Vlan must be up/up
show vlan-switch brief                   ! the seat VLANs must exist
show ip route 0.0.0.0                    ! default route to the core
show ip route 172.16.12.0                ! return path to WHITECELL
```

- A seat `Vlan` is `down/down`: its VLAN is missing from the VLAN database, or the firewall in that port is off or
  unplugged. The gateway only comes up when a port in its VLAN is up.

**4. The seat firewall** (Firepower running ASA code):

- The ASA answers a ping to its **outside** address, but by default it blocks everything going **in** to the
  team's network. That is the firewall doing its job, not a routing problem. Test the outside address first.
- Its outside address must be in its seat network (for example 192.168.101.1/24) and its default route must point
  at the edge: `route outside 0.0.0.0 0.0.0.0 192.168.101.254`. Check with `show interface ip brief` and `show route`.

**Static routes instead of OSPF.** If the core can't run OSPF, paste this on the core. The edges already have a
static default route to the core, so nothing changes there.

```
conf t
ip route 192.168.101.0 255.255.255.0 192.168.31.1
ip route 192.168.102.0 255.255.255.0 192.168.31.1
ip route 192.168.103.0 255.255.255.0 192.168.31.1
ip route 192.168.104.0 255.255.255.0 192.168.31.1
ip route 192.168.105.0 255.255.255.0 192.168.31.1
ip route 192.168.106.0 255.255.255.0 192.168.31.1
ip route 192.168.107.0 255.255.255.0 192.168.31.1
ip route 192.168.108.0 255.255.255.0 192.168.31.1
ip route 192.168.109.0 255.255.255.0 192.168.31.1
ip route 192.168.110.0 255.255.255.0 192.168.31.1
ip route 192.168.111.0 255.255.255.0 192.168.31.1
ip route 192.168.112.0 255.255.255.0 192.168.31.1
ip route 192.168.113.0 255.255.255.0 192.168.31.1
ip route 192.168.114.0 255.255.255.0 192.168.31.1
ip route 192.168.115.0 255.255.255.0 192.168.31.1
ip route 192.168.201.0 255.255.255.0 192.168.32.1
ip route 192.168.202.0 255.255.255.0 192.168.32.1
ip route 192.168.203.0 255.255.255.0 192.168.32.1
ip route 192.168.204.0 255.255.255.0 192.168.32.1
ip route 192.168.205.0 255.255.255.0 192.168.32.1
ip route 192.168.206.0 255.255.255.0 192.168.32.1
ip route 192.168.207.0 255.255.255.0 192.168.32.1
ip route 192.168.208.0 255.255.255.0 192.168.32.1
ip route 192.168.209.0 255.255.255.0 192.168.32.1
ip route 192.168.210.0 255.255.255.0 192.168.32.1
ip route 192.168.211.0 255.255.255.0 192.168.32.1
ip route 192.168.212.0 255.255.255.0 192.168.32.1
ip route 192.168.213.0 255.255.255.0 192.168.32.1
ip route 192.168.214.0 255.255.255.0 192.168.32.1
ip route 192.168.215.0 255.255.255.0 192.168.32.1
end
copy running-config startup-config
```

## What we fixed (and what to teach from it)

The configs on the real gear had problems. Each one is a good lesson.

| Problem | Where | Why it matters | Fix |
|---|---|---|---|
| A `password 7` login | CORE | Type 7 is not encryption. Free websites turn it back into the password in a second. | `secret` for every login |
| `secret 5` (MD5) hashes | CORE | MD5 hashes crack fast with a GPU. They are safe only if nobody sees them. We shared them in a log. | New passwords, and keep configs private. This IOS can't do stronger hashes; newer IOS can (`algorithm-type scrypt`). |
| No enable password, no logins | both 2811s | Anyone on the console is in charge at once. | `enable secret`, a local user, `login local` |
| `login` on vty with no password | both 2811s | Telnet is refused, so it looks safe. Add one password later and telnet is wide open. | `login local`, `transport input ssh`, and an access list |
| `ip source-route` | both 2811s | Lets a sender choose the path through your network. Old trick to get around filters. | `no ip source-route` |
| `ip http server` | 2811 (EDGE-2) | A web login page, in plain text, nobody needs. | `no ip http server` |
| `vstack` (Smart Install) | CORE | Smart Install lets anyone on the network rewrite the switch's config with no password (CVE-2018-0171). | `no vstack` |
| Wrong port descriptions | EDGE-1, CORE | EDGE-1 said it plugged into Fa1/0/48. It is on Fa1/0/47. Bad labels waste hours in an outage. | Descriptions match the cables |
| Edges did not talk to the core | both 2811s | They had a default route out, but the core had no route back to the seat networks. | OSPF on the transit VLAN |
| No time source | all | Logs from three boxes with three clocks can't be lined up. | `ntp server 172.16.11.123` (the grey NTP Pi) |

**If your own gear's configs were ever shared** (a log, a screenshot, a forum post), change every password on it,
even the hashed ones.

## Modes

The core carries the red-team access lists but does not apply them. To switch modes, use the files that
`gencfg.py` writes to `out/cisco/modes/` with `cisco_core_edge = yes`, or type the same lines:

- **CLOSED**: `interface Fa1/0/30`, `shutdown`. Also pull the red cable.
- **RED TEAM**: `interface Vlan330`, `ip access-group UPLINK-IN-REDTEAM in`, `ip access-group UPLINK-OUT-REDTEAM out`.
- **BUILD** (normal): undo either one.
