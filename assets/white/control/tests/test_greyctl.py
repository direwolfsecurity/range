"""Tests for greyctl, with fake grey servers (no SSH, no BIND, no nginx needed).

Run from the control folder, with network/registry cloned beside it (the normal two-folder clone):
    python3 -m unittest discover -s tests -v

License: GPL-3.0, Dire Wolf Security.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CONTROL = os.path.dirname(HERE)
REGISTRY = os.path.normpath(os.path.join(CONTROL, "..", "..", "..", "network", "registry"))
sys.path.insert(0, CONTROL)
import greyctl  # noqa: E402

# A fake registrar: keeps its domains in a JSON file, answers the same requests registrar-remote does.
FAKE_REGISTRAR = r'''#!/usr/bin/env python3
import json, sys
db = sys.argv[1]; words = sys.argv[2:]
data = json.load(open(db))
verb = words[0]
if verb in ("list", "export"):
    print(json.dumps(data)); sys.exit(0)
if verb == "import":
    data = json.loads(sys.stdin.read())
elif verb in ("add-a", "add-ns"):
    if any(d["label"] + "." + d["tld"] == words[1] for d in data["domains"]):
        print("error: already registered", file=sys.stderr); sys.exit(1)
    label, tld = words[1].split(".", 1)
    data["domains"].append({"label": label, "tld": tld, "registrant": "greyctl:" + words[-1]})
elif verb == "del":
    data["domains"] = [d for d in data["domains"] if d["label"] + "." + d["tld"] != words[1]]
elif verb != "apply":
    sys.exit(64)
json.dump(data, open(db, "w")); print("published")
'''

# A fake GeoIP server: checks the overlay with registry.py (like geoip-apply does), keeps it.
FAKE_GEOIP = r'''#!/bin/bash
set -e
out="$1"; registry="$2"; shift 2
case "$*" in
  overlay) cat > "$out.new"
           python3 "$registry/registry.py" "$registry/registry.csv" --overlay "$out.new" >/dev/null
           mv "$out.new" "$out"; echo "geoip-apply: ok";;
  status)  echo "overlay";;
  *) exit 64;;
esac
'''

# A fake MQTT broker: answers the requests mqtt-apply does, keeps its settings in a JSON file.
FAKE_MQTT = r'''#!/usr/bin/env python3
import json, sys
db = sys.argv[1]; words = sys.argv[2:]
data = json.load(open(db))
if words == ["status"]:
    print("mode %s" % data["mode"]); print("anonymous_read %s" % data["anon"])
    print("tls no"); print("service active"); print("users teacher")
    print("mqtt-apply: ok"); sys.exit(0)
if len(words) == 2 and words[0] == "mode" and words[1] in ("open", "secure"):
    data["mode"] = words[1]
elif len(words) == 2 and words[0] == "anonymous-read" and words[1] in ("yes", "no"):
    data["anon"] = words[1]
elif words == ["clear-retained"]:
    data["retained"] = 0
else:
    print("mqtt-apply: unknown request", file=sys.stderr); sys.exit(64)
json.dump(data, open(db, "w")); print("mqtt-apply: ok")
'''

# A fake package mirror: answers the requests mirror-apply does, keeps "offline" in a file.
FAKE_MIRROR = r'''#!/bin/sh
db="$1"; shift
case "$*" in
    status) echo "offline $(cat "$db")"; echo "service active"; echo "cache 12G"; echo "mirror-apply: ok" ;;
    "offline yes"|"offline no") echo "$2" > "$db"; echo "mirror-apply: ok, offline $2" ;;
    *) echo "mirror-apply: only status and offline are allowed" >&2; exit 64 ;;
esac
'''


PLAN = {"teams": [
    {"name": "blue1", "networks": ["192.168.103.0/24"], "org": "Kestrel Freight", "domain": "kestrel.lab",
     "a": "192.168.103.1"},
    {"name": "blue2", "networks": ["192.168.104.0/24"], "org": "Osprey Clinics", "domain": "osprey.lab"},
], "domains": [{"name": "kestre1.lab", "a": "172.16.13.50"}], "mqtt": {"mode": "secure", "anonymous_read": "no"}}


class FakeRange:
    """Fake grey servers in a temp folder. Mixed into the test classes below."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        reg = os.path.join(self.dir, "registry")
        shutil.copytree(REGISTRY, reg)
        self.registrar_db = os.path.join(self.dir, "registrar.json")
        with open(self.registrar_db, "w") as f:
            json.dump({"format": "registrar-snapshot-1", "tlds": ["lab"],
                       "domains": [{"label": "ca", "tld": "lab", "registrant": "Range Admin"}]}, f)
        self.overlay = os.path.join(self.dir, "overlay.csv")
        self.mqtt_db = os.path.join(self.dir, "mqtt.json")
        with open(self.mqtt_db, "w") as f:
            json.dump({"mode": "open", "anon": "no", "retained": 5}, f)
        for name, text in (("registrar", FAKE_REGISTRAR), ("geoip", FAKE_GEOIP), ("mqtt", FAKE_MQTT)):
            path = os.path.join(self.dir, "fake-" + name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        # Each fake gets its data file as its first word(s); greyctl adds the request words after them.
        wrap_r = os.path.join(self.dir, "registrar")
        wrap_g = os.path.join(self.dir, "geoip")
        with open(wrap_r, "w") as f:
            f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (os.path.join(self.dir, "fake-registrar"), self.registrar_db))
        with open(wrap_g, "w") as f:
            f.write('#!/bin/sh\nexec "%s" "%s" "%s" "$@"\n' % (os.path.join(self.dir, "fake-geoip"), self.overlay, reg))
        wrap_m = os.path.join(self.dir, "mqtt")
        with open(wrap_m, "w") as f:
            f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (os.path.join(self.dir, "fake-mqtt"), self.mqtt_db))
        self.mirror_db = os.path.join(self.dir, "mirror.txt")
        with open(self.mirror_db, "w") as f:
            f.write("no\n")
        fake_mi = os.path.join(self.dir, "fake-mirror")
        with open(fake_mi, "w") as f:
            f.write(FAKE_MIRROR)
        wrap_mi = os.path.join(self.dir, "mirror")
        with open(wrap_mi, "w") as f:
            f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (fake_mi, self.mirror_db))
        for path in (wrap_r, wrap_g, wrap_m, fake_mi, wrap_mi):
            os.chmod(path, 0o755)
        self.conf = dict(greyctl.DEFAULTS)
        self.conf.update({
            "STATE_DIR": os.path.join(self.dir, "state"),
            "REGISTRY_DIR": reg,
            "TOKENS_FILE": os.path.join(self.dir, "tokens"),
            "REGISTRAR": "cmd:" + wrap_r,
            "GEOIP": "cmd:" + wrap_g,
            "MQTT": "cmd:" + wrap_m,
            "MIRROR": "cmd:" + wrap_mi,
        })

    def tearDown(self):
        shutil.rmtree(self.dir)

    def registrar_names(self):
        with open(self.registrar_db) as f:
            return sorted(d["label"] + "." + d["tld"] for d in json.load(f)["domains"])

    def add_blue1(self, **extra):
        return greyctl.team_add(self.conf, "blue1", ["192.168.103.0/24"], "Kestrel Freight", "kestrel.lab",
                                a="192.168.103.1", exercise="ex1", **extra)



class GreyctlTest(FakeRange, unittest.TestCase):

    def test_team_takes_over_a_seat(self):
        team, report = self.add_blue1()
        self.assertEqual(team["asn"], 65000)
        self.assertEqual(team["place"]["city"], "Austin")           # the seat's own place
        self.assertIn("kestrel.lab", self.registrar_names())
        self.assertEqual(greyctl.lookup(self.conf, "192.168.103.77")["org"], "Kestrel Freight")
        with open(self.overlay) as f:
            self.assertIn("192.168.103.0/24", f.read())

    def test_city_moves_a_team(self):
        team, _ = greyctl.team_add(self.conf, "blue2", ["192.168.104.0/24", "192.168.105.0/24"], "Osprey Clinics",
                                   "osprey.lab", city="Tokyo", ns=["ns1.osprey.lab=192.168.104.10"])
        self.assertEqual(greyctl.lookup(self.conf, "192.168.105.1")["city"], "Tokyo")

    def test_fixed_networks_cannot_be_taken(self):
        with self.assertRaises(greyctl.GreyError):
            greyctl.team_add(self.conf, "bad", ["172.16.11.0/24"], "X", "x.lab", city="Austin")
        with self.assertRaises(greyctl.GreyError):
            greyctl.team_add(self.conf, "bad", ["192.168.103.128/25"], "X", "x.lab", city="Austin")
        self.assertEqual(greyctl.load_state(self.conf)["teams"], {})
        self.assertEqual(self.registrar_names(), ["ca.lab"])         # nothing reached the registrar

    def test_same_network_twice_is_refused(self):
        self.add_blue1()
        with self.assertRaises(greyctl.GreyError):
            greyctl.team_add(self.conf, "blue9", ["192.168.103.0/24"], "Y", "y.lab")

    def test_delete_team(self):
        self.add_blue1()
        greyctl.team_del(self.conf, "blue1")
        self.assertEqual(self.registrar_names(), ["ca.lab"])
        self.assertEqual(greyctl.lookup(self.conf, "192.168.103.77")["org"], "Bluestem Broadband")

    def test_snapshot_and_reset_to_zero(self):
        greyctl.snapshot_save(self.conf, "zero", "clean core")
        self.add_blue1()
        greyctl.domain_add(self.conf, "kestre1.lab", a="172.16.13.50", exercise="ex1")
        greyctl.snapshot_save(self.conf, "midclass")
        greyctl.snapshot_restore(self.conf, "zero")
        self.assertEqual(self.registrar_names(), ["ca.lab"])
        self.assertEqual(greyctl.load_state(self.conf)["teams"], {})
        greyctl.snapshot_restore(self.conf, "midclass")
        self.assertEqual(self.registrar_names(), ["ca.lab", "kestre1.lab", "kestrel.lab"])
        self.assertIn("blue1", greyctl.load_state(self.conf)["teams"])

    def test_zero_is_protected(self):
        greyctl.snapshot_save(self.conf, "zero")
        with self.assertRaises(greyctl.GreyError):
            greyctl.snapshot_save(self.conf, "zero")
        with self.assertRaises(greyctl.GreyError):
            greyctl.snapshot_delete(self.conf, "zero")

    def test_reset_without_zero_explains(self):
        with self.assertRaises(greyctl.GreyError) as e:
            greyctl.snapshot_restore(self.conf, "zero")
        self.assertIn("snapshot save zero", str(e.exception))

    def test_exercise_clear(self):
        self.add_blue1()
        greyctl.team_add(self.conf, "other", ["192.168.201.0/24"], "Lantern", "lantern.lab", exercise="ex2")
        gone, _ = greyctl.exercise_clear(self.conf, "ex1")
        self.assertEqual(gone, ["blue1"])
        self.assertEqual(sorted(greyctl.load_state(self.conf)["teams"]), ["other"])

    def test_tokens(self):
        token = greyctl.token_add(self.conf, "forgerange", "exercise")
        self.assertEqual(greyctl.token_check(self.conf, token), ("forgerange", "exercise"))
        self.assertIsNone(greyctl.token_check(self.conf, token + "x"))
        with open(self.conf["TOKENS_FILE"]) as f:
            self.assertNotIn(token, f.read())                         # only the hash is kept
        self.assertTrue(greyctl.scope_allows("admin", "exercise"))
        self.assertFalse(greyctl.scope_allows("exercise", "admin"))

    # ---- MQTT broker ----

    def mqtt_data(self):
        with open(self.mqtt_db) as f:
            return json.load(f)

    def test_mqtt_status_and_mode(self):
        self.assertEqual(greyctl.mqtt_status(self.conf)["mode"], "open")
        greyctl.mqtt_set(self.conf, mode="secure", anonymous_read="yes")
        self.assertEqual(self.mqtt_data()["mode"], "secure")
        self.assertIn("mode secure", greyctl.status(self.conf)["targets"]["mqtt"])
        with self.assertRaises(greyctl.GreyError):
            greyctl.mqtt_set(self.conf, mode="closed")

    def test_snapshot_keeps_mqtt_mode_and_reset_clears_retained(self):
        greyctl.snapshot_save(self.conf, "zero")                       # open, anon no
        greyctl.mqtt_set(self.conf, mode="secure", anonymous_read="yes")
        greyctl.snapshot_save(self.conf, "locked")
        greyctl.mqtt_set(self.conf, mode="open")
        greyctl.snapshot_restore(self.conf, "locked")
        self.assertEqual(self.mqtt_data()["mode"], "secure")
        self.assertEqual(self.mqtt_data()["retained"], 5)              # a normal restore keeps them
        greyctl.reset(self.conf)
        self.assertEqual(self.mqtt_data()["mode"], "open")
        self.assertEqual(self.mqtt_data()["retained"], 0)              # reset to zero wipes them

    def test_mirror_offline(self):
        self.assertEqual(greyctl.mirror_status(self.conf)["offline"], "no")
        report = greyctl.mirror_offline(self.conf, "yes")
        self.assertIn("offline yes", report[0])
        self.assertEqual(greyctl.mirror_status(self.conf)["offline"], "yes")
        self.assertIn("offline yes", greyctl.status(self.conf)["targets"]["mirror"])
        with self.assertRaises(greyctl.GreyError):
            greyctl.mirror_offline(self.conf, "maybe")
        # A snapshot restore and reset do not touch it: offline is about the real red cable.
        greyctl.snapshot_save(self.conf, "zero")
        greyctl.reset(self.conf)
        self.assertEqual(greyctl.mirror_status(self.conf)["offline"], "yes")

    def test_no_mirror_setting(self):
        self.conf["MIRROR"] = ""
        self.assertIn("not set", greyctl.status(self.conf)["targets"]["mirror"])
        with self.assertRaises(greyctl.GreyError):
            greyctl.mirror_offline(self.conf, "yes")

    def test_no_mqtt_setting_is_skipped(self):
        self.conf["MQTT"] = ""
        greyctl.snapshot_save(self.conf, "zero")
        greyctl.reset(self.conf)
        self.assertIn("not set", greyctl.status(self.conf)["targets"]["mqtt"])
        with self.assertRaises(greyctl.GreyError):
            greyctl.mqtt_status(self.conf)

    # ---- exercise start / end ----

    def test_exercise_start_and_end(self):
        greyctl.exercise_start(self.conf, "ev7", PLAN)
        self.assertEqual(sorted(greyctl.load_state(self.conf)["teams"]), ["blue1", "blue2"])
        self.assertEqual(self.mqtt_data()["mode"], "secure")
        listed = greyctl.exercise_list(self.conf)
        self.assertEqual(listed[0]["tag"], "ev7")
        self.assertTrue(listed[0]["before_snapshot"])
        with self.assertRaises(greyctl.GreyError):                     # already running
            greyctl.exercise_start(self.conf, "ev7", PLAN)
        greyctl.exercise_end(self.conf, "ev7")
        self.assertEqual(greyctl.load_state(self.conf)["teams"], {})
        self.assertEqual(self.registrar_names(), ["ca.lab"])
        self.assertEqual(self.mqtt_data()["mode"], "open")             # back to before

    def test_exercise_start_is_all_or_nothing(self):
        plan = {"teams": [dict(PLAN["teams"][0]),
                          {"name": "bad", "networks": ["172.16.11.0/24"], "org": "X", "domain": "x.lab",
                           "city": "Austin"}]}
        with self.assertRaises(greyctl.GreyError) as e:
            greyctl.exercise_start(self.conf, "ev8", plan)
        self.assertIn("undone", str(e.exception))
        self.assertEqual(greyctl.load_state(self.conf)["teams"], {})
        self.assertEqual(self.registrar_names(), ["ca.lab"])

    def test_exercise_end_clear_only_keeps_student_domains(self):
        greyctl.exercise_start(self.conf, "ev9", {"teams": [PLAN["teams"][0]]})
        greyctl.domain_add(self.conf, "student.lab", a="192.168.105.5", exercise="class")
        greyctl.exercise_end(self.conf, "ev9", restore=False)
        self.assertEqual(self.registrar_names(), ["ca.lab", "student.lab"])

    def test_csv_plan(self):
        path = os.path.join(self.dir, "teams.csv")
        with open(path, "w") as f:
            f.write("# a comment\nname,networks,org,domain,a,city\n"
                    "blue1,192.168.103.0/24,Kestrel Freight,kestrel.lab,192.168.103.1,\n"
                    "blue2,192.168.104.0/24 192.168.105.0/24,Osprey Clinics,osprey.lab,,Tokyo\n")
        plan = greyctl.read_plan(path)
        self.assertEqual(plan["teams"][1]["networks"], ["192.168.104.0/24", "192.168.105.0/24"])
        greyctl.exercise_start(self.conf, "ev10", plan)
        self.assertEqual(greyctl.lookup(self.conf, "192.168.105.9")["city"], "Tokyo")

    def test_plan_from_stdin_and_bad_paths(self):
        import io
        old = sys.stdin
        try:
            with open(os.path.join(CONTROL, "examples", "exercise.json")) as f:
                sys.stdin = io.StringIO(f.read())
            self.assertEqual(len(greyctl.read_plan("-")["teams"]), 3)
            with open(os.path.join(CONTROL, "examples", "teams.csv")) as f:
                sys.stdin = io.StringIO(f.read())
            self.assertEqual(greyctl.read_plan("-")["teams"][0]["name"], "blue1")
        finally:
            sys.stdin = old
        with self.assertRaises(greyctl.GreyError):
            greyctl.read_plan(os.path.join(self.dir, "missing.csv"))

    def test_example_plans_work(self):
        for i, name in enumerate(("exercise.json", "teams.csv")):
            plan = greyctl.read_plan(os.path.join(CONTROL, "examples", name))
            greyctl.exercise_start(self.conf, "example%d" % i, plan)
            greyctl.exercise_end(self.conf, "example%d" % i)
            self.assertEqual(greyctl.load_state(self.conf)["teams"], {})


class ApiTest(unittest.TestCase):
    """The API's routes and scopes, without starting a server."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("greyctl_api", os.path.join(CONTROL, "greyctl-api.py"))
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)

    def test_routes(self):
        r = self.api.route
        self.assertEqual(r("GET", "/v1/health"), ("health", None, None))
        self.assertEqual(r("POST", "/v1/exercises/ev7/start"), ("exercise_start", "exercise", "ev7"))
        self.assertEqual(r("POST", "/v1/exercises/ev7/end"), ("exercise_end", "exercise", "ev7"))
        self.assertEqual(r("GET", "/v1/exercises"), ("exercise_list", "read", None))
        self.assertEqual(r("POST", "/v1/mqtt"), ("mqtt_set", "exercise", None))
        self.assertEqual(r("POST", "/v1/mqtt/clear"), ("mqtt_clear", "exercise", None))
        self.assertEqual(r("GET", "/v1/mirror"), ("mirror_status", "read", None))
        self.assertEqual(r("POST", "/v1/mirror"), ("mirror_set", "exercise", None))
        self.assertEqual(r("POST", "/v1/reset"), ("reset", "admin", None))
        self.assertIsNone(r("POST", "/v1/exercises/ev7/explode"))

    def test_health_says_nothing_about_the_range(self):
        answer = self.api.handle(dict(greyctl.DEFAULTS), "health", None, None, {}, {})
        self.assertEqual(sorted(answer), ["ok", "service", "tls", "version"])


class LiveApiTest(FakeRange, unittest.TestCase):
    """A real HTTP server on 127.0.0.1 and the client in client/, against the fake grey servers."""

    def setUp(self):
        super().setUp()
        import importlib.util
        import threading
        sys.path.insert(0, os.path.join(CONTROL, "client"))
        import greyctl_client
        self.client_mod = greyctl_client
        spec = importlib.util.spec_from_file_location("greyctl_api_live", os.path.join(CONTROL, "greyctl-api.py"))
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        conf_file = os.path.join(self.dir, "control.conf")
        with open(conf_file, "w") as f:
            for key, value in self.conf.items():
                f.write('%s="%s"\n' % (key, value))
        self.old_conf = greyctl.CONF_FILE
        greyctl.CONF_FILE = conf_file
        self.server = api.ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        greyctl.snapshot_save(self.conf, "zero")
        self.ex = greyctl_client.GreyctlClient(self.url, greyctl.token_add(self.conf, "forgerange", "exercise"))
        self.reader = greyctl_client.GreyctlClient(self.url, greyctl.token_add(self.conf, "kali", "read"))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        greyctl.CONF_FILE = self.old_conf
        super().tearDown()

    def test_exercise_over_the_api(self):
        self.assertTrue(self.client_mod.GreyctlClient(self.url).health()["ok"])     # no token
        self.ex.exercise_start("ev7", teams=PLAN["teams"], mqtt={"mode": "secure"})
        self.assertEqual(self.reader.lookup("192.168.104.20")["org"], "Osprey Clinics")
        self.assertEqual([e["tag"] for e in self.reader.exercises()], ["ev7"])
        self.assertEqual(self.reader.mqtt()["mode"], "secure")
        self.ex.exercise_end("ev7")
        self.assertEqual(self.reader.teams(), [])
        self.assertEqual(self.reader.mqtt()["mode"], "open")
        with open(os.path.join(self.conf["STATE_DIR"], "changes.log")) as f:
            self.assertIn("api:forgerange exercise start ev7", f.read())

    def test_scopes_and_errors(self):
        E = self.client_mod.GreyctlError
        with self.assertRaises(E) as e:
            self.reader.exercise_start("ev7", teams=PLAN["teams"])
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(E) as e:
            self.ex.reset()                                            # admin only
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(E) as e:
            self.client_mod.GreyctlClient(self.url, "grey_wrong").info()
        self.assertEqual(e.exception.status, 401)
        with self.assertRaises(E) as e:
            self.ex.call("POST", "/v1/exercises/BAD_TAG/start", {})
        self.assertEqual(e.exception.status, 400)


if __name__ == "__main__":
    unittest.main()
