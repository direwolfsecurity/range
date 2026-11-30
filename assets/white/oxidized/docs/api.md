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
sudo bash install.sh --token forgerange config     # for ForgeRange
sudo bash install.sh --token tim read              # for looking only
sudo oxidized-api token list                       # names and scopes, never the tokens
sudo oxidized-api token del tim
```

| Scope | Can |
|---|---|
| `read` | Status, the device list, each device's list of versions |
| `config` | Also the saved configs and the diffs between versions |
| `control` | Also "back up this device now" and "read the device list again" |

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
