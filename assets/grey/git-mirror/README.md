# Git mirror (`git.lab`): read-only copies of our GitHub repos, inside the range

Range boxes clone and pull from `git.lab` instead of GitHub, so nobody has to switch a box's DNS back to the
internet for a `git pull` any more.

| | |
|---|---|
| Name | `git.lab` |
| Address | `172.16.11.40` (GREY, VLAN 110): the same box as `mirror.lab` |
| Box | The package mirror's Proxmox container (115), with a second network card |
| Outside card | `eth1`, `10.10.35.10/24` on pve5's `vmbr0`, out through the UDM (`10.10.35.1`) |
| Ports | 80 (HTTP), inside only |
| Repos | `repos.txt`: public repos only (`direwolfsecurity/range`, `forgerange`, `labs`, `learn`, `classcoin`) |

## How it works

```
GitHub  <--HTTPS--  eth1 (outside, 10.10.35.10)  [ git.lab / mirror.lab ]  eth0 (GREY, 172.16.11.40)  <--HTTP--  range boxes
                      pulls every 15 min           no routing between       read-only: clone and pull
                      never pushes                  the two cards           push is refused
```

1. Every 15 minutes, `git-mirror-sync` pulls each repo in `repos.txt` from GitHub, on the outside card.
   It looks up `github.com` on real internet DNS (`1.1.1.1`) itself, so the box keeps the range resolver.
   If GitHub can't be reached, every copy stays as it was and keeps being handed out.
2. nginx hands the copies out at `http://git.lab/OWNER/REPO.git`, using git's own web program
   (`git-http-backend`). Only clone and pull work. A push gets `403 git.lab is read-only`.
3. Each range box runs `setup.sh` once. It tells git: "when I say `https://github.com/`, use `http://git.lab/`".
   After that, the normal commands work with no other change, and so does `git pull` in clones you already have:

   ```bash
   curl -fsS http://git.lab/setup.sh | sudo sh
   git clone https://github.com/direwolfsecurity/range /opt/direwolf/range
   ```

4. `http://git.lab/` shows each repo, when it was last pulled, and its newest commit.

**The outside card also helps the package mirror.** mirror.lab gets its packages from the real servers on the same
card, so apt on the range keeps working with the core's internet uplink shut.

### Why the box can't be a way out of the range

- Forwarding is off (`net.ipv4.ip_forward = 0`, `/etc/sysctl.d/90-direwolf-no-forward.conf`).
- Its own firewall (`/etc/direwolf-git/firewall.nft`, table `inet direwolf_git`) drops anything forwarded, and on
  the outside card lets in only answers to what the box itself asked for.
- The range networks (`INSIDE_ROUTES`: `172.16.0.0/12`, `192.168.0.0/16`) have routes out the GREY card, so
  answers to range boxes never leave on the outside card. Everything else (the internet) goes out the outside card.
- No GitHub token or key is on the box. It can only read public repos, and it can't push anywhere.

## Build it

You need: the mirror box (container 115) built and working (`../mirrors/`), and this repo updated on pve5.

1. **On pve5** (web Shell, as root), give the box its outside card. Test mode first, then `--go`:

   ```bash
   cd <your range repo on pve5>/assets/grey/git-mirror/proxmox
   git pull
   bash outside-nic.sh          # shows what it will do, and pve5's own address on vmbr0
   bash outside-nic.sh --go     # adds eth1, moves the way out, checks both gateways and the internet
   ```

   If anything says FAIL, `bash outside-nic.sh --undo` puts it all back.

2. **In the box** (`pct enter 115` on its own line first), get the new files. The box can reach GitHub now, but its DNS
   is the range resolver, so hand git GitHub's address for this one pull:

   ```bash
   cd /opt/direwolf/range
   git -c http.curloptResolve=github.com:443:$(dig +short @1.1.1.1 github.com | head -n 1) pull
   cd assets/grey/git-mirror
   sudo bash install.sh           # test mode
   sudo bash install.sh --go      # installs, pulls every repo, then runs the checks
   ```

   From now on this box's own `git pull` comes from git.lab too (`install.sh --go` runs `setup.sh` on it).

3. **On root-a**, register the name. `sudo bash install.sh --registrar` prints the two lines. Then re-save zero on the
   control server (`greyctl zero`), so a reset keeps `git.lab`.

4. **On every range box** that has a clone, once: `curl -fsS http://git.lab/setup.sh | sudo sh`.
   From the WHITECELL Kali box, with your ssh names for the boxes:

   ```bash
   for b in root-a root-b resolver ca check whois geoip mqtt control; do
       ssh "$b" 'curl -fsS http://git.lab/setup.sh | sh'
   done
   ```

5. Check it any time: `sudo bash install.sh --check` in the box.

## Using it

| You want to | Do this |
|---|---|
| Clone a repo | `git clone https://github.com/direwolfsecurity/range` (after `setup.sh`), or `git clone http://git.lab/direwolfsecurity/range.git` |
| Update a clone | `git pull`, as normal |
| See what is there | `http://git.lab/` |
| Copy another public repo | Add `OWNER/REPO` to `repos.txt`, `git pull` in the box, then `sudo bash install.sh --go` |
| Get the newest commit now (not in 15 minutes) | `sudo bash install.sh --sync` in the box |
| Push a change | `git push` still goes to the real GitHub (setup.sh keeps pushes there), so push from a box that can reach it, like your own PC. git.lab has it within 15 minutes. |
| Stop a box using git.lab | `sudo git config --system --unset-all url.http://git.lab/.insteadOf` (setup.sh shows the second line) |

A repo that is not in `repos.txt` gives `repository not found` on a box that ran `setup.sh`, because every
`github.com` address goes to git.lab. Add it to `repos.txt`, or clone it with the full GitHub address on a box that
did not run `setup.sh`.

**Private repos** (cyber-city, cityplanner ...) are not copied: that would need a GitHub token on the box.
Copy those to the range by hand (`scp`) if a box needs one.

**CLOSED mode** (no internet at all): git.lab keeps handing out the last copy it pulled. `http://git.lab/` shows
`NOT PULLED: no internet` and the time of that copy.

## Settings (`git.conf`)

`OUTSIDE_IP=""` means one network card: the box reaches GitHub the same way as everything else. `core/build-core.sh`
sets that on a grey whose mirror box has no second card, such as a test grey.

| Setting | Default | What it is |
|---|---|---|
| `SERVER_NAME`, `SERVER_IP` | `git.lab`, `172.16.11.40` | The inside name and address (the mirror box). |
| `CT_ID`, `INSIDE_GW` | `115`, `172.16.11.254` | The container on pve5, and the GREY gateway. |
| `INSIDE_ROUTES` | `172.16.0.0/12 192.168.0.0/16` | Range networks: answers to them go out the GREY card. |
| `OUTSIDE_BRIDGE`, `OUTSIDE_VLAN` | `vmbr0`, none | Where the outside card plugs in on pve5. |
| `OUTSIDE_IP`, `OUTSIDE_PREFIX`, `OUTSIDE_GW` | `10.10.35.10`, `24`, `10.10.35.1` | The outside card's address and the way out (the UDM). |
| `UPSTREAM_DNS` | `1.1.1.1` | Real DNS, only for finding `github.com`. |
| `REPO_LIST` | `repos.txt` | The repos to copy. |
| `GIT_DIR` | `/srv/git` | Where the copies live (`/srv/git/OWNER/REPO.git`). |
| `SYNC_MINUTES` | `15` | How often it pulls from GitHub. |

## What is where on the box

| Thing | Where |
|---|---|
| The copies | `/srv/git/OWNER/REPO.git` (bare repos, owned by the user `gitmirror`) |
| The pull program | `/usr/local/sbin/git-mirror-sync`; timer `direwolf-git-sync.timer`; log: `journalctl -u direwolf-git-sync` |
| Last pull of each repo | `/var/lib/direwolf-git/status` |
| Web page and `setup.sh` | `/var/www/direwolf-git/` |
| nginx site | `/etc/nginx/sites-available/direwolf-git` (log: `/var/log/nginx/git-access.log`) |
| Firewall | `/etc/direwolf-git/firewall.nft`, loaded by `direwolf-git-firewall.service` |
| Range routes on eth0 | `/etc/systemd/network/eth0.network.d/direwolf-range-routes.conf` (written by `outside-nic.sh`) |

## When something is wrong

| What you see | Try |
|---|---|
| `outside-nic.sh`: outside gateway does not answer | Is `vmbr0` the 10.10.35 network? The script shows pve5's own address on it. Is `10.10.35.10` free? |
| `outside-nic.sh`: no answer from 1.1.1.1 | The UDM must let `10.10.35.10` out to the internet. |
| A range box can't reach git.lab, but the box can reach GitHub | The answer is going out the wrong card: `ip route` in the box must show the range networks on `eth0`. |
| `--check`: a repo `never pulled` | Is it public? Is the name right in `repos.txt`? `journalctl -u direwolf-git-sync` has git's message. |
| `repository not found` on a range box | That repo is not in `repos.txt` (see "Using it"). |

## Lab ideas

- `git config --system --get-regexp url` on a range box: how does git end up at git.lab when you typed github.com?
- The copies come over plain HTTP. Capture a `git clone` in Wireshark. What could someone in the middle change? Why
  does `git` not notice? (Compare: apt checks a signature on every file from mirror.lab.)
- Whoever controls git.lab controls the code every range box runs. How would you know if a copy was changed?
  (`git log` against GitHub, signed commits and tags.)

License: GPL-3.0, Dire Wolf Security.
