# greyctl API reference (v1)

The range control server's API. ForgeRange's "range ops" module, scripts and the core-check board use it.
It does exactly what the `greyctl` command does: every call runs the same Python function.

License: CC BY-SA 4.0 for this page. Dire Wolf Security.

## The basics

| | |
|---|---|
| Address | `https://172.16.12.40:8443` (WHITECELL). Only sources in `API_ALLOW` (control.conf) get through the firewall. |
| Certificate | Issued by the range CA (`ca.lab`). Clients trust `range-root.crt`. Until a certificate is installed the API is plain HTTP. |
| Login | `Authorization: Bearer grey_...` on every call except `/v1/health`. Make tokens on the server: `greyctl token add NAME SCOPE`. |
| Format | JSON in, JSON out. A POST body is a JSON object (up to 64 KB). |
| Errors | `{"error": "a sentence a person can read"}` with the HTTP code below. |
| Time | A change answers when every grey server has finished. A GeoIP rebuild takes seconds; allow up to 11 minutes before giving up. |
| One at a time | Changes queue behind a lock, so the command line and the API never change the range at the same moment. |
| Log | Every change goes to `/var/lib/greyctl/changes.log` and syslog, with the token's name (`api:forgerange`). |
| Client | `client/greyctl_client.py`: standard library only, copy it into any project. |

**Version promise.** Paths under `/v1` keep their meaning. New calls and new answer fields may be added;
nothing is renamed or removed without a `/v2`. `GET /v1/health` reports the version (`"1.1"` today).
Clients should ignore fields they do not know.

## Scopes

| Scope | Can |
|---|---|
| `read` | Every `GET`. |
| `exercise` | Also teams, domains, exercises, snapshots (except `zero`), the MQTT broker, apply. ForgeRange gets this one. |
| `admin` | Also reset to zero, save or restore `zero`, delete snapshots. Keep it for the teacher. |

## HTTP codes

| Code | Means |
|---|---|
| 200 | Done. |
| 400 | The request is wrong (a bad name, network or field). Nothing changed. |
| 401 | No token, or a wrong one. |
| 403 | The token's scope is too small, or `zero` was asked to be deleted. |
| 404 | No such call, team, domain or snapshot. |
| 409 | It clashes with what is there (the team exists, the network is taken, the exercise is running, MQTT is not connected). |
| 413 | The body is too big. |
| 500 | A problem on the control server itself (for example `registry.py` missing). |
| 502 | A grey server refused or failed. greyctl kept its own record; fix that server, then `POST /v1/apply`. |

## Using it for an exercise (what ForgeRange does at each event phase)

| Event phase | Call |
|---|---|
| Setup / start | `POST /v1/exercises/{tag}/start` with the teams (3 to 5), any extra domains, and the MQTT mode. It saves the snapshot `before-{tag}` first. If any part fails, everything is undone and the answer is an error: the range is never left half-started. |
| During | `GET /v1/info`, `GET /v1/lookup?ip=`, `GET /v1/exercises`. Teams and domains can also be added one at a time (`POST /v1/teams`, `POST /v1/domains` with `"exercise": "{tag}"`). |
| End | `POST /v1/exercises/{tag}/end`. The whole fake internet goes back to `before-{tag}`: the teams, the domains, student registrations made during the exercise, and the MQTT mode. `{"restore": false}` only removes the exercise's own teams and domains. |
| End of semester / year | `POST /v1/reset` (admin). Back to the clean core `zero`, and the MQTT broker's retained messages are wiped. Usually done by hand: `greyctl reset`. |

Tags, team names and snapshot names: lower-case letters, digits and `-`, up to 32 characters
(an exercise tag up to 25, because its snapshot is `before-{tag}`).

Team networks must be seat networks (192.168.101-115 and 201-215, each a `/24`) or networks the registry does not use.
Grey, white, red, transit, city and target networks are refused, so an exercise can never break the core.
greyctl changes what GeoIP, whois, DNS and the registrar say about a network. It does not change routing.

## Calls

### `GET /v1/health` (no token)

```json
{"ok": true, "service": "greyctl", "version": "1.1", "tls": true}
```

Says nothing about the range. For monitoring and the core-check board.

### `GET /v1/info` (read)

```json
{
  "version": "1.1",
  "teams": ["blue1", "blue2"],
  "domains": ["kestre1.lab"],
  "exercises": ["ev7"],
  "changed_at": "2026-12-01T14:02:11Z",
  "snapshots": ["before-ev7", "zero"],
  "zero_saved": true,
  "targets": {
    "registrar": "ok, 14 domains (ssh:root@172.16.11.11)",
    "geoip": "ok, overlay (ssh:root@172.16.11.50)",
    "whois": "ok, ...",
    "dns": "ok, ...",
    "mqtt": "ok, mode secure, anonymous read no (ssh:root@172.16.11.83)"
  }
}
```

Each target is `ok, ...`, `not set (not built yet)` or `PROBLEM: ...`.

### `GET /v1/lookup?ip=192.168.103.5` (read)

What GeoIP and whois say about an address: the registry columns (`network`, `org`, `org_handle`, `asn`, `as_name`,
`domain`, `country`, `region`, `city`, `latitude`, `longitude`, `time_zone`, `use` ...) plus `source`
(`registry.csv line N` or `team blue1`).

### Exercises

`GET /v1/exercises` (read)

```json
{"exercises": [{"tag": "ev7", "teams": ["blue1", "blue2"], "domains": ["kestre1.lab"], "before_snapshot": true}]}
```

`POST /v1/exercises/{tag}/start` (exercise)

```json
{
  "teams": [
    {"name": "blue1", "networks": ["192.168.103.0/24"], "org": "Kestrel Freight", "domain": "kestrel.lab", "a": "192.168.103.1"},
    {"name": "blue2", "networks": ["192.168.104.0/24"], "org": "Osprey Clinics", "domain": "osprey.lab",
     "ns": ["ns1.osprey.lab=192.168.104.10"], "city": "Tokyo"}
  ],
  "domains": [{"name": "kestre1.lab", "a": "172.16.13.50"}],
  "mqtt": {"mode": "secure", "anonymous_read": "no"}
}
```

Answer: `{"started": "ev7", "report": ["snapshot before-ev7 saved", "team blue1: ...", ...]}`.
Leave `exercise` out of the teams and domains: they all get the tag. `mqtt` is optional.
409 if the tag already has teams or domains.

`POST /v1/exercises/{tag}/end` (exercise), body optional: `{"restore": true}` (the default) or `{"restore": false}`.
Answer: `{"ended": "ev7", "report": [...]}`. Restoring `before-{tag}` also removes anything another exercise added after it started.

`POST /v1/exercises/{tag}/clear` (exercise): remove only that tag's teams and domains.
Answer: `{"removed": ["blue1", "kestre1.lab"], "report": [...]}`.

### Teams

`GET /v1/teams` (read): `{"teams": [team, ...]}`

`POST /v1/teams` (exercise)

| Field | Needed | What |
|---|---|---|
| `name` | yes | Team name. |
| `networks` | yes | List of networks, for example `["192.168.103.0/24"]`. |
| `org` | yes | The team's made-up company (up to 64 characters). |
| `domain` | yes | The team's domain, for example `kestrel.lab`. |
| `a` | one of `a`/`ns` | The domain's address. |
| `ns` | one of `a`/`ns` | Up to two name servers, `"host"` or `"host=glue-ip"`, for a team that runs its own DNS. |
| `city` | no | Any city in `registry.csv`. Default: the seat network's own city. Needed for a network that is not a seat. |
| `exercise` | no | Tag. Default `class`. |

Answer: `{"team": {...}, "report": [...]}`. The team record has `name`, `exercise`, `networks`, `org`, `org_handle`
(`T-BLUE1`), `asn` (the next free one from 65000-65499), `as_name`, `domain`, `place`, `dns`, `created_at`.

`DELETE /v1/teams/{name}` (exercise): `{"deleted": "blue1", "report": [...]}`

### Domains

`GET /v1/domains` (read): `{"domains": [{"name", "exercise", "dns", "created_at"}, ...]}`.
Only domains added through greyctl. Students' own registrations live on the registrar.

`POST /v1/domains` (exercise): `{"name": "kestre1.lab", "a": "172.16.13.50", "exercise": "ev7"}` (or `ns` in place of `a`).

`DELETE /v1/domains/{name}` (exercise)

### Snapshots

`GET /v1/snapshots` (read)

```json
{"snapshots": [{"name": "zero", "saved_at": "...", "note": "clean core", "teams": 0, "registrar_domains": 12, "mqtt_mode": "open"}]}
```

`POST /v1/snapshots` (exercise; `zero` needs admin): `{"name": "before-lab4", "note": "...", "replace": false}`

`POST /v1/snapshots/{name}/restore` (exercise; `zero` needs admin)

`DELETE /v1/snapshots/{name}` (admin; `zero` can only be replaced, never deleted)

A snapshot holds: greyctl's teams and domains, every domain on the registrar (students' included) and whether
registration is open, and the MQTT broker's mode and anonymous-read setting.
It does not hold: CA certificates, MQTT logins, Proxmox VMs.

### Package mirror

`GET /v1/mirror` (read): `{"mirror": {"offline": "no", "service": "active", "cache": "40G"}}`

`POST /v1/mirror` (exercise): `{"offline": "yes"|"no"}`. `yes` = CLOSED mode: mirror.lab never asks the internet
and hands out its copy at once. Answer: `{"report": [...], "mirror": {...}}`. Snapshots, exercise end and reset do
not change it. 409 when `MIRROR` is not set in `control.conf`.

### MQTT broker

`GET /v1/mqtt` (read): `{"mqtt": {"mode": "secure", "anonymous_read": "no", "tls": "no", "service": "active", "users": "teacher monitor ..."}}`

`POST /v1/mqtt` (exercise): `{"mode": "open"|"secure", "anonymous_read": "yes"|"no"}`, either or both.
Answer: `{"report": [...], "mqtt": {...}}`. Setting what is already set is fine (nothing happens).

`POST /v1/mqtt/clear` (exercise): the broker forgets its retained messages. Tiles publish their state again within seconds.

409 on all three when `MQTT` is not set in control.conf. Logins are never made or shown through the API.

### Other

`POST /v1/apply` (exercise): send everything to every grey server again. Safe to repeat. Use it after fixing a server that failed.

`POST /v1/reset` (admin): restore `zero` and clear MQTT's retained messages. `{"restored": "zero", "report": [...]}`

## Example

```bash
TOKEN=...        # from: greyctl token add NAME SCOPE  (never in git, never in a post)
curl -s --cacert range-root.crt https://172.16.12.40:8443/v1/health
curl -s --cacert range-root.crt -H "Authorization: Bearer $TOKEN" https://172.16.12.40:8443/v1/info
curl -s --cacert range-root.crt -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d @ev7.json https://172.16.12.40:8443/v1/exercises/ev7/start
```

```python
from greyctl_client import GreyctlClient
grey = GreyctlClient("https://172.16.12.40:8443", token=TOKEN, cafile="range-root.crt")
grey.exercise_start("ev7", teams=[...], mqtt={"mode": "secure"})
grey.exercise_end("ev7")
```
