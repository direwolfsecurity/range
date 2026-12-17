"""checker_api - the checker's HTTPS API and round clock. Started by: checker serve (systemd).

Each request needs a token:  Authorization: Bearer chk_...   (make one: checker token add NAME SCOPE)
Scopes: public (the students' status strip only), read (look only), control (load services, set vars, start/pause the clock, run a round),
admin (same as control for now), agent:TEAM (one team's inside-check agent).

  GET  /v1/health              (none)    {"ok": true, "service": "checker", "version": ...}
  GET  /v1/info                read      version, clock, services, check files, missing plugins
  GET  /v1/status              read      ForgeRange module contract: {"healthy", "items": [{name, state}]}
  GET  /v1/services            read      the team x service list
  POST /v1/services            control   ForgeRange's GET /api/paths/{path}/services answer, as is
  GET  /v1/checks              read      every check file the checker knows
  GET  /v1/vars                read      per-team values (marker, domain, ...)
  POST /v1/vars                control   {"team": "Alpha", "vars": {"marker": "...", "old": null}}
  GET  /v1/clock               read
  POST /v1/clock               control   {"running": true|false, "round_minutes"?: 15}
  POST /v1/rounds              control   run one round now (even when paused); answers the round
  GET  /v1/rounds?since=N      read      round summaries after round N
  GET  /v1/rounds/latest       read      the latest round, every result and every plugin line
  GET  /v1/rounds/N            read
  GET  /v1/board               read      the latest round as a teams x services grid
  GET  /v1/scores              read      levels reached, summed over all rounds
  GET  /v1/public              (none)    range services marked public (students' status strip): up or down only
  GET  /v1/live?since=SEQ&team=T&cell=C   read   live status: entries changed or checked after SEQ
  GET  /v1/history?team=T&cell=C&hours=N  read   changes of state, newest first
  POST /v1/check               control   {"team": T, "address"?: A, "service"?: ID, "force"?: false}
                                         check now, unscored; 429 {"error", "wait"} if pressed within a minute
  GET  /v1/range               read      the range's own service lists (grey, white, red)
  POST /v1/range               control   check the range's services now
  GET  /v1/agent/work          agent     this team's inside services and their check files
  POST /v1/agent/results       agent     {"round": N, "results": [...]}

Answers are JSON. Errors are {"error": "..."} with a 4xx or 5xx code.

License: GPL-3.0, Dire Wolf Security.
"""

from __future__ import annotations

import json
import ssl
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import checker

MAX_BODY = 1024 * 1024

ROUTES = {
    ("GET", "health"): ("health", None),
    ("GET", "info"): ("info", "read"),
    ("GET", "status"): ("status", "read"),
    ("GET", "services"): ("services_get", "read"),
    ("POST", "services"): ("services_load", "control"),
    ("GET", "checks"): ("checks", "read"),
    ("GET", "vars"): ("vars_get", "read"),
    ("POST", "vars"): ("vars_set", "control"),
    ("GET", "clock"): ("clock_get", "read"),
    ("POST", "clock"): ("clock_set", "control"),
    ("POST", "rounds"): ("round_run", "control"),
    ("GET", "rounds"): ("rounds_list", "read"),
    ("GET", "board"): ("board", "read"),
    ("GET", "scores"): ("scores", "read"),
    ("GET", "public"): ("public", None),
    ("GET", "live"): ("live", "read"),
    ("GET", "history"): ("history", "read"),
    ("POST", "check"): ("check_now", "control"),
    ("GET", "range"): ("range_get", "read"),
    ("POST", "range"): ("range_run", "control"),
    ("GET", "agent/work"): ("agent_work", "agent"),
    ("POST", "agent/results"): ("agent_results", "agent"),
}


def route(method, path):
    """(action, scope needed, extra word) for a request, or None."""
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2 or parts[0] != "v1":
        return None
    rest = "/".join(parts[1:])
    if (method, rest) in ROUTES:
        action, scope = ROUTES[(method, rest)]
        return action, scope, None
    if method == "GET" and len(parts) == 3 and parts[1] == "rounds":
        if parts[2] == "latest" or parts[2].isdigit():
            return "round_get", "read", parts[2]
    return None


def handle(conf, action, word, query, body, who):
    """Do one API action. who = (token name, scope)."""
    if action == "health":
        return {"ok": True, "service": "checker", "version": checker.VERSION}
    if action == "info":
        return checker.status(conf)
    if action == "status":
        return checker.module_status(conf)
    if action == "services_get":
        return checker.services_get(conf)
    if action == "services_load":
        return checker.services_load(conf, body)
    if action == "checks":
        out = {}
        for sid, c in checker.load_checks(conf).items():
            out[sid] = dict(c)
        return out
    if action == "vars_get":
        return checker.vars_get(conf)
    if action == "vars_set":
        return checker.vars_set(conf, str(body.get("team", "")), body.get("vars") or {})
    if action == "clock_get":
        return checker.clock_get(conf)
    if action == "clock_set":
        if not isinstance(body.get("running"), bool):
            raise checker.CheckerError('expected {"running": true or false}')
        return checker.clock_set(conf, body["running"], body.get("round_minutes"))
    if action == "round_run":
        return checker.run_round(conf, reason="api:" + who[0])
    if action == "rounds_list":
        since = query.get("since", ["0"])[0]
        return checker.rounds_list(conf, int(since) if since.isdigit() else 0)
    if action == "round_get":
        return checker.round_get(conf, word)
    if action == "board":
        return checker.board(conf)
    if action == "scores":
        return checker.scores(conf)
    if action == "public":
        return checker.public_status(conf)
    if action == "live":
        since = query.get("since", ["0"])[0]
        return checker.live_since(conf, int(since) if since.isdigit() else 0,
                                  query.get("team", [None])[0], query.get("cell", [None])[0])
    if action == "history":
        hours = query.get("hours", [""])[0]
        try:
            hours = float(hours) if hours else None
        except ValueError:
            raise checker.CheckerError("hours must be a number")
        return checker.history(conf, query.get("team", [None])[0], query.get("cell", [None])[0], hours)
    if action == "check_now":
        address = body.get("address")
        service = body.get("service")
        return checker.check_now(conf, str(body.get("team", "")),
                                 None if address is None else str(address),
                                 None if service is None else str(service),
                                 force=body.get("force") is True)
    if action == "range_get":
        return {"cells": checker.range_get(conf)}
    if action == "range_run":
        return {"results": checker.run_range(conf)}
    if action == "agent_work":
        return checker.agent_work(conf, who[1][len("agent:"):])
    if action == "agent_results":
        return checker.agent_accept(conf, who[1][len("agent:"):], body)
    raise checker.CheckerError("unknown action")


class Handler(BaseHTTPRequestHandler):
    server_version = "checker-api/1"
    conf = None

    def do_GET(self):
        self.serve("GET")

    def do_POST(self):
        self.serve("POST")

    def send_json(self, code, data):
        raw = json.dumps(data, indent=1, sort_keys=True).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def serve(self, method):
        url = urllib.parse.urlsplit(self.path)
        found = route(method, url.path)
        if not found:
            return self.send_json(404, {"error": "no such call: %s %s" % (method, url.path)})
        action, scope, word = found
        who = ("anyone", "none")
        if scope is not None:
            header = self.headers.get("Authorization", "")
            token = header[7:] if header.startswith("Bearer ") else ""
            who = checker.token_check(self.conf, token)
            if not who:
                return self.send_json(401, {"error": "a good token is needed (Authorization: Bearer chk_...)"})
            if not checker.scope_allows(who[1], scope):
                return self.send_json(403, {"error": "token %s (%s) can't do this; it needs %s" % (
                    who[0], who[1], scope)})
        body = {}
        if method == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self.send_json(413, {"error": "body too big"})
            if length:
                try:
                    body = json.loads(self.rfile.read(length).decode())
                except ValueError:
                    return self.send_json(400, {"error": "body is not JSON"})
            if not isinstance(body, dict):
                return self.send_json(400, {"error": "body must be a JSON object"})
        try:
            data = handle(self.conf, action, word, urllib.parse.parse_qs(url.query), body, who)
        except checker.TooSoon as e:
            return self.send_json(429, {"error": str(e), "wait": e.wait})
        except checker.CheckerError as e:
            return self.send_json(400, {"error": str(e)})
        except Exception as e:  # keep the server up; say what broke
            return self.send_json(500, {"error": "%s: %s" % (type(e).__name__, e)})
        return self.send_json(200, data)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def range_loop(conf, stop):
    """The range's own services (grey, white, red), every RANGE_SECONDS. 0 turns it off.
    Its own thread, so a slow range check never holds up a scored round."""
    every = int(conf["RANGE_SECONDS"])
    if every <= 0:
        return
    while not stop.is_set():
        started = time.monotonic()
        try:
            checker.run_range(conf)
        except Exception as e:  # a broken range file must not stop the loop
            print("range check failed: %s: %s" % (type(e).__name__, e), file=sys.stderr, flush=True)
        stop.wait(max(5, every - (time.monotonic() - started)))


def clock_loop(conf, stop):
    """Run a round whenever the clock says one is due. Checks every 5 seconds."""
    while not stop.is_set():
        try:
            if checker.due(conf):
                data = checker.run_round(conf, reason="clock")
                print("round %s: %s results" % (data["round"], len(data["results"])), flush=True)
        except Exception as e:  # a bad round must not stop the clock
            print("round failed: %s: %s" % (type(e).__name__, e), file=sys.stderr, flush=True)
        stop.wait(5)


def make_server(conf, host, port):
    handler = type("BoundHandler", (Handler,), {"conf": conf})
    return ThreadingHTTPServer((host, port), handler)


def serve(conf):
    host = conf.get("API_BIND", "0.0.0.0")
    port = int(conf["API_PORT"])
    server = make_server(conf, host, port)
    scheme = "http"
    if conf["TLS_CERT"] and conf["TLS_KEY"]:
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(conf["TLS_CERT"], conf["TLS_KEY"])
            server.socket = context.wrap_socket(server.socket, server_side=True)
            scheme = "https"
        except OSError as e:
            print("No HTTPS (%s): the API runs on plain HTTP." % e, file=sys.stderr, flush=True)
    stop = threading.Event()
    threading.Thread(target=clock_loop, args=(conf, stop), daemon=True).start()
    threading.Thread(target=range_loop, args=(conf, stop), daemon=True).start()
    print("checker %s API on %s://%s:%s" % (checker.VERSION, scheme, host, port), flush=True)
    try:
        server.serve_forever()
    finally:
        stop.set()
        time.sleep(0.1)
