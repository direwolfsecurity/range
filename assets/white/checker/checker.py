#!/usr/bin/env python3
"""checker - the range service checker. Scores every team's services in rounds, at four levels.

    1 ping        the address answers
    2 handshake   the TCP handshake completes on the service's ports
    3 health      the service does its basic job (a page loads, a login works)
    4 integrity   a known record matches its baseline (the team's marker is there)

It works like Nagios: a check is a small program (a "plugin") that prints one line and exits
0 OK, 1 WARNING, 2 CRITICAL or 3 UNKNOWN. JSON files in checks/ say which plugins run at which
level for each kind of service. To check a new kind of service, write one JSON file and, if no
plugin fits yet, one script. Real Nagios plugins (the monitoring-plugins package) work too.

Where the list of services comes from: ForgeRange's GET /api/paths/{path}/services answer
(a team passes a tier, its new services join the list). ForgeRange pushes it here
(POST /v1/services), or you load the same JSON by hand (checker services load FILE).

    checker status                       clock, round, services, missing plugins
    checker services load FILE           the team x service list (ForgeRange's JSON)
    checker services show
    checker checks                       which check file and plugins each service uses
    checker vars set TEAM KEY VALUE      per-team values for checks (marker, domain, ...)
    checker vars unset TEAM KEY
    checker vars show
    checker test SERVICE ADDRESS [--var k=v] [--ports tcp/80,...]   try a check now, record nothing
    checker run                          one scored round now (even when the clock is paused)
    checker check TEAM [--address A] [--service ID]   check now, unscored (the "Check" buttons)
    checker range                        check the range's own services now (grey, white, red)
    checker live [--team T] [--cell C]   what is up and down right now
    checker history [--team T] [--hours N]   every change of state (up, down, back up)
    checker board [--round N]            teams x services grid of the latest round
    checker scores                       total levels per team and service, over every round
    checker clock start [--minutes N]    rounds every N minutes from now
    checker clock pause
    checker token add NAME SCOPE         scopes: read, control, admin, agent:TEAM
    checker token list | remove NAME
    checker serve                        the API and the round clock (systemd runs this)
    checker agent --central URL --token T [--ca FILE] [--once]   inside checks for one team

Two kinds of checking feed one live status (live.json, history.jsonl):
  - scored rounds on the clock, for an event (the round files are the score record), and
  - unscored checks: the range's own services every RANGE_SECONDS (range/*.json, cells grey, white,
    red), and "check now" for a team, a server or a service in class time.

Settings: /etc/checker/checker.conf (or CHECKER_CONF=path). Standard library only.

License: GPL-3.0, Dire Wolf Security.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

VERSION = "1.1.0"
LEVELS = ["ping", "handshake", "health", "integrity"]
SCOPES = ["public", "read", "control", "admin"]    # each includes the ones before it
STATES = {0: "ok", 1: "warning", 2: "critical", 3: "unknown"}

DEFAULTS = {
    "CHECKER_IP": "172.16.12.60",
    "API_PORT": "8443",
    "API_ALLOW": "172.16.12.0/24",
    "ROUND_MINUTES": "15",
    "CHECK_TIMEOUT": "10",
    "PARALLEL": "16",
    "KEEP_ROUNDS": "5000",
    "STATE_DIR": "/var/lib/checker",
    "TOKENS_FILE": "/var/lib/checker/tokens",
    "CHECKS_DIRS": "/etc/checker/checks /opt/checker/checks",
    "PLUGIN_DIRS": "/etc/checker/plugins /opt/checker/plugins /usr/lib/nagios/plugins",
    "TLS_CERT": "",
    "TLS_KEY": "",
    "RANGE_DIRS": "/etc/checker/range /opt/checker/range",
    "RANGE_SECONDS": "60",
    "CHECK_NOW_SECONDS": "60",
    "HISTORY_HOURS": "24",
}

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")          # team names
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")                     # service ids, var names
VAR_RE = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
VALUE_RE = re.compile(r"^[!-~]{1,200}$")          # what may go into a plugin argument: no spaces, one line
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
PORT_RE = re.compile(r"^(tcp|udp)/([0-9]{1,5})$")
PLUGIN_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
FIELD_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


class CheckerError(Exception):
    """A problem the person running the checker should see, in plain words."""


class MissingVar(Exception):
    """A check needs a value (like {marker}) that this team does not have yet."""


# ---------------------------------------------------------------- settings and files

def read_conf(path=None):
    """KEY="value" lines, the same file install.sh reads. Missing keys get DEFAULTS."""
    path = path or os.environ.get("CHECKER_CONF", "/etc/checker/checker.conf")
    conf = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.split(" #")[0].strip().strip('"').strip("'")
                conf[key.strip()] = value
    return conf


def state_path(conf, *parts):
    return os.path.join(conf["STATE_DIR"], *parts)


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, data, mode=0o640):
    """Write to a temporary file, then move it into place, so a reader never sees half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


_thread_lock = threading.Lock()


class Locked:
    """One writer at a time: the API, the clock and the command line all take this lock."""

    def __init__(self, conf):
        self.path = state_path(conf, ".lock")

    def __enter__(self):
        _thread_lock.acquire()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path, "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()
        _thread_lock.release()


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def iso(t):
    return t.isoformat().replace("+00:00", "Z") if t else None


def parse_time(text):
    if not text:
        return None
    t = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t


# ---------------------------------------------------------------- the service list

def clean_value(name, value):
    value = str(value)
    if not VALUE_RE.match(value) or value.startswith("-"):
        raise CheckerError("%s: %r is not allowed (one word, no spaces, at most 200 characters, "
                           "and it can't start with -)" % (name, value))
    return value


def clean_vars(where, data):
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise CheckerError("%s: vars must be an object" % where)
    out = {}
    for key, value in data.items():
        if not VAR_RE.match(str(key)):
            raise CheckerError("%s: bad var name %r" % (where, key))
        if value is None:
            continue
        out[key] = clean_value("%s var %s" % (where, key), value)
    return out


def clean_services(data):
    """Check ForgeRange's services answer (or a hand-made file in the same shape).
    Returns the list of teams the checker keeps. Raises CheckerError on anything odd."""
    if not isinstance(data, dict) or not isinstance(data.get("teams"), list):
        raise CheckerError('expected {"teams": [...]} (ForgeRange GET /api/paths/{path}/services)')
    teams = []
    seen = set()
    for t in data["teams"]:
        name = str(t.get("name", ""))
        if not NAME_RE.match(name):
            raise CheckerError("bad team name %r" % name)
        if name in seen:
            raise CheckerError("team %r is listed twice" % name)
        seen.add(name)
        seat = t.get("seat")
        if seat is not None and (not isinstance(seat, int) or not 0 <= seat <= 65535):
            raise CheckerError("team %s: bad seat %r" % (name, seat))
        services = []
        ids = set()
        for s in t.get("services") or []:
            sid = str(s.get("id", ""))
            if not ID_RE.match(sid):
                raise CheckerError("team %s: bad service id %r" % (name, sid))
            if sid in ids:
                raise CheckerError("team %s: service %s is listed twice" % (name, sid))
            ids.add(sid)
            address = s.get("address")
            if address is not None:
                address = str(address)
                if not HOST_RE.match(address):
                    raise CheckerError("team %s, %s: bad address %r" % (name, sid, address))
            ports = [str(p) for p in s.get("ports") or []]
            for p in ports:
                m = PORT_RE.match(p)
                if not m or not 1 <= int(m.group(2)) <= 65535:
                    raise CheckerError("team %s, %s: bad port %r (use tcp/80 or udp/53)" % (name, sid, p))
            source = s.get("source", s.get("from", "grey"))
            if source not in ("grey", "inside"):
                raise CheckerError("team %s, %s: source must be grey or inside" % (name, sid))
            since = s.get("since")
            if since:
                since = iso(parse_time(since))
            check_id = str(s.get("check") or sid)
            if not ID_RE.match(check_id):
                raise CheckerError("team %s, %s: bad check id %r" % (name, sid, check_id))
            services.append({
                "id": sid,
                "title": str(s.get("title") or sid)[:80],
                "address": address,
                "ports": ports,
                "source": source,
                "ping": bool(s.get("ping", True)),
                "since": since,
                "step_id": str(s.get("step_id") or "")[:40],
                "check": check_id,
                "public": bool(s.get("public", False)),
                "vars": clean_vars("team %s, %s" % (name, sid), s.get("vars")),
            })
        teams.append({
            "name": name,
            "team_id": str(t.get("team_id") or "")[:40],
            "seat": seat,
            "vars": clean_vars("team %s" % name, t.get("vars")),
            "services": services,
        })
    return teams


def services_load(conf, data):
    teams = clean_services(data)
    with Locked(conf):
        write_json(state_path(conf, "services.json"), {
            "loaded_at": iso(now_utc()),
            "path_key": str(data.get("path_key") or "")[:80],
            "version": str(data.get("version") or "")[:40],
            "teams": teams,
        })
    try:
        live_forget(conf, listed_keys(conf))
    except CheckerError:
        pass            # a broken range file is reported by status; the team list still loads
    return {"teams": len(teams), "services": sum(len(t["services"]) for t in teams)}


def services_get(conf):
    return read_json(state_path(conf, "services.json"), {"teams": [], "loaded_at": None})


# ---------------------------------------------------------------- per-team values (marker, domain...)

def vars_get(conf):
    return read_json(state_path(conf, "vars.json"), {})


def vars_set(conf, team, values):
    if not NAME_RE.match(team):
        raise CheckerError("bad team name %r" % team)
    clean = {}
    for key, value in (values or {}).items():
        if not VAR_RE.match(str(key)):
            raise CheckerError("bad var name %r" % key)
        clean[key] = None if value is None else clean_value(key, value)
    with Locked(conf):
        allv = vars_get(conf)
        mine = allv.get(team, {})
        for key, value in clean.items():
            if value is None:
                mine.pop(key, None)
            else:
                mine[key] = value
        if mine:
            allv[team] = mine
        else:
            allv.pop(team, None)
        write_json(state_path(conf, "vars.json"), allv)
    return allv.get(team, {})


# ---------------------------------------------------------------- check files

def load_checks(conf):
    """{service id: check} from every checks folder. A file in the first folder (/etc/checker/checks,
    yours) wins over one with the same service id in a later folder (/opt/checker/checks, ours)."""
    checks = {}
    for folder in conf["CHECKS_DIRS"].split():
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".json"):
                continue
            path = os.path.join(folder, name)
            check = read_check(path)
            if check["service"] not in checks:
                checks[check["service"]] = check
    return checks


def read_check(path):
    """Read and check one check file. Raises CheckerError naming the file."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise CheckerError("%s: %s" % (path, e))
    where = os.path.basename(path)
    sid = str(data.get("service", ""))
    if not ID_RE.match(sid):
        raise CheckerError("%s: \"service\" must be a service id like website" % where)
    levels = data.get("levels") or {}
    if not isinstance(levels, dict):
        raise CheckerError("%s: \"levels\" must be an object" % where)
    for level, steps in levels.items():
        if level not in LEVELS:
            raise CheckerError("%s: unknown level %r (use %s)" % (where, level, ", ".join(LEVELS)))
        if not isinstance(steps, list):
            raise CheckerError("%s: level %s must be a list of steps" % (where, level))
        for step in steps:
            if not isinstance(step, dict) or not PLUGIN_RE.match(str(step.get("plugin", ""))):
                raise CheckerError("%s: level %s: each step needs \"plugin\": a plugin name" % (where, level))
            args = step.get("args", [])
            if not isinstance(args, list) or not all(isinstance(a, (str, int)) for a in args):
                raise CheckerError("%s: level %s: \"args\" must be a list of strings" % (where, level))
            env = step.get("env", {})
            if not isinstance(env, dict) or not all(re.match(r"^[A-Z][A-Z0-9_]{0,40}$", k) and isinstance(v, str)
                                                    for k, v in env.items()):
                raise CheckerError("%s: level %s: \"env\" must map NAMES to strings" % (where, level))
            if "timeout" in step and not (isinstance(step["timeout"], (int, float)) and 1 <= step["timeout"] <= 120):
                raise CheckerError("%s: level %s: \"timeout\" must be 1 to 120 seconds" % (where, level))
            for key in ("when_port", "unless_port"):
                if key in step and not PORT_RE.match(str(step[key])):
                    raise CheckerError("%s: level %s: %s must look like tcp/443" % (where, level, key))
    return {
        "service": sid,
        "title": str(data.get("title") or sid),
        "about": str(data.get("about") or ""),
        "vars": clean_vars(where, data.get("vars")),
        "levels": levels,
        "file": path,
    }


def find_plugin(conf, name):
    """The first executable file called NAME in the plugin folders, or None."""
    if not PLUGIN_RE.match(name):
        return None
    for folder in conf["PLUGIN_DIRS"].split():
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def fill(text, values):
    """Put values into {fields}. Raises MissingVar for a field this team has no value for."""
    def one(m):
        if m.group(1) not in values:
            raise MissingVar(m.group(1))
        return str(values[m.group(1)])
    text = str(text)
    for _ in range(3):          # a value may hold a field too: ldap_user = checker@{domain}
        if not FIELD_RE.search(text):
            break
        text = FIELD_RE.sub(one, text)
    return text


def levels_for(service, check):
    """The steps for each level of one service: {level: [steps] or "skip:why" or None}.
    skip = the level does not apply and counts as passed (ping turned off, no TCP port).
    None = nothing defined: the chain stops there and the level isn't counted."""
    out = {}
    levels = (check or {}).get("levels", {})
    ports = set(service["ports"])

    def keep(steps):
        kept = []
        for step in steps:
            if "when_port" in step and step["when_port"] not in ports:
                continue
            if "unless_port" in step and step["unless_port"] in ports:
                continue
            kept.append(step)
        return kept

    if not service["ping"]:
        out["ping"] = "skip:ping is off for this service"
    elif "ping" in levels:
        out["ping"] = keep(levels["ping"]) or "skip:no ping step for these ports"
    else:
        out["ping"] = [{"plugin": "dw_ping", "args": ["{address}"]}]

    if "handshake" in levels:
        out["handshake"] = keep(levels["handshake"]) or "skip:no handshake step for these ports"
    else:
        tcp = [p.split("/")[1] for p in service["ports"] if p.startswith("tcp/")]
        if tcp:
            out["handshake"] = [{"plugin": "dw_tcp", "args": ["--host", "{address}", "--port", port]} for port in tcp]
        else:
            out["handshake"] = "skip:no TCP port (UDP is checked at health)"

    for level in ("health", "integrity"):
        steps = keep(levels.get(level, []))
        out[level] = steps or None
    return out


# ---------------------------------------------------------------- running checks

def run_plugin(conf, step, values):
    """Run one plugin the Nagios way. Never raises: a broken plugin is an 'unknown' result."""
    started = time.monotonic()
    name = step["plugin"]
    try:
        args = [fill(a, values) for a in step.get("args", [])]
        extra_env = {k: fill(v, values) for k, v in (step.get("env") or {}).items()}
    except MissingVar as e:
        return {"plugin": name, "state": "unknown", "code": 3, "ms": 0,
                "output": "needs {%s}: set it with  checker vars set TEAM %s VALUE" % (e.args[0], e.args[0]),
                "missing": e.args[0]}
    path = find_plugin(conf, name)
    if not path:
        return {"plugin": name, "state": "unknown", "code": 3, "ms": 0,
                "output": "plugin %s not found in %s" % (name, conf["PLUGIN_DIRS"])}
    timeout = float(step.get("timeout") or conf["CHECK_TIMEOUT"])   # a step may ask for longer
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
    env.update(extra_env)   # secrets go to a plugin this way, not on its command line
    try:
        r = subprocess.run([path] + args, capture_output=True, text=True, timeout=timeout,
                           env=env, stdin=subprocess.DEVNULL)
        code = r.returncode if r.returncode in STATES else 3
        lines = (r.stdout or r.stderr or "").strip().splitlines()
        output = lines[0] if lines else "(no output)"
    except subprocess.TimeoutExpired:
        code, output = 2, "timed out after %gs" % timeout
    except OSError as e:
        code, output = 3, "could not run: %s" % e
    return {"plugin": name, "state": STATES[code], "code": code, "output": output[:300],
            "ms": int((time.monotonic() - started) * 1000)}


def service_values(team, service, check, team_vars):
    """Every {field} a check may use, from most general to most specific."""
    values = {}
    values.update((check or {}).get("vars", {}))
    values.update(team.get("vars", {}))
    values.update(team_vars or {})
    values.update(service.get("vars", {}))
    values.update({
        "address": service["address"],
        "team": team["name"],
        "service": service["id"],
    })
    if team.get("seat") is not None:
        values["seat"] = str(team["seat"])
    return values


def check_service(conf, team, service, check, team_vars=None):
    """Run a service's levels in order and stop at the first that doesn't pass.
    Returns the result for one team x service."""
    values = service_values(team, service, check, team_vars)
    plan = levels_for(service, check)
    result = {
        "team": team["name"],
        "service": service["id"],
        "title": service["title"],
        "address": service["address"],
        "source": service["source"],
        "check_file": os.path.basename(check["file"]) if check else None,
        "level": 0,
        "max_level": 0,
        "levels": [],
    }
    for number, level in enumerate(LEVELS, start=1):
        if plan[level] is not None:
            result["max_level"] = number
    stopped = False
    for number, level in enumerate(LEVELS, start=1):
        steps = plan[level]
        entry = {"level": number, "name": level, "state": "", "detail": "", "steps": []}
        if stopped:
            entry["state"] = "not reached"
        elif steps is None:
            entry["state"] = "none"
            entry["detail"] = "no %s check for %s yet" % (level, service["id"])
            stopped = True
        elif isinstance(steps, str):
            entry["state"] = "skip"
            entry["detail"] = steps.split(":", 1)[1]
            result["level"] = number
        else:
            for step in steps:
                entry["steps"].append(run_plugin(conf, step, values))
            bad = [s for s in entry["steps"] if s["state"] not in ("ok", "warning")]
            if bad:
                entry["state"] = "missing" if bad[0].get("missing") else "fail"
                entry["detail"] = bad[0]["output"]
                stopped = True
            else:
                entry["state"] = "pass"
                entry["detail"] = "; ".join(s["output"] for s in entry["steps"])[:300]
                result["level"] = number
        result["levels"].append(entry)
    return result


def pending_inside(team, service):
    """An inside service before its team's agent reports: scored 0 until it does."""
    return {
        "team": team["name"], "service": service["id"], "title": service["title"],
        "address": service["address"], "source": "inside", "check_file": None,
        "level": 0, "max_level": 0, "levels": [], "waiting": "no report from this team's agent yet",
    }


def due_services(conf, at, source):
    """(team, service) pairs to check: they have an address and their round 0 has passed."""
    out = []
    for team in services_get(conf)["teams"]:
        for service in team["services"]:
            if service["source"] != source or not service["address"]:
                continue
            since = parse_time(service.get("since"))
            if since and since > at:
                continue
            out.append((team, service))
    return out


def check_id(service):
    """Which check file a service uses: its "check" (several range DNS servers share one), else its id."""
    return service.get("check") or service["id"]


def check_many(conf, pairs):
    checks = load_checks(conf)
    allv = vars_get(conf)
    workers = max(1, int(conf["PARALLEL"]))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(check_service, conf, team, service, checks.get(check_id(service)),
                               allv.get(team["name"], {}))
                   for team, service in pairs]
        return [f.result() for f in futures]


# ---------------------------------------------------------------- rounds and the clock

def clock_get(conf):
    return read_json(state_path(conf, "clock.json"), {
        "running": False, "round": 0, "round_minutes": int(conf["ROUND_MINUTES"]),
        "next_at": None, "last_round_at": None,
    })


def clock_set(conf, running, minutes=None):
    with Locked(conf):
        clock = clock_get(conf)
        if minutes is not None:
            if not isinstance(minutes, int) or not 1 <= minutes <= 1440:
                raise CheckerError("round minutes must be 1 to 1440")
            clock["round_minutes"] = minutes
        clock["running"] = bool(running)
        clock["next_at"] = iso(now_utc()) if running else None
        write_json(state_path(conf, "clock.json"), clock)
    return clock


def round_file(conf, number):
    return state_path(conf, "rounds", "%06d.json" % number)


def run_round(conf, reason="clock"):
    """Check every due grey service, record the round, move the clock on. Returns the round."""
    started = now_utc()
    pairs = due_services(conf, started, "grey")
    results = check_many(conf, pairs)
    for team, service in due_services(conf, started, "inside"):
        results.append(pending_inside(team, service))
    with Locked(conf):
        clock = clock_get(conf)
        number = clock["round"] + 1
        data = {
            "round": number,
            "reason": reason,
            "started": iso(started),
            "finished": iso(now_utc()),
            "results": sorted(results, key=lambda r: (r["team"], r["service"])),
        }
        data["teams"] = tally(data["results"])
        write_json(round_file(conf, number), data)
        clock["round"] = number
        clock["last_round_at"] = data["started"]
        if clock["running"]:
            minutes = int(clock.get("round_minutes") or conf["ROUND_MINUTES"])
            clock["next_at"] = iso(started + datetime.timedelta(minutes=minutes))
        write_json(state_path(conf, "clock.json"), clock)
        prune_rounds(conf, number)
    live_record(conf, data["results"], "round %s" % number)
    return data


def prune_rounds(conf, newest):
    keep = int(conf["KEEP_ROUNDS"])
    old = newest - keep
    if old > 0 and os.path.exists(round_file(conf, old)):
        os.remove(round_file(conf, old))


def tally(results):
    """Per team: levels reached and levels possible this round."""
    teams = {}
    for r in results:
        t = teams.setdefault(r["team"], {"levels": 0, "possible": 0, "services": 0})
        t["levels"] += r["level"]
        t["possible"] += r["max_level"] or len(LEVELS)
        t["services"] += 1
    return teams


def round_get(conf, number):
    if number == "latest":
        number = clock_get(conf)["round"]
    data = read_json(round_file(conf, int(number)), None)
    if data is None:
        raise CheckerError("no round %s" % number)
    return data


def rounds_list(conf, since=0):
    folder = state_path(conf, "rounds")
    out = []
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".json") or int(name[:6]) <= since:
                continue
            data = read_json(os.path.join(folder, name), None)
            if data:
                out.append({"round": data["round"], "reason": data["reason"], "started": data["started"],
                            "finished": data["finished"], "teams": data["teams"]})
    return out


def board(conf, number="latest"):
    """The latest round as a grid: {teams: [...], services: [...], cells: {team: {service: level}}}."""
    data = round_get(conf, number)
    teams, services, cells = [], [], {}
    for r in data["results"]:
        if r["team"] not in teams:
            teams.append(r["team"])
        if r["service"] not in services:
            services.append(r["service"])
        cells.setdefault(r["team"], {})[r["service"]] = {"level": r["level"], "max_level": r["max_level"]}
    return {"round": data["round"], "started": data["started"], "teams": teams,
            "services": sorted(services), "cells": cells}


def scores(conf):
    """Levels reached, summed over every round, per team and service. ForgeRange turns these into
    points with its own weights; this is the raw count."""
    out = {}
    for summary in rounds_list(conf):
        data = round_get(conf, summary["round"])
        for r in data["results"]:
            t = out.setdefault(r["team"], {"total": 0, "services": {}})
            t["services"][r["service"]] = t["services"].get(r["service"], 0) + r["level"]
            t["total"] += r["level"]
    return out


def due(conf):
    clock = clock_get(conf)
    if not clock["running"] or not clock["next_at"]:
        return False
    return now_utc() >= parse_time(clock["next_at"])


# ---------------------------------------------------------------- the range's own services (grey, white, red)
#
# The range cells get service lists of their own, in files kept in the range repo (range/*.json), in the
# same shape as one ForgeRange team:  {"name": "grey-cell", "cell": "grey", "services": [...]}.
# They are checked every RANGE_SECONDS, with or without an event, and never count toward scores.

CELLS = ("grey", "white", "red")


def range_get(conf):
    """Every range cell's list, as team-shaped dicts with a "cell". A file in /etc/checker/range wins
    over one with the same name in /opt/checker/range."""
    files = {}
    for folder in conf["RANGE_DIRS"].split():
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if name.endswith(".json") and name not in files:
                files[name] = os.path.join(folder, name)
    cells = []
    for name in sorted(files):
        try:
            with open(files[name]) as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise CheckerError("%s: %s" % (files[name], e))
        cell = str(data.get("cell", ""))
        if cell not in CELLS:
            raise CheckerError("%s: \"cell\" must be grey, white or red" % files[name])
        team = clean_services({"teams": [{"name": data.get("name") or cell + "-cell",
                                          "vars": data.get("vars"), "services": data.get("services")}]})[0]
        team["cell"] = cell
        cells.append(team)
    return cells


def run_range(conf):
    """Check every range service once and record the live status. Returns the results."""
    pairs = [(cell, s) for cell in range_get(conf) for s in cell["services"] if s["address"]]
    results = check_many(conf, pairs)
    cell_of = {c["name"]: c["cell"] for c, _ in pairs}
    for r in results:
        r["cell"] = cell_of.get(r["team"])
    live_record(conf, results, "range")
    return results


# ---------------------------------------------------------------- live status and history
#
# The one place that says what is up right now, for teams and the range. Every check feeds it: scored
# rounds, the range loop, "check now" buttons and team agents. live.json keeps the newest state of each
# team x service; history.jsonl keeps every change (up -> down and back) for HISTORY_HOURS.
# Scores never come from here: they come from the round files only.

def result_state(r):
    """up (every level passed), degraded (some), down (none), waiting (agent hasn't reported),
    unknown (nothing to check)."""
    if r.get("waiting"):
        return "waiting"
    if not r.get("max_level"):
        return "unknown"
    if r["level"] >= r["max_level"]:
        return "up"
    if r["level"] == 0:
        return "down"
    return "degraded"


def first_problem(r):
    for entry in r.get("levels") or []:
        if entry.get("state") in ("fail", "missing"):
            return "%s: %s" % (entry["name"], entry["detail"])
    return r.get("waiting") or ""


def live_get(conf):
    return read_json(state_path(conf, "live.json"), {"seq": 0, "entries": {}})


def live_record(conf, results, how):
    """Put results into the live status; write a history line for every change of state."""
    if not results:
        return
    at = iso(now_utc())
    changes = []
    with Locked(conf):
        live = live_get(conf)
        for r in results:
            key = r["team"] + "\t" + r["service"]
            old = live["entries"].get(key) or {}
            state = result_state(r)
            live["seq"] += 1
            changed = state != old.get("state")
            entry = {
                "team": r["team"],
                "service": r["service"],
                "title": r.get("title") or r["service"],
                "address": r.get("address"),
                "source": r.get("source"),
                "cell": r.get("cell") or old.get("cell"),
                "state": state,
                "level": r.get("level", 0),
                "max_level": r.get("max_level", 0),
                "problem": first_problem(r),
                "checked_at": at,
                "checked_by": how,
                "changed_at": at if changed else old.get("changed_at", at),
                "last_up_at": at if state == "up" else old.get("last_up_at"),
                "levels": r.get("levels") or [],
                "seq": live["seq"],
            }
            # "was up, now down": it worked once and doesn't now. The board shows these first.
            entry["regressed"] = state in ("down", "degraded") and bool(entry["last_up_at"])
            live["entries"][key] = entry
            if changed:
                changes.append({"at": at, "team": r["team"], "service": r["service"],
                                "cell": entry["cell"], "from": old.get("state"), "to": state,
                                "level": entry["level"], "max_level": entry["max_level"],
                                "problem": entry["problem"], "by": how})
        write_json(state_path(conf, "live.json"), live)
        if changes:
            history_add(conf, changes)


def live_since(conf, since=0, team=None, cell=None):
    """Entries changed or checked after seq SINCE (0 = all). ForgeRange asks again with the seq it got."""
    live = live_get(conf)
    rows = []
    for e in live["entries"].values():
        if e["seq"] <= since:
            continue
        if team and e["team"] != team:
            continue
        if cell and e.get("cell") != cell:
            continue
        rows.append(e)
    rows.sort(key=lambda e: (e["team"], e["service"]))
    return {"seq": live["seq"], "now": iso(now_utc()), "entries": rows}


def live_forget(conf, keep):
    """Drop live entries for team x service pairs no longer listed (a service removed, a team renamed)."""
    with Locked(conf):
        live = live_get(conf)
        gone = [k for k in live["entries"] if k not in keep]
        for k in gone:
            del live["entries"][k]
        if gone:
            write_json(state_path(conf, "live.json"), live)


def listed_keys(conf):
    keys = set()
    for team in services_get(conf)["teams"] + range_get(conf):
        for s in team["services"]:
            keys.add(team["name"] + "\t" + s["id"])
    return keys


def history_path(conf):
    return state_path(conf, "history.jsonl")


def history_add(conf, changes):
    """Append changes (the caller holds the lock). Lines older than HISTORY_HOURS are dropped
    once the file passes 1 MB; a scored event's full record is in its round files."""
    path = history_path(conf)
    with open(path, "a") as f:
        for c in changes:
            f.write(json.dumps(c, sort_keys=True) + "\n")
    os.chmod(path, 0o640)
    if os.path.getsize(path) > 1024 * 1024:
        history_prune(conf)


def history_prune(conf):
    cutoff = now_utc() - datetime.timedelta(hours=float(conf["HISTORY_HOURS"]))
    path = history_path(conf)
    kept = [c for c in history_read(conf) if parse_time(c["at"]) >= cutoff]
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        for c in kept:
            f.write(json.dumps(c, sort_keys=True) + "\n")
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def history_read(conf):
    out = []
    try:
        with open(history_path(conf)) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def history(conf, team=None, cell=None, hours=None):
    """Changes in the last HOURS (default HISTORY_HOURS), newest first."""
    hours = float(hours or conf["HISTORY_HOURS"])
    cutoff = now_utc() - datetime.timedelta(hours=hours)
    rows = [c for c in history_read(conf)
            if parse_time(c["at"]) >= cutoff
            and (not team or c["team"] == team)
            and (not cell or c.get("cell") == cell)]
    rows.reverse()
    return {"hours": hours, "changes": rows}


def public_status(conf):
    """What students may see: range services marked "public" (the grey "internet", ForgeRange, the
    checker), with no detail beyond up or down. Never white or red tools, never team results."""
    public = set()
    for cell in range_get(conf):
        for s in cell["services"]:
            if s["public"]:
                public.add(cell["name"] + "\t" + s["id"])
    live = live_get(conf)
    rows = []
    for key in sorted(public):
        e = live["entries"].get(key)
        rows.append({"service": key.split("\t", 1)[1],
                     "title": e["title"] if e else key.split("\t", 1)[1],
                     "state": e["state"] if e else "unknown",
                     "changed_at": e["changed_at"] if e else None,
                     "checked_at": e["checked_at"] if e else None})
    return {"now": iso(now_utc()), "services": rows}


# ---------------------------------------------------------------- "check now" (class time, no schedule)

class TooSoon(CheckerError):
    def __init__(self, wait):
        CheckerError.__init__(self, "checked less than a minute ago: try again in %d s" % wait)
        self.wait = wait


def check_now(conf, team_name, address=None, service_id=None, force=False):
    """Check one team's (or range cell's) services now: all of them, one server (address) or one
    service. Unscored. A team may press each button once per CHECK_NOW_SECONDS (force skips that).
    Inside services are left to the team's agent; "since" is ignored (teams check before sign-off)."""
    team = next((t for t in services_get(conf)["teams"] + range_get(conf) if t["name"] == team_name), None)
    if not team:
        raise CheckerError("no team or range cell called %r" % team_name)
    if address is not None and not HOST_RE.match(str(address)):
        raise CheckerError("bad address %r" % address)
    if service_id is not None and not ID_RE.match(str(service_id)):
        raise CheckerError("bad service id %r" % service_id)
    pairs, inside = [], 0
    for s in team["services"]:
        if not s["address"]:
            continue
        if address is not None and s["address"] != address:
            continue
        if service_id is not None and s["id"] != service_id:
            continue
        if s["source"] == "inside":
            inside += 1
            continue
        pairs.append((team, s))
    if not pairs and not inside:
        raise CheckerError("nothing to check for %s there" % team_name)
    key = "%s\t%s\t%s" % (team_name, address or "*", service_id or "*")
    limit = int(conf["CHECK_NOW_SECONDS"])
    with Locked(conf):
        presses = read_json(state_path(conf, "presses.json"), {})
        last = parse_time(presses.get(key))
        now = now_utc()
        if last and not force and (now - last).total_seconds() < limit:
            raise TooSoon(int(limit - (now - last).total_seconds()) + 1)
        presses[key] = iso(now)
        cutoff = now - datetime.timedelta(hours=1)
        presses = {k: v for k, v in presses.items() if parse_time(v) >= cutoff}
        write_json(state_path(conf, "presses.json"), presses)
    results = check_many(conf, pairs)
    for r in results:
        r["cell"] = team.get("cell")
    live_record(conf, results, "check now")
    return {"team": team_name, "checked": len(results), "inside_left_to_agent": inside, "results": results}


# ---------------------------------------------------------------- agents (distributed checks)

def agent_work(conf, team_name):
    """What one team's agent should check: the inside services of the latest round."""
    clock = clock_get(conf)
    team = next((t for t in services_get(conf)["teams"] if t["name"] == team_name), None)
    if not team:
        return {"round": clock["round"], "team": team_name, "services": [], "vars": {}, "checks": {}}
    services = [s for s in team["services"] if s["source"] == "inside" and s["address"]]
    checks = load_checks(conf)
    send = {}
    for s in services:
        if check_id(s) in checks:
            c = dict(checks[check_id(s)])
            c.pop("file", None)
            send[s["id"]] = c
    return {"round": clock["round"], "team": team_name, "seat": team.get("seat"),
            "team_vars": team.get("vars", {}), "vars": vars_get(conf).get(team_name, {}),
            "services": services, "checks": send}


def agent_accept(conf, team_name, body):
    """Put one agent's inside results into the round they were made for (latest or the one before)."""
    number = body.get("round")
    results = body.get("results")
    if not isinstance(number, int) or not isinstance(results, list):
        raise CheckerError('expected {"round": N, "results": [...]}')
    with Locked(conf):
        latest = clock_get(conf)["round"]
        if number not in (latest, latest - 1) or number < 1:
            raise CheckerError("round %s is closed (latest is %s)" % (number, latest))
        data = round_get(conf, number)
        wanted = {r["service"] for r in data["results"] if r["team"] == team_name and r["source"] == "inside"}
        taken = 0
        for new in results:
            if not isinstance(new, dict) or new.get("service") not in wanted:
                continue
            level = new.get("level")
            max_level = new.get("max_level")
            if not isinstance(level, int) or not isinstance(max_level, int) or not 0 <= level <= max_level <= 4:
                raise CheckerError("bad level in the result for %s" % new.get("service"))
            for i, old in enumerate(data["results"]):
                if old["team"] == team_name and old["service"] == new["service"]:
                    keep = {k: new.get(k) for k in ("level", "max_level", "levels", "check_file")}
                    keep["levels"] = keep["levels"] if isinstance(keep["levels"], list) else []
                    data["results"][i] = dict(old, **keep)
                    data["results"][i].pop("waiting", None)
                    data["results"][i]["reported_by"] = "agent"
                    taken += 1
        data["teams"] = tally(data["results"])
        write_json(round_file(conf, number), data)
        mine = [r for r in data["results"] if r["team"] == team_name and r.get("reported_by") == "agent"]
    live_record(conf, mine, "agent, round %s" % number)
    return {"round": number, "taken": taken}


def http_json(url, token, method="GET", body=None, ca=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Content-Type", "application/json")
    context = None
    if url.startswith("https:"):
        context = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=context) as r:
        return json.loads(r.read().decode())


def agent_once(conf, central, token, ca=None, last=0):
    """One pass of the agent: fetch work, check if it's a new round, report. Returns the round done."""
    work = http_json(central.rstrip("/") + "/v1/agent/work", token, ca=ca)
    if work["round"] <= last or not work["services"]:
        return last
    team = {"name": work["team"], "seat": work.get("seat"), "vars": work.get("team_vars") or {}}
    results = []
    for service in work["services"]:
        check = work["checks"].get(service["id"])
        if check:
            check = dict(check, file=check.get("service", service["id"]) + ".json")
        results.append(check_service(conf, team, service, check, work.get("vars") or {}))
    http_json(central.rstrip("/") + "/v1/agent/results", token, "POST",
              {"round": work["round"], "results": results}, ca=ca)
    return work["round"]


def agent_loop(conf, central, token, ca=None, once=False):
    last = 0
    while True:
        try:
            done = agent_once(conf, central, token, ca, last)
            if done != last:
                print("checked round %s" % done, flush=True)
            last = done
        except (OSError, urllib.error.URLError, ValueError, KeyError) as e:
            print("could not reach the checker: %s" % e, file=sys.stderr, flush=True)
        if once:
            return last
        time.sleep(30)


# ---------------------------------------------------------------- tokens

def read_tokens(conf):
    tokens = []
    path = conf["TOKENS_FILE"]
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 3 and not line.startswith("#"):
                    tokens.append({"name": parts[0], "scope": parts[1], "sha256": parts[2]})
    return tokens


def write_tokens(conf, tokens):
    path = conf["TOKENS_FILE"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("# name scope sha256-of-token   (made by: checker token add)\n")
        for t in tokens:
            f.write("%s %s %s\n" % (t["name"], t["scope"], t["sha256"]))
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def scope_ok(scope):
    if scope in SCOPES:
        return True
    return scope.startswith("agent:") and bool(NAME_RE.match(scope[6:])) and " " not in scope


def token_add(conf, name, scope):
    if not re.match(r"^[A-Za-z0-9_.-]{1,40}$", name):
        raise CheckerError("token name: letters, digits, _ . - only")
    if not scope_ok(scope):
        raise CheckerError("scope must be read, control, admin or agent:TEAM (a team name with no spaces)")
    with Locked(conf):
        tokens = [t for t in read_tokens(conf) if t["name"] != name]
        token = "chk_" + secrets.token_urlsafe(32)
        tokens.append({"name": name, "scope": scope, "sha256": hashlib.sha256(token.encode()).hexdigest()})
        write_tokens(conf, tokens)
    return token


def token_remove(conf, name):
    with Locked(conf):
        tokens = read_tokens(conf)
        left = [t for t in tokens if t["name"] != name]
        if len(left) == len(tokens):
            raise CheckerError("no token called %s" % name)
        write_tokens(conf, left)


def token_check(conf, token):
    """(name, scope) for a good token, or None."""
    digest = hashlib.sha256((token or "").encode()).hexdigest()
    for t in read_tokens(conf):
        if secrets.compare_digest(t["sha256"], digest):
            return t["name"], t["scope"]
    return None


def scope_allows(have, need):
    if need is None:
        return True
    if need == "agent":
        return have.startswith("agent:")
    if have not in SCOPES:
        return False
    return SCOPES.index(have) >= SCOPES.index(need)


# ---------------------------------------------------------------- status

def status(conf):
    clock = clock_get(conf)
    svc = services_get(conf)
    problems = []
    try:
        checks = load_checks(conf)
    except CheckerError as e:
        checks = {}
        problems.append(str(e))
    used = set()
    missing_check = set()
    try:
        cells = range_get(conf)
    except CheckerError as e:
        cells = []
        problems.append(str(e))
    for team in svc["teams"] + cells:
        for s in team["services"]:
            used.add(check_id(s))
            if check_id(s) not in checks:
                missing_check.add(check_id(s))
    missing_plugins = set()
    for check in checks.values():
        for steps in check["levels"].values():
            for step in steps:
                if not find_plugin(conf, step["plugin"]):
                    missing_plugins.add(step["plugin"])
    for builtin in ("dw_ping", "dw_tcp"):
        if not find_plugin(conf, builtin):
            missing_plugins.add(builtin)
    last = parse_time(clock.get("last_round_at"))
    late = False
    if clock["running"] and last:
        late = (now_utc() - last).total_seconds() > 2 * 60 * int(clock["round_minutes"]) + 120
    return {
        "version": VERSION,
        "clock": clock,
        "services_loaded_at": svc.get("loaded_at"),
        "teams": len(svc["teams"]),
        "services": sum(len(t["services"]) for t in svc["teams"]),
        "range_cells": [c["name"] for c in cells],
        "range_services": sum(len(c["services"]) for c in cells),
        "checks": sorted(checks),
        "services_without_check_file": sorted(missing_check),
        "missing_plugins": sorted(missing_plugins),
        "rounds_late": late,
        "problems": problems,
    }


def module_status(conf):
    """The ForgeRange module contract: {healthy, items: [{name, state}]}."""
    s = status(conf)
    items = [
        {"name": "clock", "state": "running" if s["clock"]["running"] else "paused",
         "detail": "round %s, every %s min" % (s["clock"]["round"], s["clock"]["round_minutes"])},
        {"name": "services", "state": "ok" if s["services"] else "empty",
         "detail": "%s services for %s teams" % (s["services"], s["teams"])},
        {"name": "plugins", "state": "ok" if not s["missing_plugins"] else "missing",
         "detail": ", ".join(s["missing_plugins"]) or "all found"},
        {"name": "rounds", "state": "late" if s["rounds_late"] else "ok",
         "detail": "last round " + str(s["clock"].get("last_round_at"))},
        {"name": "range", "state": "ok" if s["range_services"] else "empty",
         "detail": "%s range services in %s" % (s["range_services"], ", ".join(s["range_cells"]) or "no cells")},
    ]
    healthy = not s["missing_plugins"] and not s["rounds_late"] and not s["problems"]
    return {"healthy": healthy, "items": items}


# ---------------------------------------------------------------- the command line

def print_result(r, verbose=True):
    print("%-14s %-12s %-16s level %d of %d%s" % (
        r["team"][:14], r["service"], r["address"] or "-", r["level"], r["max_level"],
        "   (" + r["waiting"] + ")" if r.get("waiting") else ""))
    if not verbose:
        return
    for entry in r["levels"]:
        print("    %d %-10s %-12s %s" % (entry["level"], entry["name"], entry["state"], entry["detail"]))
        for step in entry["steps"]:
            print("        %-12s %-8s %s" % (step["plugin"], step["state"], step["output"]))


def print_board(b):
    if not b["teams"]:
        print("Round %s checked nothing." % b["round"])
        return
    width = max(8, max(len(s) for s in b["services"]) + 1)
    print("Round %s  (%s)   level reached / possible" % (b["round"], b["started"]))
    print("%-16s" % "team" + "".join("%-*s" % (width, s) for s in b["services"]))
    for team in b["teams"]:
        row = "%-16s" % team[:15]
        for s in b["services"]:
            cell = b["cells"].get(team, {}).get(s)
            row += "%-*s" % (width, "%d/%d" % (cell["level"], cell["max_level"]) if cell else ".")
        print(row)


def print_live(entries):
    if not entries:
        print("Nothing checked yet.")
        return
    for e in sorted(entries, key=lambda e: (not e["regressed"], e["team"], e["service"])):
        print("%-14s %-14s %-16s %-9s %d/%d  since %s%s" % (
            e["team"][:14], e["service"][:14], e["address"] or "-", e["state"].upper() if e["regressed"] else e["state"],
            e["level"], e["max_level"], e["changed_at"], "   " + e["problem"][:50] if e["problem"] else ""))


def parse_var_args(items):
    out = {}
    for item in items or []:
        if "=" not in item:
            raise CheckerError("--var needs KEY=VALUE")
        key, value = item.split("=", 1)
        out[key] = value
    return clean_vars("--var", out)


def cmd_test(conf, a):
    """Try one kind of check against any address, record nothing. The quickest way to write a check."""
    if not ID_RE.match(a.service):
        raise CheckerError("bad service id %r" % a.service)
    if not HOST_RE.match(a.address):
        raise CheckerError("bad address %r" % a.address)
    ports = [p for p in (a.ports or "").split(",") if p]
    for p in ports:
        if not PORT_RE.match(p):
            raise CheckerError("bad port %r" % p)
    checks = load_checks(conf)
    check = checks.get(a.service)
    if a.check_file:
        check = read_check(a.check_file)
    if not check:
        print("No check file for %s: only ping and handshake will run." % a.service)
    team = {"name": a.team, "seat": a.seat, "vars": {}}
    if not NAME_RE.match(team["name"]):
        raise CheckerError("bad team name")
    service = {"id": a.service, "title": a.service, "address": a.address, "ports": ports,
               "source": "grey", "ping": not a.no_ping, "vars": parse_var_args(a.var)}
    team_vars = vars_get(conf).get(a.team, {})
    print_result(check_service(conf, team, service, check, team_vars))


def main(argv=None):
    p = argparse.ArgumentParser(prog="checker", description="Range service checker. See the top of checker.py.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sp = sub.add_parser("services")
    sp.add_argument("action", choices=["load", "show"])
    sp.add_argument("file", nargs="?")
    sub.add_parser("checks")
    vp = sub.add_parser("vars")
    vp.add_argument("action", choices=["set", "unset", "show"])
    vp.add_argument("team", nargs="?")
    vp.add_argument("key", nargs="?")
    vp.add_argument("value", nargs="?")
    tp = sub.add_parser("test")
    tp.add_argument("service")
    tp.add_argument("address")
    tp.add_argument("--ports", default="", help="tcp/80,udp/53 ...")
    tp.add_argument("--var", action="append", help="KEY=VALUE, as many as needed")
    tp.add_argument("--team", default="test")
    tp.add_argument("--seat", type=int)
    tp.add_argument("--no-ping", action="store_true")
    tp.add_argument("--check-file", help="try a check file that isn't installed yet")
    sub.add_parser("run")
    np_ = sub.add_parser("check")
    np_.add_argument("team")
    np_.add_argument("--address")
    np_.add_argument("--service")
    sub.add_parser("range")
    lp = sub.add_parser("live")
    lp.add_argument("--team")
    lp.add_argument("--cell", choices=CELLS)
    hp = sub.add_parser("history")
    hp.add_argument("--team")
    hp.add_argument("--hours", type=float)
    bp = sub.add_parser("board")
    bp.add_argument("--round", default="latest")
    sub.add_parser("scores")
    cp = sub.add_parser("clock")
    cp.add_argument("action", choices=["start", "pause"])
    cp.add_argument("--minutes", type=int)
    kp = sub.add_parser("token")
    kp.add_argument("action", choices=["add", "list", "remove"])
    kp.add_argument("name", nargs="?")
    kp.add_argument("scope", nargs="?")
    sub.add_parser("serve")
    ap = sub.add_parser("agent")
    ap.add_argument("--central", required=True, help="https://172.16.12.60:8443")
    ap.add_argument("--token", default=os.environ.get("CHECKER_TOKEN"), help="or CHECKER_TOKEN")
    ap.add_argument("--ca", help="the range CA certificate, to trust the checker's HTTPS")
    ap.add_argument("--once", action="store_true")
    a = p.parse_args(argv)
    conf = read_conf()

    try:
        if a.cmd == "status":
            print(json.dumps(status(conf), indent=1))
        elif a.cmd == "services":
            if a.action == "load":
                if not a.file:
                    raise CheckerError("services load FILE  (- for standard input)")
                text = sys.stdin.read() if a.file == "-" else open(a.file).read()
                print("Loaded %(services)s services for %(teams)s teams." % services_load(conf, json.loads(text)))
            else:
                for team in services_get(conf)["teams"]:
                    print("%s (seat %s)" % (team["name"], team["seat"]))
                    for s in team["services"]:
                        print("    %-12s %-16s %-22s %-6s since %s" % (
                            s["id"], s["address"] or "(no network)", ",".join(s["ports"]) or "-",
                            s["source"], s["since"] or "-"))
        elif a.cmd == "checks":
            for sid, check in sorted(load_checks(conf).items()):
                print("%-12s %s" % (sid, check["file"]))
                for level in LEVELS:
                    for step in check["levels"].get(level, []):
                        found = find_plugin(conf, step["plugin"]) or "NOT FOUND"
                        print("    %-10s %-12s %s" % (level, step["plugin"], found))
        elif a.cmd == "vars":
            if a.action == "show":
                print(json.dumps(vars_get(conf), indent=1, sort_keys=True))
            elif a.action == "set":
                if not (a.team and a.key and a.value):
                    raise CheckerError("vars set TEAM KEY VALUE")
                print(json.dumps(vars_set(conf, a.team, {a.key: a.value}), sort_keys=True))
            else:
                if not (a.team and a.key):
                    raise CheckerError("vars unset TEAM KEY")
                print(json.dumps(vars_set(conf, a.team, {a.key: None}), sort_keys=True))
        elif a.cmd == "test":
            cmd_test(conf, a)
        elif a.cmd == "run":
            data = run_round(conf, reason="by hand")
            for r in data["results"]:
                print_result(r, verbose=False)
            print("Round %s recorded." % data["round"])
        elif a.cmd == "check":
            done = check_now(conf, a.team, a.address, a.service, force=True)
            for r in done["results"]:
                print_result(r)
            if done["inside_left_to_agent"]:
                print("%d inside service(s) left to the team's agent." % done["inside_left_to_agent"])
        elif a.cmd == "range":
            for r in run_range(conf):
                print_result(r, verbose=False)
        elif a.cmd == "live":
            print_live(live_since(conf, 0, a.team, a.cell)["entries"])
        elif a.cmd == "history":
            for c in history(conf, a.team, None, a.hours)["changes"]:
                print("%s  %-14s %-14s %-9s -> %-9s %s" % (c["at"], c["team"][:14], c["service"][:14],
                                                         c["from"] or "(new)", c["to"], c["problem"][:60]))
        elif a.cmd == "board":
            print_board(board(conf, a.round))
        elif a.cmd == "scores":
            print(json.dumps(scores(conf), indent=1, sort_keys=True))
        elif a.cmd == "clock":
            clock = clock_set(conf, a.action == "start", a.minutes)
            print("Clock %s, every %s minutes, round %s." % (
                "running" if clock["running"] else "paused", clock["round_minutes"], clock["round"]))
        elif a.cmd == "token":
            if a.action == "add":
                if not (a.name and a.scope):
                    raise CheckerError("token add NAME SCOPE")
                print(token_add(conf, a.name, a.scope))
                print("Shown once. Keep it in ForgeRange's settings or the agent's agent.conf, never in git.")
            elif a.action == "remove":
                token_remove(conf, a.name or "")
            else:
                for t in read_tokens(conf):
                    print("%-20s %s" % (t["name"], t["scope"]))
        elif a.cmd == "serve":
            import checker_api  # same folder
            checker_api.serve(conf)
        elif a.cmd == "agent":
            if not a.token:
                raise CheckerError("agent needs --token or CHECKER_TOKEN")
            agent_loop(conf, a.central, a.token, a.ca, a.once)
    except CheckerError as e:
        print("checker: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
