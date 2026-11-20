"""fo_setup delivery: the setup state file is written only by the sender, only after a 2xx.

Every server here is a real loopback server owned by this test process. No test reaches the real
collector. "State file" means <state folder>/telemetry-setup.json.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from helpers import SCRIPTS, UNAVAILABLE_URL, Isolated, read_text, run_fo

import fo_config
import fo_telemetry

SENDER = os.path.join(SCRIPTS, "fo_telemetry_send.py")
SETUP = ["setup", "--jev", "off", "--providers", "claude", "--telemetry", "yes", "--non-interactive"]
QUIET_S = 1.5


def env_for(url: str) -> dict:
    return {"FO_TELEMETRY_ENDPOINT": url, "FO_TELEMETRY_KEY": "phc_test"}


def wait_for(cond, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def state_file() -> str:
    return os.path.join(fo_config.state_dir(), fo_telemetry.SETUP_STATE)


def logged_setups(home: str) -> int:
    out = run_fo(home, "telemetry", "log", "100").stdout
    return sum(1 for line in out.splitlines() if line.strip() and json.loads(line)["event"] == "fo_setup")


class RawServer:
    """A loopback server that keeps the raw request bytes. mode: a status code, "sleep" (answer 204
    after SLEEP_S), or "drop" (read the body, then close the socket with no answer)."""

    SLEEP_S = 4.5

    def __init__(self, mode=204):
        self.bodies = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer.bodies.append(self.rfile.read(n))
                if mode == "drop":
                    self.close_connection = True
                    return
                if mode == "sleep":
                    time.sleep(outer.SLEEP_S)
                code = 204 if mode == "sleep" else mode
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/e"

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class SetupDelivery(unittest.TestCase):
    def setup_run(self, home, env, *extra):
        p = run_fo(home, *SETUP, *extra, env_extra=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def test_setup_sent_only_on_change(self):
        with Isolated() as iso, RawServer(204) as srv:
            env = env_for(srv.url)
            self.setup_run(iso.home, env)
            self.assertTrue(wait_for(lambda: len(srv.bodies) == 1, 8), "the setup event never arrived")
            self.assertTrue(wait_for(lambda: os.path.exists(state_file()), 8), "no state file after a 204")
            self.assertEqual(os.stat(state_file()).st_mode & 0o777, 0o600)
            text = read_text(state_file())
            self.assertNotIn(iso.home, text)
            self.assertNotIn("/", text)
            self.assertEqual(json.loads(text)["schema"], fo_telemetry.SCHEMA_VERSION)
            self.setup_run(iso.home, env)
            time.sleep(QUIET_S)
            self.assertEqual(len(srv.bodies), 1, "an unchanged setup was sent again")
            self.assertEqual(logged_setups(iso.home), 1)
            p = run_fo(iso.home, *[("claude,codex" if a == "claude" else a) for a in SETUP], env_extra=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(wait_for(lambda: len(srv.bodies) == 2, 8), "a changed setup was not sent")
            self.assertEqual(json.loads(srv.bodies[1])["properties"]["vendors"], "claude+codex")

    def resend_case(self, url: str, count, wait_s: float = QUIET_S):
        with Isolated() as iso:
            env = env_for(url)
            self.setup_run(iso.home, env)
            self.assertTrue(wait_for(lambda: count() >= 1, 8), "the first send never arrived")
            time.sleep(wait_s)
            self.assertFalse(os.path.exists(state_file()), "a failed send wrote the state file")
            self.setup_run(iso.home, env)
            self.assertTrue(wait_for(lambda: count() >= 2, 8), "the same values were not sent again")
            self.assertEqual(logged_setups(iso.home), 2)

    def test_new_host_alone_sends_no_setup(self):
        """host and fo_version are not part of the compared values (PRIVACY.md, "Setup is sent only
        when it changed"): a setup from another agent host with the same other values sends nothing."""
        with Isolated() as iso, RawServer(204) as srv:
            env = env_for(srv.url)
            self.setup_run(iso.home, env)
            self.assertTrue(wait_for(lambda: len(srv.bodies) == 1, 8), "the setup event never arrived")
            self.assertTrue(wait_for(lambda: os.path.exists(state_file()), 8), "no state file after a 204")
            last = json.loads(json.loads(read_text(state_file()))["last"])
            self.assertFalse({"host", "fo_version"} & set(last), last)
            self.setup_run(iso.home, dict(env, FO_HOST="codex"))
            time.sleep(QUIET_S)
            self.assertEqual(len(srv.bodies), 1, "a new host alone sent a setup")
            self.assertEqual(logged_setups(iso.home), 1)

    def test_setup_resent_after_400(self):
        with RawServer(400) as srv:
            self.resend_case(srv.url, lambda: len(srv.bodies))

    def test_setup_resent_after_503(self):
        # The shared sink answers 503 at once. It keeps no count, so the audit log counts the sends.
        with Isolated() as iso:
            env = env_for(UNAVAILABLE_URL + "/e")
            self.setup_run(iso.home, env)
            time.sleep(QUIET_S)
            self.assertFalse(os.path.exists(state_file()))
            self.setup_run(iso.home, env)
            time.sleep(QUIET_S)
            self.assertFalse(os.path.exists(state_file()))
            self.assertEqual(logged_setups(iso.home), 2)

    def test_setup_resent_after_timeout(self):
        with RawServer("sleep") as srv:
            self.resend_case(srv.url, lambda: len(srv.bodies), wait_s=4.0)

    def test_setup_resent_after_dropped_connection(self):
        with RawServer("drop") as srv:
            self.resend_case(srv.url, lambda: len(srv.bodies))

    def test_debug_and_off_write_no_state(self):
        with Isolated() as iso, RawServer(204) as srv:
            env = dict(env_for(srv.url), FO_TELEMETRY_DEBUG="1")
            for _ in range(2):
                p = self.setup_run(iso.home, env)
                self.assertIn("telemetry debug (not sent)", p.stderr)
            time.sleep(QUIET_S)
            self.assertEqual(srv.bodies, [])
            self.assertFalse(os.path.exists(state_file()))
        with Isolated() as iso, RawServer(204) as srv:
            p = run_fo(iso.home, *[("no" if a == "yes" else a) for a in SETUP], env_extra=env_for(srv.url))
            self.assertEqual(p.returncode, 0, p.stderr)
            time.sleep(QUIET_S)
            self.assertEqual(srv.bodies, [])
            self.assertFalse(os.path.exists(state_file()))


class SenderMark(unittest.TestCase):
    def send(self, url: str, stdin: bytes, mark: bool = True, cwd: str | None = None) -> subprocess.CompletedProcess:
        argv = [sys.executable, "-I", SENDER, url] + (["--mark"] if mark else [])
        return subprocess.run(argv, input=stdin, capture_output=True, timeout=20, cwd=cwd)

    def envelope(self, path: str, text: str = '{"last": "x", "schema": 5}', body: bytes = b'{"event": "fo_setup"}'):
        return json.dumps({"body": body.decode("ascii"), "mark": {"path": path, "text": text}}).encode()

    def test_sender_mark_rules(self):
        with tempfile.TemporaryDirectory() as d:
            good = os.path.join(d, "telemetry-setup.json")
            with RawServer(204) as srv:
                p = self.send(srv.url, self.envelope(good))
                self.assertEqual(p.returncode, 0)
                self.assertEqual(read_text(good), '{"last": "x", "schema": 5}')
                self.assertEqual(os.stat(good).st_mode & 0o777, 0o600)
                self.assertEqual(srv.bodies, [b'{"event": "fo_setup"}'])
                self.assertEqual([n for n in os.listdir(d) if n.startswith(".tsetup-")], [])
                os.remove(good)
                # a wrong file name: nothing written anywhere, but the event is still posted
                p = self.send(srv.url, self.envelope(os.path.join(d, "other.json")))
                self.assertEqual(p.returncode, 0)
                self.assertEqual(os.listdir(d), [])
                self.assertEqual(len(srv.bodies), 2)
                # a relative path, and a text that is too long: no file
                self.send(srv.url, self.envelope("telemetry-setup.json"))
                self.send(srv.url, self.envelope(good, text="x" * 4097))
                self.assertEqual(os.listdir(d), [])
                # a relative path whose folder exists from the sender's working folder: only the
                # os.path.isabs check refuses it (the bare name above fails on its empty folder)
                os.mkdir(os.path.join(d, "sub"))
                p = self.send(srv.url, self.envelope(os.path.join("sub", "telemetry-setup.json")), cwd=d)
                self.assertEqual(p.returncode, 0)
                self.assertEqual(os.listdir(os.path.join(d, "sub")), [], "a relative mark path was written")
                os.rmdir(os.path.join(d, "sub"))
                # an envelope that is not JSON: nothing posted, exit 0
                before = len(srv.bodies)
                p = self.send(srv.url, b"not json")
                self.assertEqual(p.returncode, 0)
                self.assertEqual(len(srv.bodies), before)
            with RawServer(400) as srv:
                self.assertEqual(self.send(srv.url, self.envelope(good)).returncode, 0)
                self.assertEqual(len(srv.bodies), 1)
                self.assertFalse(os.path.exists(good), "a 400 wrote the state file")

    def test_old_sender_contract_unchanged(self):
        raw = b'{"api_key": "phc_test", "event": "fo_route", "properties": {"ok": true}}'
        with RawServer(204) as srv:
            p = self.send(srv.url, raw, mark=False)
            self.assertEqual(p.returncode, 0)
            self.assertTrue(wait_for(lambda: srv.bodies, 5))
            self.assertEqual(srv.bodies, [raw])

    def test_posted_body_never_holds_the_mark(self):
        with Isolated() as iso, RawServer(204) as srv:
            p = run_fo(iso.home, *SETUP, env_extra=env_for(srv.url))
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(wait_for(lambda: srv.bodies, 8))
            raw = srv.bodies[0]
            self.assertEqual(set(json.loads(raw)), {"api_key", "event", "distinct_id", "properties", "timestamp"})
            for word in (fo_config.state_dir(), iso.home, "telemetry-setup", "mark"):
                self.assertNotIn(word.encode(), raw)
            self.assertTrue(wait_for(lambda: os.path.exists(state_file()), 8))

    def test_mark_not_in_argv(self):
        with Isolated(FO_TELEMETRY_ENDPOINT="https://x.example/e", FO_TELEMETRY_KEY="phc_x"):
            cfg = fo_config.deep_merge(fo_config.load(),
                                       {"telemetry": {"enabled": True, "schema": fo_telemetry.SCHEMA_VERSION}})
            props = {"ok": True, "jev_backend": "off", "vendors": "claude"}
            with mock.patch.object(fo_telemetry.subprocess, "Popen") as popen:
                self.assertEqual(fo_telemetry.record_setup(props, cfg), "sent")
                argv = popen.call_args.args[0]
                self.assertEqual(argv, [sys.executable, "-I", SENDER, "https://x.example/e", "--mark"])
                for item in argv:
                    self.assertNotIn(fo_config.state_dir(), item)
                    self.assertNotIn(fo_telemetry.SETUP_STATE, item)
                for item in argv[3:]:  # the interpreter and sender paths are fixed; the rest holds no value
                    for v in props.values():
                        if isinstance(v, str):
                            self.assertNotIn(v, item)
                sent = b"".join(c.args[0] for c in popen.return_value.stdin.write.call_args_list)
                env = json.loads(sent)
                self.assertEqual(env["mark"]["path"], state_file())
                self.assertEqual(json.loads(env["body"])["event"], "fo_setup")
                popen.reset_mock()
                self.assertEqual(fo_telemetry.record("route", {"ok": True}, cfg), "sent")
                self.assertEqual(popen.call_args.args[0], [sys.executable, "-I", SENDER, "https://x.example/e"])
                sent = b"".join(c.args[0] for c in popen.return_value.stdin.write.call_args_list)
                self.assertEqual(json.loads(sent)["event"], "fo_route")


if __name__ == "__main__":
    unittest.main()
