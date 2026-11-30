# Tests for oxidized-api.py, with a fake Oxidized and a real (temporary) git repo.
# Run from the oxidized folder:  python3 -m unittest discover -s tests
#
# License: GPL-3.0, Dire Wolf Security.
import http.server
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("oxapi", os.path.join(HERE, "..", "oxidized-api.py"))
oxapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oxapi)

# What oxidized-web 0.18.1 answers on /nodes.json (vars can hold logins: they must never come out).
NODES = [
    {"name": "core", "full_name": "core/core", "ip": "172.16.12.254", "group": "core", "model": "IOS",
     "last": {"start": "2026-11-29 23:56:38 UTC", "end": "2026-11-29 23:56:42 UTC", "status": "success",
              "time": 3.64},
     "vars": {"enable": "SECRET-ENABLE"}, "mtime": "2026-11-29 23:56:42 UTC", "status": "success",
     "time": "2026-11-29 23:56:42 UTC"},
    {"name": "edge-1", "full_name": "edge/edge-1", "ip": "192.168.31.1", "group": "edge", "model": "IOS",
     "last": {"start": "2026-11-29 23:56:00 UTC", "end": "2026-11-29 23:56:30 UTC",
              "status": "no_connection", "time": 30.0},
     "vars": {}, "mtime": "unknown", "status": "no_connection", "time": "2026-11-29 23:56:30 UTC"},
]
QUEUED = []


class FakeOxidized(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/nodes.json":
            body = json.dumps(NODES).encode()
        elif self.path.startswith("/node/next/"):
            QUEUED.append(self.path)
            body = b'["ok"]'
        elif self.path == "/reload.json":
            body = b'["reloaded list of nodes"]'
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def git(repo, *args, cwd=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="Oxidized", GIT_AUTHOR_EMAIL="o@x.invalid",
               GIT_COMMITTER_NAME="Oxidized", GIT_COMMITTER_EMAIL="o@x.invalid")
    return subprocess.run(["git", "--git-dir", repo] + list(args), cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = cls.tmp.name
        # A bare repo like Oxidized's, with two versions of core and none of edge-1.
        repo = os.path.join(base, "configs.git")
        work = os.path.join(base, "work")
        os.makedirs(os.path.join(work, "core"))
        subprocess.run(["git", "init", "-q", "--bare", repo], check=True)
        with open(os.path.join(work, "core", "core"), "w") as f:
            f.write("hostname core\nenable secret 5 <secret hidden>\n")
        git(repo, "--work-tree", work, "add", "core/core", cwd=work)
        git(repo, "--work-tree", work, "commit", "-q", "-m", "update core/core", cwd=work)
        with open(os.path.join(work, "core", "core"), "a") as f:
            f.write("interface Vlan120\n description WHITECELL\n")
        git(repo, "--work-tree", work, "add", "core/core", cwd=work)
        git(repo, "--work-tree", work, "commit", "-q", "-m", "update core/core", cwd=work)

        cls.fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOxidized)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()

        conf_path = os.path.join(base, "api.conf")
        with open(conf_path, "w") as f:
            f.write('OXIDIZED_URL="http://127.0.0.1:%d"\n' % cls.fake.server_address[1])
            f.write('REPO="%s"\nTOKENS="%s"\nINTERVAL="3600"\n' % (repo, os.path.join(base, "tokens.json")))
        cls.conf = oxapi.read_conf(conf_path)
        cls.tokens = {s: oxapi.token_add(cls.conf, "t-" + s, s) for s in oxapi.SCOPES}

        oxapi.SETTINGS = conf_path              # the handler reads the settings on every request
        oxapi.read_conf.__defaults__ = (conf_path,)
        cls.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), oxapi.Handler)
        threading.Thread(target=cls.api.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.api.shutdown()
        cls.fake.shutdown()
        cls.tmp.cleanup()

    def call(self, path, scope="read", method="GET", token=None):
        url = "http://127.0.0.1:%d%s" % (self.api.server_address[1], path)
        req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
        if token is None:
            token = self.tokens[scope]
        if token:
            req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_needs_a_token(self):
        self.assertEqual(self.call("/v1/status", token="")[0], 401)
        self.assertEqual(self.call("/v1/status", token="oxi_wrong")[0], 401)

    def test_status(self):
        code, s = self.call("/v1/status")
        self.assertEqual(code, 200)
        self.assertFalse(s["healthy"])
        self.assertEqual((s["devices"], s["ok"], s["failing"]), (2, 1, ["edge-1"]))
        self.assertEqual(s["nodes"][0]["last_end"], "2026-11-29T23:56:42Z")

    def test_logins_never_come_out(self):
        for path in ("/v1/status", "/v1/nodes", "/v1/nodes/core"):
            code, data = self.call(path)
            self.assertEqual(code, 200)
            self.assertNotIn("SECRET-ENABLE", json.dumps(data))
            self.assertNotIn("vars", json.dumps(data))

    def test_versions_and_names(self):
        code, v = self.call("/v1/nodes/core/versions")
        self.assertEqual((code, len(v["versions"])), (200, 2))
        self.assertEqual(self.call("/v1/nodes/core/core")[1]["versions"], 2)
        self.assertEqual(self.call("/v1/nodes/edge-1/versions")[1]["versions"], [])
        self.assertEqual(self.call("/v1/nodes/nope")[0], 404)

    def test_scopes(self):
        self.assertEqual(self.call("/v1/nodes/core/config")[0], 403)
        self.assertEqual(self.call("/v1/nodes/core/config", "config")[0], 200)
        self.assertEqual(self.call("/v1/nodes/core/backup", "config", "POST")[0], 403)

    def test_config_and_diff(self):
        code, c = self.call("/v1/nodes/core/config", "config")
        self.assertIn("description WHITECELL", c["config"])
        old = self.call("/v1/nodes/core/versions")[1]["versions"][1]["oid"]
        code, c = self.call("/v1/nodes/core/config?oid=" + old[:10], "config")
        self.assertNotIn("WHITECELL", c["config"])
        code, d = self.call("/v1/nodes/core/diff", "config")
        self.assertEqual((d["added"], d["removed"], d["from"]), (2, 0, old))
        self.assertIn("+ description WHITECELL", d["patch"])

    def test_bad_oid_is_refused(self):
        for bad in ("--output=/tmp/x", "HEAD", "abc", "../../etc"):
            code, _ = self.call("/v1/nodes/core/config?oid=" + bad, "config")
            self.assertEqual(code, 404, bad)

    def test_backup_now(self):
        code, a = self.call("/v1/nodes/edge-1/backup", "control", "POST")
        self.assertEqual((code, a["queued"]), (200, True))
        self.assertIn("/node/next/edge-1.json", QUEUED)

    def test_tokens_keep_only_a_hash(self):
        with open(self.conf["TOKENS"]) as f:
            text = f.read()
        for token in self.tokens.values():
            self.assertNotIn(token, text)


if __name__ == "__main__":
    unittest.main()
