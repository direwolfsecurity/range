#!/usr/bin/env python3
# oxidized-api.py - the range's config backup API, for ForgeRange and scripts.
#
# Oxidized has its own web API (oxidized-web), but it has no login, and its device list
# can show login details. This small server sits in front of it:
#   - every request needs a token:  Authorization: Bearer oxi_...
#   - it hands out status, versions, configs and diffs as clean JSON, never device logins
#   - it uses the same token and scope idea as greyctl (assets/white/control)
#
# Status comes from Oxidized (it is only in Oxidized's memory). Versions, configs and diffs
# come straight from the local git repo Oxidized saves into.
#
# Usage:
#   oxidized-api serve                       run the API (systemd does this)
#   oxidized-api status                      the backup table, on this machine
#   oxidized-api token add forgerange config make a token (shown once; only its SHA-256 is kept)
#   oxidized-api token list | token del NAME
#   oxidized-api router-db                   print router.db made from the device lists (install.sh)
#   oxidized-api work                        do queued requests, as root (systemd starts it)
#
# Standard library only. License: GPL-3.0, Dire Wolf Security.
from __future__ import annotations

import argparse
import datetime
import hashlib
import http.server
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

SETTINGS = "/etc/direwolf-oxidized/api.conf"

# Each scope can do everything the one before it can.
#   read     status, the device list, the list of versions
#   config   also the saved configs and the diffs between versions
#   control  also "back up this device now", "read the device list again",
#            "here is the device and team list" (ForgeRange) and "run this rangeplay change"
SCOPES = ("read", "config", "control")

API_VERSION = 1


class ApiError(Exception):
    """A problem to send back. status is the HTTP code."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def read_conf(path: str = SETTINGS) -> dict:
    """Read KEY="value" lines. Missing keys get the defaults below."""
    conf = {
        "OXIDIZED_URL": "http://127.0.0.1:8888",
        "REPO": "/var/lib/oxidized/configs.git",
        "TOKENS": "/etc/direwolf-oxidized/tokens.json",
        "LISTEN": "127.0.0.1",
        "PORT": "8890",
        "INTERVAL": "3600",
        "REMOVE_SECRETS": "true",
        "OXIDIZED_VERSION": "",
        "OXIDIZED_WEB_VERSION": "",
        # The device and team list from ForgeRange, and rangeplay runs (see "ForgeRange's
        # inventory" below). The API only drops requests in SPOOL; a root worker does them.
        "SPOOL": "/var/spool/direwolf-oxapi",
        "RESULTS": "/var/lib/direwolf-oxapi",
        "ETC": "/etc/direwolf-oxidized",
        "ROUTER_DB": "/var/lib/oxidized/router.db",
        "SERVICE_USER": "oxidized",
        "ANSIBLE_ETC": "/etc/direwolf-ansible",
        "RANGEPLAY": "/usr/local/sbin/rangeplay",
    }
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                conf[key.strip()] = value.strip().strip('"')
    return conf


# ---------------------------------------------------------------------------
# Tokens (the same idea as greyctl: shown once, only the SHA-256 is kept)
# ---------------------------------------------------------------------------

def read_tokens(conf: dict) -> list[dict]:
    try:
        with open(conf["TOKENS"], encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def write_tokens(conf: dict, tokens: list[dict]) -> None:
    path = conf["TOKENS"]
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=1)
    os.chmod(tmp, 0o640)
    if os.path.exists(path):
        st = os.stat(path)
        os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)


def check_name(name: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", name):
        raise ApiError("a token name is lowercase letters, numbers, - and _ (up to 32)")


def token_add(conf: dict, name: str, scope: str) -> str:
    check_name(name)
    if scope not in SCOPES:
        raise ApiError("scope must be one of: " + ", ".join(SCOPES))
    tokens = [t for t in read_tokens(conf) if t["name"] != name]
    token = "oxi_" + secrets.token_urlsafe(32)
    tokens.append({"name": name, "scope": scope,
                   "sha256": hashlib.sha256(token.encode()).hexdigest(),
                   "made": now_iso()})
    write_tokens(conf, tokens)
    return token


def token_del(conf: dict, name: str) -> bool:
    tokens = read_tokens(conf)
    kept = [t for t in tokens if t["name"] != name]
    write_tokens(conf, kept)
    return len(kept) != len(tokens)


def token_check(conf: dict, token: str) -> tuple[str, str] | None:
    """Returns (name, scope) for a good token, or None."""
    digest = hashlib.sha256((token or "").encode()).hexdigest()
    for t in read_tokens(conf):
        if secrets.compare_digest(t["sha256"], digest):
            return t["name"], t["scope"]
    return None


def scope_allows(have: str, need: str) -> bool:
    return SCOPES.index(have) >= SCOPES.index(need)


# ---------------------------------------------------------------------------
# Talking to Oxidized and its git repo
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_iso(text: str | None) -> str | None:
    """Oxidized writes times like "2026-11-29 23:56:42 UTC". Turn that into ISO 8601."""
    if not text or text in ("never", "unknown"):
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M:%S %z"):
        try:
            t = datetime.datetime.strptime(text, fmt)
        except ValueError:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=datetime.timezone.utc)
        return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return text


def age_seconds(iso: str | None) -> int | None:
    if not iso:
        return None
    t = datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    return int((datetime.datetime.now(datetime.timezone.utc) - t).total_seconds())


def oxidized_get(conf: dict, path: str):
    """GET a JSON answer from oxidized-web (it listens only on this machine)."""
    url = conf["OXIDIZED_URL"].rstrip("/") + path
    try:
        with urllib.request.urlopen(url, timeout=10) as reply:
            return json.load(reply)
    except (urllib.error.URLError, OSError) as e:
        raise ApiError("Oxidized is not answering (%s). On the server: systemctl status oxidized" % e, 503)


def git(conf: dict, *args: str) -> str:
    """Run git on the backup repo, read only. safe.directory: the repo belongs to the oxidized user."""
    cmd = ["git", "-c", "safe.directory=*", "--git-dir", conf["REPO"]] + list(args)
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if done.returncode != 0:
        raise ApiError("git: " + (done.stderr.strip() or "failed")[:200], 404)
    return done.stdout


def clean_node(raw: dict) -> dict:
    """One device, without the vars Oxidized keeps for it (they can hold logins)."""
    last = raw.get("last") or {}
    return {
        "name": raw["name"],
        "full_name": raw.get("full_name") or raw["name"],
        "group": raw.get("group") or "default",
        "ip": raw.get("ip"),
        "model": raw.get("model"),
        "status": last.get("status") or "never",
        "last_start": to_iso(last.get("start")),
        "last_end": to_iso(last.get("end")),
        "last_seconds": round(last["time"], 1) if last.get("time") is not None else None,
        "last_change": to_iso(raw.get("mtime")),
    }


def all_nodes(conf: dict) -> list[dict]:
    nodes = [clean_node(n) for n in oxidized_get(conf, "/nodes.json")]
    return sorted(nodes, key=lambda n: n["full_name"])


def find_node(conf: dict, name: str) -> dict:
    for node in all_nodes(conf):
        if name in (node["name"], node["full_name"]):
            return node
    raise ApiError("no device called %s" % name, 404)


def repo_path(node: dict) -> str:
    """Where the device's config is in the repo: group/name (one repo for all groups)."""
    return node["full_name"]


def versions(conf: dict, node: dict) -> list[dict]:
    """Every saved version of one device, newest first."""
    try:
        out = git(conf, "log", "--format=%H%x09%cI%x09%s", "--", repo_path(node))
    except ApiError:
        return []                      # no backup yet: the repo may not exist
    found = []
    for line in out.splitlines():
        oid, when, message = line.split("\t", 2)
        when = datetime.datetime.fromisoformat(when).astimezone(datetime.timezone.utc)
        found.append({"oid": oid, "time": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "message": message})
    return found


def check_oid(conf: dict, node: dict, oid: str | None) -> str:
    """An oid from the query string must be one of this device's versions. Empty = newest."""
    known = versions(conf, node)
    if not known:
        raise ApiError("no backup of %s yet" % node["name"], 404)
    if not oid:
        return known[0]["oid"]
    for v in known:
        if v["oid"].startswith(oid.lower()) and len(oid) >= 7:
            return v["oid"]
    raise ApiError("%s has no version %s" % (node["name"], oid), 404)


def config_at(conf: dict, node: dict, oid: str | None) -> dict:
    oid = check_oid(conf, node, oid)
    text = git(conf, "show", "%s:%s" % (oid, repo_path(node)))
    return {"device": node["name"], "oid": oid, "secrets_hidden": conf["REMOVE_SECRETS"] == "true",
            "config": text}


def diff_between(conf: dict, node: dict, old: str | None, new: str | None) -> dict:
    """The change between two versions. No versions given: the newest change."""
    known = versions(conf, node)
    new = check_oid(conf, node, new)
    if old:
        old = check_oid(conf, node, old)
    else:
        oids = [v["oid"] for v in known]
        position = oids.index(new)
        if position + 1 >= len(oids):
            return {"device": node["name"], "from": None, "to": new, "added": 0, "removed": 0,
                    "patch": "", "note": "this is the first backup: nothing to compare with"}
        old = oids[position + 1]
    path = repo_path(node)
    patch = git(conf, "diff", old, new, "--", path)
    numbers = git(conf, "diff", "--numstat", old, new, "--", path).split()
    added = int(numbers[0]) if numbers else 0
    removed = int(numbers[1]) if numbers else 0
    return {"device": node["name"], "from": old, "to": new, "added": added, "removed": removed,
            "patch": patch}


def status(conf: dict) -> dict:
    """The one call ForgeRange polls: is every device backed up?"""
    nodes = all_nodes(conf)
    interval = int(conf["INTERVAL"])
    ok, failing, never, late = [], [], [], []
    for node in nodes:
        if node["status"] == "never":
            never.append(node["name"])
        elif node["status"] != "success":
            failing.append(node["name"])
        else:
            ok.append(node["name"])
            # A good backup older than two rounds means Oxidized has stopped trying.
            age = age_seconds(node["last_end"])
            if age is not None and age > 2 * interval + 600:
                late.append(node["name"])
    ends = [n["last_end"] for n in nodes if n["last_end"]]
    return {
        "healthy": bool(nodes) and not failing and not never and not late,
        "devices": len(nodes),
        "ok": len(ok),
        "failing": failing,
        "never": never,
        "late": late,
        "newest_attempt": max(ends) if ends else None,
        "oldest_attempt": min(ends) if ends else None,
        "interval_seconds": interval,
        "nodes": nodes,
    }


def info(conf: dict) -> dict:
    return {"service": "oxidized", "api_version": API_VERSION,
            "oxidized": conf["OXIDIZED_VERSION"], "oxidized_web": conf["OXIDIZED_WEB_VERSION"],
            "interval_seconds": int(conf["INTERVAL"]), "secrets_hidden": conf["REMOVE_SECRETS"] == "true",
            "scopes": list(SCOPES), "time": now_iso()}


def backup_now(conf: dict, node: dict, who: str) -> dict:
    """Put the device at the front of Oxidized's queue. The answer comes back before the backup ends:
    poll /v1/nodes/NAME and watch last_end change."""
    oxidized_get(conf, "/node/next/%s.json" % urllib.parse.quote(node["name"]))
    return {"device": node["name"], "queued": True, "by": who}


def reload_list(conf: dict) -> dict:
    oxidized_get(conf, "/reload.json")
    return {"reloaded": True, "devices": len(all_nodes(conf))}


# ---------------------------------------------------------------------------
# ForgeRange's inventory, and rangeplay runs
#
# ForgeRange keeps the one list of range devices. It sends the devices Oxidized should back up,
# and which seats belong to which team, with PUT /v1/inventory. It can also ask for a rangeplay
# change (POST /v1/ansible/runs). Both need root on this server (router.db, the device logins),
# and this API runs as a plain user with no way to become root. So the API only checks a
# request and drops it in SPOOL/queue. A systemd path unit sees the file and starts
# "oxidized-api work" as root, which checks it AGAIN (never trust the spool), does it, and
# writes the result to RESULTS, which only root can write and the API can read.
# ---------------------------------------------------------------------------

DEVICE_NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
MODEL_OK = re.compile(r"^[a-z0-9_]{1,30}$")
GROUP_OK = re.compile(r"^[a-z0-9_-]{1,30}$")
# rangeplay's own rules: a LIMIT never starts with "-"; extra variables start with dw_.
LIMIT_OK = re.compile(r"^[A-Za-z0-9_*!][A-Za-z0-9_.:*!&-]{0,199}$")
VAR_NAME_OK = re.compile(r"^dw_[a-z0-9_]{1,40}$")
PLAYBOOK_OK = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
WHO_OK = re.compile(r"[^A-Za-z0-9@._:/-]")
REQUEST_ID_OK = re.compile(r"^\d{8}T\d{12}-[0-9a-f]{8}$")
MAX_DEVICES = 2000
MAX_TEAM_ROWS = 2000
MAX_BODY = 1_000_000
RUN_TIMEOUT = 30 * 60


def one_line(value, what: str, longest: int = 300) -> str:
    """A single line of text: no line breaks, not too long."""
    if not isinstance(value, str):
        raise ApiError("%s must be text" % what, 422)
    if "\n" in value or "\r" in value or "\x00" in value:
        raise ApiError("%s must be one line" % what, 422)
    if len(value) > longest:
        raise ApiError("%s is longer than %d characters" % (what, longest), 422)
    return value


def clean_device(raw) -> dict:
    """One device for router.db: name, address, model, group, ssh port."""
    if not isinstance(raw, dict):
        raise ApiError("each device is an object", 422)
    name = str(raw.get("name", ""))
    if not DEVICE_NAME_OK.match(name):
        raise ApiError("device name %r: letters, numbers, dot, dash, underscore" % name[:40], 422)
    try:
        address = str(ipaddress.ip_address(str(raw.get("address", "")).strip()))
    except ValueError:
        raise ApiError("device %s: %r is not an IP address" % (name, str(raw.get("address"))[:40]), 422)
    model = str(raw.get("model", "")).strip().lower()
    if not MODEL_OK.match(model):
        raise ApiError("device %s: model %r is not an Oxidized model name (ios, asa, ...)" % (name, model[:30]), 422)
    group = str(raw.get("group") or "default").strip().lower()
    if not GROUP_OK.match(group):
        raise ApiError("device %s: group %r: lowercase letters, numbers, - and _" % (name, group[:30]), 422)
    port = raw.get("port") or 22
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ApiError("device %s: port must be a number from 1 to 65535" % name, 422)
    return {"name": name, "address": address, "model": model, "group": group, "port": port}


def clean_team_row(raw) -> dict:
    """One team,seat line for rangeplay's teams.csv."""
    if not isinstance(raw, dict):
        raise ApiError("each team row is an object", 422)
    team = one_line(raw.get("team", ""), "team name", 80).replace(",", " ").strip()
    seat = raw.get("seat")
    if not team:
        raise ApiError("a team row needs a team name", 422)
    if not isinstance(seat, int) or isinstance(seat, bool) or not 1 <= seat <= 999:
        raise ApiError("team %s: seat must be a number from 1 to 999" % team, 422)
    return {"team": team, "seat": seat}


def clean_inventory(body) -> dict:
    """PUT /v1/inventory body -> the checked request. Raises ApiError (422) on anything odd."""
    if not isinstance(body, dict):
        raise ApiError("send a JSON object: {\"devices\": [...], \"teams\": [...]}", 422)
    devices = body.get("devices")
    teams = body.get("teams", [])
    if not isinstance(devices, list) or not isinstance(teams, list):
        raise ApiError("devices and teams must be lists", 422)
    if len(devices) > MAX_DEVICES or len(teams) > MAX_TEAM_ROWS:
        raise ApiError("too many devices or team rows", 422)
    cleaned = [clean_device(d) for d in devices]
    names = [d["name"] for d in cleaned]
    doubles = sorted({n for n in names if names.count(n) > 1})
    if doubles:
        raise ApiError("device names must be unique: " + ", ".join(doubles), 422)
    return {"kind": "inventory", "devices": cleaned, "teams": [clean_team_row(t) for t in teams]}


def clean_run(body) -> dict:
    """POST /v1/ansible/runs body -> the checked request.

    action "run":   a playbook on LIMIT, with dw_ variables
    action "lines": config lines on LIMIT (optionally inside one section, "parents")
    action "show":  one "show ..." command on LIMIT; never changes anything
    Without "go": true, run and lines are a dry run (rangeplay's own default)."""
    if not isinstance(body, dict):
        raise ApiError("send a JSON object", 422)
    action = body.get("action", "run")
    limit = str(body.get("limit", ""))
    if not LIMIT_OK.match(limit):
        raise ApiError("limit: device or group names with : between them (example: seat_101:core)", 422)
    go = body.get("go", False) is True
    out = {"kind": "ansible", "action": action, "limit": limit, "go": go}
    if action == "run":
        playbook = str(body.get("playbook", ""))
        if not PLAYBOOK_OK.match(playbook):
            raise ApiError("playbook: the name from the list (example: syslog)", 422)
        variables = body.get("vars") or {}
        if not isinstance(variables, dict) or len(variables) > 20:
            raise ApiError("vars must be an object of up to 20 dw_name: value pairs", 422)
        clean = {}
        for key, value in variables.items():
            if not VAR_NAME_OK.match(str(key)):
                raise ApiError("variable names start with dw_ (got %s)" % str(key)[:40], 422)
            clean[key] = one_line(value, key)
        out.update(playbook=playbook, vars=clean)
    elif action == "lines":
        lines = body.get("lines")
        if not isinstance(lines, list) or not 1 <= len(lines) <= 50:
            raise ApiError("lines: a list of 1 to 50 config lines", 422)
        clean_lines = []
        for line in lines:
            line = one_line(line, "a config line").strip()
            if not line or line in ("--go", "--in"):
                raise ApiError("a config line can't be empty, --go or --in", 422)
            clean_lines.append(line)
        parents = body.get("parents") or ""
        if parents:
            parents = one_line(parents, "parents").strip()
        out.update(lines=clean_lines, parents=parents)
    elif action == "show":
        command = one_line(body.get("command", ""), "command").strip()
        if not command.startswith("show "):
            raise ApiError('only "show ..." commands here', 422)
        out.update(command=command, go=False)
    else:
        raise ApiError("action is run, lines or show", 422)
    return out


def new_request_id() -> str:
    # Microseconds too, so requests sort in the order they came in.
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    return "%s-%s" % (stamp, secrets.token_hex(4))


def enqueue(conf: dict, request: dict, who: str, body=None) -> dict:
    """Write a checked request where the root worker will find it. Answers at once.
    "by" is the token's name, plus the person ForgeRange says asked ("for" in the body)."""
    request = dict(request)
    request["id"] = new_request_id()
    person = body.get("for") if isinstance(body, dict) else None
    if isinstance(person, str) and person.strip():
        who = "%s/%s" % (who, person.strip())
    request["by"] = WHO_OK.sub("_", who)[:80]
    request["queued_at"] = now_iso()
    queue = os.path.join(conf["SPOOL"], "queue")
    os.makedirs(queue, exist_ok=True)
    tmp = os.path.join(conf["SPOOL"], request["id"] + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(request, f)
    # Rename into the queue only when the file is whole, so the worker never reads half of it.
    os.replace(tmp, os.path.join(queue, request["id"] + ".json"))
    return {"id": request["id"], "queued": True}


def read_result(conf: dict, request_id: str) -> dict | None:
    if not REQUEST_ID_OK.match(request_id):
        return None
    path = os.path.join(conf["RESULTS"], "runs", request_id + ".json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def queued_ids(conf: dict) -> list[str]:
    try:
        names = os.listdir(os.path.join(conf["SPOOL"], "queue"))
    except FileNotFoundError:
        return []
    return sorted(n[:-5] for n in names if n.endswith(".json") and REQUEST_ID_OK.match(n[:-5]))


def inventory_state(conf: dict) -> dict:
    """GET /v1/inventory: the last list ForgeRange sent, and whether one is still waiting."""
    last = None
    try:
        with open(os.path.join(conf["RESULTS"], "inventory.json"), encoding="utf-8") as f:
            last = json.load(f)
    except (FileNotFoundError, ValueError):
        pass
    waiting = []
    for request_id in queued_ids(conf):
        try:
            with open(os.path.join(conf["SPOOL"], "queue", request_id + ".json"), encoding="utf-8") as f:
                if json.load(f).get("kind") == "inventory":
                    waiting.append(request_id)
        except (OSError, ValueError):
            continue
    return {"waiting": waiting, "last": last}


def ansible_state(conf: dict) -> dict:
    """GET /v1/ansible: rangeplay's playbooks, devices and groups, as the worker last saw them."""
    try:
        with open(os.path.join(conf["RESULTS"], "ansible.json"), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {"installed": os.path.exists(conf["RANGEPLAY"]), "playbooks": [], "hosts": [], "groups": [],
                "updated": None, "note": "not read yet: it is read after the first inventory or run"}


def list_runs(conf: dict, count: int = 50) -> dict:
    folder = os.path.join(conf["RESULTS"], "runs")
    try:
        names = sorted((n for n in os.listdir(folder) if n.endswith(".json")), reverse=True)
    except FileNotFoundError:
        names = []
    runs = []
    for name in names[:count]:
        r = read_result(conf, name[:-5])
        if r and r.get("kind") == "ansible":
            r.pop("output", None)
            runs.append(r)
    queued = [{"id": i, "state": "queued"} for i in queued_ids(conf)]
    return {"queued": queued, "runs": runs}


def run_detail(conf: dict, request_id: str, offset: int) -> dict:
    """One run, and its output from byte OFFSET on (so a page can follow along)."""
    result = read_result(conf, request_id)
    if result is None:
        if request_id in queued_ids(conf):
            return {"id": request_id, "state": "queued", "output": "", "next_offset": 0}
        raise ApiError("no run %s" % request_id, 404)
    output = ""
    log = os.path.join(conf["RESULTS"], "runs", request_id + ".log")
    try:
        with open(log, "rb") as f:
            f.seek(max(0, offset))
            output = f.read(400_000).decode("utf-8", "replace")
            offset = f.tell()
    except FileNotFoundError:
        offset = 0
    result = dict(result)
    result["output"] = output
    result["next_offset"] = offset
    return result


# ---- the root worker ------------------------------------------------------

def read_device_file(path: str) -> list[dict]:
    """name,address,model,group[,ssh port] lines. Bad lines are left out (and said)."""
    found = []
    if not os.path.exists(path):
        return found
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip().replace("\r", "")
            if not line or line.startswith("#"):
                continue
            cols = [c.strip() for c in line.split(",")]
            try:
                found.append(clean_device({
                    "name": cols[0], "address": cols[1], "model": cols[2],
                    "group": cols[3] if len(cols) > 3 else "",
                    "port": int(cols[4]) if len(cols) > 4 and cols[4].isdigit() else 22}))
            except (ApiError, IndexError) as e:
                print("   left out a line of %s: %s" % (path, e), file=sys.stderr)
    return found


def device_sources(conf: dict) -> list[tuple[str, str]]:
    """The device lists, in order. A later list wins over an earlier one for the same name,
    so ForgeRange's list (last) wins over the files kept on this server."""
    etc = conf["ETC"]
    return [("repo", os.path.join(etc, "devices.repo.csv")),
            ("local", os.path.join(etc, "devices.local.csv")),
            ("forgerange", os.path.join(etc, "devices.forgerange.csv"))]


def router_db_text(conf: dict) -> tuple[str, dict]:
    """router.db, made from every device list. Also says where each device came from."""
    merged: dict[str, dict] = {}
    source_of: dict[str, str] = {}
    for source, path in device_sources(conf):
        for device in read_device_file(path):
            merged[device["name"]] = device
            source_of[device["name"]] = source
    lines = ["# Made by oxidized-api from devices.repo.csv, devices.local.csv and devices.forgerange.csv",
             "# (ForgeRange's list wins). Don't edit: it is made again on every change."]
    for name in sorted(merged):
        d = merged[name]
        lines.append("%s,%s,%s,%s,%d" % (d["name"], d["address"], d["model"], d["group"], d["port"]))
    return "\n".join(lines) + "\n", source_of


def write_file(path: str, text: str, mode: int, owner: str | None = None) -> bool:
    """Write a file whole (temp file + rename). True if it changed."""
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except FileNotFoundError:
        pass
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    if owner:
        import pwd                      # only on the server, as root
        pw = pwd.getpwnam(owner)
        os.chown(tmp, pw.pw_uid, pw.pw_gid)
    os.replace(tmp, path)
    return True


def teams_csv_text(rows: list[dict]) -> str:
    lines = ["# teams.csv for rangeplay. Written by ForgeRange (through oxidized-api). Edit teams in",
             "# ForgeRange, not here: the next change there writes this file again."]
    for row in sorted(rows, key=lambda r: (r["team"].lower(), r["seat"])):
        lines.append("%s,%d" % (row["team"], row["seat"]))
    return "\n".join(lines) + "\n"


def apply_inventory(conf: dict, request: dict) -> dict:
    """Write ForgeRange's devices and teams, make router.db again, tell Oxidized and rangeplay."""
    checked = clean_inventory(request)            # never trust the spool
    etc = conf["ETC"]
    lines = ["# devices.forgerange.csv - written by ForgeRange (through oxidized-api). Don't edit:",
             "# change the device in ForgeRange's Range inventory instead."]
    for d in checked["devices"]:
        lines.append("%s,%s,%s,%s,%d" % (d["name"], d["address"], d["model"], d["group"], d["port"]))
    write_file(os.path.join(etc, "devices.forgerange.csv"), "\n".join(lines) + "\n", 0o644)

    text, source_of = router_db_text(conf)
    changed = write_file(conf["ROUTER_DB"], text, 0o640, conf["SERVICE_USER"])
    reloaded = False
    note = ""
    if changed:
        try:
            oxidized_get(conf, "/reload.json")
            reloaded = True
        except ApiError as e:
            note = str(e)

    teams_written = False
    if os.path.isdir(conf["ANSIBLE_ETC"]):
        teams_written = write_file(os.path.join(conf["ANSIBLE_ETC"], "teams.csv"),
                                   teams_csv_text(checked["teams"]), 0o644)
    elif checked["teams"]:
        note = (note + " " if note else "") + "rangeplay is not installed here, so teams.csv was not written."

    not_forgerange = sorted(n for n, s in source_of.items() if s != "forgerange")
    return {
        "devices_from_forgerange": len(checked["devices"]),
        "devices_in_oxidized": len(source_of),
        "only_in_server_files": not_forgerange,
        "router_db_changed": changed,
        "oxidized_reloaded": reloaded,
        "team_rows": len(checked["teams"]),
        "teams_csv_changed": teams_written,
        "note": note.strip(),
    }


def rangeplay_argv(conf: dict, request: dict) -> list[str]:
    """The rangeplay command for a checked run request. A list, never a shell line."""
    r = clean_run(request)                        # never trust the spool
    argv = [conf["RANGEPLAY"]]
    if r["action"] == "show":
        return argv + ["show", r["limit"], r["command"]]
    if r["action"] == "lines":
        argv += ["lines", r["limit"]] + r["lines"]
        if r["parents"]:
            argv += ["--in", r["parents"]]
    else:
        argv += ["run", r["playbook"], r["limit"]]
        for key in sorted(r["vars"]):
            argv += ["-e", "%s=%s" % (key, r["vars"][key])]
    if r["go"]:
        argv.append("--go")
    return argv


def changed_devices(output: str) -> list[str]:
    """Devices the PLAY RECAP says changed (or would change, in a dry run)."""
    hosts = []
    for line in output.splitlines():
        m = re.match(r"^(\S+)\s*:\s*ok=\d+\s+changed=(\d+)", line)
        if m and int(m.group(2)) > 0:
            hosts.append(m.group(1))
    return hosts


def save_result(conf: dict, result: dict) -> None:
    folder = os.path.join(conf["RESULTS"], "runs")
    os.makedirs(folder, mode=0o750, exist_ok=True)
    write_file(os.path.join(folder, result["id"] + ".json"), json.dumps(result, indent=1), 0o640)


def do_run(conf: dict, request: dict) -> dict:
    result = {"id": request["id"], "kind": "ansible", "by": request.get("by", "?"),
              "queued_at": request.get("queued_at"), "started_at": now_iso(), "finished_at": None,
              "state": "running", "rc": None, "changed": []}
    for key in ("action", "playbook", "limit", "go", "command", "lines", "parents"):
        if key in request:
            result[key] = request[key]
    try:
        argv = rangeplay_argv(conf, request)
    except ApiError as e:
        result.update(state="failed", error=str(e), finished_at=now_iso())
        save_result(conf, result)
        return result
    if not os.path.exists(conf["RANGEPLAY"]):
        result.update(state="failed", error="rangeplay is not installed on this server "
                      "(range assets/white/ansible/install.sh)", finished_at=now_iso())
        save_result(conf, result)
        return result
    save_result(conf, result)
    log = os.path.join(conf["RESULTS"], "runs", request["id"] + ".log")
    env = dict(os.environ)
    env["DWA_WHO"] = result["by"]                 # rangeplay writes it in its own run log
    output = []
    with open(log, "w", encoding="utf-8") as f:
        os.chmod(log, 0o640)
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        assert proc.stdout is not None
        started = datetime.datetime.now()
        for line in proc.stdout:
            f.write(line)
            f.flush()
            output.append(line)
            if (datetime.datetime.now() - started).total_seconds() > RUN_TIMEOUT:
                proc.kill()
                f.write("\nStopped: the run took longer than %d minutes.\n" % (RUN_TIMEOUT // 60))
                break
        rc = proc.wait()
    result.update(state="done" if rc == 0 else "failed", rc=rc, finished_at=now_iso(),
                  changed=changed_devices("".join(output)))
    save_result(conf, result)
    return result


def refresh_ansible(conf: dict) -> None:
    """Save rangeplay's playbooks, devices and groups for GET /v1/ansible."""
    state = {"installed": os.path.exists(conf["RANGEPLAY"]), "playbooks": [], "hosts": [], "groups": [],
             "skipped": [], "updated": now_iso(), "note": ""}
    if state["installed"]:
        for what in ("list", "hosts"):
            argv = [conf["RANGEPLAY"], what, "--json"] + (["all"] if what == "hosts" else [])
            done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
            if done.returncode != 0:
                state["note"] = "rangeplay %s: %s" % (what, (done.stderr.strip() or "failed")[:300])
                continue
            try:
                state.update(json.loads(done.stdout))
            except ValueError:
                state["note"] = "rangeplay %s --json gave no JSON (update rangeplay)" % what
    os.makedirs(conf["RESULTS"], mode=0o750, exist_ok=True)
    write_file(os.path.join(conf["RESULTS"], "ansible.json"), json.dumps(state, indent=1), 0o640)


def read_request(path: str) -> dict | None:
    """Read one queued request safely: a plain file, not a link, not huge."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not (st.st_mode & 0o170000 == 0o100000) or st.st_size > MAX_BODY:
            return None
        with os.fdopen(fd, encoding="utf-8") as f:
            fd = -1
            data = json.load(f)
    except (OSError, ValueError):
        return None
    finally:
        if fd != -1:
            os.close(fd)
    return data if isinstance(data, dict) else None


def work(conf: dict) -> int:
    """Do every queued request (systemd's path unit starts this as root).
    The newest inventory replaces older ones; then rangeplay runs, oldest first."""
    queue = os.path.join(conf["SPOOL"], "queue")
    os.makedirs(os.path.join(conf["RESULTS"], "runs"), mode=0o750, exist_ok=True)
    ids = queued_ids(conf)
    requests = []
    for request_id in ids:
        path = os.path.join(queue, request_id + ".json")
        request = read_request(path)
        try:
            os.remove(path)
        except OSError:
            pass
        if request is None:
            print("skipped %s: not a readable request" % request_id, file=sys.stderr)
            continue
        request["id"] = request_id
        requests.append(request)

    inventories = [r for r in requests if r.get("kind") == "inventory"]
    touched_ansible = False
    if inventories:
        newest = inventories[-1]
        state = {"id": newest["id"], "by": newest.get("by", "?"), "queued_at": newest.get("queued_at"),
                 "applied_at": now_iso(), "replaced": [r["id"] for r in inventories[:-1]]}
        try:
            state.update(ok=True, **apply_inventory(conf, newest))
        except ApiError as e:
            state.update(ok=False, error=str(e))
        write_file(os.path.join(conf["RESULTS"], "inventory.json"), json.dumps(state, indent=1), 0o640)
        print("inventory %s: %s" % (newest["id"], "ok" if state["ok"] else state["error"]))
        touched_ansible = True

    for request in requests:
        if request.get("kind") == "ansible":
            result = do_run(conf, request)
            print("run %s: %s rc=%s" % (result["id"], result["state"], result["rc"]))
            touched_ansible = True
        elif request.get("kind") == "refresh":
            touched_ansible = True

    if touched_ansible:
        try:
            refresh_ansible(conf)
        except (OSError, subprocess.SubprocessError) as e:
            print("could not read rangeplay's lists: %s" % e, file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# The web server
# ---------------------------------------------------------------------------

def route(method: str, path: str) -> tuple[str, str, str | None]:
    """Which action a request is. Returns (action, scope it needs, device name or None)."""
    parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
    if not parts or parts[0] != "v1":
        raise ApiError("not found (the API is under /v1/)", 404)
    parts = parts[1:]
    if method == "GET" and parts == ["info"]:
        return "info", "read", None
    if method == "GET" and parts == ["status"]:
        return "status", "read", None
    if method == "GET" and parts == ["nodes"]:
        return "nodes", "read", None
    if method == "POST" and parts == ["reload"]:
        return "reload", "control", None
    if parts == ["inventory"]:
        if method == "GET":
            return "inventory", "read", None
        if method == "PUT":
            return "inventory_put", "control", None
    if method == "GET" and parts == ["ansible"]:
        return "ansible", "read", None
    if parts == ["ansible", "runs"]:
        if method == "GET":
            return "runs", "read", None
        if method == "POST":
            return "run_post", "control", None
    # A run's output can show config lines, so it needs the config scope, like a saved config.
    if method == "GET" and len(parts) == 3 and parts[:2] == ["ansible", "runs"]:
        return "run", "config", parts[2]
    # Device names may contain "/" when given as group/name, so the action is the last part.
    if parts and parts[0] == "nodes" and len(parts) >= 2:
        last = parts[-1]
        if method == "GET" and last in ("versions", "config", "diff") and len(parts) >= 3:
            scope = "read" if last == "versions" else "config"
            return last, scope, "/".join(parts[1:-1])
        if method == "POST" and last == "backup" and len(parts) >= 3:
            return "backup", "control", "/".join(parts[1:-1])
        if method == "GET":
            return "node", "read", "/".join(parts[1:])
    raise ApiError("not found: %s %s" % (method, path), 404)


def handle(conf: dict, action: str, name: str | None, query: dict, who: str, body=None):
    one = {k: v[0] for k, v in query.items()}
    if action == "inventory":
        return inventory_state(conf)
    if action == "inventory_put":
        return enqueue(conf, clean_inventory(body), who, body)
    if action == "ansible":
        return ansible_state(conf)
    if action == "runs":
        return list_runs(conf)
    if action == "run_post":
        return enqueue(conf, clean_run(body), who, body)
    if action == "run":
        offset = one.get("offset", "0")
        return run_detail(conf, name or "", int(offset) if offset.isdigit() else 0)
    if action == "info":
        return info(conf)
    if action == "status":
        return status(conf)
    if action == "nodes":
        return {"nodes": all_nodes(conf)}
    if action == "reload":
        return reload_list(conf)
    node = find_node(conf, name or "")
    if action == "node":
        node = dict(node)
        node["versions"] = len(versions(conf, node))
        return node
    if action == "versions":
        return {"device": node["name"], "versions": versions(conf, node)}
    if action == "config":
        return config_at(conf, node, one.get("oid"))
    if action == "diff":
        return diff_between(conf, node, one.get("from"), one.get("to"))
    if action == "backup":
        return backup_now(conf, node, who)
    raise ApiError("not found", 404)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "direwolf-oxidized-api"
    sys_version = ""

    def do_GET(self):
        self.serve("GET")

    def do_POST(self):
        self.serve("POST")

    def do_PUT(self):
        self.serve("PUT")

    def read_body(self):
        """The JSON body of a PUT or POST (None if there is none)."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError("the request is too big", 413)
        if length <= 0:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            raise ApiError("the body is not JSON", 400)

    def send_json(self, code: int, data: dict) -> None:
        body = json.dumps(data, indent=1).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def serve(self, method: str) -> None:
        conf = read_conf()          # read again each time: a new token works at once
        url = urllib.parse.urlsplit(self.path)
        try:
            action, need, name = route(method, url.path)
            auth = self.headers.get("Authorization", "")
            found = token_check(conf, auth[7:] if auth.startswith("Bearer ") else "")
            if not found:
                raise ApiError("missing or wrong token (Authorization: Bearer oxi_...)", 401)
            who, have = found
            if not scope_allows(have, need):
                raise ApiError("token %s has scope %s; this needs %s" % (who, have, need), 403)
            body = self.read_body() if method in ("POST", "PUT") else None
            answer = handle(conf, action, name, urllib.parse.parse_qs(url.query), "api:" + who, body)
            self.send_json(202 if action in ("inventory_put", "run_post") else 200, answer)
        except ApiError as e:
            self.send_json(e.status, {"error": str(e)})
        except Exception as e:         # never crash the server on one bad request
            self.send_json(500, {"error": "server problem: %s" % e.__class__.__name__})

    def log_message(self, fmt, *args):
        # One line per request in the journal. nginx passes the real address in X-Real-IP.
        who = self.headers.get("X-Real-IP", self.client_address[0]) if self.headers else self.client_address[0]
        sys.stderr.write("%s %s\n" % (who, fmt % args))


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def print_status(conf: dict) -> int:
    s = status(conf)
    print("   %-22s %-15s %-14s %-21s %s" % ("device", "address", "status", "last try (UTC)", "versions"))
    for node in s["nodes"]:
        count = len(versions(conf, node))
        when = (node["last_end"] or "never").replace("T", " ").replace("Z", "")
        print("   %-22s %-15s %-14s %-21s %d" % (node["full_name"], node["ip"], node["status"], when, count))
    print()
    if s["healthy"]:
        print("   ok    every device is backed up")
        return 0
    for word in ("failing", "never", "late"):
        if s[word]:
            print("   %-5s %s: %s" % ("WAIT" if word == "never" else "FAIL", word, ", ".join(s[word])))
    if s["never"] and not s["failing"] and not s["late"]:
        # Only "not tried yet" (Oxidized just started): not a failure. Exit code 2 = wait.
        print("         Oxidized has not tried these yet. Check again in a few minutes.")
        return 2
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oxidized-api", description="The range config backup API.")
    parser.add_argument("--conf", default=SETTINGS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("status")
    sub.add_parser("router-db")
    sub.add_parser("work")
    tok = sub.add_parser("token").add_subparsers(dest="tcmd", required=True)
    p = tok.add_parser("add")
    p.add_argument("name")
    p.add_argument("scope", choices=SCOPES)
    p = tok.add_parser("del")
    p.add_argument("name")
    tok.add_parser("list")
    args = parser.parse_args(argv)
    conf = read_conf(args.conf)

    try:
        if args.cmd == "serve":
            server = http.server.ThreadingHTTPServer((conf["LISTEN"], int(conf["PORT"])), Handler)
            print("oxidized-api listening on %s:%s" % (conf["LISTEN"], conf["PORT"]), flush=True)
            server.serve_forever()
        if args.cmd == "status":
            return print_status(conf)
        if args.cmd == "router-db":
            text, _ = router_db_text(conf)
            sys.stdout.write(text)
            return 0
        if args.cmd == "work":
            if os.geteuid() != 0:
                raise ApiError("work runs as root (systemd starts it when a request is queued)")
            return work(conf)
        if args.tcmd == "add":
            token = token_add(conf, args.name, args.scope)
            print("Token for %s (scope %s). It is shown only this once:" % (args.name, args.scope))
            print()
            print("   " + token)
            print()
            print("Keep it in a password manager or ForgeRange's .env, never in git.")
            return 0
        if args.tcmd == "del":
            print("deleted" if token_del(conf, args.name) else "no token called " + args.name)
            return 0
        if args.tcmd == "list":
            for t in read_tokens(conf):
                print("   %-20s %-8s made %s" % (t["name"], t["scope"], t.get("made", "?")))
            return 0
    except ApiError as e:
        print("oxidized-api: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
