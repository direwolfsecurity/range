# Service checker

The service checker scores every team's services, every round, at four levels. It is the same checker for three
jobs:

- **The ladder.** When a team passes a tier, the services that tier added join the checker. The tier check is that
  service's round 0.
- **The defense event** (the April competition, and next year's Inherit and Defend). Rounds every few minutes, and the
  scores go to ForgeRange.
- **ClassCoin** (later). A company only produces while its specialty service passes.

It runs on WHITECELL (proposed: a Proxmox container at `172.16.12.60`). Every team is kept off WHITECELL.

## The four levels

Each level needs the one before it. A service scores the highest level it reached in a row.

| Level | Name | Passes when | Who writes it |
|---|---|---|---|
| 1 | ping | The address answers a ping | Built in. Skipped (counts as passed) when the service has `"ping": false`, from Tier 9 |
| 2 | handshake | The TCP handshake completes on every TCP port of the service | Built in. Skipped when the service only has UDP ports |
| 3 | health | The service does its basic job (a page loads, a login works) | The service's check file |
| 4 | integrity | A known record matches its baseline (the team's marker is there) | The service's check file |

A level with nothing written for it ends the chain and is not counted. Without a check file, a service can only
reach 2 of 2.

## How it works, like Nagios

A **plugin** is any small program that checks one thing. It follows the Nagios plugin rules:

- print **one line** saying what it found
- exit **0** OK, **1** WARNING, **2** CRITICAL (down or wrong), **3** UNKNOWN (the check itself broke)

OK and WARNING pass. Real Nagios plugins (Ubuntu's `monitoring-plugins` package, set `NAGIOS_PLUGINS="yes"`) work
as they are.

A **check file** is JSON. It says which plugins run at which level for one kind of service. Its `service` must
match the service `id` in the team's list (`website`, `dns`, `mail`...).

Our plugins (`plugins/`, standard library Python, nothing to install):

| Plugin | Checks |
|---|---|
| `dw_ping` | the address answers a ping |
| `dw_tcp` | the TCP handshake on one port |
| `dw_http` | status code, page text, HTTPS certificate valid for a name |
| `dw_dns` | a record exists, or an A record has the right address (UDP or TCP). Builds the packet by hand |
| `dw_smtp` | banner and EHLO; with `--rcpt`, the server accepts mail for that address |
| `dw_ldap` | a bind with an account (BER built by hand) |
| `dw_openvpn` | OpenVPN on UDP starts a handshake |

Our check files (`checks/`): `website`, `dns`, `mail`, `directory`, `specialty`, `vpn`. They follow
`learn/paths/company-ladder/service-checks.md`. Not written yet: directory integrity (a seeded user), specialty
integrity (one per app), mail read-back, the VPN check account.

## Write your own check

Say a team runs a wiki on port 3000, with service id `wiki`. There is a full example in `examples/custom/`.

1. Write `/etc/checker/checks/wiki.json`:

   ```json
   {
     "service": "wiki",
     "vars": {"wiki_port": "3000"},
     "levels": {
       "handshake": [{"plugin": "dw_tcp", "args": ["--host", "{address}", "--port", "{wiki_port}"]}],
       "health":    [{"plugin": "dw_http", "args": ["--host", "{address}", "--port", "{wiki_port}", "--path", "/login"]}],
       "integrity": [{"plugin": "dw_http", "args": ["--host", "{address}", "--port", "{wiki_port}", "--contains", "{marker}"]}]
     }
   }
   ```

2. If no plugin does what you need, write one in any language. Put it in `/etc/checker/plugins/` and make it
   executable (`chmod +x`). `examples/custom/check_banner` is a 30-line bash example.
3. Try it against any address. Nothing is recorded:

   ```bash
   sudo checker test wiki 192.168.105.60 --ports tcp/3000 --var marker=alpha-7f3k
   ```

4. Check that every plugin is found: `sudo checker checks`.

Rules for check files:

- **Levels:** `ping`, `handshake`, `health`, `integrity`. Each is a list of steps, and every step must pass. Leave
  out `ping` and `handshake` to use the built-in ones.
- **A step:** `{"plugin": NAME, "args": [...]}`. Optional: `"when_port": "tcp/443"` (run only if the service has
  that port), `"unless_port"`, `"timeout": 40` (seconds, for a slow step; the default is `CHECK_TIMEOUT`), and
  `"env": {"CHECK_PASSWORD": "{ldap_password}"}`. Use `env` for secrets, so they don't show on the command line.
- **One check file for many services:** a service may say `"check": "core"` to use the check file for `core`
  instead of the one named after its own id (the range's DNS servers all share one).
- **Fields in `{braces}`**, from the most general to the most specific:
  1. the check file's `vars`
  2. the team's values (`checker vars set TEAM KEY VALUE`, or from ForgeRange)
  3. the service's own `vars`
  4. always: `{address}`, `{team}`, `{service}`, `{seat}`

  If a field has no value for a team, that level shows **missing** with the field's name. That is how you notice a
  team with no `{marker}` yet.
- **Your files win.** A check file in `/etc/checker/checks` replaces ours with the same `service`. Our files in
  `/opt/checker` are replaced on every `install.sh --go`, and yours are never touched.
- **Plugin names** are looked up only in the plugin folders, never as a path. Values can't start with `-` and can't
  hold spaces, so a team's value can never become a plugin option.

## Values each team needs

| Field | Used by | Example |
|---|---|---|
| `marker` | website and every integrity check | `alpha-7f3k` (planted by our packages, so it is known before the server exists) |
| `domain` | dns, mail, website on 443 | `alpha.lab` |
| `ldap_password` | directory (the check account `checker@DOMAIN`) | lab throwaway only |
| `specialty_port`, `specialty_path` | specialty | `8080`, `/login` |

Set them by hand (`sudo checker vars set Alpha marker alpha-7f3k`) until ForgeRange sends them. Anyone with a
`read` token can see these values, so they are lab-only secrets. Copy the range CA to `/etc/checker/range-ca.crt`
for the website's HTTPS check.

## Where the service list comes from

ForgeRange's `GET /api/paths/{path}/services` lists, per team: seat, and each passed service's address, ports,
`source` (`grey` or `inside`), `ping`, and `since` (round 0). The checker takes that answer as it is:

- ForgeRange pushes it: `POST /v1/services` with a `control` token. That part of ForgeRange is not built yet.
- Or by hand: save the JSON, then `sudo checker services load FILE`. `examples/services.json` has the shape.

A service is checked only once it has an address (the team has a company network) and its `since` has passed.

## Install

On a fresh Ubuntu 24.04 container on WHITECELL (`172.16.12.60`, gateway `172.16.12.254`):

1. Clone the range repo, or only this folder:
   `git clone --filter=blob:none --sparse https://github.com/direwolfsecurity/range && cd range && git sparse-checkout set assets/white/checker assets/white/core-check` (the range checks use core-check)
2. `cd assets/white/checker`, then look over `checker.conf`.
3. `sudo bash install.sh` (test), then `sudo bash install.sh --go`.
4. HTTPS: get a certificate for `172.16.12.60` from `ca.lab` (the same way as greyctl). Put it in
   `/etc/checker/tls/server.crt` and `server.key`. The checker user must be able to read them:
   ```
   sudo chown root:checker /etc/checker/tls/server.*
   sudo chmod 640 /etc/checker/tls/server.*
   sudo systemctl restart checker
   ```
   Running `install.sh --go` again does the chown and chmod for you. If the log says
   `No HTTPS ([Errno 13] Permission denied)`, this is the step that was missed.
5. Tokens, each shown once:
   - `sudo checker token add forgerange control`: for ForgeRange
   - `sudo checker token add board read`: for a status board or the projector
6. Try it: `sudo checker services load /opt/checker/examples/services.json`, then `sudo checker run` and
   `sudo checker board`. Load the real list afterwards.

`sudo bash install.sh --check` checks the service, the API and the plugins.

## Rounds and the clock

- `sudo checker run` runs one scored round now, even when the clock is paused.
- `sudo checker clock start --minutes 15` starts a round every 15 minutes, from now on. `sudo checker clock pause`
  stops it.
- The class meets 6 hours a day, so an event runs on and off over a week: start the clock at the bell, pause it at
  the end. ForgeRange does the same through `POST /v1/clock`.
- Every round is a file in `/var/lib/checker/rounds/`, with every plugin's line. `checker board` shows the latest
  round as a grid, and `checker scores` shows the levels summed over all rounds.

**Scoring stays in ForgeRange.** The checker reports levels reached. ForgeRange turns them into points with the
event's weights, and also takes points off for red (bi-directional scoring: a red hit, corruption or phone-home
costs blue points). Integrity is where corruption shows up first: a defaced page loses its marker.

## Live status: one board for the whole range

Every check feeds one live status (`/var/lib/checker/live.json`): what is up right now, for every team and for
the range itself. Scores never come from it; they come only from the round files.

| Where checks come from | When | Scored? |
|---|---|---|
| Scored rounds | on the clock, during an event | yes (the round files) |
| The range's own services (`range/grey.json`, `white.json`, `red.json`) | every `RANGE_SECONDS` (60), always | no |
| **Check now**: a whole team, one server or one service | when a team or the teacher presses the button (ForgeRange) | no |
| Team agents (inside checks) | each round | as part of the round |

Each team × service has a state: **up** (every level passed), **degraded** (some), **down** (none), **waiting**
(an inside service whose agent hasn't reported), **unknown** (nothing to check). A service that was up and now
isn't is marked **regressed**, so the board can put it first. Every change of state goes into
`/var/lib/checker/history.jsonl`, kept for `HISTORY_HOURS` (24). A scored event's full record is its round files.

"Check now" checks the services that have an address, ignoring `since` (teams check before the teacher signs the
tier off). Each button (team, server or service) can be pressed once per `CHECK_NOW_SECONDS` (60). Inside
services are left to the team's agent.

```bash
sudo checker check Alpha                      # every service of team Alpha, now (the CLI skips the minute rule)
sudo checker check Alpha --address 192.168.105.80
sudo checker range                            # the range's own services, now
sudo checker live                             # regressed first
sudo checker history --hours 2
```

### The range's own services (grey, white, red)

The range cells have service lists of their own in `range/` (copied to `/opt/checker/range`). Put your own copy
in `/etc/checker/range/` (same file name) to change one, for example to take out a server you haven't built
yet. The grey and white servers use the `core` check: its `dw_core` plugin runs **core-check's own tests**
(`assets/white/core-check`) for one board row, so the tests that used to run by hand on the Kali box now run
here every minute, and there is one set of tests to keep. `install.sh` copies core-check.py to `/opt/checker/lib`.

A service with `"public": true` is on the **students' Range status strip** (`GET /v1/public`, no token, up or
down only): every grey server, ForgeRange and the checker. White tools (greyctl, Oxidized, syslog) and the red
cell are never on it. portal.lab shows the strip (`assets/grey/portal`), so students can still see it when
ForgeRange is down. That needs one line on the core: `network/devices/core/CHANGE-checker-public.txt`.

## Inside checks: the agent (distributed scoring)

Some services can only be seen from inside a team's network (the domain controller, the office PC). The checker
marks those `source: inside` and scores them 0 ("waiting for agent") until that team's **agent** reports.

The agent is the same program in a small container on the team's Proxmox, inside the team's firewall:

1. On the central checker: `sudo checker token add agent-alpha agent:Alpha`
2. In the team's container: clone this folder, `sudo bash install.sh --agent`. Fill in `/etc/checker/agent.conf`
   (`CENTRAL`, `CHECKER_TOKEN`, `CA`), then `sudo bash install.sh --agent --go`.

Every 30 seconds the agent asks for its team's inside services. When a new round starts, it runs their checks and
reports. An agent token can only report for its own team, and only for the latest round or the one before.

**Trust:** the agent sits inside the team's network, so the team must not be able to reach that container. Keep it
on the team's Proxmox under the teacher's account, not a student's. Results it sends are marked
`"reported_by": "agent"`.

## API

`Authorization: Bearer chk_...` on every call except `/v1/health` and `/v1/public`. Scopes: `public` (the
students' strip only), `read`, `control` (and `admin`, the same for now), `agent:TEAM`.

| Call | Scope | What |
|---|---|---|
| `GET /v1/health` | none | `{"ok": true, "service": "checker", "version": ...}` |
| `GET /v1/info` | read | clock, services, check files, missing plugins |
| `GET /v1/status` | read | ForgeRange module contract: `{"healthy", "items": [{name, state, detail}]}` |
| `GET` / `POST /v1/services` | read / control | the team × service list (ForgeRange's JSON, as is) |
| `GET /v1/checks` | read | every check file |
| `GET` / `POST /v1/vars` | read / control | `{"team": "Alpha", "vars": {"marker": "...", "old_key": null}}` |
| `GET` / `POST /v1/clock` | read / control | `{"running": true, "round_minutes": 15}` |
| `POST /v1/rounds` | control | run a round now, answers the round |
| `GET /v1/rounds?since=N` | read | round summaries after round N |
| `GET /v1/rounds/latest`, `/v1/rounds/N` | read | one round, every result and plugin line |
| `GET /v1/board` | read | latest round as a teams × services grid |
| `GET /v1/scores` | read | levels summed over all rounds |
| `GET /v1/public` | none | the students' strip: public range services, up or down only |
| `GET /v1/live?since=SEQ&team=T&cell=C` | read | live status; entries changed or checked after `SEQ` (ask again with the `seq` you got) |
| `GET /v1/history?team=T&cell=C&hours=N` | read | changes of state, newest first |
| `POST /v1/check` | control | `{"team": "Alpha", "address"?: "...", "service"?: "website"}`: check now, unscored. `429 {"wait": s}` within a minute |
| `GET` / `POST /v1/range` | read / control | the range's own lists / check them now |
| `GET /v1/agent/work`, `POST /v1/agent/results` | agent:TEAM | the inside-check agent |

## Tests

```bash
cd assets/white/checker && python3 -m unittest discover -s tests -v
```

The tests use small fake servers on `127.0.0.1` (web, DNS, SMTP, LDAP, OpenVPN), so no range is needed.

License: GPL-3.0, Dire Wolf Security.
