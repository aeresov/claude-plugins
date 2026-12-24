# SPDX-License-Identifier: AGPL-3.0-only
"""check-version-bump.py on real git repositories: a change that reaches users needs a higher version."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check-version-bump.py"


class VersionBump(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git("init", "-q", "-b", "main")
        self.release("alpha", "0.9.0")
        self.release("beta", "1.0.0")
        self.write("plugins/alpha/skills/alpha/SKILL.md", "one")
        self.write("plugins/alpha/scripts/tool/tests/test_tool.py", "one")
        self.base = self.commit()
        self.git("checkout", "-q", "-b", "work")

    def git(self, *args):
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", *who, *args], cwd=self.repo, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def release(self, plugin, version):
        self.write(f"plugins/{plugin}/.claude-plugin/plugin.json", json.dumps({"name": plugin, "version": version}))

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def check(self, *args, cwd="."):
        done = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.repo / cwd, capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def assertFails(self, *plugins, base="main"):
        code, out = self.check(base)
        self.assertEqual(code, 1, out)
        self.assertEqual([p for p in ("alpha", "beta") if f"{p}:" in out], list(plugins), out)
        return out

    def assertPasses(self, base="main"):
        code, out = self.check(base)
        self.assertEqual(code, 0, out)

    def test_a_change_needs_a_higher_version(self):
        self.assertPasses()
        self.write("plugins/alpha/skills/alpha/SKILL.md", "two")
        self.assertIn("skills/alpha/SKILL.md", self.assertFails("alpha"))  # not committed yet
        self.commit()
        self.assertFails("alpha")
        self.release("alpha", "0.10.0")  # higher, though not as text
        self.assertPasses()
        self.commit()
        self.assertPasses()

    def test_a_lower_or_other_plugins_version_does_not_count(self):
        self.write("plugins/alpha/README.md", "new")
        self.release("alpha", "0.8.9")
        self.release("beta", "1.0.1")
        self.assertFails("alpha")

    def test_added_deleted_and_moved_files_count(self):
        self.write("plugins/beta/new.md", "untracked")
        self.assertFails("beta")
        self.release("beta", "1.0.1")
        self.git("mv", "plugins/alpha/skills/alpha/SKILL.md", "plugins/alpha/scripts/tool/tests/moved.md")
        self.assertFails("alpha")

    def test_what_users_do_not_get_needs_no_bump(self):
        for name in ("CLAUDE.md", "scripts/tool/tests/test_tool.py", "scripts/tool/Makefile", "scripts/tool/.python-version", "scripts/tool/pyproject.toml", "scripts/tool/uv.lock"):
            self.write(f"plugins/alpha/{name}", "two")
        self.write("README.md", "outside the plugins")
        self.assertPasses()

    def test_a_servers_project_file_is_shipped(self):
        # openvpn-on-demand installs its server from these on the user's machine.
        for name in ("pyproject.toml", "uv.lock", ".python-version"):
            with self.subTest(name):
                self.write(f"plugins/beta/servers/vpn/{name}", "two")
                self.assertFails("beta")
                (self.repo / f"plugins/beta/servers/vpn/{name}").unlink()

    def test_the_claude_manifest_is_shipped_too(self):
        manifest = "plugins/alpha/.claude-plugin/plugin.json"
        self.write(manifest, json.dumps({"version": "0.9.0", "name": "alpha"}, indent=4))  # the same, written differently
        self.assertPasses()
        self.write(manifest, json.dumps({"name": "alpha", "version": "0.9.0", "hooks": {}}))
        self.assertIn("plugin.json", self.assertFails("alpha"))

    def test_from_any_folder_of_the_repository(self):
        self.write("plugins/alpha/skills/alpha/SKILL.md", "two")
        self.assertEqual(self.check("main", cwd="plugins/alpha/skills")[0], 1)

    def test_new_and_removed_plugins(self):
        self.release("gamma", "0.1.0")
        self.write("plugins/gamma/README.md", "new")
        self.git("rm", "-qr", "plugins/beta")
        self.commit()
        self.assertPasses()

    def test_a_version_the_base_has_meanwhile_is_taken(self):
        self.write("plugins/alpha/skills/alpha/SKILL.md", "two")
        self.release("alpha", "0.9.1")
        self.commit()
        self.git("checkout", "-q", "main")
        self.write("plugins/alpha/README.md", "theirs")
        self.release("alpha", "0.9.1")
        self.write("plugins/beta/README.md", "theirs")
        self.release("beta", "1.1.0")
        self.commit()
        self.git("checkout", "-q", "work")
        self.assertFails("alpha")  # and not beta, which this branch didn't touch

    def test_a_push_to_main_is_compared_with_the_commit_before(self):
        self.git("checkout", "-q", "main")
        self.write("plugins/alpha/README.md", "two")
        self.commit()
        self.assertFails("alpha", base=self.base)

    def test_an_unknown_base_is_not_a_pass(self):
        code, out = self.check("no-such-ref")
        self.assertEqual(code, 2, out)
        self.assertIn("no-such-ref", out)
        self.assertNotIn("Traceback", out)


if __name__ == "__main__":
    unittest.main()
