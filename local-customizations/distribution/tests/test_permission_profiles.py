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

    def cli(self, *argv, ok=True):
        result = subprocess.run([LAUNCHER, "permissions", *argv], cwd=self.home,
                                env=dict(HOME=str(self.home), PATH=os.environ["PATH"],
                                         PYTHONDONTWRITEBYTECODE="1"),
                                text=True, capture_output=True, timeout=10)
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


if __name__ == "__main__":
    unittest.main()
