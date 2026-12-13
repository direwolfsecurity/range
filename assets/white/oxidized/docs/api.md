# Config backup API (for ForgeRange and scripts)

The backup server answers JSON on `http://172.16.12.50/v1/`. It is a small server in front of Oxidized
(`oxidized-api.py`). It uses the same idea as greyctl's API (`assets/white/control`): a Bearer token with a scope,
shown once, with only its SHA-256 kept on the server.

License: CC BY-SA 4.0 for this guide, GPL-3.0 for the code. Dire Wolf Security.

## Why not Oxidized's own API?

Oxidized's web add-on (oxidized-web) has a JSON API too, and it is still there for people on the web page
(`http://172.16.12.50/nodes.json` and so on, behind the web login). But:

- It has no login of its own. nginx adds one, but a script would then need a person's password.
- Its device list (`/nodes.json`) includes each device's variables, and those can hold logins.
- Its stats call (`/nodes/stats.json`) is broken in 0.18.1, and its diffs come back as an HTML page.

So ForgeRange talks to `/v1/` instead. It hands out the same facts as clean JSON and never a login.

## Tokens

On the backup server:

```bash
sudo bash install.sh --token forgerange control    # for ForgeRange (it sends the device list, starts changes)
sudo bash install.sh --token tim read              # for looking only
sudo oxidized-api token list                       # names and scopes, never the tokens
sudo oxidized-api token del tim
```

| Scope | Can |
|---|---|
| `read` | Status, the device list, each device's list of versions |
| `config` | Also the saved configs and the diffs between versions |
| `control` | Also "back up this device now", "read the device list again", ForgeRange's device and team list, and rangeplay changes |

The token is shown once. Keep it outside git: ForgeRange keeps it in its `.env`, next to greyctl's token.
Never hardcode the server's address in ForgeRange either: give it a setting, like the greyctl URL.

Every request: `Authorization: Bearer oxi_...`. Who may connect at all is set by `API_ALLOW` in `oxidized.conf`
(WHITECELL, `172.16.12.0/24`, by default).

## Calls

| Call | Scope | What |
|---|---|---|
| `GET /v1/info` | read | Versions of Oxidized and oxidized-web, backup interval, whether secrets are hidden, the scopes |
| `GET /v1/status` | read | **The one to poll.** `healthy`, counts, which devices fail, every device's last try |
| `GET /v1/nodes` | read | Every device |
| `GET /v1/nodes/NAME` | read | One device, plus how many versions are saved |
| `GET /v1/nodes/NAME/versions` | read | Every saved version, newest first: `oid`, `time`, `message` |
| `GET /v1/nodes/NAME/config` | config | The newest saved config. `?oid=...` (7 or more characters) for an older one |
| `GET /v1/nodes/NAME/diff` | config | What changed in the newest version. `?from=OID&to=OID` for any two |
| `POST /v1/nodes/NAME/backup` | control | Back it up now. Answers at once; watch `last_end` change on `/v1/nodes/NAME` |
| `POST /v1/reload` | control | Read the device list again (after editing devices on the server) |
| `PUT /v1/inventory` | control | ForgeRange's device list and teams (below). Answers 202 at once |
| `GET /v1/inventory` | read | The last list ForgeRange sent, what it did, and any still waiting |
| `GET /v1/ansible` | read | rangeplay's playbooks, devices and groups (never a login) |
| `POST /v1/ansible/runs` | control | Start a rangeplay change (below). Answers 202 with an `id` |
| `GET /v1/ansible/runs` | read | The last 50 runs and any waiting, without their output |
| `GET /v1/ansible/runs/ID` | config | One run and its output. `?offset=N` gives only the output after byte N |

`NAME` is the device name (`core`) or group and name (`core/core`). All times are UTC, ISO 8601 (`2026-11-29T23:56:42Z`).

Errors are JSON too: `{"error": "..."}` with 401 (no or wrong token), 403 (scope too small), 404 (no such device or
version), 503 (Oxidized is not answering).

## What a device looks like

```json
{
 "name": "core",
 "full_name": "core/core",
 "group": "core",
 "ip": "172.16.12.254",
 "model": "IOS",
 "status": "success",
 "last_start": "2026-11-29T23:56:38Z",
 "last_end": "2026-11-29T23:56:42Z",
 "last_seconds": 3.6,
 "last_change": "2026-11-29T23:56:42Z"
}
```

| `status` | Meaning |
|---|---|
| `success` | The last backup worked. A new version is saved only if the config changed. |
| `no_connection` | Could not log in: wrong address, route, `MGMT-ONLY` list, or SSH crypto. |
| `fail` | Logged in, but a command did not work (often a missing or wrong enable secret). |
| `never` | Not tried yet (just added, or Oxidized just started). |

## Status: is every device backed up?

```json
{
 "healthy": false,
 "devices": 3,
 "ok": 2,
 "failing": ["edge-2"],
 "never": [],
 "late": [],
 "newest_attempt": "2026-11-29T23:58:54Z",
 "oldest_attempt": "2026-11-29T23:58:50Z",
 "interval_seconds": 3600,
 "nodes": [ ... every device, as above ... ]
}
```

`healthy` is true only when every device's last try worked and none is `late` (a good backup older than two rounds
plus 10 minutes, which means Oxidized has stopped trying).

## A diff

```json
{
 "device": "core",
 "from": "c6ab41c3...",
 "to": "65b2c99a...",
 "added": 2,
 "removed": 0,
 "patch": "diff --git a/core/core b/core/core\n...\n+interface Vlan120\n+ description WHITECELL\n"
}
```

With `REMOVE_SECRETS="true"` (the default), passwords, secrets and SNMP communities are replaced with
`<secret hidden>` before a config is saved, so configs and diffs never hold a password hash.

## Examples (from a WHITECELL machine)

```bash
TOKEN=oxi_...        # from install.sh --token
curl -s -H "Authorization: Bearer $TOKEN" http://172.16.12.50/v1/status
curl -s -H "Authorization: Bearer $TOKEN" http://172.16.12.50/v1/nodes/core/versions
curl -s -H "Authorization: Bearer $TOKEN" http://172.16.12.50/v1/nodes/core/diff
curl -s -X POST -H "Authorization: Bearer $TOKEN" http://172.16.12.50/v1/nodes/core/backup
```

Python, the way ForgeRange would call it:

```python
import httpx

def backup_status(base_url: str, token: str) -> dict:
    reply = httpx.get(base_url + "/v1/status", headers={"Authorization": "Bearer " + token}, timeout=10)
    reply.raise_for_status()
    return reply.json()
```

## Ideas for ForgeRange (not built)

- Poll `/v1/status` every few minutes and show "network gear backed up" on the white cell dashboard.
- At the start and end of an exercise, `POST /v1/nodes/NAME/backup` for every device, then save the two `oid`s with
  the event. `GET /v1/nodes/NAME/diff?from=START&to=END` then shows exactly what changed on the gear during it.
- A new version during an exercise that nobody planned is a finding: someone changed the config.

## ForgeRange's device list (`PUT /v1/inventory`)

ForgeRange's Range inventory is the one list of devices. Whenever it changes, ForgeRange sends the devices
Oxidized should back up, and which seats belong to which team:

```json
{
 "devices": [
  {"name": "core",   "address": "172.16.12.254", "model": "ios", "group": "core"},
  {"name": "fp-101", "address": "<FIREPOWER_MGMT_IP>", "model": "asa", "group": "firepower", "port": 22}
 ],
 "teams": [{"team": "Red", "seat": 101}],
 "for": "tim"
}
```

- The devices are written to `/etc/direwolf-oxidized/devices.forgerange.csv`. `router.db` is made again from
  `devices.repo.csv` (this folder's `devices.csv`), `devices.local.csv` and that file. **ForgeRange's entry wins**
  for a name. Once ForgeRange lists every device, empty `devices.local.csv`: `GET /v1/inventory` shows, in
  `only_in_server_files`, which devices still come from the files on the server.
- Oxidized is told to read the list again only when `router.db` really changed.
- The teams are written to rangeplay's `/etc/direwolf-ansible/teams.csv` (groups `team_<name>`).
- Logins never travel: the device login stays in Oxidized's config (`install.sh --login`).

## rangeplay changes (`POST /v1/ansible/runs`)

Needs rangeplay on this server (`assets/white/ansible`). The same three things `sudo rangeplay` does:

```json
{"action": "run",   "playbook": "syslog", "limit": "team_red", "vars": {"dw_syslog_server": "172.16.12.30"}, "go": false}
{"action": "lines", "limit": "seat_101", "lines": ["logging host 172.16.12.30"], "parents": "", "go": false}
{"action": "show",  "limit": "core", "command": "show ip route"}
```

Without `"go": true` a run is a **dry run**, like rangeplay itself. `show` never changes anything. `"for"` names the
person who asked (ForgeRange sends the user); it goes in rangeplay's own log with the token's name. A run's answer:
`state` (`queued`, `running`, `done`, `failed`), `rc`, `changed` (devices the PLAY RECAP says changed, or would
change in a dry run) and `output`.

## How the API does root things without being root

The API runs as the `oxapi` user and cannot become root (`NoNewPrivileges`). Writing `router.db` and running
rangeplay both need root. So the API checks a request and drops it in `/var/spool/direwolf-oxapi/queue/`.
`direwolf-oxapi-work.path` sees the file and starts `direwolf-oxapi-work.service` (`oxidized-api work`, root), which
checks the request **again**, does it, and writes the result to `/var/lib/direwolf-oxapi/`, where only root writes.
One request at a time, so two changes never hit a device at once. On the server:

```bash
journalctl -u direwolf-oxapi-work -n 50        # what the worker did
sudo oxidized-api router-db                    # the device list Oxidized would get now
```
