"""Telemetry end to end on the client side, against a local collector. Never the real one."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest

from helpers import FO, TELEMETRY_SINK, Isolated, Server, clean_env

import fo_config
import fo_telemetry
from test_installer import signed_in_clis


class NeverTheRealCollector(unittest.TestCase):
    def test_every_test_environment_points_at_the_sink(self):
        self.assertEqual(clean_env("/nonexistent")["FO_TELEMETRY_ENDPOINT"], TELEMETRY_SINK)
        with Isolated():
            self.assertEqual(fo_telemetry.collector()["endpoint"], TELEMETRY_SINK)

    def test_sink_is_loopback(self):
        self.assertTrue(TELEMETRY_SINK.startswith("http://127.0.0.1:"))


class InstallerSendsOneCleanEvent(unittest.TestCase):
    def run_install(self, home, url, providers="1,2"):
        env = clean_env(home, PATH=os.path.join(home, "bin") + ":/usr/bin:/bin", FO_TUI="plain",
                        FO_TELEMETRY_ENDPOINT=url)
        # engine none; providers (1,2 = Claude + Codex); telemetry YES; default ledger
        return subprocess.run([sys.executable, "-I", FO, "install"], input=f"4\n{providers}\n1\n\n\n",
                              capture_output=True, text=True, env=env, timeout=60)

    def wait_requests(self, srv, n, timeout=8.0):
        deadline = time.time() + timeout
        while len(srv.requests) < n and time.time() < deadline:
            time.sleep(0.1)  # the sender is detached
        return len(srv.requests)

    def check_body(self, iso, req):
        body = req["body"]
        self.assertEqual(req["path"], "/api/e")
        self.assertEqual(body["event"], "fo_setup")  # the collector stores it as "setup"
        fixed = {"schema": fo_telemetry.SCHEMA_VERSION, "$lib": "frontier-orchestration",
                 "$geoip_disable": True, "$process_person_profile": False}  # PRIVACY.md "fixed fields"
        props = dict(body["properties"])
        self.assertEqual({k: props.pop(k, None) for k in fixed}, fixed)
        self.assertNotIn("mode", props)
        self.assertLessEqual(set(props), set(fo_telemetry.EVENT_PROPS["setup"]), "a property outside the allowlist was sent")
        self.assertEqual(set(body), {"api_key", "event", "distinct_id", "properties", "timestamp"})
        raw = json.dumps(body)
        for secret in (iso.home, os.path.basename(iso.home), os.environ.get("USER", "\0")):
            self.assertNotIn(secret, raw, "a path or user name was sent")
        return body

    def test_setup_event_reaches_the_collector_with_allowlisted_fields_only(self):
        with Isolated() as iso, Server(lambda path, body, headers: (204, {})) as srv:
            os.makedirs(os.path.join(iso.home, "bin"))
            signed_in_clis(os.path.join(iso.home, "bin"))
            state = os.path.join(fo_config.state_dir(), fo_telemetry.SETUP_STATE)
            p = self.run_install(iso.home, srv.url + "/api/e")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.wait_requests(srv, 1), 1, "no event reached the local collector")
            first = self.check_body(iso, srv.requests[0])
            self.assertEqual(first["properties"]["vendors"], "claude+codex")
            deadline = time.time() + 8
            while not os.path.exists(state) and time.time() < deadline:
                time.sleep(0.1)  # the sender writes the state file after the 204
            self.assertTrue(os.path.exists(state), "no setup state file after a 204")
            # the same answers again: the collector already has these values, so nothing is sent
            p = self.run_install(iso.home, srv.url + "/api/e")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            time.sleep(1.5)
            self.assertEqual(len(srv.requests), 1, "an unchanged setup was sent again")
            # other providers: one new event, with a fresh id (no install id)
            p = self.run_install(iso.home, srv.url + "/api/e", providers="1")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.wait_requests(srv, 2), 2, "a changed setup was not sent")
            second = self.check_body(iso, srv.requests[1])
            self.assertEqual(second["properties"]["vendors"], "claude")
            self.assertNotEqual(first["distinct_id"], second["distinct_id"], "the event id must be fresh each time")


if __name__ == "__main__":
    unittest.main()
