#!/usr/bin/env python3
"""ledger-export.py - turn Caldera operations into the Dire Wolf red ledger.

The red cell plan (learn paths/company-ladder/red-side.md and the CCDC defense event) needs every
red action recorded with time, team, target and ATT&CK technique, so a team's Tier 10 incident
report and the event score can be matched against what red actually did. Caldera already records
all of that; this script reads it over Caldera's REST API and writes one row per action as CSV.

It uses only the Python standard library, so it runs anywhere (the Caldera box, WHITECELL, or a
ForgeRange host) without installing anything.

Usage:
    # On the Caldera box, read the red API token from /root/caldera-secrets:
    sudo python3 ledger-export.py --out /opt/direwolf/ledger/red-ledger.csv

    # From elsewhere, give the server and token explicitly:
    python3 ledger-export.py --url http://caldera.lab:8888 --key RED_API_TOKEN --out ledger.csv

    # Only one operation, or JSON instead of CSV:
    python3 ledger-export.py --operation <id> --format json

"team" is taken from the agent group the operation ran against (the red cell uses group "redcell"
for the automated plays; per-team plays should name the group or the operation after the team).
A --team-from-operation flag reads the team out of the operation name instead (e.g. "team03 - ...").

License: GPL-3.0, Dire Wolf Security.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.error
import urllib.request

FIELDS = [
    "time", "team", "operation", "target_host", "target_paw",
    "tactic", "technique_id", "technique_name", "ability", "command", "status", "result",
]


def read_key_from_secrets(path: str = "/root/caldera-secrets") -> str | None:
    """Pull the red API token out of the file install.sh wrote, if we can read it."""
    try:
        with open(path) as fh:
            for line in fh:
                if "Red  API token" in line:
                    return line.split(":", 1)[1].strip()
    except OSError:
        return None
    return None


def api(url: str, key: str, path: str, method: str = "GET", body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{url.rstrip('/')}{path}", data=data, method=method,
        headers={"KEY": key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (internal range host)
        return json.loads(resp.read().decode())


def team_for(operation: dict, from_name: bool) -> str:
    if from_name:
        m = re.match(r"\s*(team[-_ ]?\d+)", operation.get("name", ""), re.I)
        if m:
            return m.group(1).lower().replace(" ", "").replace("-", "").replace("_", "")
    # Default: the group the operation targeted.
    return operation.get("group") or operation.get("host_group") or "redcell"


def rows_from_report(report: dict, operation: dict, team: str):
    """Caldera's operation report has one block per agent (paw), each with a list of steps.
    Field names have shifted across 4.x/5.x, so we read defensively and skip nothing silently."""
    op_name = operation.get("name", operation.get("id", ""))
    steps_by_paw = report.get("steps", {}) or {}
    host_names = {h.get("paw"): h.get("host") for h in report.get("host_group", []) if isinstance(h, dict)}
    for paw, block in steps_by_paw.items():
        steps = block.get("steps", block) if isinstance(block, dict) else block
        for s in steps or []:
            attack = s.get("attack", {}) or {}
            yield {
                "time": s.get("run") or s.get("finish") or s.get("decide") or "",
                "team": team,
                "operation": op_name,
                "target_host": host_names.get(paw, s.get("host", "")),
                "target_paw": paw,
                "tactic": attack.get("tactic", ""),
                "technique_id": attack.get("technique_id", s.get("technique_id", "")),
                "technique_name": attack.get("technique_name", s.get("technique_name", "")),
                "ability": s.get("name", s.get("ability_id", "")),
                "command": s.get("command", ""),
                "status": s.get("status", ""),
                "result": (s.get("output") or "").strip()[:500],
            }


def main() -> int:
    ap = argparse.ArgumentParser(description="Export Caldera operations as the red ledger.")
    ap.add_argument("--url", default="http://caldera.lab:8888", help="Caldera base URL")
    ap.add_argument("--key", help="Red API token (default: read /root/caldera-secrets)")
    ap.add_argument("--operation", help="Only this operation id (default: all)")
    ap.add_argument("--out", help="Write here (default: stdout)")
    ap.add_argument("--format", choices=["csv", "json"], default="csv")
    ap.add_argument("--team-from-operation", action="store_true",
                    help="Read the team from the operation name, not the agent group")
    args = ap.parse_args()

    key = args.key or read_key_from_secrets()
    if not key:
        print("No API token. Pass --key, or run as root so /root/caldera-secrets can be read.",
              file=sys.stderr)
        return 2

    try:
        operations = api(args.url, key, "/api/v2/operations")
    except (urllib.error.URLError, urllib.error.HTTPError) as e:
        print(f"Could not reach Caldera at {args.url}: {e}", file=sys.stderr)
        return 1
    if args.operation:
        operations = [o for o in operations if o.get("id") == args.operation]

    rows = []
    for op in operations:
        team = team_for(op, args.team_from_operation)
        try:
            report = api(args.url, key, f"/api/v2/operations/{op['id']}/report",
                         method="POST", body={"enable_agent_output": True})
        except (urllib.error.URLError, urllib.error.HTTPError) as e:
            print(f"  (skipping operation {op.get('id')}: report failed: {e})", file=sys.stderr)
            continue
        rows.extend(rows_from_report(report, op, team))

    out = open(args.out, "w", newline="") if args.out else sys.stdout
    try:
        if args.format == "json":
            json.dump(rows, out, indent=2)
            out.write("\n")
        else:
            w = csv.DictWriter(out, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rows)
    finally:
        if args.out:
            out.close()
    print(f"{len(rows)} ledger rows from {len(operations)} operation(s).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
