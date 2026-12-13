# Range config backups (Oxidized)

Oxidized logs in to the network gear over SSH once an hour, saves each running config, and keeps a new version
every time a config changes. You can see who changed what and when, compare any two versions, and get a config
back after a student (or you) breaks a device.

- **Oxidized** does the backups. The configs go into a local git repo on this server, never to GitHub.
- **oxidized-web** is its web page: every device, its last backup, its versions and the diffs.
- **`oxidized-api.py`** is a small token API in front of it, for ForgeRange and scripts. See [docs/api.md](docs/api.md).

It is a white cell asset: off-limits to both teams. No Docker: Ruby gems on Ubuntu Server 24.04.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the scripts. Dire Wolf Security.

## Where it sits: two network cards

| Card | Network | Address | Used for |
|---|---|---|---|
| 1st (`ens18`) | Your building's **infrastructure network** (where the Proxmox management cards are) | `<INFRA_IP>` (private: in your inventory, not here) | Internet for building, and the management ports of gear that lives there (for example Firepower management interfaces) |
| 2nd (`ens19`) | **WHITECELL**, VLAN 120 | **172.16.12.50** | The range gear: CORE and both EDGE routers only allow SSH from WHITECELL (`MGMT-ONLY`) |

The first card has the default route. The second card gets routes to the range only. **Never turn on IP forwarding
on this server**: it must not become a path between the range and the building network.

No `.lab` name on purpose. The fake internet's DNS is for things students may find; this server is not one of
them. Use its address, like the range control server (`assets/white/control`).

## What it backs up

| Device | Address | Model | Where it is listed |
|---|---|---|---|
| core (3750) | 172.16.12.254 | `ios` | `devices.csv` (this folder) |
| edge-1 (2811) | 192.168.31.1 | `ios` | `devices.csv` |
| edge-2 (2811) | 192.168.32.1 | `ios` | `devices.csv` |
| Anything with an address you don't publish | | | `/etc/direwolf-oxidized/devices.local.csv` on the server only |

The range gear only speaks old SSH crypto (`diffie-hellman-group1-sha1`, `ssh-rsa`, `aes128-cbc`). The config allows
those as a last choice, so newer gear still gets modern crypto. This was tested against a fake device that speaks
only the old crypto.

Plain `ssh` on Ubuntu 24.04 refuses that crypto ("no matching key exchange method found"). That is the `ssh` command,
not Oxidized: Oxidized has its own SSH library. To try a device by hand, add the old crypto for that one command:

```bash
ssh -o KexAlgorithms=+diffie-hellman-group1-sha1 -o HostKeyAlgorithms=+ssh-rsa \
    -o PubkeyAcceptedAlgorithms=+ssh-rsa -o Ciphers=+aes128-cbc dwadmin@172.16.12.254
```

**Firepowers:** list them in `devices.local.csv`. Use model `firelinuxos` if they run FTD, or `asa` if they run ASA
code. They have their own login, so they go in their own group (4th column, `firepower`) with its own login (step 5).
On the range Firepowers that user is `admin`, not `dwadmin`. Each ASA must also allow SSH from this server on its
management port and route back to it:

```
configure terminal
ssh <INFRA_IP> 255.255.255.255 management          # this server's first card
route management <INFRA_NET> 255.255.255.0 <management network gateway>
end
write memory
```

## What you need

| Item | Notes |
|---|---|
| Ubuntu Server 24.04 **VM** on pve5 | 2 cores, 2 GB RAM (building the gems needs it), 16 GB disk. A VM, not a container: the second card needs its own routes. |
| Two network cards | net0 on the infrastructure bridge; net1 on `vmbr1`, VLAN tag 120 |
| Internet on the first card | For `apt`, `gem install` and `git clone` |

## Build it

### 1. The VM and its two cards

On pve5: create the VM from the Ubuntu Server 24.04 ISO. Add the second card under Hardware > Add > Network Device
(bridge `vmbr1`, VLAN tag `120`). Install Ubuntu with only the first card set up, then log in and write the network
file. `ip -br link` shows the card names (usually `ens18` and `ens19`).

```bash
sudo nano /etc/netplan/50-cloud-init.yaml
```

```yaml
network:
  version: 2
  ethernets:
    ens18:                          # 1st card: infrastructure network
      addresses: [<INFRA_IP>/24]
      routes:
        - to: default
          via: <INFRA_GATEWAY>
      nameservers:
        addresses: [<INFRA_DNS>]
    ens19:                          # 2nd card: WHITECELL, VLAN 120
      addresses: [172.16.12.50/24]
      routes:                       # only the range goes this way
        - to: 172.16.0.0/12
          via: 172.16.12.254
        - to: 192.168.31.0/24
          via: 172.16.12.254
        - to: 192.168.32.0/24
          via: 172.16.12.254
```

```bash
sudo chmod 600 /etc/netplan/50-cloud-init.yaml
sudo netplan apply
ip route get 192.168.31.1      # should say "dev ens19 src 172.16.12.50"
```

**Time:** sync the clock to the range time server (the GPS NTP Pi, 172.16.11.123), so backup times line up with
the gear's logs. The route above already sends it out the WHITECELL card. Ubuntu uses systemd-timesyncd:

```bash
sudo mkdir -p /etc/systemd/timesyncd.conf.d
printf '[Time]\nNTP=172.16.11.123\nFallbackNTP=ntp.ubuntu.com\n' | sudo tee /etc/systemd/timesyncd.conf.d/range.conf
sudo systemctl restart systemd-timesyncd
timedatectl timesync-status     # "Server: 172.16.11.123", and a small Offset
```

`FallbackNTP` is only used if the Pi can't be reached (this server keeps internet through the first card).

**DNS:** this server keeps the building's DNS for good. It reaches every device by address and never needs a range
name, so it does not switch to `172.16.11.10` like the grey servers do.

### 2. Get the folder

```bash
sudo apt update && sudo apt install -y git
git clone --depth 1 --filter=blob:none --sparse https://github.com/direwolfsecurity/range.git
cd range
git sparse-checkout set assets/white/oxidized
cd assets/white/oxidized
```

### 3. Install

```bash
sudo bash install.sh          # test mode: shows the plan, changes nothing
sudo bash install.sh --go
```

The first `--go` takes 3 to 5 minutes: it builds the Ruby gems (Oxidized 0.38.0, oxidized-web 0.18.1, pinned in
`oxidized.conf`). It makes two service users: `oxidized` (does the backups) and `oxapi` (the API, which can only read
the backups). At the end the device lines say `FAIL` and the login line says `WAIT`. That is expected until step 4.

### 4. The device login

```bash
sudo bash install.sh --login
```

It asks for the username (`dwadmin`), the password and the enable secret. If that user lands straight at `#` (the range gear does: `privilege 15`), press Enter at the enable secret: a secret there makes Oxidized wait for a password prompt that never comes. Nothing is shown on screen, and they are
saved only in `/var/lib/oxidized/config` (only the `oxidized` user can read it). Never in git, never in this folder.
Oxidized restarts and tries every device at once.

### 5. Extra devices (Firepowers) and their own login

```bash
sudo nano /etc/direwolf-oxidized/devices.local.csv     # one line per device: name,address,model,group
sudo bash install.sh --go
sudo bash install.sh --login firepower                 # the range Firepowers: user admin, not dwadmin
```

### 6. Logins for people and for ForgeRange

```bash
sudo bash install.sh --web-user tim                    # the web page; the password is shown once
sudo bash install.sh --token forgerange config         # ForgeRange's API token; shown once
```

Put both in your password manager. The token goes in ForgeRange's `.env`.

### 7. Check it

```bash
sudo bash install.sh --check
```

Every line should say `ok`. Then, from the Kali desktop: open `http://172.16.12.50/` and log in. You should see
every device with a green last backup. The Kali status board (`assets/white/core-check`) has an Oxidized line too.

## Using it

| To | Do |
|---|---|
| See every device and its last backup | `http://172.16.12.50/`, or `sudo oxidized-api status` on the server |
| See what changed | Web page > a device > Versions > pick one > Diff |
| Back up one device now | Web page: the refresh button on its line. API: `POST /v1/nodes/core/backup` |
| Get an old config back | Web page > Versions > the one you want > copy it. Passwords show as `<secret hidden>`: type those in again from your password manager. |
| Look at the git repo by hand | `sudo -u oxidized git --git-dir /var/lib/oxidized/configs.git log --stat` |
| Read the log | `journalctl -u oxidized` (backups), `journalctl -u direwolf-oxidized-api` (API calls, with who asked) |

## Settings

`oxidized.conf` (in git, no passwords): versions, how often (`INTERVAL`, default once an hour), the device user,
`REMOVE_SECRETS`, who may reach the API (`API_ALLOW`, WHITECELL only). After a change: `sudo bash install.sh --go`.

On the server only, never in git:

| File | What |
|---|---|
| `/etc/direwolf-oxidized/local.conf` | `API_ALLOW_EXTRA`: more networks that may reach the API, for example the infrastructure network |
| `/etc/direwolf-oxidized/devices.local.csv` | Devices with addresses you don't publish |
| `/etc/direwolf-oxidized/tokens.json` | API tokens (only their SHA-256) |
| `/etc/direwolf-oxidized/web-users` | Web page logins (hashed) |
| `/var/lib/oxidized/config` | Oxidized's config, with the device logins. Made by install.sh. |
| `/var/lib/oxidized/configs.git` | Every saved version of every config |

`REMOVE_SECRETS="true"` (the default) replaces passwords, secrets and SNMP communities with `<secret hidden>` before
a config is saved. So the backups, the web page and the API never hold a password hash. The cost: a restore needs the
passwords typed in again. Set it to `false` only if you need full restores, and then treat the backups as secrets.

## Update after a git pull

```bash
cd ~/range && git pull && cd assets/white/oxidized
sudo bash install.sh --go
```

Re-runs are safe. Your logins, tokens, local devices and saved configs stay. Files it replaces are copied to
`/var/backups/direwolf-oxidized/` first.

## Files

| File | What |
|---|---|
| `oxidized.conf` | Settings |
| `devices.csv` | The range gear to back up (no passwords) |
| `install.sh` | Install, update, logins, tokens, check. Test mode unless given `--go`. |
| `oxidized-api.py` | The token API for ForgeRange. Python standard library only. Installed as `/usr/local/sbin/oxidized-api`. |
| `tools/make-config.rb` | Writes Oxidized's config. install.sh runs it. |
| `tools/ssh-test.rb` | `install.sh --test NAME`: one device, the real reason it fails. |
| `docs/api.md` | The API, for ForgeRange |
| `tests/test_oxidized_api.py` | `python3 -m unittest discover -s tests` |

## Where this was tested

On an Ubuntu 24.04 test machine, 2026-11-30, with systemd stubbed: the gems built from the pinned versions,
`install.sh` in test mode, `--go` (twice: the second run changed nothing), `--login` for every device and for a
group, `--web-user`, `--token` and `--check`. Two fake Cisco devices that speak ONLY the old SSH crypto were backed
up, a config change made a second version, enable and user secrets and the SNMP community were hidden, diffs came
through the API, the scopes were enforced, and "back up now" worked. Nine unit tests for the API.

**Not tested yet:** on pve5, against the real 3750 and 2811s, and against a Firepower.

## When something is not green

| `--check` says | Fix |
|---|---|
| `core ... does not answer` | `ip route get 172.16.12.254` must say `dev ens19`. If it does, check that `MGMT-ONLY` on the device permits `172.16.12.0/24`. |
| status `no_connection` (but the device answers) | Run `sudo bash install.sh --test core` (any device name). It logs in the way Oxidized does and prints the real reason and the last steps of the SSH conversation. Usually a wrong login (`--login` again) or an SSH key on the device that is too small (on the device: `crypto key generate rsa modulus 2048`). |
| `--test` says `an enable secret is set, but the login lands at "#"` | The user is already privileged (`privilege 15`). Oxidized types `enable` and waits for a password prompt that never comes. `sudo bash install.sh --login` and press Enter at the enable secret. |
| `never` right after `--go` | Oxidized restarted and hasn't tried yet. `--check` shows WAIT, not FAIL. Check again in a few minutes. |
| status `fail` | Logged in, but a command failed. Usually the enable secret: `--login` again. Details: `journalctl -u oxidized`. |
| `no device login yet` | `sudo bash install.sh --login` |
| **403** in a browser or in ForgeRange, with the sentence `your address (...) may not use this server` | The door (nginx) only lets in `API_ALLOW` (WHITECELL, `172.16.12.0/24`). Open the page from a WHITECELL box (the Kali desktop) at `http://172.16.12.50/`, and point ForgeRange at `http://172.16.12.50` (not the 10.10.35 address). To let another network in, add it to `API_ALLOW_EXTRA` in `/etc/direwolf-oxidized/local.conf` and run `--go`. Who was turned away: `sudo grep ' 403 ' /var/log/nginx/access.log \| tail`. |
| **403** with JSON `token ... has scope read; this needs config` | The address is fine; the token is too small for that request. Make one with a bigger scope: `sudo bash install.sh --token NAME config`. |
| `/v1/info gave 502` | The API is not running: `journalctl -u direwolf-oxidized-api` |
