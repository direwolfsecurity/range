"""Tests for the service checker, with small fake servers on 127.0.0.1 (no range needed).

Run from the checker folder:
    python3 -m unittest discover -s tests -v

License: GPL-3.0, Dire Wolf Security.
"""

import http.server
import json
import os
import shutil
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CHECKER = os.path.dirname(HERE)
PLUGINS = os.path.join(CHECKER, "plugins")
sys.path.insert(0, CHECKER)
import checker  # noqa: E402
import checker_api  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def plugin(name, *args, env=None):
    r = subprocess.run([os.path.join(PLUGINS, name)] + list(args), capture_output=True, text=True,
                       timeout=20, env=env)
    return r.returncode, r.stdout.strip()


# ---------------------------------------------------------------- fake servers

class Page(http.server.BaseHTTPRequestHandler):
    body = b"<h1>Alpha Widgets</h1> marker-alpha-123"

    def do_GET(self):
        self.send_response(200 if self.path == "/" else 404)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


def start_http():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class FakeDNS(socketserver.BaseRequestHandler):
    """Answers every A question with 192.168.101.80 and every SOA question with one SOA record."""

    def handle(self):
        data, sock = self.request
        qid = struct.unpack(">H", data[:2])[0]
        i = 12
        while data[i]:
            i += 1 + data[i]
        qtype = struct.unpack(">H", data[i + 1:i + 3])[0]
        question = data[12:i + 5]
        if qtype == 1:
            rdata = socket.inet_aton("192.168.101.80")
        else:
            rdata = b"\x02ns\x00\x05admin\x00" + struct.pack(">IIIII", 1, 2, 3, 4, 5)
        answer = b"\xc0\x0c" + struct.pack(">HHIH", qtype, 1, 60, len(rdata)) + rdata
        reply = struct.pack(">HHHHHH", qid, 0x8180, 1, 1, 0, 0) + question + answer
        sock.sendto(reply, self.client_address)


class FakeSMTP(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 mail.alpha.lab ESMTP test\r\n")
        for line in self.rfile:
            word = line.decode().strip().upper()
            if word.startswith("EHLO"):
                self.wfile.write(b"250-mail.alpha.lab\r\n250 OK\r\n")
            elif word.startswith("RCPT") and "BOSS@ALPHA.LAB" not in word:
                self.wfile.write(b"550 no such user\r\n")
            elif word.startswith("QUIT"):
                self.wfile.write(b"221 bye\r\n")
                return
            else:
                self.wfile.write(b"250 OK\r\n")


class FakeLDAP(socketserver.BaseRequestHandler):
    """Success for the password 'right', invalid credentials (49) for anything else."""

    def handle(self):
        data = self.request.recv(4096)
        code = 0 if b"right" in data else 49
        bind_response = b"\x0a\x01" + bytes([code]) + b"\x04\x00\x04\x00"
        message = b"\x02\x01\x01" + b"\x61" + bytes([len(bind_response)]) + bind_response
        self.request.sendall(b"\x30" + bytes([len(message)]) + message)


class FakeOpenVPN(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        if data[0] >> 3 == 7:
            sock.sendto(bytes([8 << 3]) + b"\x00" * 13, self.client_address)


def start(server_class, handler):
    server = server_class(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------- plugin tests

class PluginTests(unittest.TestCase):
    def test_tcp(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        code, out = plugin("dw_tcp", "--host", "127.0.0.1", "--port", str(port))
        self.assertEqual(code, 0, out)
        listener.close()
        code, out = plugin("dw_tcp", "--host", "127.0.0.1", "--port", str(free_port()))
        self.assertEqual(code, 2)
        self.assertIn("refused", out)

    def test_http(self):
        server = start_http()
        port = str(server.server_address[1])
        self.assertEqual(plugin("dw_http", "--host", "127.0.0.1", "--port", port)[0], 0)
        code, out = plugin("dw_http", "--host", "127.0.0.1", "--port", port, "--contains", "marker-alpha-123")
        self.assertEqual(code, 0, out)
        code, out = plugin("dw_http", "--host", "127.0.0.1", "--port", port, "--contains", "marker-bravo")
        self.assertEqual(code, 2)
        code, out = plugin("dw_http", "--host", "127.0.0.1", "--port", port, "--path", "/gone")
        self.assertEqual(code, 2)
        self.assertIn("404", out)
        server.shutdown()

    def test_dns_question_on_the_wire(self):
        # www.alpha.lab, type A, class IN, id 0x1234, recursion desired
        expected = (struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
                    + b"\x03www\x05alpha\x03lab\x00" + struct.pack(">HH", 1, 1))
        source = open(os.path.join(PLUGINS, "dw_dns")).read().split("def main():")[0]
        scope = {}
        exec(compile(source, "dw_dns", "exec"), scope)
        self.assertEqual(scope["question"]("www.alpha.lab", 1, 0x1234), expected)

    def test_dns_against_fake_server(self):
        server = start(socketserver.ThreadingUDPServer, FakeDNS)
        port = server.server_address[1]
        # dw_dns always asks port 53, so test through a copy that asks our fake port.
        tmp = tempfile.mkdtemp()
        copy = os.path.join(tmp, "dw_dns")
        with open(os.path.join(PLUGINS, "dw_dns")) as f:
            text = f.read().replace("(server, 53)", "(server, %d)" % port)
        with open(copy, "w") as f:
            f.write(text)
        os.chmod(copy, 0o755)
        r = subprocess.run([copy, "--server", "127.0.0.1", "--name", "www.alpha.lab", "--expect", "192.168.101.80"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        r = subprocess.run([copy, "--server", "127.0.0.1", "--name", "www.alpha.lab", "--expect", "10.0.0.1"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        r = subprocess.run([copy, "--server", "127.0.0.1", "--name", "alpha.lab", "--type", "SOA"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        shutil.rmtree(tmp)
        server.shutdown()

    def test_smtp(self):
        server = start(socketserver.ThreadingTCPServer, FakeSMTP)
        port = str(server.server_address[1])
        code, out = plugin("dw_smtp", "--host", "127.0.0.1", "--port", port)
        self.assertEqual(code, 0, out)
        code, out = plugin("dw_smtp", "--host", "127.0.0.1", "--port", port, "--rcpt", "boss@alpha.lab")
        self.assertEqual(code, 0, out)
        code, out = plugin("dw_smtp", "--host", "127.0.0.1", "--port", port, "--rcpt", "nobody@alpha.lab")
        self.assertEqual(code, 2)
        server.shutdown()

    def test_ldap(self):
        server = start(socketserver.ThreadingTCPServer, FakeLDAP)
        port = str(server.server_address[1])
        env = dict(os.environ, CHECK_PASSWORD="right")
        code, out = plugin("dw_ldap", "--host", "127.0.0.1", "--port", port, "--user", "checker@alpha.lab", env=env)
        self.assertEqual(code, 0, out)
        env = dict(os.environ, CHECK_PASSWORD="wrong")
        code, out = plugin("dw_ldap", "--host", "127.0.0.1", "--port", port, "--user", "checker@alpha.lab", env=env)
        self.assertEqual(code, 2)
        self.assertIn("invalid credentials", out)
        server.shutdown()

    def test_openvpn(self):
        server = start(socketserver.ThreadingUDPServer, FakeOpenVPN)
        port = str(server.server_address[1])
        code, out = plugin("dw_openvpn", "--host", "127.0.0.1", "--port", port)
        self.assertEqual(code, 0, out)
        server.shutdown()
        code, out = plugin("dw_openvpn", "--host", "127.0.0.1", "--port", str(free_port()), "--timeout", "1")
        self.assertEqual(code, 2)

    def test_custom_bash_example(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        def greet():
            conn, _ = listener.accept()
            conn.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")
            conn.close()
        threading.Thread(target=greet, daemon=True).start()
        r = subprocess.run([os.path.join(CHECKER, "examples", "custom", "check_banner"), "127.0.0.1", str(port),
                            "OpenSSH"], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stdout)
        listener.close()


# ---------------------------------------------------------------- engine tests

FAKE_PING = "#!/bin/sh\necho 'OK - fake ping'\nexit 0\n"
FAKE_FAIL = "#!/bin/sh\necho 'CRITICAL - fake failure'\nexit 2\n"
FAKE_ENV = "#!/bin/sh\nif [ \"$CHECK_PASSWORD\" = secret ]; then echo 'OK - got it'; exit 0; fi\necho 'CRITICAL - no'; exit 2\n"


class EngineBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake = os.path.join(self.tmp, "fake-plugins")
        self.mychecks = os.path.join(self.tmp, "checks")
        os.makedirs(self.fake)
        os.makedirs(self.mychecks)
        for name, text in (("dw_ping", FAKE_PING), ("always_fail", FAKE_FAIL), ("needs_env", FAKE_ENV)):
            path = os.path.join(self.fake, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        self.conf = dict(checker.DEFAULTS)
        self.conf.update({
            "STATE_DIR": os.path.join(self.tmp, "state"),
            "TOKENS_FILE": os.path.join(self.tmp, "state", "tokens"),
            "CHECKS_DIRS": "%s %s" % (self.mychecks, os.path.join(CHECKER, "checks")),
            "PLUGIN_DIRS": "%s %s" % (self.fake, PLUGINS),
            "CHECK_TIMEOUT": "5",
            "RANGE_DIRS": os.path.join(self.tmp, "range"),
        })
        os.makedirs(os.path.join(self.tmp, "range"))
        self.web = start_http()
        self.web_port = self.web.server_address[1]
        # One check file for a local web service on our test port.
        with open(os.path.join(self.mychecks, "shop.json"), "w") as f:
            json.dump({"service": "shop", "levels": {
                "health": [{"plugin": "dw_http", "args": ["--host", "{address}", "--port", str(self.web_port)]}],
                "integrity": [{"plugin": "dw_http", "args": ["--host", "{address}", "--port", str(self.web_port),
                                                              "--contains", "{marker}"]}]}}, f)

    def tearDown(self):
        self.web.shutdown()
        shutil.rmtree(self.tmp)

    def services(self, since="2026-01-01T00:00:00Z", **extra):
        svc = {"id": "shop", "title": "Shop", "address": "127.0.0.1", "ports": ["tcp/%d" % self.web_port],
               "source": "grey", "ping": True, "since": since}
        svc.update(extra)
        return {"path_key": "test", "version": "1", "teams": [
            {"team_id": "t1", "name": "Alpha", "seat": 101, "services": [svc]},
            {"team_id": "t2", "name": "Bravo", "seat": 105, "services": []},
        ]}


class EngineTests(EngineBase):
    def test_four_levels_with_marker(self):
        checker.services_load(self.conf, self.services())
        checker.vars_set(self.conf, "Alpha", {"marker": "marker-alpha-123"})
        data = checker.run_round(self.conf, "test")
        r = data["results"][0]
        self.assertEqual((r["level"], r["max_level"]), (4, 4), json.dumps(r, indent=1))
        self.assertEqual(data["teams"]["Alpha"], {"levels": 4, "possible": 4, "services": 1})

    def test_missing_marker_stops_at_health(self):
        checker.services_load(self.conf, self.services())
        r = checker.run_round(self.conf)["results"][0]
        self.assertEqual(r["level"], 3)
        self.assertEqual(r["levels"][3]["state"], "missing")
        self.assertIn("{marker}", r["levels"][3]["detail"])

    def test_wrong_marker_fails_integrity(self):
        checker.services_load(self.conf, self.services())
        checker.vars_set(self.conf, "Alpha", {"marker": "someone-elses"})
        r = checker.run_round(self.conf)["results"][0]
        self.assertEqual(r["level"], 3)
        self.assertEqual(r["levels"][3]["state"], "fail")

    def test_down_service_stops_at_handshake(self):
        port = free_port()
        checker.services_load(self.conf, self.services(ports=["tcp/%d" % port]))
        r = checker.run_round(self.conf)["results"][0]
        self.assertEqual(r["level"], 1)
        self.assertEqual(r["levels"][1]["state"], "fail")
        self.assertEqual(r["levels"][2]["state"], "not reached")

    def test_ping_off_counts_as_passed(self):
        checker.services_load(self.conf, self.services(ping=False))
        r = checker.run_round(self.conf)["results"][0]
        self.assertEqual(r["levels"][0]["state"], "skip")
        self.assertGreaterEqual(r["level"], 3)

    def test_no_check_file_scores_ping_and_handshake_only(self):
        data = self.services()
        data["teams"][0]["services"][0]["id"] = "mystery"
        checker.services_load(self.conf, data)
        r = checker.run_round(self.conf)["results"][0]
        self.assertEqual((r["level"], r["max_level"]), (2, 2))
        self.assertEqual(r["levels"][2]["state"], "none")

    def test_round_zero_not_yet(self):
        checker.services_load(self.conf, self.services(since="2099-01-01T00:00:00Z"))
        self.assertEqual(checker.run_round(self.conf)["results"], [])

    def test_no_address_is_not_checked(self):
        checker.services_load(self.conf, self.services(address=None))
        self.assertEqual(checker.run_round(self.conf)["results"], [])

    def test_my_check_file_wins_over_ours(self):
        with open(os.path.join(self.mychecks, "website.json"), "w") as f:
            json.dump({"service": "website", "levels": {"health": [{"plugin": "always_fail"}]}}, f)
        self.assertEqual(checker.load_checks(self.conf)["website"]["file"],
                         os.path.join(self.mychecks, "website.json"))

    def test_when_and_unless_port(self):
        check = checker.read_check(os.path.join(CHECKER, "checks", "website.json"))
        plain = {"id": "website", "ports": ["tcp/80"], "ping": True}
        tls = {"id": "website", "ports": ["tcp/80", "tcp/443"], "ping": True}
        self.assertNotIn("--tls", checker.levels_for(plain, check)["integrity"][0]["args"])
        self.assertIn("--tls", checker.levels_for(tls, check)["integrity"][0]["args"])
        self.assertEqual(len(checker.levels_for(tls, check)["integrity"]), 1)

    def test_udp_only_skips_handshake(self):
        plan = checker.levels_for({"id": "vpn", "ports": ["udp/1194"], "ping": False}, None)
        self.assertTrue(plan["handshake"].startswith("skip:"))

    def test_nested_var(self):
        self.assertEqual(checker.fill("{ldap_user}", {"ldap_user": "checker@{domain}", "domain": "alpha.lab"}),
                         "checker@alpha.lab")

    def test_secret_goes_by_env(self):
        with open(os.path.join(self.mychecks, "dc.json"), "w") as f:
            json.dump({"service": "dc", "levels": {"health": [
                {"plugin": "needs_env", "env": {"CHECK_PASSWORD": "{pw}"}}]}}, f)
        data = self.services()
        data["teams"][0]["services"][0].update({"id": "dc", "vars": {"pw": "secret"}})
        checker.services_load(self.conf, data)
        r = checker.run_round(self.conf)["results"][0]
        self.assertEqual(r["level"], 3, json.dumps(r, indent=1))

    def test_bad_input_is_refused(self):
        bad = self.services(address="-oProxyCommand=x")
        with self.assertRaises(checker.CheckerError):
            checker.services_load(self.conf, bad)
        with self.assertRaises(checker.CheckerError):
            checker.services_load(self.conf, self.services(ports=["tcp/99999"]))
        with self.assertRaises(checker.CheckerError):
            checker.vars_set(self.conf, "Alpha", {"marker": "--evil"})
        with self.assertRaises(checker.CheckerError):
            checker.vars_set(self.conf, "Alpha", {"marker": "two words"})

    def test_plugin_name_cannot_leave_the_folders(self):
        self.assertIsNone(checker.find_plugin(self.conf, "../../bin/sh"))

    def test_clock_and_board_and_scores(self):
        checker.services_load(self.conf, self.services())
        clock = checker.clock_set(self.conf, True, 15)
        self.assertTrue(checker.due(self.conf))
        checker.run_round(self.conf)
        self.assertFalse(checker.due(self.conf))
        self.assertEqual(checker.clock_get(self.conf)["round"], 1)
        checker.run_round(self.conf)
        b = checker.board(self.conf)
        self.assertEqual(b["round"], 2)
        self.assertEqual(b["cells"]["Alpha"]["shop"]["level"], 3)
        self.assertEqual(checker.scores(self.conf)["Alpha"]["total"], 6)
        checker.clock_set(self.conf, False)
        self.assertFalse(checker.due(self.conf))
        self.assertTrue(clock["running"])

    def test_example_services_file_loads(self):
        with open(os.path.join(CHECKER, "examples", "services.json")) as f:
            self.assertEqual(checker.services_load(self.conf, json.load(f)), {"teams": 2, "services": 3})

    def test_shipped_and_example_check_files_read(self):
        for folder in ("checks", os.path.join("examples", "custom")):
            for name in os.listdir(os.path.join(CHECKER, folder)):
                if name.endswith(".json"):
                    checker.read_check(os.path.join(CHECKER, folder, name))


class AgentTests(EngineBase):
    def test_agent_results_fill_inside_services(self):
        data = self.services(source="inside")
        checker.services_load(self.conf, data)
        first = checker.run_round(self.conf)["results"][0]
        self.assertEqual(first["level"], 0)
        self.assertIn("waiting", first)
        work = checker.agent_work(self.conf, "Alpha")
        self.assertEqual([s["id"] for s in work["services"]], ["shop"])
        team = {"name": "Alpha", "seat": 101, "vars": {}}
        result = checker.check_service(self.conf, team, work["services"][0], dict(work["checks"]["shop"], file="shop.json"))
        out = checker.agent_accept(self.conf, "Alpha", {"round": work["round"], "results": [result]})
        self.assertEqual(out["taken"], 1)
        r = checker.round_get(self.conf, "latest")["results"][0]
        self.assertEqual((r["level"], r["reported_by"]), (3, "agent"))

    def test_agent_cannot_report_for_another_team_or_an_old_round(self):
        checker.services_load(self.conf, self.services(source="inside"))
        checker.run_round(self.conf)
        fake = {"service": "shop", "level": 4, "max_level": 4, "levels": []}
        self.assertEqual(checker.agent_accept(self.conf, "Bravo", {"round": 1, "results": [fake]})["taken"], 0)
        checker.run_round(self.conf)
        checker.run_round(self.conf)
        with self.assertRaises(checker.CheckerError):
            checker.agent_accept(self.conf, "Alpha", {"round": 1, "results": [fake]})
        with self.assertRaises(checker.CheckerError):
            checker.agent_accept(self.conf, "Alpha", {"round": 3, "results": [dict(fake, level=9)]})


class LiveTests(EngineBase):
    """Unscored status: the range lists, live status, history, check now, the public strip."""

    def range_file(self, address="127.0.0.1"):
        with open(os.path.join(self.tmp, "range", "grey.json"), "w") as f:
            json.dump({"cell": "grey", "name": "grey-cell", "services": [
                {"id": "web-a", "title": "Web A", "address": address, "ports": ["tcp/%d" % self.web_port],
                 "check": "shop", "public": True},
                {"id": "secret", "title": "Hidden", "address": address, "ports": ["tcp/%d" % self.web_port],
                 "check": "shop"},
            ]}, f)

    def test_range_lists_use_check_ids(self):
        self.range_file()
        cells = checker.range_get(self.conf)
        self.assertEqual(cells[0]["cell"], "grey")
        self.assertEqual(cells[0]["services"][0]["check"], "shop")
        results = checker.run_range(self.conf)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["check_file"], "shop.json")
        self.assertEqual(checker.status(self.conf)["range_services"], 2)
        with open(os.path.join(self.tmp, "range", "bad.json"), "w") as f:
            json.dump({"cell": "blue", "services": []}, f)
        with self.assertRaises(checker.CheckerError):
            checker.range_get(self.conf)

    def test_states_history_and_regression(self):
        checker.services_load(self.conf, self.services())
        checker.vars_set(self.conf, "Alpha", {"marker": "marker-alpha-123"})
        checker.check_now(self.conf, "Alpha")
        e = checker.live_since(self.conf)["entries"][0]
        self.assertEqual((e["state"], e["regressed"]), ("up", False))
        seq = checker.live_since(self.conf)["seq"]
        # The web page loses its marker: degraded, and it was up before, so regressed.
        checker.vars_set(self.conf, "Alpha", {"marker": "marker-gone"})
        checker.check_now(self.conf, "Alpha", force=True)
        e = checker.live_since(self.conf, since=seq)["entries"][0]
        self.assertEqual((e["state"], e["regressed"], e["level"]), ("degraded", True, 3))
        self.assertIn("integrity", e["problem"])
        changes = checker.history(self.conf, team="Alpha")["changes"]
        self.assertEqual([(c["from"], c["to"]) for c in changes], [("up", "degraded"), (None, "up")])
        # Nothing changed since the last seq: an empty answer.
        last = checker.live_since(self.conf)["seq"]
        self.assertEqual(checker.live_since(self.conf, since=last)["entries"], [])

    def test_scored_rounds_feed_live_status_too(self):
        checker.services_load(self.conf, self.services())
        checker.run_round(self.conf)
        e = checker.live_since(self.conf, team="Alpha")["entries"][0]
        self.assertEqual(e["checked_by"], "round 1")
        self.assertEqual(e["state"], "degraded")      # no marker set: stops at health

    def test_check_now_once_a_minute(self):
        checker.services_load(self.conf, self.services(since="2099-01-01T00:00:00Z"))
        done = checker.check_now(self.conf, "Alpha", address="127.0.0.1")
        self.assertEqual(done["checked"], 1)          # "since" is ignored: teams check before sign-off
        with self.assertRaises(checker.TooSoon):
            checker.check_now(self.conf, "Alpha", address="127.0.0.1")
        checker.check_now(self.conf, "Alpha", service_id="shop")   # another button: its own minute
        with self.assertRaises(checker.CheckerError):
            checker.check_now(self.conf, "Alpha", address="10.9.9.9")
        with self.assertRaises(checker.CheckerError):
            checker.check_now(self.conf, "Nobody")

    def test_public_shows_only_public_services(self):
        self.range_file()
        checker.services_load(self.conf, self.services())
        checker.check_now(self.conf, "Alpha")
        checker.run_range(self.conf)
        public = checker.public_status(self.conf)["services"]
        self.assertEqual([p["service"] for p in public], ["web-a"])
        self.assertEqual(set(public[0]), {"service", "title", "state", "changed_at", "checked_at"})

    def test_removed_services_leave_live_status(self):
        checker.services_load(self.conf, self.services())
        checker.check_now(self.conf, "Alpha")
        self.assertEqual(len(checker.live_since(self.conf)["entries"]), 1)
        data = self.services()
        data["teams"][0]["services"] = []
        checker.services_load(self.conf, data)
        self.assertEqual(checker.live_since(self.conf)["entries"], [])

    def test_dw_core_lists_core_check_assets(self):
        code, out = plugin("dw_core", "--list")
        self.assertEqual(code, 0, out)
        for name in ("resolver", "root-a", "time.lab", "greyctl"):
            self.assertIn(name, out.split())
        self.assertEqual(plugin("dw_core", "no-such-asset")[0], 3)

    def test_shipped_range_lists_are_valid(self):
        conf = dict(self.conf, RANGE_DIRS=os.path.join(CHECKER, "range"))
        cells = checker.range_get(conf)
        self.assertEqual(sorted(c["cell"] for c in cells), ["grey", "red", "white"])
        checks = checker.load_checks(dict(self.conf, CHECKS_DIRS=os.path.join(CHECKER, "checks")))
        assets = plugin("dw_core", "--list")[1].split()
        for cell in cells:
            for s in cell["services"]:
                self.assertIn(checker.check_id(s), checks, s["id"])
                if s["check"] == "core":
                    self.assertIn(s["vars"]["asset"], assets, s["id"])
                if cell["cell"] in ("red",):
                    self.assertFalse(s["public"], "red is never shown to students")


class ApiTests(EngineBase):
    def setUp(self):
        super().setUp()
        self.server = checker_api.make_server(self.conf, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.read = checker.token_add(self.conf, "board", "read")
        self.control = checker.token_add(self.conf, "forgerange", "control")
        self.agent = checker.token_add(self.conf, "agent-alpha", "agent:Alpha")

    def tearDown(self):
        self.server.shutdown()
        super().tearDown()

    def call(self, method, path, token=None, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_health_needs_no_token(self):
        self.assertEqual(self.call("GET", "/v1/health")[1]["service"], "checker")

    def test_tokens_and_scopes(self):
        self.assertEqual(self.call("GET", "/v1/info")[0], 401)
        self.assertEqual(self.call("GET", "/v1/info", "chk_wrong")[0], 401)
        self.assertEqual(self.call("GET", "/v1/info", self.read)[0], 200)
        self.assertEqual(self.call("POST", "/v1/rounds", self.read)[0], 403)
        self.assertEqual(self.call("GET", "/v1/agent/work", self.read)[0], 403)
        self.assertEqual(self.call("GET", "/v1/info", self.agent)[0], 403)

    def test_forgerange_flow(self):
        code, out = self.call("POST", "/v1/services", self.control, self.services())
        self.assertEqual((code, out["services"]), (200, 1))
        self.assertEqual(self.call("POST", "/v1/vars", self.control,
                                   {"team": "Alpha", "vars": {"marker": "marker-alpha-123"}})[0], 200)
        self.assertEqual(self.call("POST", "/v1/clock", self.control, {"running": True, "round_minutes": 10})[1]
                         ["round_minutes"], 10)
        code, data = self.call("POST", "/v1/rounds", self.control)
        self.assertEqual(data["results"][0]["level"], 4)
        self.assertEqual(self.call("GET", "/v1/rounds/latest", self.read)[1]["round"], 1)
        self.assertEqual(self.call("GET", "/v1/rounds/1", self.read)[1]["round"], 1)
        self.assertEqual(len(self.call("GET", "/v1/rounds?since=0", self.read)[1]), 1)
        self.assertEqual(self.call("GET", "/v1/board", self.read)[1]["cells"]["Alpha"]["shop"]["level"], 4)
        status = self.call("GET", "/v1/status", self.read)[1]
        self.assertIn("healthy", status)
        self.assertEqual(self.call("GET", "/v1/rounds/9", self.read)[0], 400)
        self.assertEqual(self.call("POST", "/v1/services", self.control, {"teams": "nope"})[0], 400)

    def test_live_check_and_public(self):
        self.call("POST", "/v1/services", self.control, self.services())
        code, out = self.call("POST", "/v1/check", self.control, {"team": "Alpha"})
        self.assertEqual((code, out["checked"]), (200, 1))
        code, out = self.call("POST", "/v1/check", self.control, {"team": "Alpha"})
        self.assertEqual(code, 429)
        self.assertGreater(out["wait"], 0)
        self.assertEqual(self.call("POST", "/v1/check", self.read, {"team": "Alpha"})[0], 403)
        live = self.call("GET", "/v1/live?team=Alpha", self.read)[1]
        self.assertEqual(live["entries"][0]["service"], "shop")
        self.assertEqual(self.call("GET", "/v1/live?since=%d" % live["seq"], self.read)[1]["entries"], [])
        self.assertEqual(len(self.call("GET", "/v1/history?team=Alpha", self.read)[1]["changes"]), 1)
        self.assertEqual(self.call("GET", "/v1/live")[0], 401)
        code, out = self.call("GET", "/v1/public")          # no token: the students' strip
        self.assertEqual((code, out["services"]), (200, []))
        self.assertEqual(self.call("GET", "/v1/range", self.read)[1]["cells"], [])
        public = checker.token_add(self.conf, "portal", "public")
        self.assertEqual(self.call("GET", "/v1/live", public)[0], 403)

    def test_agent_over_http(self):
        self.call("POST", "/v1/services", self.control, self.services(source="inside"))
        self.call("POST", "/v1/rounds", self.control)
        done = checker.agent_once(self.conf, self.base, self.agent)
        self.assertEqual(done, 1)
        r = self.call("GET", "/v1/rounds/latest", self.read)[1]["results"][0]
        self.assertEqual(r["reported_by"], "agent")
        self.assertEqual(r["level"], 3)


class CommandLineTests(EngineBase):
    def run_cli(self, *args):
        conf_file = os.path.join(self.tmp, "checker.conf")
        with open(conf_file, "w") as f:
            for key in ("STATE_DIR", "TOKENS_FILE", "CHECKS_DIRS", "PLUGIN_DIRS", "CHECK_TIMEOUT"):
                f.write('%s="%s"\n' % (key, self.conf[key]))
        env = dict(os.environ, CHECKER_CONF=conf_file)
        return subprocess.run([sys.executable, os.path.join(CHECKER, "checker.py")] + list(args),
                              capture_output=True, text=True, env=env, timeout=60)

    def test_test_command(self):
        r = self.run_cli("test", "shop", "127.0.0.1", "--ports", "tcp/%d" % self.web_port,
                         "--var", "marker=marker-alpha-123")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("level 4 of 4", r.stdout)

    def test_load_run_board(self):
        path = os.path.join(self.tmp, "services.json")
        with open(path, "w") as f:
            json.dump(self.services(), f)
        self.assertIn("Loaded 1 services", self.run_cli("services", "load", path).stdout)
        self.assertIn("Round 1 recorded", self.run_cli("run").stdout)
        self.assertIn("3/4", self.run_cli("board").stdout)
        self.assertEqual(self.run_cli("vars", "set", "Alpha", "marker", "-x").returncode, 2)  # argparse: looks like a flag


if __name__ == "__main__":
    unittest.main()
