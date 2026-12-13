#!/usr/bin/env python3
# inventory.py - Ansible's device list, made fresh on every run from what Oxidized already knows.
#
# Devices come from Oxidized's router.db (ForgeRange's list + devices.csv + devices.local.csv), and the logins from
# Oxidized's config, so a device or a login is set up in ONE place (oxidized install.sh).
# Teams come from /etc/direwolf-ansible/teams.csv. ForgeRange writes it (through oxidized-api) on every change.
#
# Ansible runs it as:  inventory.py --list
# It prints the device logins (Ansible needs them), so only root may run it. To SEE the
# devices and groups without any password, use:  sudo rangeplay hosts
#
# License: GPL-3.0, Dire Wolf Security.
from __future__ import annotations

import csv
import json
import os
import re
import sys

import yaml  # PyYAML comes with ansible-core, in the same venv

OX_HOME = os.environ.get("OX_HOME", "/var/lib/oxidized")
ETC = os.environ.get("DWA_ETC", "/etc/direwolf-ansible")

# Oxidized model -> Ansible's name for the device's OS. Other models are left out.
NETWORK_OS = {
    "ios": "cisco.ios.ios",
    "asa": "cisco.asa.asa",
}

NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
SEAT_IN_NAME = re.compile(r"-(\d{3})$")          # fp-101 -> seat 101


def read_devices(path: str) -> list[dict]:
    """router.db lines: name,address,model,group[,ssh port]."""
    devices = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            cols = [c.strip() for c in line.split(",")]
            if len(cols) < 4 or not NAME_OK.match(cols[0]):
                continue
            devices.append({
                "name": cols[0],
                "address": cols[1],
                "model": cols[2],
                "group": cols[3],
                "port": int(cols[4]) if len(cols) > 4 and cols[4].isdigit() else 22,
            })
    return devices


def read_logins(path: str) -> dict:
    """The login for each Oxidized group. Key "" = the login for every device."""
    with open(path, encoding="utf-8") as f:
        # Oxidized (Ruby) writes this file. It may hold Ruby-only tags, so load it loosely.
        config = yaml.load(f, Loader=yaml.BaseLoader) or {}
    logins = {}
    top_vars = config.get("vars") or {}
    logins[""] = {
        "user": config.get("username", ""),
        "password": config.get("password", ""),
        "enable": top_vars.get("enable", ""),
    }
    for name, group in (config.get("groups") or {}).items():
        group = group or {}
        group_vars = group.get("vars") or {}
        logins[name] = {
            "user": group.get("username", logins[""]["user"]),
            "password": group.get("password", logins[""]["password"]),
            # "false" = this group has no enable secret, even if every device has one.
            "enable": group_vars.get("enable", logins[""]["enable"]),
        }
    return logins


def read_teams(path: str) -> dict[str, list[str]]:
    """teams.csv lines: team,seat. Returns team -> seats."""
    teams: dict[str, list[str]] = {}
    if not os.path.exists(path):
        return teams
    with open(path, encoding="utf-8") as f:
        for row in csv.reader(line for line in f if line.strip() and not line.lstrip().startswith("#")):
            if len(row) < 2:
                continue
            team = re.sub(r"[^a-z0-9_]", "_", row[0].strip().lower())
            seat = row[1].strip()
            if team and seat.isdigit():
                teams.setdefault(team, []).append(seat)
    return teams


def login_vars(login: dict) -> dict:
    """Ansible variables for one login."""
    out = {"ansible_user": login["user"], "ansible_password": login["password"]}
    enable = str(login.get("enable") or "")
    if enable and enable.lower() != "false":
        # The login lands at ">": Ansible types "enable" and this secret.
        out["ansible_become"] = True
        out["ansible_become_method"] = "ansible.netcommon.enable"
        out["ansible_become_password"] = enable
    else:
        # The login lands at "#" already (privilege 15): never type "enable".
        out["ansible_become"] = False
    return out


def build(devices: list[dict], logins: dict, teams: dict[str, list[str]], with_secrets: bool = True) -> dict:
    """The inventory, in the JSON shape Ansible wants from --list."""
    hostvars: dict[str, dict] = {}
    groups: dict[str, set[str]] = {}
    skipped = []
    host_names = {d["name"] for d in devices}

    def join(group: str, host: str) -> None:
        if group in host_names:
            return          # a group can't have a device's name (core): the device name works alone
        groups.setdefault(group, set()).add(host)

    for d in devices:
        network_os = NETWORK_OS.get(d["model"])
        if network_os is None:
            skipped.append(d["name"] + " (model " + d["model"] + ")")
            continue
        hv = {
            "ansible_host": d["address"],
            "ansible_port": d["port"],
            "ansible_network_os": network_os,
            "ansible_connection": "ansible.netcommon.network_cli",
            # Range gear gets new SSH keys when it is rebuilt or reset, so keys are not pinned
            # (the same as Oxidized). rangeplay also empties Ansible's own known_hosts each run.
            "ansible_host_key_checking": False,
            "dw_model": d["model"],
            "dw_group": d["group"],
        }
        login = logins.get(d["group"], logins.get(""))
        if login and login.get("password"):
            if with_secrets:
                hv.update(login_vars(login))
            else:
                hv["ansible_user"] = login["user"]
        hostvars[d["name"]] = hv
        join(d["model"], d["name"])
        join(d["group"], d["name"])
        seat = SEAT_IN_NAME.search(d["name"])
        if seat:
            hv["dw_seat"] = seat.group(1)
            join("seat_" + seat.group(1), d["name"])
            join("seats", d["name"])

    for team, seats in teams.items():
        for seat in seats:
            for host in groups.get("seat_" + seat, set()):
                join("team_" + team, host)
                hostvars[host].setdefault("dw_teams", []).append(team)

    out: dict = {"_meta": {"hostvars": hostvars}}
    out["all"] = {"children": sorted(groups) + ["ungrouped"]}
    for name, members in groups.items():
        out[name] = {"hosts": sorted(members)}
    out["ungrouped"] = {"hosts": []}
    if skipped:
        out["_meta"]["skipped"] = skipped
    return out


def main() -> int:
    if "--host" in sys.argv:
        print("{}")
        return 0
    with_secrets = "--no-secrets" not in sys.argv
    if with_secrets and os.geteuid() != 0:
        print("inventory.py: run as root (it reads the device logins)", file=sys.stderr)
        return 1
    devices = read_devices(os.path.join(OX_HOME, "router.db"))
    logins = read_logins(os.path.join(OX_HOME, "config")) if with_secrets or os.access(
        os.path.join(OX_HOME, "config"), os.R_OK) else {}
    teams = read_teams(os.path.join(ETC, "teams.csv"))
    print(json.dumps(build(devices, logins, teams, with_secrets), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
