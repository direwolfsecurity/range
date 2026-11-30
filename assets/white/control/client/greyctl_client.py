"""greyctl_client - a small client for the range control API (greyctl-api).

For ForgeRange and scripts. Standard library only, so it can be copied into any project.
The API itself is described in ../API.md; this file is just a thin, typed wrapper around it.

    from greyctl_client import GreyctlClient, GreyctlError
    grey = GreyctlClient("https://172.16.12.40:8443", token=os.environ["GREYCTL_TOKEN"],
                         cafile="/etc/forgerange/range-root.crt")
    grey.health()                                   # no token needed
    grey.exercise_start("ev7", teams=[{"name": "blue1", "networks": ["192.168.103.0/24"],
                                       "org": "Kestrel Freight", "domain": "kestrel.lab",
                                       "a": "192.168.103.1"}],
                        mqtt={"mode": "secure", "anonymous_read": "no"})
    grey.exercise_end("ev7")                        # the whole fake internet goes back to before ev7

Never put the token in code or git. ForgeRange keeps it in its .env.

License: GPL-3.0, Dire Wolf Security.
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional


class GreyctlError(Exception):
    """The API said no, or could not be reached. status is the HTTP code (0 = no answer)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class GreyctlClient:
    def __init__(self, base_url: str, token: str = "", cafile: Optional[str] = None, timeout: float = 660):
        # The API waits for the grey servers before it answers, and one of them may take up to
        # 10 minutes, so the default timeout is a little longer than that.
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.context = ssl.create_default_context(cafile=cafile) if base_url.startswith("https") else None

    # ---- the one place requests are made ----

    def call(self, method: str, path: str, body: Optional[dict] = None, query: Optional[dict] = None) -> Any:
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.context) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                message = json.loads(e.read()).get("error", e.reason)
            except ValueError:
                message = str(e.reason)
            raise GreyctlError(message, e.code) from None
        except (urllib.error.URLError, OSError) as e:
            raise GreyctlError("could not reach %s: %s" % (self.base_url, e), 0) from None

    # ---- read ----

    def health(self) -> dict:
        return self.call("GET", "/v1/health")

    def info(self) -> dict:
        return self.call("GET", "/v1/info")

    def lookup(self, ip: str) -> dict:
        return self.call("GET", "/v1/lookup", query={"ip": ip})

    def teams(self) -> list:
        return self.call("GET", "/v1/teams")["teams"]

    def domains(self) -> list:
        return self.call("GET", "/v1/domains")["domains"]

    def exercises(self) -> list:
        return self.call("GET", "/v1/exercises")["exercises"]

    def snapshots(self) -> list:
        return self.call("GET", "/v1/snapshots")["snapshots"]

    def mqtt(self) -> dict:
        return self.call("GET", "/v1/mqtt")["mqtt"]

    # ---- exercise scope ----

    def exercise_start(self, tag: str, teams: Optional[list] = None, domains: Optional[list] = None,
                       mqtt: Optional[dict] = None) -> dict:
        body: dict = {"teams": teams or [], "domains": domains or []}
        if mqtt:
            body["mqtt"] = mqtt
        return self.call("POST", "/v1/exercises/%s/start" % urllib.parse.quote(tag), body)

    def exercise_end(self, tag: str, restore: bool = True) -> dict:
        return self.call("POST", "/v1/exercises/%s/end" % urllib.parse.quote(tag), {"restore": restore})

    def exercise_clear(self, tag: str) -> dict:
        return self.call("POST", "/v1/exercises/%s/clear" % urllib.parse.quote(tag))

    def team_add(self, team: dict) -> dict:
        return self.call("POST", "/v1/teams", team)

    def team_del(self, name: str) -> dict:
        return self.call("DELETE", "/v1/teams/" + urllib.parse.quote(name))

    def domain_add(self, domain: dict) -> dict:
        return self.call("POST", "/v1/domains", domain)

    def domain_del(self, name: str) -> dict:
        return self.call("DELETE", "/v1/domains/" + urllib.parse.quote(name))

    def apply(self) -> dict:
        return self.call("POST", "/v1/apply")

    def snapshot_save(self, name: str, note: str = "", replace: bool = False) -> dict:
        return self.call("POST", "/v1/snapshots", {"name": name, "note": note, "replace": replace})

    def snapshot_restore(self, name: str) -> dict:
        return self.call("POST", "/v1/snapshots/%s/restore" % urllib.parse.quote(name))

    def mqtt_set(self, mode: Optional[str] = None, anonymous_read: Optional[str] = None) -> dict:
        body = {}
        if mode:
            body["mode"] = mode
        if anonymous_read:
            body["anonymous_read"] = anonymous_read
        return self.call("POST", "/v1/mqtt", body)

    def mqtt_clear(self) -> dict:
        return self.call("POST", "/v1/mqtt/clear")

    # ---- admin scope ----

    def snapshot_delete(self, name: str) -> dict:
        return self.call("DELETE", "/v1/snapshots/" + urllib.parse.quote(name))

    def reset(self) -> dict:
        return self.call("POST", "/v1/reset")
