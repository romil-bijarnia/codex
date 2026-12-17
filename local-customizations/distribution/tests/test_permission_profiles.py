"""Exercise the installed launcher contract without using any real home or account."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

LAUNCHER = Path(__file__).resolve().parents[1] / "bin/codex"


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.shared = self.home / ".codex"
        self.config = self.home / ".local/share/codex-plus-one/home/config.toml"
        package = self.shared / "packages/standalone/current"
        (package / "bin").mkdir(parents=True)
        (package / "bin/codex").touch()
        (package / "custom-build.json").write_text(json.dumps({"launcher_mode": "personal-harness"}))
        self.original = """# Keep this comment
model = "fixture"
sandbox_mode = "danger-full-access"
default_permissions = ':danger-full-access'  # user preference
[features]
goals = true
"""
        (self.shared / "config.toml").write_text(self.original)

    def cli(self, *argv, ok=True, stdin=""):
        result = subprocess.run([LAUNCHER, "permissions", *argv], cwd=self.home,
                                env=dict(HOME=str(self.home), PATH=os.environ["PATH"],
                                         PYTHONDONTWRITEBYTECODE="1"),
                                text=True, input=stdin, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0 if ok else 2, result.stderr)
        self.assertEqual((self.shared / "config.toml").read_text(), self.original)
        return result.stdout if ok else result.stderr

    def test_create_select_and_reopen_after_upgrade(self):
        self.cli("create", "audit", "--description", "My read-only setup")
        self.cli("create", "docs", "--base", "workspace", "--deny", "private files",
                 "--network", "on")
        data = tomllib.loads(self.config.read_text())
        self.assertEqual(data["default_permissions"], ":danger-full-access")
        self.assertEqual(data["permissions"]["audit"], {
            "extends": ":read-only", "network": {"enabled": False},
            "description": "My read-only setup"})
        self.assertEqual(data["permissions"]["docs"], {
            "extends": ":workspace", "network": {"enabled": True},
            "filesystem": {str(self.home / "private files"): "deny"}})
        self.cli("default", "audit")
        self.assertIn('default_permissions = "audit"  # user preference', self.config.read_text())
        self.assertIn("audit  My read-only setup", self.cli("list"))
        self.assertEqual(tomllib.loads(self.config.read_text())["features"], {"goals": True})
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.cli("default", ":danger-full-access")
        self.assertEqual(tomllib.loads(self.config.read_text()), data)

    def test_builtin_default_then_show_custom_definition(self):
        self.cli("default", ":read-only")
        self.assertIn("Default: :read-only", self.cli())
        self.assertNotIn("permissions", tomllib.loads(self.config.read_text()))
        self.cli("create", "docs")
        self.assertEqual(json.loads(self.cli("show", "docs")),
                         {"extends": ":read-only", "network": {"enabled": False}})
        self.cli("show", "missing", ok=False)

    def test_invalid_edits_do_not_write(self):
        self.cli("create", "docs")
        before = self.config.read_bytes()
        for argv in (["create", "docs"], ["create", "el2"], ["create", ":workspace"],
                     ["create", "foo.bar"], ["create", "bad", "--write", "a", "--deny", "./a"],
                     ["create", "bad", "--write", "*"], ["default", "nonexistent"]):
            with self.subTest(argv=argv):
                self.cli(*argv, ok=False)
                self.assertEqual(self.config.read_bytes(), before)

    def test_new_setup_and_quoted_paths(self):
        self.original = 'model = "fixture"\n'
        (self.shared / "config.toml").write_text(self.original)
        self.cli("create", "preview", ok=False)
        self.cli("create", "preview", "--default", "--write", 'work "here"', "--read", "notes")
        data = tomllib.loads(self.config.read_text())
        self.assertEqual(data["default_permissions"], "preview")
        self.assertEqual(data["permissions"]["preview"]["filesystem"],
                         {str(self.home / 'work "here"'): "write", str(self.home / "notes"): "read"})

    def test_multiline_comment_like_selector_is_not_changed(self):
        self.original = """instructions = '''
default_permissions = "example"
'''
default_permissions = ":workspace"
"""
        (self.shared / "config.toml").write_text(self.original)
        self.cli("create", "docs", "--default")
        data = tomllib.loads(self.config.read_text())
        self.assertEqual(data["default_permissions"], "docs")
        self.assertEqual(data["instructions"], tomllib.loads(self.original)["instructions"])


    def test_guided_profile_and_el2_are_selectable(self):
        marker = self.config.parent / "state/owner-el2-selection/default.json"
        marker.parent.mkdir(parents=True)
        marker.write_text('{"enabled":true}')
        self.assertIn("EL2 Control", self.cli("list"))
        self.assertEqual(json.loads(self.cli("show", "el2"))["selector"], "/permissions el2")
        self.cli("add", stdin="docs\nWorkspace docs\nworkspace\noff\n\n\nprivate\n\ny\n")
        self.assertEqual(json.loads(self.cli("show", "docs"))["filesystem"],
                         {str(self.home / "private"): "deny"})
        self.cli("default", "docs")
        self.assertIn("Default: docs", self.cli())
        self.cli("default", "el2")
        self.assertIn("Default: el2", self.cli())
        self.assertEqual(marker.read_text(), '{"enabled":true}')

    def test_guided_cancel_is_read_only(self):
        self.cli("list")
        before = self.config.read_bytes()
        self.cli("add", stdin="draft\n\n\n\n\n\n\nn\n")
        self.assertEqual(self.config.read_bytes(), before)

    def test_install_export_replace_and_remove_are_atomic(self):
        source = self.home / "team.toml"
        text = """[permissions.editor]
extends = "review"
description = "Docs only"
[permissions.editor.filesystem]
":workspace_roots" = "write"
[permissions.review]
extends = ":read-only"
[permissions.review.network]
enabled = false
"""
        source.write_text(text)
        self.cli("list")
        initial = self.config.read_bytes()
        self.cli("install", str(source), "--check")
        self.assertEqual(self.config.read_bytes(), initial)
        self.cli("install", str(source))
        self.assertEqual(tomllib.loads(self.cli("export", "editor")), tomllib.loads(text))
        before = self.config.read_bytes()
        self.cli("remove", "review", ok=False)
        self.cli("install", "-", stdin=text, ok=False)
        self.assertEqual(self.config.read_bytes(), before)
        self.cli("install", "-", "--replace", stdin=text.replace("Docs only", "Docs"))
        self.assertEqual(json.loads(self.cli("show", "editor"))["description"], "Docs")
        self.cli("default", "editor")
        self.cli("remove", "editor", ok=False)
        self.cli("default", ":read-only")
        self.cli("remove", "editor", "review")
        self.assertNotIn("permissions", tomllib.loads(self.config.read_text()))
        self.assertIn("# Keep this comment", self.config.read_text())

    def test_install_into_empty_config_and_repeat_without_drift(self):
        self.original = 'model = "fixture"\n'
        (self.shared / "config.toml").write_text(self.original)
        text = '[permissions.review]\nextends = ":read-only"\n'
        self.cli("install", "-", "--default", "other", stdin=text, ok=False)
        self.cli("install", "-", "--default", "review", stdin=text)
        saved = self.config.read_bytes()
        self.cli("install", "-", "--replace", stdin=text)
        self.assertEqual(self.config.read_bytes(), saved)
        self.assertIn("Default: review", self.cli())

    def test_no_implicit_host_activation(self):
        self.cli("list")
        original = self.config.read_bytes()
        self.cli("default", "el2", ok=False)
        self.cli("export", "el2", ok=False)
        self.cli("export", ":workspace", ok=False)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertFalse((self.config.parent / "state/owner-el2-selection/default.json").exists())

    def test_bad_bundles_never_modify_config(self):
        self.cli("create", "keeper")
        before = self.config.read_bytes()
        for invalid in (
            '[permissions.el2]\nextends = ":workspace"',
            '[permissions.bad]\nextends = "missing"',
            '[permissions.a]\nextends = "b"\n[permissions.b]\nextends = "a"',
            '[permissions.bad]\nextends = ":danger-full-access"',
            '[permissions.bad]\nextends = ":workspace"\ncommand = "run"',
            '[permissions.bad.network]\nenabled = "yes"',
            '[permissions.bad.filesystem]\n":unknown" = "deny"',
            '[permissions.bad.filesystem]\n"relative" = "read"',
            '[permissions.bad.filesystem]\n"/tmp" = "all"',
            '[permissions.keeper]\nextends = ":read-only"',
            '[features]\nother = true',
        ):
            with self.subTest(invalid=invalid):
                self.cli("install", "-", stdin='[permissions.good]\nextends = ":read-only"\n'+invalid, ok=False)
                self.assertEqual(self.config.read_bytes(), before)

    def test_dependent_profiles_and_manual_edits(self):
        self.cli("create", "base")
        self.cli("create", "child", "--base", "base", "--write", "folder")
        self.cli("remove", "base", ok=False)
        self.config.write_text(self.config.read_text().replace("[permissions.child]", "[permissions.child] # manual note"))
        before = self.config.read_bytes()
        self.cli("remove", "child", ok=False)
        self.assertEqual(self.config.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
