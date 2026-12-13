# Unit tests for inventory.py and rangeplay. Run from the ansible folder:
#   /opt/direwolf-ansible/venv/bin/python3 -m unittest discover -s tests
# (inventory.py needs PyYAML, which the venv has.)
# License: GPL-3.0, Dire Wolf Security.
import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


inventory = load("inventory", os.path.join(ROOT, "tools", "inventory.py"))
rangeplay = load("rangeplay", os.path.join(ROOT, "rangeplay.py"))

ROUTER_DB = """# made by install.sh
core,172.16.12.254,ios,core
edge-1,192.168.31.1,ios,edge
fp-101,10.0.0.101,asa,firepower
fp-102,10.0.0.102,asa,firepower,2222
odd-1,10.0.0.9,firelinuxos,firepower
bad line
"""

CONFIG = """---
username: dwadmin
password: pw1
prompt: !ruby/regexp /^([\\w.@-]+[#>]\\s?)$/
groups:
  firepower:
    username: admin
    password: pw2
    vars:
      enable: en2
  edge:
    username: dwadmin
    password: pw3
    vars:
      enable: false
vars:
  remove_secret: true
"""

TEAMS = """# teams
red,101
Red Team,102
blue,201
nonsense
"""


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for name, text in (("router.db", ROUTER_DB), ("config", CONFIG), ("teams.csv", TEAMS)):
            with open(os.path.join(self.tmp.name, name), "w") as f:
                f.write(text)
        self.devices = inventory.read_devices(os.path.join(self.tmp.name, "router.db"))
        self.logins = inventory.read_logins(os.path.join(self.tmp.name, "config"))
        self.teams = inventory.read_teams(os.path.join(self.tmp.name, "teams.csv"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_devices(self):
        names = [d["name"] for d in self.devices]
        self.assertEqual(names, ["core", "edge-1", "fp-101", "fp-102", "odd-1"])
        self.assertEqual(self.devices[3]["port"], 2222)

    def test_logins_by_group(self):
        inv = inventory.build(self.devices, self.logins, self.teams)
        hv = inv["_meta"]["hostvars"]
        # core: the login for every device, which lands at "#": no enable.
        self.assertEqual(hv["core"]["ansible_user"], "dwadmin")
        self.assertFalse(hv["core"]["ansible_become"])
        # firepower group: own user and an enable secret.
        self.assertEqual(hv["fp-101"]["ansible_user"], "admin")
        self.assertTrue(hv["fp-101"]["ansible_become"])
        self.assertEqual(hv["fp-101"]["ansible_become_password"], "en2")
        # enable: false = no enable for this group.
        self.assertFalse(hv["edge-1"]["ansible_become"])
        self.assertEqual(hv["fp-102"]["ansible_port"], 2222)

    def test_groups_seats_teams(self):
        inv = inventory.build(self.devices, self.logins, self.teams)
        self.assertEqual(inv["ios"]["hosts"], ["core", "edge-1"])
        self.assertEqual(inv["firepower"]["hosts"], ["fp-101", "fp-102"])
        self.assertNotIn("core", inv)               # a group can't have a device's name
        self.assertEqual(inv["seat_101"]["hosts"], ["fp-101"])
        self.assertEqual(inv["team_red"]["hosts"], ["fp-101"])
        self.assertEqual(inv["team_red_team"]["hosts"], ["fp-102"])
        self.assertNotIn("team_blue", inv)          # seat 201 has no device
        self.assertNotIn("odd-1", inv["_meta"]["hostvars"])
        self.assertIn("odd-1 (model firelinuxos)", inv["_meta"]["skipped"])

    def test_no_secrets(self):
        inv = inventory.build(self.devices, self.logins, self.teams, with_secrets=False)
        text = repr(inv)
        for secret in ("pw1", "pw2", "pw3", "en2"):
            self.assertNotIn(secret, text)
        self.assertEqual(inv["_meta"]["hostvars"]["fp-101"]["ansible_user"], "admin")


class RangeplayTest(unittest.TestCase):
    def test_changed_hosts(self):
        recap = (
            "PLAY RECAP *****\n"
            "core                       : ok=3    changed=1    unreachable=0    failed=0\n"
            "edge-1                     : ok=2    changed=0    unreachable=0    failed=0\n"
            "fp-101                     : ok=3    changed=2    unreachable=0    failed=0\n"
        )
        self.assertEqual(rangeplay.changed_hosts(recap), ["core", "fp-101"])

    def test_has_settings(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "site.yml")
            with open(path, "w") as f:
                f.write("---\n# only comments\n#dw_x: 1\n")
            self.assertFalse(rangeplay.has_settings(path))
            with open(path, "a") as f:
                f.write("dw_syslog_server: 172.16.12.30\n")
            self.assertTrue(rangeplay.has_settings(path))
            self.assertFalse(rangeplay.has_settings(os.path.join(d, "missing.yml")))

    def test_limit_and_var_rules(self):
        self.assertTrue(rangeplay.LIMIT_OK.match("seat_101:seat_102"))
        self.assertTrue(rangeplay.LIMIT_OK.match("firepower:!fp-101"))
        self.assertFalse(rangeplay.LIMIT_OK.match("all;rm -rf /"))
        self.assertFalse(rangeplay.LIMIT_OK.match("--version"))
        self.assertFalse(rangeplay.LIMIT_OK.match("-e@/etc/shadow"))
        self.assertTrue(rangeplay.VAR_NAME_OK.match("dw_lines"))
        self.assertFalse(rangeplay.VAR_NAME_OK.match("ansible_become_password"))

    def test_list_as_json(self):
        import contextlib
        import io
        import json
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rangeplay.cmd_list({"APP": ROOT}, as_json=True)
        names = [p["name"] for p in json.loads(out.getvalue())["playbooks"]]
        self.assertIn("syslog", names)
        self.assertIn("config-lines", names)


if __name__ == "__main__":
    unittest.main()
