# White cell assets

White assets run and score the exercise. They live on VLAN 120 (WHITECELL, 172.16.12.0/24) and are off-limits to both teams.
One folder per asset; see `..\README.md` for the layout.

ForgeRange code is not kept here. It is written by Tim alone and lives in its own repo.
This folder holds only how the range deploys and connects to it.

Expected here:

- ForgeRange scoring host (.20) and database (.21): deployment notes only
- Syslog collector (.30, `syslog.lab`): `syslog\`. Script written and tested on a test machine, not built on the range yet. DNS query logs from the grey cell come later.
- Config backups (.50, Oxidized, no `.lab` name): `oxidized\`. Two network cards (building infrastructure network + WHITECELL).
  Backs up CORE and both EDGEs (and Firepowers), with a token API for ForgeRange. Tested on a test machine only.
- Config changes (`ansible\`), on the same server as Oxidized: Ansible + `rangeplay`. Changes CORE, the EDGEs and
  the seat Firepowers from playbooks, by device, seat or team; uses Oxidized's device list and logins.
  Tested on a test machine only.
- Monitoring and exercise-control tools
- Practice lab servers (`practice-proxmox\`): gets each Proxmox server that runs ForgeRange Practice labs ready
  (pool, private lab bridges, ForgeRange's user and token). Tested on a test machine only.
- Service checker (.60, proposed, `checker\`): scores every team's services in rounds at four levels (ping, handshake,
  health, integrity), Nagios-style plugins + JSON check files, API for ForgeRange, inside-check agent per team.
  Tested with fake servers only, not built on the range yet.
- Range sensor (.70, `range-sensor\`): Suricata, traffic counts and a rolling capture on a SPAN copy of the core's
  edge uplinks, with an API for ForgeRange's event timeline. Tested with real Suricata in network namespaces, not
  built on the range yet.
- Grey core check (`core-check\`): a status board run from the Kali desktop that checks every core grey asset from the outside.

No asset list has been agreed yet.
