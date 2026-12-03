"""The Claude Code plugin options (the /plugin menu) and the SessionStart hook that bridges them.

The options live only in the environment of the Claude Code session that received them: the hook
(hooks/session_env.py) copies CLAUDE_PLUGIN_OPTION_<KEY> into CLAUDE_ENV_FILE as FO_PLUGIN_*, and
fo_policy.resolve reads FO_PLUGIN_* with the validators of the config keys. These tests check the
manifest against fo_policy, the hook script, the real hook command line (no python3 on PATH, a
plugin root with a space), the order of the layers, the "not set" spellings, the number grammar,
that a bad value stops a command as a bad FO_PROFILE does, the setup summary, and that nothing new
is sent. No test calls a vendor CLI or starts a Claude Code session.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from helpers import FO, ROOT, Isolated, clean_env, read_json, read_text, run_fo
from test_policy import CONFIG, RUN, LedgerBase, ReviewBox, events, run_dbg
from test_policy_review2 import ANSWER, SETUP, home_tree

import fo_policy

MANIFEST = os.path.join(ROOT, ".claude-plugin", "plugin.json")
HOOKS = os.path.join(ROOT, "hooks", "hooks.json")
SCRIPT = os.path.join(ROOT, "hooks", "session_env.py")
OPTION = {key: "CLAUDE_PLUGIN_OPTION_" + key.upper() for key in fo_policy.PLUGIN_ENV}
ALL_PLUGIN = {"FO_PLUGIN_PROFILE": "fast", "FO_PLUGIN_MAX_ROUNDS": "12", "FO_PLUGIN_FIX_FLOOR": "low"}


def hook_command() -> str:
    return read_json(HOOKS)["hooks"]["SessionStart"][0]["hooks"][0]["command"]


def env_lines(profile="", max_rounds="", fix_floor="") -> str:
    return (f"export FO_PLUGIN_PROFILE='{profile}'\nexport FO_PLUGIN_MAX_ROUNDS='{max_rounds}'\n"
            f"export FO_PLUGIN_FIX_FLOOR='{fix_floor}'\n")


class Box:
    """A temp folder with a plugin root that has a space in its path, an env file and two PATHs."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.root = os.path.join(base, "plugin root")
        shutil.copytree(os.path.join(ROOT, "hooks"), os.path.join(self.root, "hooks"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.env_file = os.path.join(base, "session env", "sessionstart-hook-0.sh")
        os.makedirs(os.path.dirname(self.env_file))
        self.bin = os.path.join(base, "bin")  # python3 here is this test's interpreter
        self.empty = os.path.join(base, "empty")  # no python3, no other program
        os.makedirs(self.bin)
        os.makedirs(self.empty)
        with open(os.path.join(self.bin, "python3"), "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        os.chmod(os.path.join(self.bin, "python3"), 0o755)
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()

    def script(self, env: dict) -> subprocess.CompletedProcess:
        """hooks/session_env.py alone, with exactly `env` (plus PATH)."""
        return subprocess.run([sys.executable, "-I", os.path.join(self.root, "hooks", "session_env.py")],
                              capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", **env}, timeout=30)

    def hook(self, options: dict, path=None, inline=True, env_file=True) -> subprocess.CompletedProcess:
        """The command line of hooks/hooks.json as Claude Code runs it (sh -c, shell form). inline: the
        placeholder replaced in the text first; else the shell expands the exported variable."""
        cmd = hook_command()
        if inline:
            cmd = cmd.replace("${CLAUDE_PLUGIN_ROOT}", self.root)
        env = {"PATH": path or self.bin, "CLAUDE_PLUGIN_ROOT": self.root, **options}
        if env_file:
            env["CLAUDE_ENV_FILE"] = self.env_file
        return subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, env=env, timeout=30,
                              input='{"hook_event_name": "SessionStart", "source": "startup"}')

    def written(self) -> str:
        return read_text(self.env_file) if os.path.exists(self.env_file) else ""


# ---------- the manifest and the hook file ----------

class Manifest(unittest.TestCase):
    def test_options_equal_the_policy_lists(self):
        cfg = read_json(MANIFEST)["userConfig"]
        self.assertEqual(set(cfg), set(fo_policy.PLUGIN_ENV))
        profile, rounds, floor = cfg["profile"], cfg["max_rounds"], cfg["fix_floor"]
        self.assertEqual(profile["options"], [fo_policy.PLUGIN_UNSET["profile"], *fo_policy.PROFILES_ORDER])
        self.assertEqual(sorted(fo_policy.PROFILES_ORDER), sorted(fo_policy.PROFILES))
        self.assertEqual(floor["options"], [fo_policy.PLUGIN_UNSET["fix_floor"], *fo_policy.SEVERITIES])
        for opt in (profile, floor):
            self.assertEqual((opt["type"], opt["default"]), ("string", opt["options"][0]))
        self.assertEqual((rounds["type"], rounds["min"], rounds["max"]), ("number", 1, fo_policy.MAX_ROUNDS_LIMIT))
        self.assertNotIn("default", rounds)
        allowed = {"type", "title", "description", "default", "required", "options", "min", "max"}
        for key, opt in cfg.items():
            with self.subTest(key=key):
                self.assertLessEqual(set(opt), allowed)
                self.assertFalse(opt.get("required", False))
                self.assertFalse(opt.get("sensitive", False))
                self.assertIn("Applies from the next session.", opt["description"])
        self.assertIn('"from config": the profile comes from FO_PROFILE or fo.py config', profile["description"])
        self.assertIn('"from profile": the floor comes from the config, then the profile', floor["description"])

    def test_only_the_claude_manifest_has_options(self):
        for rel in (".codex-plugin/plugin.json", ".antigravity-plugin/plugin.json", ".claude-plugin/marketplace.json"):
            with self.subTest(rel=rel):
                self.assertNotIn("userConfig", read_text(os.path.join(ROOT, rel)))
        self.assertNotIn("hooks", read_json(MANIFEST))  # hooks/hooks.json loads by default; no second copy

    def test_hook_file(self):
        data = read_json(HOOKS)
        self.assertEqual(list(data["hooks"]), ["SessionStart"])
        groups = data["hooks"]["SessionStart"]
        self.assertEqual(len(groups), 1)
        self.assertNotIn("matcher", groups[0])  # every source: startup, resume, clear, compact, fork
        (hook,) = groups[0]["hooks"]
        self.assertEqual(hook["type"], "command")
        self.assertEqual(hook["timeout"], 5)  # seconds
        self.assertNotIn("args", hook)  # shell form: quiet also when python3 is missing
        self.assertNotIn("async", hook)
        self.assertIn('"${CLAUDE_PLUGIN_ROOT}/hooks/session_env.py"', hook["command"])
        self.assertNotIn("user_config", hook["command"])
        self.assertTrue(hook["command"].endswith("; exit 0"))
        self.assertTrue(os.path.isfile(SCRIPT))

    def test_script_names_equal_the_policy_names(self):
        tree = ast.parse(read_text(SCRIPT))
        imports = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imports |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertEqual(imports, {"os", "re", "sys"})  # nothing from the skill, no network
        options = next(n for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "OPTIONS")
        pairs = [tuple(e.value for e in t.elts) for t in options.value.elts]
        self.assertEqual(pairs, [(fo_policy.PLUGIN_ENV[k], OPTION[k]) for k in ("profile", "max_rounds", "fix_floor")])

    def test_claude_plugin_validate(self):
        exe = os.path.expanduser("~/.local/bin/claude")
        exe = exe if os.path.isfile(exe) else shutil.which("claude")
        if not exe:
            self.skipTest("claude is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            env = clean_env(tmp, PATH=f"{os.path.dirname(exe)}:/usr/bin:/bin")
            p = subprocess.run([exe, "plugin", "validate", "--strict", ROOT], capture_output=True, text=True,
                               env=env, cwd=tmp, timeout=180)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Validation passed", p.stdout + p.stderr)


# ---------- the hook script ----------

class HookScript(unittest.TestCase):
    def test_valid_values(self):
        with Box() as box:
            p = box.script({"CLAUDE_ENV_FILE": box.env_file, OPTION["profile"]: "cheap",
                            OPTION["max_rounds"]: "12", OPTION["fix_floor"]: "from profile"})
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
            self.assertEqual(box.written(), env_lines("cheap", "12", "from profile"))

    def test_each_variable_invalid_empty_or_absent(self):
        bad = ["cheap'; touch x; '", "cheap\n", "a$(id)", "a`id`", "frée", "x" * 41, "a\tb", "a;b", "a\"b",
               "a/b", "", "   ", None]
        for key in ("profile", "max_rounds", "fix_floor"):
            for value in bad:
                with self.subTest(key=key, value=value), Box() as box:
                    env = {"CLAUDE_ENV_FILE": box.env_file, OPTION["profile"]: "fast", OPTION["max_rounds"]: "7",
                           OPTION["fix_floor"]: "high"}
                    if value is None:
                        del env[OPTION[key]]
                    else:
                        env[OPTION[key]] = value
                    p = box.script(env)
                    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
                    good = {"profile": "fast", "max_rounds": "7", "fix_floor": "high", key: ""}
                    self.assertEqual(box.written(), env_lines(**good))

    def test_forty_characters_pass_and_nothing_is_interpreted(self):
        with Box() as box:
            box.script({"CLAUDE_ENV_FILE": box.env_file, OPTION["profile"]: "y" * 40,
                        OPTION["max_rounds"]: "6.0", OPTION["fix_floor"]: " high "})
            self.assertEqual(box.written(), env_lines("y" * 40, "6.0", " high "))

    def test_appends_three_lines_each_start_and_the_last_wins(self):
        with Box() as box:
            with open(box.env_file, "w", encoding="utf-8") as f:
                f.write("export OTHER_HOOK=1\n")
            box.script({"CLAUDE_ENV_FILE": box.env_file, OPTION["profile"]: "cheap", OPTION["max_rounds"]: "12"})
            box.script({"CLAUDE_ENV_FILE": box.env_file, OPTION["fix_floor"]: "low"})
            self.assertEqual(box.written(), "export OTHER_HOOK=1\n" + env_lines("cheap", "12") + env_lines(fix_floor="low"))
            p = subprocess.run(["/bin/sh", "-c", '. "$1"; printf "%s|%s|%s|%s" "$OTHER_HOOK" "$FO_PLUGIN_PROFILE" '
                                '"$FO_PLUGIN_MAX_ROUNDS" "$FO_PLUGIN_FIX_FLOOR"', "sh", box.env_file],
                               capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=30)
            self.assertEqual(p.stdout, "1|||low")

    def test_no_env_file_or_an_unwritable_one(self):
        with Box() as box:
            not_a_dir = os.path.join(box.tmp.name, "a file")
            with open(not_a_dir, "w", encoding="utf-8") as f:
                f.write("x")
            for env_file in (None, "", os.path.join(not_a_dir, "env.sh"), box.tmp.name):
                with self.subTest(env_file=env_file):
                    env = {OPTION["profile"]: "cheap"}
                    if env_file is not None:
                        env["CLAUDE_ENV_FILE"] = env_file
                    p = box.script(env)
                    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
            self.assertEqual(read_text(not_a_dir), "x")


# ---------- the real hook command line ----------

class HookCommand(unittest.TestCase):
    OPTIONS = {OPTION["profile"]: "cheap", OPTION["max_rounds"]: "12", OPTION["fix_floor"]: "low"}

    def test_root_with_a_space(self):
        for inline in (True, False):
            with self.subTest(inline=inline), Box() as box:
                self.assertIn(" ", box.root)
                p = box.hook(self.OPTIONS, inline=inline)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
                self.assertEqual(box.written(), env_lines("cheap", "12", "low"))

    def test_no_python3_on_path(self):
        with Box() as box:
            p = box.hook(self.OPTIONS, path=box.empty)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
            self.assertFalse(os.path.exists(box.env_file))

    def test_a_failing_script_is_quiet(self):
        with Box() as box:
            with open(os.path.join(box.root, "hooks", "session_env.py"), "w", encoding="utf-8") as f:
                f.write("import sys\nprint('out')\nprint('err', file=sys.stderr)\nraise SystemExit(3)\n")
            p = box.hook(self.OPTIONS)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
            p = box.hook(self.OPTIONS, env_file=False)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def test_the_session_sees_the_options(self):
        """The hook writes the env file; a Bash command of the session runs it first, then fo.py."""
        with Box() as box, Isolated() as iso:
            self.assertEqual(box.hook(self.OPTIONS).returncode, 0)
            env = clean_env(iso.home, DO_NOT_TRACK="1", PATH=f"{box.bin}:/usr/bin:/bin")
            p = subprocess.run(["/bin/sh", "-c", '. "$1"; python3 -I "$2" policy --json', "sh", box.env_file, FO],
                               capture_output=True, text=True, cwd=iso.home, env=env, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            pol = json.loads(p.stdout)
            self.assertEqual((pol["profile"], pol["source"]), ("cheap", fo_policy.PLUGIN_SOURCE))
            self.assertEqual((pol["max_rounds"], pol["max_rounds_source"]), (12, fo_policy.PLUGIN_SOURCE))
            self.assertEqual((pol["fix_floor"], pol["fix_floor_source"]), ("low", fo_policy.PLUGIN_SOURCE))


# ---------- fo_policy.resolve ----------

def cfg_with(**policy) -> dict:
    return {"policy": policy} if policy else {}


class ResolveOrder(unittest.TestCase):
    def test_profile_order(self):
        env = {"FO_PROFILE": "fast", "FO_PLUGIN_PROFILE": "cheap"}
        cfg = cfg_with(profile="fast")
        self.assertEqual(fo_policy.resolve(cfg, env, "frontier")["source"], "flag")
        self.assertEqual(fo_policy.resolve(cfg, env)["source"], "env")
        p = fo_policy.resolve(cfg, {"FO_PLUGIN_PROFILE": "cheap"})
        self.assertEqual((p["profile"], p["source"]), ("cheap", fo_policy.PLUGIN_SOURCE))
        p = fo_policy.resolve(cfg, {})
        self.assertEqual((p["profile"], p["source"]), ("fast", "config"))
        p = fo_policy.resolve({}, {})
        self.assertEqual((p["profile"], p["source"]), ("frontier", "default"))

    def test_max_rounds_and_fix_floor_order(self):
        cases = (("max_rounds", "FO_PLUGIN_MAX_ROUNDS", "12", 12, 4, 3),
                 ("fix_floor", "FO_PLUGIN_FIX_FLOOR", "low", "low", "blocker", "high"))
        for key, name, raw, plug, conf, cheap_default in cases:
            with self.subTest(key=key):
                both = cfg_with(profile="cheap", **{key: conf})
                p = fo_policy.resolve(both, {name: raw}, "fast")  # a flag sets the profile, never the knob
                self.assertEqual((p[key], p[key + "_source"]), (plug, fo_policy.PLUGIN_SOURCE))
                p = fo_policy.resolve(both, {})
                self.assertEqual((p[key], p[key + "_source"]), (conf, "config"))
                p = fo_policy.resolve(cfg_with(profile="cheap"), {})
                self.assertEqual((p[key], p[key + "_source"]), (cheap_default, "profile"))
                # the default of the profile in effect: a plugin profile counts
                p = fo_policy.resolve(cfg_with(profile="frontier"), {"FO_PLUGIN_PROFILE": "cheap"})
                self.assertEqual((p[key], p[key + "_source"]), (cheap_default, "profile"))

    def test_last_round_floor_uses_the_plugin_floor(self):
        p = fo_policy.resolve({}, {"FO_PLUGIN_FIX_FLOOR": "blocker"})
        self.assertEqual((p["fix_floor"], p["last_round_floor"]), ("blocker", "blocker"))

    def test_not_set_spellings(self):
        cfg = cfg_with(profile="fast", max_rounds=4, fix_floor="blocker")
        for value in (None, "", "   ", "\t"):
            for key, name in fo_policy.PLUGIN_ENV.items():
                with self.subTest(key=key, value=value):
                    env = {} if value is None else {name: value}
                    p = fo_policy.resolve(cfg, env)
                    self.assertEqual(p["source" if key == "profile" else key + "_source"], "config")
        for key, word in fo_policy.PLUGIN_UNSET.items():
            for value in (word, f" {word} "):
                with self.subTest(key=key, value=value):
                    p = fo_policy.resolve(cfg, {fo_policy.PLUGIN_ENV[key]: value})
                    self.assertEqual(p["source" if key == "profile" else key + "_source"], "config")
        # the "nothing" word of one option is not a value of another
        for name, value in (("FO_PLUGIN_FIX_FLOOR", "from config"), ("FO_PLUGIN_PROFILE", "from profile"),
                            ("FO_PLUGIN_MAX_ROUNDS", "from config")):
            with self.subTest(name=name):
                with self.assertRaises(fo_policy.PolicyError):
                    fo_policy.resolve(cfg, {name: value})

    def test_number_grammar(self):
        good = {"6": 6, "6.0": 6, "06": 6, "6.000000": 6, "1": 1, "50": 50, "50.0": 50, " 7 ": 7}
        for raw, want in good.items():
            with self.subTest(raw=raw):
                p = fo_policy.resolve({}, {"FO_PLUGIN_MAX_ROUNDS": raw})
                self.assertEqual(p["max_rounds"], want)
                self.assertIs(type(p["max_rounds"]), int)
        bad = ("6.5", "6.0000000000000001", "6.0000000", "51", "0", "00", "0.0", "-1", "+6", "6.", ".0", "1e1",
               "100", "6 0", "six", "٦", "６", "6,0", "0x6", "true")
        for raw in bad:
            with self.subTest(raw=raw):
                with self.assertRaises(fo_policy.PolicyError) as ctx:
                    fo_policy.resolve({}, {"FO_PLUGIN_MAX_ROUNDS": raw})
                self.assertIn("FO_PLUGIN_MAX_ROUNDS must be a whole number from 1 to 50", str(ctx.exception))
                self.assertIn("/plugin", str(ctx.exception))

    def test_bad_values_use_the_config_validators(self):
        for name, raw in (("FO_PLUGIN_PROFILE", "Cheap"), ("FO_PLUGIN_PROFILE", "gold"),
                          ("FO_PLUGIN_FIX_FLOOR", "HIGH"), ("FO_PLUGIN_FIX_FLOOR", "critical")):
            with self.subTest(name=name, raw=raw):
                with self.assertRaises(fo_policy.PolicyError) as ctx:
                    fo_policy.resolve({}, {name: raw})
                self.assertTrue(str(ctx.exception).startswith(f"{name} must be "), str(ctx.exception))

    def test_a_bad_plugin_profile_is_masked_like_a_bad_fo_profile(self):
        """Mirror: a bad FO_PROFILE is no error under a flag; a bad plugin profile is no error under a
        flag or a valid FO_PROFILE. The cap and the floor have no higher layer: always an error."""
        bad = {"FO_PLUGIN_PROFILE": "gold"}
        self.assertEqual(fo_policy.resolve({}, bad, "cheap")["profile"], "cheap")
        self.assertEqual(fo_policy.resolve({}, {**bad, "FO_PROFILE": "fast"})["profile"], "fast")
        with self.assertRaises(fo_policy.PolicyError):
            fo_policy.resolve({}, {**bad, "FO_PROFILE": " "})
        for name in ("FO_PLUGIN_MAX_ROUNDS", "FO_PLUGIN_FIX_FLOOR"):
            with self.subTest(name=name):
                with self.assertRaises(fo_policy.PolicyError):
                    fo_policy.resolve(cfg_with(max_rounds=3), {name: "gold", "FO_PROFILE": "fast"}, "cheap")

    def test_text_forms_name_the_source(self):
        p = fo_policy.resolve({}, ALL_PLUGIN)
        self.assertEqual(fo_policy.summary_line(p), "policy: profile fast (plugin option), max rounds 12 "
                                                    "(plugin option), fix floor low (plugin option)")
        text = fo_policy.render_policy(p)
        for line in ("policy: profile fast (from plugin option)", "  max rounds: 12 (plugin option)",
                     "  fix floor: low (plugin option); on the last round: high"):
            self.assertIn(line, text.splitlines())
        self.assertTrue(fo_policy.route_line(p).startswith("policy: profile fast (plugin option); "))
        triage = fo_policy.render_triage(fo_policy.triage([], p, 2))
        self.assertIn("profile fast (plugin option), fix floor low", triage)


# ---------- the commands ----------

class Commands(LedgerBase):
    def untouched(self, home, argv, env, code=1):
        before = home_tree(home)
        p = run_dbg(home, *argv, env=env)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertEqual(events(p.stderr), [], argv)
        self.assertEqual(home_tree(home), before, argv)
        return p

    def test_a_bad_plugin_value_stops_every_command_like_a_bad_fo_profile(self):
        with Isolated() as iso:
            self.new_run(iso.home)
            self.round(iso.home, 1)
            with open(os.path.join(iso.home, "a.md"), "w", encoding="utf-8") as f:
                f.write(ANSWER)
            argvs = (["route", "--demo"], ["route", "--check"], ["policy"], ["policy", "--json"], ["triage", "a.md"],
                     ["lessons", "rounds"], ["lessons", "run-round", RUN, "--round", "2", "--reviewer", "codex",
                                             "--verdict", "approve", "--cause", "fix_regression"], list(SETUP))
            for argv in argvs:
                typo = self.untouched(iso.home, argv, {"FO_PROFILE": "typo"})
                for name in fo_policy.PLUGIN_ENV.values():
                    with self.subTest(argv=argv, name=name):
                        p = self.untouched(iso.home, argv, {name: "typo"})
                        self.assertEqual(p.stdout, typo.stdout)
                        self.assertIn(f"config error: {name} must be ", p.stderr)
                        self.assertEqual(p.stderr.splitlines()[-1].split(":")[0], typo.stderr.splitlines()[-1].split(":")[0])
        with ReviewBox(FO_TELEMETRY_DEBUG="1", FO_PLUGIN_MAX_ROUNDS="0") as box:
            p = box.run("--reviewers", "codex:m1", "--prompt", "x")
            self.assertEqual((p.returncode, events(p.stderr), box.ran()), (1, [], False))
            self.assertIn("FO_PLUGIN_MAX_ROUNDS must be", p.stderr)

    def test_doctor_with_a_bad_plugin_value(self):
        with Isolated() as iso:
            p = run_dbg(iso.home, "doctor", env={"FO_PLUGIN_FIX_FLOOR": "typo"})
            self.assertEqual((p.returncode, events(p.stderr)), (1, []))
            self.assertTrue(p.stdout.startswith("FAIL policy: FO_PLUGIN_FIX_FLOOR must be"), p.stdout)

    def test_installer_stops_before_any_work(self):
        with Isolated() as iso:
            p = self.untouched(iso.home, ["install"], {"FO_PLUGIN_MAX_ROUNDS": "99"})
            self.assertIn("config error: FO_PLUGIN_MAX_ROUNDS must be", p.stderr)

    def test_the_plugin_cap_is_the_cap_of_run_round(self):
        with Isolated() as iso:
            cap = {"FO_PLUGIN_MAX_ROUNDS": "3"}
            self.new_run(iso.home)
            for n in (1, 2, 3):
                self.round(iso.home, n, env=cap)
            argv = ["lessons", "run-round", RUN, "--round", "4", "--reviewer", "codex", "--verdict", "approve",
                    "--cause", "final_approve"]
            p = self.untouched(iso.home, argv, cap)
            self.assertTrue(p.stderr.startswith("STOP: round 4 is above the round cap 3 (profile frontier)."), p.stderr)
            p = run_dbg(iso.home, *argv)  # without the session's option: the profile cap 6
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_policy_json_is_one_document(self):
        with Isolated() as iso:
            p = run_dbg(iso.home, "policy", "--json", env=ALL_PLUGIN)
            self.assertEqual(p.returncode, 0, p.stderr)
            pol = json.loads(p.stdout)
            self.assertEqual([pol[k] for k in ("source", "max_rounds_source", "fix_floor_source")],
                             [fo_policy.PLUGIN_SOURCE] * 3)
            self.assertEqual(events(p.stderr), [])

    def test_doctor_and_route_name_the_source(self):
        with Isolated() as iso:
            p = run_dbg(iso.home, "doctor", env=ALL_PLUGIN)
            self.assertIn("ok   policy profile fast (plugin option): max rounds 12, fix floor low, review timeout 900 s",
                          p.stdout.splitlines())
            p = run_dbg(iso.home, "route", "--demo", env=ALL_PLUGIN)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(p.stdout.splitlines()[-1].startswith("policy: profile fast (plugin option); "), p.stdout)

    def test_setup_on_a_configured_install_with_every_option(self):
        """E5: the summary formatter knows the new source; setup exits 0 after it writes the config."""
        with Isolated() as iso:
            self.assertEqual(run_fo(iso.home, *SETUP).returncode, 0)
            p = run_fo(iso.home, "setup", "--non-interactive", env_extra=ALL_PLUGIN)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("policy: profile fast (plugin option), max rounds 12 (plugin option), "
                          "fix floor low (plugin option)", p.stdout.splitlines())
            self.assertNotIn("note: later commands", p.stdout)
            p = run_fo(iso.home, "setup", "--non-interactive", "--profile", "cheap", "--max-rounds", "3",
                       "--fix-floor", "high", env_extra=ALL_PLUGIN)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(read_json(os.path.join(iso.home, CONFIG))["policy"],
                             {"profile": "cheap", "max_rounds": 3, "fix_floor": "high"})
            lines = p.stdout.splitlines()
            i = lines.index("policy: profile cheap (flag), max rounds 12 (plugin option), fix floor low (plugin option)")
            self.assertEqual(lines[i + 1], "note: later commands use profile fast (from plugin option), "
                                           "which wins over the config")

    def test_setup_with_a_bad_plugin_value_changes_nothing(self):
        with Isolated() as iso:
            self.assertEqual(run_fo(iso.home, *SETUP).returncode, 0)
            for name in fo_policy.PLUGIN_ENV.values():
                with self.subTest(name=name):
                    self.untouched(iso.home, ["setup", "--non-interactive", "--max-rounds", "4"], {name: "typo"})
            for name in ("FO_PLUGIN_MAX_ROUNDS", "FO_PLUGIN_FIX_FLOOR"):  # no flag sets them: always an error
                with self.subTest(name=name):
                    self.untouched(iso.home, ["setup", "--non-interactive", "--profile", "cheap", "--max-rounds", "4"],
                                   {name: "typo"})
            # As for a bad FO_PROFILE: --profile wins over a bad plugin profile, and the note says so.
            p = run_fo(iso.home, "setup", "--non-interactive", "--profile", "cheap",
                       env_extra={"FO_PLUGIN_PROFILE": "typo"})
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("note: later commands stop with a config error: FO_PLUGIN_PROFILE must be", p.stdout)

    def test_setup_flag_with_a_bad_fo_profile_reports_after_the_write(self):
        """--profile wins over a bad FO_PROFILE in setup (as before); the note after the write is no error."""
        with Isolated() as iso:
            p = run_fo(iso.home, *SETUP, "--profile", "cheap", env_extra={"FO_PROFILE": "typo"})
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("note: later commands stop with a config error: FO_PROFILE must be", p.stdout)

    def test_installer_warns_about_a_plugin_profile(self):
        src = read_text(os.path.join(ROOT, "skills", "frontier-orchestration", "scripts", "fo_install.py"))
        self.assertIn('os.environ.get("FO_PLUGIN_PROFILE", "").strip() not in ("", fo_policy.PLUGIN_UNSET["profile"])',
                      src)


if __name__ == "__main__":
    unittest.main()
