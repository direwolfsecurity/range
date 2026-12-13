#!/usr/bin/env python3
# rangeplay - make changes on the range network gear with Ansible, safely.
#
#   sudo rangeplay list                                  the playbooks, one line each
#   sudo rangeplay hosts [LIMIT]                         devices, groups, seats, teams (no passwords)
#   sudo rangeplay show LIMIT "show ip route"            one show command; changes nothing
#   sudo rangeplay lines LIMIT "line" ["line" ...] [--in "interface X"] [--go]
#   sudo rangeplay run PLAYBOOK LIMIT [-e name=value ...] [--go]
#   sudo rangeplay log [N]                               the last N runs (default 20)
#   sudo rangeplay list --json  /  hosts all --json       the same, as JSON (for oxidized-api / ForgeRange)
#   sudo rangeplay ansible ...  /  ansible-playbook ...   plain Ansible, with this server's settings
#
# Without --go, "lines" and "run" are a DRY RUN: they log in, compare, and show what they would
# change, but change nothing. Add --go to do it.
#
# LIMIT picks the devices, the Ansible way: a device (core), a group (ios, asa, firepower,
# seats, seat_104, team_red), several with ":" (seat_101:seat_102), or "all". There is no
# default: you always say which devices.
#
# Every run is logged in /var/log/direwolf-ansible/ (who, what, which devices, the full output).
# After a real change, Oxidized is asked to back up the changed devices right away.
#
# License: GPL-3.0, Dire Wolf Security.
from __future__ import annotations

import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import urllib.request

CONF = os.environ.get("DWA_CONF", "/etc/direwolf-ansible/rangeplay.conf")

DEFAULTS = {
    "APP": "/opt/direwolf-ansible",
    "ETC": "/etc/direwolf-ansible",
    "LOG_DIR": "/var/log/direwolf-ansible",
    "OXIDIZED_WEB": "http://127.0.0.1:8888",
    "STATE": "/var/lib/direwolf-ansible",
}

# Never starts with "-", so a LIMIT can't sneak in an Ansible option.
LIMIT_OK = re.compile(r"^[A-Za-z0-9_*!][A-Za-z0-9_.:*!&-]*$")
VAR_NAME_OK = re.compile(r"^dw_[a-z0-9_]+$")


def load_conf() -> dict:
    """KEY="value" lines, written by install.sh."""
    conf = dict(DEFAULTS)
    if os.path.exists(CONF):
        with open(CONF, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    key, value = line.split("=", 1)
                    conf[key.strip()] = value.strip().strip('"')
    return conf


def fail(message: str) -> int:
    print("rangeplay: " + message, file=sys.stderr)
    return 2


def ansible_env(conf: dict) -> dict:
    env = dict(os.environ)
    # Ansible gets a home of its own. The SSH library under network_cli remembers each device's
    # key in HOME/.ssh/known_hosts even when key checking is off, and then refuses a device that
    # was rebuilt with a new key. Range gear is rebuilt often, so that file is emptied every run
    # (see fresh_known_hosts). Your own ~/.ssh is never touched.
    env["HOME"] = conf["STATE"]
    env["ANSIBLE_CONFIG"] = os.path.join(conf["APP"], "ansible.cfg")
    env["PATH"] = os.path.join(conf["APP"], "venv", "bin") + ":" + env.get("PATH", "")
    env["PYTHONWARNINGS"] = "ignore"     # old-crypto warnings from the SSH library, not errors
    return env


def playbooks(conf: dict) -> dict[str, str]:
    """Playbook name -> its one-line "about"."""
    found = {}
    folder = os.path.join(conf["APP"], "playbooks")
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".yml"):
            continue
        about = ""
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            for line in f:
                if line.startswith("# about:"):
                    about = line[len("# about:"):].strip()
                    break
        found[name[:-4]] = about
    return found


def fresh_known_hosts(conf: dict) -> None:
    """Forget the device SSH keys Ansible saw last time (see ansible_env)."""
    os.makedirs(os.path.join(conf["STATE"], ".ssh"), mode=0o700, exist_ok=True)
    path = os.path.join(conf["STATE"], ".ssh", "known_hosts")
    if os.path.exists(path):
        os.remove(path)


def matched_hosts(conf: dict, limit: str) -> list[str]:
    """The device names a LIMIT picks (asks Ansible, so the rules are Ansible's own)."""
    out = subprocess.run(["ansible", limit, "--list-hosts"], env=ansible_env(conf),
                         capture_output=True, text=True)
    hosts = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if line and not line.startswith("hosts ("):
            hosts.append(line)
    return hosts


def inventory_no_secrets(conf: dict) -> dict:
    out = subprocess.run([os.path.join(conf["APP"], "venv", "bin", "python3"),
                          os.path.join(conf["APP"], "inventory.py"), "--no-secrets"],
                         capture_output=True, text=True, env=ansible_env(conf))
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "inventory.py failed")
    return json.loads(out.stdout)


def has_settings(path: str) -> bool:
    """True if a YAML file has more than comments (Ansible refuses an empty -e @file)."""
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8") as f:
        return any(line.strip() and not line.lstrip().startswith(("#", "---")) for line in f)


def cmd_list(conf: dict, as_json: bool = False) -> int:
    if as_json:
        print(json.dumps({"playbooks": [{"name": n, "about": a} for n, a in playbooks(conf).items()]}))
        return 0
    for name, about in playbooks(conf).items():
        print("  %-14s %s" % (name, about))
    print("\nTry one without changing anything:  sudo rangeplay run NAME LIMIT")
    return 0


def cmd_hosts(conf: dict, limit: str, as_json: bool = False) -> int:
    inv = inventory_no_secrets(conf)
    hostvars = inv["_meta"]["hostvars"]
    names = matched_hosts(conf, limit) if limit != "all" else sorted(hostvars)
    if as_json:
        # Never a login: only the user name, like the table below.
        hosts = [{"name": n, "address": hostvars.get(n, {}).get("ansible_host", ""),
                  "model": hostvars.get(n, {}).get("dw_model", ""), "group": hostvars.get(n, {}).get("dw_group", ""),
                  "seat": hostvars.get(n, {}).get("dw_seat", ""), "teams": hostvars.get(n, {}).get("dw_teams", []),
                  "has_login": bool(hostvars.get(n, {}).get("ansible_user"))} for n in names]
        groups = {g: sorted(inv[g].get("hosts", [])) for g in inv
                  if g not in ("_meta", "all", "ungrouped") and isinstance(inv[g], dict)}
        print(json.dumps({"hosts": hosts, "groups": [{"name": g, "hosts": h} for g, h in sorted(groups.items())],
                          "skipped": inv["_meta"].get("skipped", [])}))
        return 0
    print("  %-10s %-16s %-6s %-10s %-6s %-12s %s" % ("device", "address", "model", "group", "seat", "teams",
                                                    "login user"))
    for name in names:
        hv = hostvars.get(name, {})
        print("  %-10s %-16s %-6s %-10s %-6s %-12s %s" % (
            name, hv.get("ansible_host", ""), hv.get("dw_model", ""), hv.get("dw_group", ""),
            hv.get("dw_seat", ""), ",".join(hv.get("dw_teams", [])), hv.get("ansible_user", "(no login)")))
    groups = sorted(g for g in inv if g not in ("_meta", "all", "ungrouped"))
    print("\n  groups: " + " ".join(groups))
    for skipped in inv["_meta"].get("skipped", []):
        print("  left out (Ansible has no module for this model): " + skipped)
    return 0


def log_run(conf: dict, record: dict) -> None:
    os.makedirs(conf["LOG_DIR"], mode=0o750, exist_ok=True)
    with open(os.path.join(conf["LOG_DIR"], "runs.log"), "a", encoding="utf-8") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def changed_hosts(output: str) -> list[str]:
    """Devices the PLAY RECAP says changed."""
    hosts = []
    for line in output.splitlines():
        m = re.match(r"^(\S+)\s*:\s*ok=\d+\s+changed=(\d+)", line)
        if m and int(m.group(2)) > 0:
            hosts.append(m.group(1))
    return hosts


def back_up_now(conf: dict, hosts: list[str]) -> None:
    """Ask Oxidized to back these devices up next (its web page's refresh button)."""
    for host in hosts:
        url = conf["OXIDIZED_WEB"].rstrip("/") + "/node/next/" + host
        try:
            urllib.request.urlopen(url, timeout=5).read()
            print("  Oxidized will back up %s now." % host)
        except Exception as e:  # noqa: BLE001 - a backup nudge must never fail the run
            print("  (could not ask Oxidized to back up %s: %s)" % (host, e))


def run_playbook(conf: dict, name: str, limit: str, extra: dict, go: bool) -> int:
    if name not in playbooks(conf):
        return fail("no playbook called %s. See: sudo rangeplay list" % name)
    if not LIMIT_OK.match(limit):
        return fail("a LIMIT is device or group names, with : between them")
    hosts = matched_hosts(conf, limit)
    if not hosts:
        return fail("LIMIT %r matches no device. See: sudo rangeplay hosts all" % limit)
    for key in extra:
        if not VAR_NAME_OK.match(key):
            return fail("variable names start with dw_ (got %s)" % key)

    cmd = ["ansible-playbook", os.path.join(conf["APP"], "playbooks", name + ".yml"), "--limit", limit]
    site = os.path.join(conf["ETC"], "site.yml")
    if has_settings(site):
        cmd += ["-e", "@" + site]
    if extra:
        cmd += ["-e", json.dumps(extra)]       # JSON, so a value can't turn into another option
    read_only = name == "show"
    if not go and not read_only:
        cmd += ["--check", "--diff"]
        print("DRY RUN on %d device(s): nothing will change. Add --go to do it.\n" % len(hosts))
    elif not read_only:
        print("CHANGING %d device(s): %s\n" % (len(hosts), " ".join(hosts)))

    started = datetime.datetime.now()
    stamp = started.strftime("%Y%m%d-%H%M%S")
    os.makedirs(conf["LOG_DIR"], mode=0o750, exist_ok=True)
    out_file = os.path.join(conf["LOG_DIR"], "%s-%s.log" % (stamp, name))

    # One run at a time, so two people never push to the same device at once.
    with open("/run/direwolf-ansible.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another rangeplay run is going. Waiting for it to finish ...")
            fcntl.flock(lock, fcntl.LOCK_EX)
        fresh_known_hosts(conf)
        proc = subprocess.Popen(cmd, env=ansible_env(conf), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        lines = []
        with open(out_file, "w", encoding="utf-8") as f:
            assert proc.stdout is not None
            for line in proc.stdout:
                sys.stdout.write(line)
                f.write(line)
                lines.append(line)
        rc = proc.wait()

    output = "".join(lines)
    changed = changed_hosts(output)
    log_run(conf, {
        "time": started.isoformat(timespec="seconds"),
        "who": os.environ.get("DWA_WHO") or os.environ.get("SUDO_USER") or "root",
        "playbook": name,
        "limit": limit,
        "mode": "show" if read_only else ("go" if go else "dry-run"),
        "vars": sorted(extra),
        "changed": changed,
        "rc": rc,
        "output": out_file,
    })
    if go and changed and not read_only:
        back_up_now(conf, changed)
    if not go and not read_only and changed:
        print("\nThat was a dry run. %d device(s) would change: %s" % (len(changed), " ".join(changed)))
        print("To do it, run the same command again with --go")
    print("\nFull output: " + out_file)
    return rc


def cmd_log(conf: dict, count: int) -> int:
    path = os.path.join(conf["LOG_DIR"], "runs.log")
    if not os.path.exists(path):
        print("No runs yet.")
        return 0
    with open(path, encoding="utf-8") as f:
        records = [json.loads(line) for line in f if line.strip()]
    for r in records[-count:]:
        print("  %s  %-8s %-7s %-13s %-18s rc=%s changed: %s" % (
            r["time"], r["who"], r["mode"], r["playbook"], r["limit"], r["rc"],
            " ".join(r["changed"]) or "-"))
    return 0


def parse_go(args: list[str]) -> tuple[list[str], bool]:
    go = "--go" in args
    return [a for a in args if a != "--go"], go


def main(argv: list[str]) -> int:
    conf = load_conf()
    if not argv or argv[0] in ("-h", "--help", "help"):
        with open(__file__, encoding="utf-8") as f:
            print("".join(f.readlines()[1:20]).replace("# ", "").replace("#", ""))
        return 0
    if os.geteuid() != 0:
        return fail("run with sudo (it reads the device logins)")
    what, args = argv[0], argv[1:]

    as_json = "--json" in args
    if what in ("list", "hosts"):
        args = [a for a in args if a != "--json"]
    if what == "list":
        return cmd_list(conf, as_json)
    if what == "hosts":
        return cmd_hosts(conf, args[0] if args else "all", as_json)
    if what == "log":
        return cmd_log(conf, int(args[0]) if args and args[0].isdigit() else 20)
    if what in ("ansible", "ansible-playbook", "ansible-inventory", "ansible-doc"):
        if what == "ansible-inventory":
            print("Note: this shows the device logins. Use  sudo rangeplay hosts  to see devices without them.")
        fresh_known_hosts(conf)
        return subprocess.call([what] + args, env=ansible_env(conf))
    if what == "show":
        if len(args) != 2:
            return fail('usage: rangeplay show LIMIT "show ..."')
        if not args[1].startswith("show "):
            return fail('only "show ..." commands. To change things: rangeplay lines or rangeplay run')
        return run_playbook(conf, "show", args[0], {"dw_command": args[1]}, go=False)
    if what == "lines":
        args, go = parse_go(args)
        parents = None
        if "--in" in args:
            at = args.index("--in")
            if at + 1 >= len(args):
                return fail('--in needs a section, for example --in "interface FastEthernet0/1"')
            parents = args[at + 1]
            args = args[:at] + args[at + 2:]
        if len(args) < 2:
            return fail('usage: rangeplay lines LIMIT "line" ["line" ...] [--in "section"] [--go]')
        extra: dict = {"dw_lines": args[1:]}
        if parents:
            extra["dw_parents"] = [parents]
        return run_playbook(conf, "config-lines", args[0], extra, go)
    if what == "run":
        args, go = parse_go(args)
        extra = {}
        rest = []
        i = 0
        while i < len(args):
            if args[i] == "-e" and i + 1 < len(args) and "=" in args[i + 1]:
                key, value = args[i + 1].split("=", 1)
                extra[key] = value
                i += 2
                continue
            rest.append(args[i])
            i += 1
        if len(rest) != 2:
            return fail("usage: rangeplay run PLAYBOOK LIMIT [-e dw_name=value ...] [--go]")
        return run_playbook(conf, rest[0], rest[1], extra, go)
    return fail("unknown command %s (try: rangeplay help)" % what)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
