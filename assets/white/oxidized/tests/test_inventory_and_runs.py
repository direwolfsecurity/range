# Tests for the ForgeRange side of oxidized-api.py: the device and team list (PUT /v1/inventory)
# and rangeplay runs (POST /v1/ansible/runs), done by the root worker ("oxidized-api work").
# Everything runs in a temporary folder with a fake Oxidized and a fake rangeplay.
# Run from the oxidized folder:  python3 -m unittest discover -s tests
#
# License: GPL-3.0, Dire Wolf Security.
import getpass
import http.server
import importlib.util
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("oxapi_inv", os.path.join(HERE, "..", "oxidized-api.py"))
oxapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oxapi)

RELOADS = []

# A stand-in for rangeplay: prints its arguments and who asked, and a PLAY RECAP.
FAKE_RANGEPLAY = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["list", "--json"]:
    print(json.dumps({"playbooks": [{"name": "syslog", "about": "Syslog to syslog.lab"}]}))
    sys.exit(0)
if args[:1] == ["hosts"]:
    print(json.dumps({"hosts": [{"name": "core", "address": "172.16.12.254", "model": "ios", "group": "core",
                                 "seat": "", "teams": [], "has_login": True}],
                      "groups": [{"name": "ios", "hosts": ["core"]}], "skipped": []}))
    sys.exit(0)
print("ARGS " + json.dumps(args))
print("WHO " + os.environ.get("DWA_WHO", ""))
print("PLAY RECAP")
print("core   : ok=2    changed=1    unreachable=0    failed=0")
sys.exit(0)
'''


class FakeOxidized(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/reload.json":
            RELOADS.append(1)
            body = b'["ok"]'
        else:
            body = b"[]"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class InventoryAndRunsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOxidized)
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        paths = {
            "SPOOL": os.path.join(base, "spool"),
            "RESULTS": os.path.join(base, "results"),
            "ETC": os.path.join(base, "etc"),
            "ROUTER_DB": os.path.join(base, "router.db"),
            "ANSIBLE_ETC": os.path.join(base, "ansible-etc"),
            "RANGEPLAY": os.path.join(base, "rangeplay"),
            "TOKENS": os.path.join(base, "tokens.json"),
        }
        for key in ("ETC", "ANSIBLE_ETC"):
            os.makedirs(paths[key])
        with open(paths["RANGEPLAY"], "w") as f:
            f.write(FAKE_RANGEPLAY)
        os.chmod(paths["RANGEPLAY"], 0o755)
        with open(os.path.join(paths["ETC"], "devices.repo.csv"), "w") as f:
            f.write("# public list\ncore,172.16.12.254,ios,core\nedge-1,192.168.31.1,ios,edge\n")
        with open(os.path.join(paths["ETC"], "devices.local.csv"), "w") as f:
            f.write("fp-101,10.0.0.101,asa,firepower\n")
        conf_path = os.path.join(base, "api.conf")
        with open(conf_path, "w") as f:
            f.write('OXIDIZED_URL="http://127.0.0.1:%d"\n' % self.fake.server_address[1])
            f.write('SERVICE_USER="%s"\n' % getpass.getuser())
            for key, value in paths.items():
                f.write('%s="%s"\n' % (key, value))
        self.conf = oxapi.read_conf(conf_path)
        self.tokens = {s: oxapi.token_add(self.conf, "t-" + s, s) for s in oxapi.SCOPES}
        oxapi.SETTINGS = conf_path
        oxapi.read_conf.__defaults__ = (conf_path,)
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), oxapi.Handler)
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        RELOADS.clear()

    def tearDown(self):
        self.api.shutdown()
        self.fake.shutdown()
        self.tmp.cleanup()

    def call(self, path, scope="read", method="GET", body=None):
        url = "http://127.0.0.1:%d%s" % (self.api.server_address[1], path)
        data = json.dumps(body).encode() if body is not None else (b"" if method != "GET" else None)
        req = urllib.request.Request(url, method=method, data=data)
        req.add_header("Authorization", "Bearer " + self.tokens[scope])
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    INVENTORY = {
        "devices": [
            {"name": "core", "address": "172.16.12.254", "model": "ios", "group": "core"},
            {"name": "fp-101", "address": "10.12.12.101", "model": "asa", "group": "firepower", "port": 22},
            {"name": "rt-101", "address": "172.31.101.2", "model": "ios", "group": "teamrouter"},
        ],
        "teams": [{"team": "Red Team", "seat": 101}, {"team": "Red Team", "seat": 102}],
    }

    def test_inventory_needs_control(self):
        self.assertEqual(self.call("/v1/inventory", "config", "PUT", self.INVENTORY)[0], 403)
        code, answer = self.call("/v1/inventory", "control", "PUT", self.INVENTORY)
        self.assertEqual(code, 202)
        self.assertTrue(answer["queued"])
        state = self.call("/v1/inventory")[1]
        self.assertEqual(state["waiting"], [answer["id"]])

    def test_inventory_is_checked(self):
        bad = [
            {"devices": [{"name": "x;rm -rf /", "address": "1.2.3.4", "model": "ios"}]},
            {"devices": [{"name": "a", "address": "1.2.3", "model": "ios"}]},
            {"devices": [{"name": "a", "address": "1.2.3.4", "model": "IOS,evil"}]},
            {"devices": [{"name": "a", "address": "1.2.3.4", "model": "ios"},
                         {"name": "a", "address": "1.2.3.5", "model": "ios"}]},
            {"devices": [], "teams": [{"team": "x\ny", "seat": 1}]},
            {"devices": [], "teams": [{"team": "x", "seat": "101"}]},
            {"devices": "core"},
        ]
        for body in bad:
            code, _ = self.call("/v1/inventory", "control", "PUT", body)
            self.assertEqual(code, 422, body)
        self.assertEqual(oxapi.queued_ids(self.conf), [])

    def test_worker_writes_router_db_and_teams(self):
        self.call("/v1/inventory", "control", "PUT", self.INVENTORY)
        oxapi.work(self.conf)
        with open(self.conf["ROUTER_DB"]) as f:
            router_db = f.read()
        # ForgeRange's fp-101 address wins over devices.local.csv; edge-1 is only in the repo file.
        self.assertIn("fp-101,10.12.12.101,asa,firepower,22", router_db)
        self.assertNotIn("10.0.0.101", router_db)
        self.assertIn("edge-1,192.168.31.1,ios,edge,22", router_db)
        self.assertIn("rt-101,172.31.101.2,ios,teamrouter,22", router_db)
        self.assertEqual(stat.S_IMODE(os.stat(self.conf["ROUTER_DB"]).st_mode), 0o640)
        self.assertEqual(RELOADS, [1])
        with open(os.path.join(self.conf["ANSIBLE_ETC"], "teams.csv")) as f:
            self.assertIn("Red Team,101\nRed Team,102\n", f.read())
        state = self.call("/v1/inventory")[1]
        self.assertEqual(state["waiting"], [])
        self.assertTrue(state["last"]["ok"])
        self.assertEqual(state["last"]["only_in_server_files"], ["edge-1"])
        # The same list again changes nothing, so Oxidized is not reloaded.
        self.call("/v1/inventory", "control", "PUT", self.INVENTORY)
        oxapi.work(self.conf)
        self.assertEqual(RELOADS, [1])
        self.assertFalse(self.call("/v1/inventory")[1]["last"]["router_db_changed"])

    def test_newest_inventory_wins(self):
        self.call("/v1/inventory", "control", "PUT", self.INVENTORY)
        second = dict(self.INVENTORY, devices=self.INVENTORY["devices"][:1])
        self.call("/v1/inventory", "control", "PUT", second)
        oxapi.work(self.conf)
        with open(self.conf["ROUTER_DB"]) as f:
            self.assertNotIn("rt-101", f.read())
        self.assertEqual(len(self.call("/v1/inventory")[1]["last"]["replaced"]), 1)

    def test_a_planted_link_is_not_read(self):
        queue = os.path.join(self.conf["SPOOL"], "queue")
        os.makedirs(queue)
        os.symlink("/etc/hostname", os.path.join(queue, "20261213T000000000000-deadbeef.json"))
        oxapi.work(self.conf)
        self.assertFalse(os.path.exists(os.path.join(self.conf["RESULTS"], "inventory.json")))

    def test_run_a_playbook(self):
        body = {"action": "run", "playbook": "syslog", "limit": "core", "vars": {"dw_syslog_server": "1.2.3.4"},
                "for": "tim; rm -rf /"}
        self.assertEqual(self.call("/v1/ansible/runs", "config", "POST", body)[0], 403)
        code, answer = self.call("/v1/ansible/runs", "control", "POST", body)
        self.assertEqual(code, 202)
        self.assertEqual(self.call("/v1/ansible/runs/" + answer["id"], "config")[1]["state"], "queued")
        oxapi.work(self.conf)
        # Output can hold config lines: config scope, like a saved config.
        self.assertEqual(self.call("/v1/ansible/runs/" + answer["id"])[0], 403)
        code, run = self.call("/v1/ansible/runs/" + answer["id"], "config")
        self.assertEqual((code, run["state"], run["rc"], run["changed"]), (200, "done", 0, ["core"]))
        self.assertIn('ARGS ["run", "syslog", "core", "-e", "dw_syslog_server=1.2.3.4"]', run["output"])
        self.assertIn("WHO api:t-control/tim__rm_-rf_/", run["output"])
        # A page can follow along: ask again from where it got to.
        self.assertEqual(self.call("/v1/ansible/runs/%s?offset=%d" % (answer["id"], run["next_offset"]),
                                   "config")[1]["output"], "")
        runs = self.call("/v1/ansible/runs")[1]["runs"]
        self.assertEqual([r["id"] for r in runs], [answer["id"]])
        self.assertNotIn("output", runs[0])
        ansible = self.call("/v1/ansible")[1]
        self.assertEqual(ansible["playbooks"][0]["name"], "syslog")
        self.assertEqual(ansible["groups"][0]["name"], "ios")

    def test_lines_and_show(self):
        code, a = self.call("/v1/ansible/runs", "control", "POST",
                            {"action": "lines", "limit": "seat_101", "lines": ["logging host 172.16.12.30"],
                             "parents": "", "go": True})
        code, b = self.call("/v1/ansible/runs", "control", "POST",
                            {"action": "show", "limit": "core", "command": "show ip route", "go": True})
        oxapi.work(self.conf)
        out_a = self.call("/v1/ansible/runs/" + a["id"], "config")[1]["output"]
        out_b = self.call("/v1/ansible/runs/" + b["id"], "config")[1]["output"]
        self.assertIn('["lines", "seat_101", "logging host 172.16.12.30", "--go"]', out_a)
        # show never gets --go, even when asked.
        self.assertIn('["show", "core", "show ip route"]', out_b)

    def test_runs_are_checked(self):
        bad = [
            {"action": "run", "playbook": "../x", "limit": "core"},
            {"action": "run", "playbook": "syslog", "limit": "--extra-vars=x"},
            {"action": "run", "playbook": "syslog", "limit": "core", "vars": {"ansible_host": "x"}},
            {"action": "run", "playbook": "syslog", "limit": "core", "vars": {"dw_x": "a\nb"}},
            {"action": "lines", "limit": "core", "lines": []},
            {"action": "lines", "limit": "core", "lines": ["--go"]},
            {"action": "show", "limit": "core", "command": "conf t"},
            {"action": "ansible", "limit": "core"},
        ]
        for body in bad:
            self.assertEqual(self.call("/v1/ansible/runs", "control", "POST", body)[0], 422, body)

    def test_router_db_command(self):
        text, sources = oxapi.router_db_text(self.conf)
        self.assertIn("core,172.16.12.254,ios,core,22", text)
        self.assertEqual(sources["fp-101"], "local")


if __name__ == "__main__":
    unittest.main()
