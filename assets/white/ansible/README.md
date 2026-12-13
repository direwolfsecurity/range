# Range changes (Ansible + rangeplay)

Oxidized backs up the network gear. This folder **changes** it: Ansible logs in to the 3750, the 2811s and the
seat Firepowers over SSH and makes config changes from short, readable files called playbooks. You pick the devices
by name, by group, by seat or by team, see exactly what would change first, and then do it.

- **Ansible** makes the changes. It uses the Cisco modules `cisco.ios` (3750, 2811) and `cisco.asa` (Firepowers
  running ASA code).
- **`rangeplay`** is a small wrapper for class: dry run by default, one run at a time, a log of every run, and it
  asks Oxidized to back up whatever it changed straight away.
- **No second device list and no second login.** Ansible reads the devices and the logins that Oxidized already
  has (`assets/white/oxidized`). Add a device or change a login there, once.
- **ForgeRange drives it.** ForgeRange's Range inventory is the one device list: it sends the devices and the
  teams (`teams.csv`) through the Oxidized server's API on every change, and its Admin > Range > Ansible page starts
  the same runs as `sudo rangeplay` (dry run first). See `../oxidized/docs/api.md`. `sudo rangeplay` still works
  by hand, and both write to the same run log.

It is a white cell asset and lives on the Oxidized server (`172.16.12.50`), which already reaches every device on
its two network cards. No Docker: a private Python venv on Ubuntu 24.04.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the scripts and playbooks. Dire Wolf Security.

## What you need

The Oxidized server, built and backing up (`assets/white/oxidized`, `install.sh --check` all `ok`). Nothing else:
this adds about 300 MB to it.

## Build it

### 1. Get the folder

On the Oxidized server, in the same copy of the repo you used for Oxidized:

```bash
cd ~/range && git pull
git sparse-checkout add assets/white/ansible
cd assets/white/ansible
```

### 2. Install

```bash
sudo bash install.sh          # test mode: shows the plan, changes nothing
sudo bash install.sh --go
```

It takes a minute or two. It installs Ansible and its SSH library (versions pinned in `ansible.conf`) and the four
Cisco collections (pinned in `requirements.yml`) into `/opt/direwolf-ansible`, and the `rangeplay` command. At the
end it lists every device it found, with its group, seat and login user (never the password), and checks that
each device answers on SSH.

### 3. Try one login

```bash
sudo bash install.sh --test core
sudo bash install.sh --test fp-101
```

Each one logs in with Ansible and prints `show version`. If one fails, the Oxidized `--test` for the same device
usually says why (`sudo bash ../oxidized/install.sh --test core`).

## Using it

`rangeplay` always needs sudo, because it reads the device logins.

| To | Run |
|---|---|
| See every device, group, seat and team | `sudo rangeplay hosts all` |
| Ask devices something (changes nothing) | `sudo rangeplay show seat_104 "show route"` |
| Add config lines: **dry run** | `sudo rangeplay lines firepower "ssh <INSTRUCTOR_IP> 255.255.255.255 management"` |
| ...and do it | the same command with `--go` at the end |
| Lines inside a section | `sudo rangeplay lines core "permit 172.16.11.0 0.0.0.255" --in "ip access-list standard MGMT-ONLY" --go` |
| Take a line out | `sudo rangeplay lines edge-1 "no logging host 10.1.1.1" --go` |
| List the playbooks | `sudo rangeplay list` |
| Run a playbook (dry run, then `--go`) | `sudo rangeplay run syslog ios` |
| See the last runs | `sudo rangeplay log` |
| Plain Ansible, for teaching | `sudo rangeplay ansible-playbook --help` (same settings and devices) |

**Dry run first, always.** Without `--go`, `lines` and `run` log in, compare, and print the lines they *would* send,
then change nothing. A line that is already on a device is left alone, so running the same thing twice is safe:
the second run says `changed=0`.

After a real change, each changed device is saved (`write memory`) and Oxidized is asked to back it up now, so the
new version and its diff are on the Oxidized web page a minute later. To undo a change: run the `no ...` line, or
copy the old lines from Oxidized (Versions > Diff).

### Picking devices (LIMIT)

The second word is always which devices. There is no default, so you can't change everything by accident.

| LIMIT | Picks |
|---|---|
| `core`, `edge-1`, `fp-104` | one device |
| `ios` / `asa` | by model (the 3rd column of the device list) |
| `firepower`, `edge` | by Oxidized group (the 4th column of the device list) |
| `seats`, `seat_104` | all seat devices, or one seat (from the name: `fp-104` is seat 104) |
| `team_red` | a team (see below) |
| `seat_101:seat_102`, `firepower:!fp-110` | several (`:`), or all but one (`:!`) |
| `all` | everything. You have to type it. |

### Teams

Put the seats of this class or exercise in `/etc/direwolf-ansible/teams.csv`, one `team,seat` line each:

```
red,101
red,102
blue,201
```

Each team becomes a group straight away: `sudo rangeplay show team_red "show interface ip brief"`. The file is on
the server only, never in git. Once ForgeRange is hooked up it writes this file from its own teams on every change
(so edit teams in ForgeRange then, not here).

## The playbooks

| Playbook | Does |
|---|---|
| `show` | One `show` command; prints each device's answer. `rangeplay show` runs it. |
| `config-lines` | Adds config lines (or `no ...` lines), inside a section if you give one, then saves. `rangeplay lines` runs it. |
| `syslog` | Points the core and edge routers at the range syslog server (`syslog.lab`, 172.16.12.30). |
| `save` | `write memory` on every device you pick. |

A new playbook is a `.yml` file in `playbooks/` with a `# about:` line at the top. Copy `syslog.yml`, change it,
`git pull` on the server and run `install.sh --go`. Variables you pass with `-e` must start with `dw_`. Values
that are true only for your range (and must not go in git) go in `/etc/direwolf-ansible/site.yml`, which every run
reads.

## The log

Every run is logged in `/var/log/direwolf-ansible/`: `runs.log` has one line per run (when, who, which playbook,
which devices, dry run or real, what changed) and each run's full output is in its own file. Show commands are
logged too.

## Settings

`ansible.conf` (in git, no passwords): versions, how many devices at once (`FORKS`), timeouts, where Oxidized is.
After a change: `sudo bash install.sh --go`.

On the server only, never in git:

| File | What |
|---|---|
| `/etc/direwolf-ansible/teams.csv` | Seats per team |
| `/etc/direwolf-ansible/site.yml` | Values for the playbooks that are true only for your range |
| `/var/lib/oxidized/config` | The device logins (Oxidized's, read by Ansible; root only) |
| `/var/log/direwolf-ansible/` | Every run |

**SSH keys are not pinned**, the same as Oxidized: range gear gets a new SSH key every time it is rebuilt or reset,
and a pinned key would stop every run after that. Ansible keeps its own `known_hosts` in
`/var/lib/direwolf-ansible/.ssh/` and `rangeplay` empties it before each run. Your own `~/.ssh` is never used.

**Old SSH crypto:** the 3750 and 2811 only speak `diffie-hellman-group1-sha1`, `ssh-rsa` and `aes128-cbc`. The SSH
library Ansible uses here (paramiko 3.5) still offers those as a last choice, after the modern kinds. paramiko 4
dropped them, so `ansible.conf` keeps it below 4. (The other SSH library, libssh, can't be given `aes128-cbc` from
Ansible, which is why this uses paramiko.)

## Update after a git pull

```bash
cd ~/range && git pull && cd assets/white/ansible
sudo bash install.sh --go
```

Re-runs are safe. `teams.csv`, `site.yml` and the log stay.

## Files

| File | What |
|---|---|
| `ansible.conf` | Settings |
| `requirements.yml` | The Cisco collections, pinned |
| `install.sh` | Install, update, check, test one device. Test mode unless given `--go`. |
| `rangeplay.py` | The `rangeplay` command. Installed as `/usr/local/sbin/rangeplay`. |
| `tools/inventory.py` | Makes Ansible's device list from Oxidized's, with groups, seats and teams |
| `playbooks/*.yml` | The playbooks |
| `tests/fake_cisco.py` | A pretend IOS or ASA box that speaks only the old crypto, for testing without gear |
| `tests/test_tools.py` | `/opt/direwolf-ansible/venv/bin/python3 -m unittest discover -s tests` |

## Where this was tested

On an Ubuntu 24.04 test machine, 2026-12-02, against pretend devices (`tests/fake_cisco.py`): two IOS boxes that
land at `#` and two ASA boxes with their own user that land at `>` and need `enable`, all speaking ONLY the old SSH
crypto. Install in test mode and `--go`, `--check`, `--test`, `hosts` with seats and teams, `show` on a team,
`lines` dry run then `--go` (sent, saved, second run `changed=0`), lines inside a section and `no` lines, the
`syslog` and `save` playbooks, the Oxidized "back up now" call, a device that came back with a new SSH key, and
the refusals (unknown playbook, a LIMIT that matches nothing or starts with `-`, a variable not starting with
`dw_`, a `show` that isn't a show). Seven unit tests.

**Not tested yet:** on the Oxidized server, against the real 3750 and 2811s, and against a real Firepower.

## When something goes wrong

| You see | Fix |
|---|---|
| `LIMIT ... matches no device` | `sudo rangeplay hosts all` shows the names and groups. |
| A device is missing from `hosts` | Add it to Oxidized's list (`/etc/direwolf-oxidized/devices.local.csv`), run Oxidized's `install.sh --go`. |
| `left out (Ansible has no module for this model)` | Only `ios` and `asa` are supported. FTD Firepowers (`firelinuxos`) are managed through FMC/FDM, not SSH. |
| `(no login)` | The device's Oxidized group has no login: Oxidized's `install.sh --login GROUP`. |
| `Authentication failed` | The login Oxidized has is wrong for this device. Check Oxidized's `--test` for it. |
| `unable to elevate privilege to enable mode` | The enable secret in Oxidized's login is wrong, or set when it should be empty. Oxidized's README has the rule. |
| A device does not answer | The same fixes as Oxidized: routes, and the device's `MGMT-ONLY` list or `ssh ... management` line. |
| `Another rangeplay run is going` | Someone else is running one. Yours starts when theirs ends. |
