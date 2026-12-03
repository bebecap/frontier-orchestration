"""The collector schema files are immutable, and each one is pinned by its canonical digest.

This test reads only files under collector/. It imports no client code and no other test module.
tests/test_package.py (client lane) imports PINS from this file, so a client change cannot "fix"
a parity failure by editing a collector schema file: the pin here would then fail.

A changed allowlist is a new schema number: a new collector/schema-v<N>.json with a new pin.
Never edit a pinned file and its pin together.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COLLECTOR = os.path.join(ROOT, "collector")

# Schema number -> (file name in collector/, full canonical sha256).
# schema.json keeps its historical name: it is the frozen schema 4 file.
PINS = {
    4: ("schema.json", "d87f730eaeb6d488f07a26c0ac379c2a8acc29abf2444e35ac9a6b3ccce0726d"),
    5: ("schema-v5.json", "bf74b4fd1032bead013dd612be42f42c1566b105d985c6608ed9e62ce1f1d396"),
}

VERSION_RE = re.compile(r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$")
INT_KEY_RE = re.compile(r"^[0-9]+$")


def load(name: str):
    with open(os.path.join(COLLECTOR, name), encoding="utf-8") as f:
        return json.load(f)


def canonical_digest(obj) -> str:
    """The digest that the collector banner, the README one-liner and this test all use.
    It equals Node's createHash("sha256").update(JSON.stringify(obj), "utf8") for these files."""
    text = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def schema_files() -> list:
    """Every schema file in collector/: schema.json and schema-v<N>.json, as base names."""
    names = [os.path.basename(p) for p in glob.glob(os.path.join(COLLECTOR, "schema-v*.json"))]
    if os.path.exists(os.path.join(COLLECTOR, "schema.json")):
        names.append("schema.json")
    return sorted(names)


def number_from_name(name: str):
    if name == "schema.json":
        return 4
    m = re.fullmatch(r"schema-v([1-9][0-9]*)\.json", name)
    return int(m.group(1)) if m else None


def walk(value, keys: list, strings: list, numbers: list):
    """Collect every key, every string and every number in a JSON value."""
    if isinstance(value, dict):
        for k, v in value.items():
            keys.append(k)
            walk(v, keys, strings, numbers)
    elif isinstance(value, list):
        for v in value:
            walk(v, keys, strings, numbers)
    elif isinstance(value, str):
        strings.append(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        numbers.append(value)


class CollectorSchema(unittest.TestCase):
    def test_every_schema_file_is_pinned(self):
        names = schema_files()
        self.assertIn("schema.json", names)
        self.assertIn("schema-v5.json", names)
        pinned = {name: n for n, (name, _) in PINS.items()}
        for name in names:
            with self.subTest(file=name):
                self.assertIn(name, pinned, f"collector/{name} has no pin: a new schema needs a new pin")
                self.assertEqual(canonical_digest(load(name)), PINS[pinned[name]][1],
                                 f"collector/{name} changed: a pinned schema file is immutable; "
                                 "make a new schema-v<N>.json instead")
        for n, (name, _) in PINS.items():
            self.assertIn(name, names, f"pin {n} names a missing file collector/{name}")

    def test_schema_number_matches_file_name(self):
        for name in schema_files():
            with self.subTest(file=name):
                n = number_from_name(name)
                self.assertIsNotNone(n, f"collector/{name}: bad schema file name")
                self.assertEqual(load(name)["schema"], n)
                self.assertEqual(PINS[n][0], name)

    def test_files_are_printable_ascii_without_integer_keys(self):
        # JSON.stringify keeps key order unless a key looks like an array index, and it writes
        # non-ASCII text as is. With printable ASCII, no integer-like key and integer numbers only,
        # JSON.stringify and json.dumps(separators=(",", ":"), ensure_ascii=False) give equal bytes.
        for name in schema_files():
            with self.subTest(file=name):
                keys, strings, numbers = [], [], []
                walk(load(name), keys, strings, numbers)
                for s in keys + strings:
                    self.assertTrue(all(0x20 <= ord(c) <= 0x7E for c in s), f"not printable ASCII: {s!r}")
                for k in keys:
                    self.assertIsNone(INT_KEY_RE.match(k), f"integer-like key: {k!r}")
                for x in numbers:
                    self.assertIsInstance(x, int, f"not an integer: {x!r}")

    def test_v5_groups_are_closed(self):
        s = load("schema-v5.json")
        self.assertEqual(s["ints"], [])
        self.assertEqual(s["via_keys"], [])
        self.assertEqual(s["via"], [])
        self.assertEqual(s["strings"], {})
        self.assertEqual(s["releases"], ["fo_version"])
        self.assertEqual(s["bools"], ["ok"])
        self.assertEqual(list(s["event_props"]), s["events"], "one event_props list per event, same order")
        grouped = set(s["enums"]) | set(s["bools"]) | set(s["releases"])
        for event, keys in s["event_props"].items():
            with self.subTest(event=event):
                self.assertEqual(len(keys), len(set(keys)), "no repeated key")
                for k in keys:
                    self.assertIn(k, grouped, f"{event}.{k} is in no closed group")
                for k in s["unscoped"]:
                    self.assertIn(k, keys, f"{event} lacks the stable key {k}")
                if event != "setup":
                    for k in ("platform", "python", "jev_backend", "vendors"):
                        self.assertNotIn(k, keys, f"{k} is a setup-only field")
        for k, values in s["enums"].items():
            with self.subTest(enum=k):
                self.assertTrue(values, f"enum {k} is empty")
                self.assertEqual(len(values), len(set(values)), f"enum {k} repeats a value")
                self.assertTrue(all(isinstance(v, str) for v in values))

    def test_versions_list_is_small_and_closed(self):
        v = load("versions.json")
        self.assertEqual(list(v), ["versions"])
        versions = v["versions"]
        self.assertIsInstance(versions, list)
        self.assertTrue(1 <= len(versions) <= 3, "collector/versions.json holds 1 to 3 versions")
        self.assertEqual(len(versions), len(set(versions)), "no duplicate version")
        for x in versions:
            self.assertIsInstance(x, str)
            self.assertRegex(x, VERSION_RE)
            self.assertNotEqual(x, "other")

    def test_stable_part_is_at_most_20(self):
        # host x fo_version (the listed versions plus "other") is the part of an event that can
        # stay the same for one user. The per-event cap of 20,000 counts on this being at most 20.
        hosts = load("schema-v5.json")["enums"]["host"]
        versions = load("versions.json")["versions"]
        self.assertLessEqual(len(hosts) * (len(versions) + 1), 20)


if __name__ == "__main__":
    unittest.main()
