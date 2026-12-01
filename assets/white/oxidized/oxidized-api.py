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
#
# Standard library only. License: GPL-3.0, Dire Wolf Security.
from __future__ import annotations

import argparse
import datetime
import hashlib
import http.server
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
#   control  also "back up this device now" and "read the device list again"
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


def handle(conf: dict, action: str, name: str | None, query: dict, who: str):
    one = {k: v[0] for k, v in query.items()}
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
            answer = handle(conf, action, name, urllib.parse.parse_qs(url.query), "api:" + who)
            self.send_json(200, answer)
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
