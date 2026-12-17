"""fo_refresh.update_tool: each CLI is updated by the tool that installed it."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from helpers import SCRIPTS  # noqa: F401  (puts the scripts folder on sys.path)

import fo_refresh


def make_exe(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)


class CodexUpdate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []

    def fake_run(self, cmd, timeout):
        self.calls.append(cmd)
        return 0, "done"

    def link(self, target: str) -> str:
        """A bin/codex symlink to target, as Homebrew and the app bundle make it."""
        link = os.path.join(self.tmp.name, "bin", "codex")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(target, link)
        return link

    def test_homebrew_cask_codex_is_upgraded_with_brew(self):
        # `codex update` cannot find a cask install ("Could not detect the Codex installation
        # method"), so the cask is upgraded by the brew of the same prefix.
        prefix = os.path.realpath(self.tmp.name)  # on macOS /var is a link to /private/var
        make_exe(os.path.join(prefix, "Caskroom", "codex", "0.178.0", "bin", "codex"))
        make_exe(os.path.join(prefix, "bin", "brew"))
        path = self.link(os.path.join(prefix, "Caskroom", "codex", "0.178.0", "bin", "codex"))
        with mock.patch.object(fo_refresh, "run", self.fake_run):
            out = fo_refresh.update_tool("codex", path)
        self.assertEqual(self.calls, [[os.path.join(prefix, "bin", "brew"), "upgrade", "--cask", "codex"]])
        self.assertEqual(out, "ok: done")

    def test_homebrew_cask_codex_without_brew_is_not_run(self):
        prefix = self.tmp.name
        make_exe(os.path.join(prefix, "Caskroom", "codex", "0.178.0", "bin", "codex"))
        path = self.link(os.path.join(prefix, "Caskroom", "codex", "0.178.0", "bin", "codex"))
        with mock.patch.object(fo_refresh, "run", self.fake_run), \
                mock.patch.object(fo_refresh.shutil, "which", return_value=None):
            out = fo_refresh.update_tool("codex", path)
        self.assertEqual(self.calls, [])
        self.assertEqual(out, "managed by Homebrew: brew not found")

    def test_app_bundle_codex_is_not_run(self):
        target = os.path.join(self.tmp.name, "ChatGPT.app", "Contents", "Resources", "codex-cli", "bin", "codex")
        make_exe(target)
        with mock.patch.object(fo_refresh, "run", self.fake_run):
            out = fo_refresh.update_tool("codex", self.link(target))
        self.assertEqual(self.calls, [])
        self.assertEqual(out, "managed by its app bundle")

    def test_other_codex_runs_its_own_update(self):
        target = os.path.join(self.tmp.name, "lib", "node_modules", "@openai", "codex", "bin", "codex")
        make_exe(target)
        path = self.link(target)
        with mock.patch.object(fo_refresh, "run", self.fake_run):
            fo_refresh.update_tool("codex", path)
        self.assertEqual(self.calls, [[path, "update"]])


if __name__ == "__main__":
    unittest.main()
