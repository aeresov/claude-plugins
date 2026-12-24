# SPDX-License-Identifier: AGPL-3.0-only
"""Where the plugins look for a project's `.claude/<plugin>.local.md`, against real git repositories.

Each plugin that needs the script ships it, because a plugin is installed on its own."""

import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COPIES = {
    "openvpn-on-demand": ROOT / "plugins/openvpn-on-demand/servers/openvpn/src/openvpn_mcp/find_settings.py",
    "mysql-client": ROOT / "plugins/mysql-client/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/find_settings.py",
    "gitlab-client": ROOT / "plugins/gitlab-client/scripts/gitlab-client/src/gitlab_client/find_settings.py",
}
PLUGIN = "mysql-client"
SCRIPT = COPIES[PLUGIN]
# The scripts run under the host's python3, which can be older than the one that runs these tests.
PYTHON = os.environ.get("HOST_PYTHON", sys.executable)


class FindSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve() / "with space"
        self.base.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
            | {f"GIT_{who}_{what}": "t@example.com" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
        )

    def git(self, *args, cwd):
        subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True)

    def repo(self, name="main"):
        top = self.base / name
        (top / "svc/api/src").mkdir(parents=True)
        (top / "svc/api/src/f").write_text("x")
        self.git("init", "-q", "-b", "main", cwd=top)
        self.git("add", ".", cwd=top)
        self.git("commit", "-q", "-m", "i", cwd=top)
        return top

    def worktree(self, top, name="wt"):
        self.git("worktree", "add", "-q", str(self.base / name), "-b", name, cwd=top)
        return self.base / name

    def settings(self, folder, plugin=PLUGIN):
        path = folder / f".claude/{plugin}.local.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nconnection_cmd: echo SECRET\n---\n")
        return path

    def run_script(self, cwd, *args, script=SCRIPT):
        return subprocess.run([PYTHON, str(script), *(args or (PLUGIN,))], cwd=cwd, env=self.env, capture_output=True, text=True)

    def assert_found(self, cwd, project, ignored="no"):
        result = self.run_script(cwd)
        expected = f"project={project}\nsettings={project}/.claude/{PLUGIN}.local.md\nignored={ignored}\n"
        self.assertEqual((result.returncode, result.stdout), (0, expected), result.stderr)

    def assert_none(self, cwd, searched, new):
        result = self.run_script(cwd)
        folders = ", ".join(map(str, searched))
        self.assertEqual((result.returncode, result.stdout), (1, f"none: no .claude/{PLUGIN}.local.md in {folders}\nnew={new}\n"), result.stderr)

    def test_the_copies_are_the_same_and_each_finds_its_own_file(self):
        self.assertEqual(len({path.read_text() for path in COPIES.values()}), 1)
        top = self.repo()
        for plugin, script in COPIES.items():
            self.settings(top, plugin)
            self.assertIn(f"{plugin}.local.md", self.run_script(top / "svc", plugin, script=script).stdout)

    def test_the_file_in_the_current_folder(self):
        top = self.repo()
        self.settings(top)
        self.assert_found(top, top)

    def test_from_a_subfolder_the_nearest_file_wins(self):
        top = self.repo()
        self.settings(top)
        self.assert_found(top / "svc/api/src", top)
        self.settings(top / "svc/api")
        self.assert_found(top / "svc/api/src", top / "svc/api")
        self.assert_found(top / "svc", top)

    def test_a_worktree_uses_the_main_checkouts_file(self):
        top = self.repo()
        self.settings(top)
        tree = self.worktree(top)
        self.assert_found(tree, top)
        self.assert_found(tree / "svc/api", top)

    def test_a_worktrees_own_file_wins(self):
        top = self.repo()
        self.settings(top)
        self.settings(top / "svc/api")
        tree = self.worktree(top)
        self.assert_found(tree / "svc/api", top / "svc/api")
        self.settings(tree)
        self.assert_found(tree / "svc/api", tree)

    def test_a_worktree_inside_the_main_checkout(self):
        top = self.repo()  # where Claude Code puts its own: .claude/worktrees/<name>
        self.settings(top)
        self.git("worktree", "add", "-q", str(top / ".claude/worktrees/x"), "-b", "x", cwd=top)
        self.assert_found(top / ".claude/worktrees/x/svc", top)

    def test_without_a_file_it_names_where_it_looked_and_where_a_new_one_belongs(self):
        top = self.repo()
        self.assert_none(top, [top], new=top)
        self.assert_none(top / "svc/api", [top / "svc/api", top / "svc", top], new=top)
        tree = self.worktree(top)
        self.assert_none(tree / "svc", [tree / "svc", tree, top / "svc", top], new=top)

    def test_it_stays_inside_the_repository(self):
        # The file holds a command that gets run, so one lying around further up must not be picked up.
        self.settings(self.base)
        top = self.repo()
        self.assert_none(top / "svc", [top / "svc", top], new=top)
        self.settings(top)
        nested = self.repo("main/nested")
        self.assert_none(nested, [nested], new=nested)

    def test_outside_a_repository_only_the_current_folder_counts(self):
        self.settings(self.base)
        sub = self.base / "sub"
        sub.mkdir()
        self.assert_none(sub, [sub], new=sub)
        self.assert_found(self.base, self.base, ignored="unknown")

    def test_without_git_only_the_current_folder_counts(self):
        top = self.repo()
        self.settings(top)
        self.env["PATH"] = str(self.base)
        self.assert_none(top / "svc", [top / "svc"], new=top / "svc")
        self.assert_found(top, top, ignored="unknown")

    def test_a_repository_of_another_user_is_not_searched(self):
        # git refuses such a repository ("dubious ownership"); /tmp/.git with a settings file beside it is the case to fear.
        top = self.repo()
        self.settings(top)
        self.env["GIT_TEST_ASSUME_DIFFERENT_OWNER"] = "1"
        self.assert_none(top / "svc", [top / "svc"], new=top / "svc")

    def test_a_main_checkout_of_another_user_is_not_searched(self):
        # Trusting one's own worktree says nothing about the checkout it belongs to: git is asked about that one as well.
        top = self.repo()
        self.settings(top)
        tree = self.worktree(top)
        trusted = self.base / "gitconfig"
        trusted.write_text(f'[safe]\n\tdirectory = "{tree}"\n')
        self.env |= {"GIT_CONFIG_GLOBAL": str(trusted), "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}
        self.assert_none(tree, [tree], new=tree)
        trusted.write_text(f'[safe]\n\tdirectory = "{tree}"\n\tdirectory = "{top}"\n')
        self.assert_found(tree, top)

    def test_it_says_whether_git_ignores_the_file(self):
        # The file can hold a password. `.claude/*.local.md` covers only the folder of the .gitignore it stands in.
        top = self.repo()
        (top / ".gitignore").write_text(".claude/*.local.md\n")
        self.settings(top)
        self.assert_found(top / "svc", top, ignored="yes")
        self.assert_found(self.worktree(top), top, ignored="yes")
        self.settings(top / "svc")
        self.assert_found(top / "svc", top / "svc", ignored="no")
        (top / ".gitignore").write_text("**/.claude/*.local.md\n")
        self.assert_found(top / "svc", top / "svc", ignored="yes")
        # Once git tracks the file it gets committed, whatever .gitignore says.
        self.git("add", "-f", ".claude", cwd=top / "svc")
        self.assert_found(top / "svc", top / "svc", ignored="tracked")
        (top / ".gitignore").unlink()
        self.assert_found(top / "svc", top / "svc", ignored="tracked")

    def test_a_folder_of_that_name_is_no_settings_file(self):
        top = self.repo()
        self.settings(top)
        (top / "svc/.claude" / f"{PLUGIN}.local.md").mkdir(parents=True)
        self.assert_found(top / "svc", top)

    def test_git_pointed_at_another_repository(self):
        top, other = self.repo(), self.repo("other")
        self.settings(top)
        self.settings(other)
        self.env |= {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}
        self.assert_none(top / "svc", [top / "svc"], new=top / "svc")

    def test_a_folder_name_that_is_not_utf8(self):
        top = self.repo()
        name = os.fsdecode(b"caf\xe9")
        try:
            (top / name).mkdir()
        except OSError:
            self.skipTest("this file system takes UTF-8 names only")
        self.settings(top / name)
        self.env["PYTHONIOENCODING"] = "utf-8:strict"  # what Python uses in a UTF-8 locale
        result = subprocess.run([PYTHON, str(SCRIPT), PLUGIN], cwd=top / name, env=self.env, capture_output=True)
        self.assertEqual((result.returncode, result.stdout.splitlines()[:1]), (0, [b"project=" + os.fsencode(top / name)]), result.stderr)

    def test_failing_to_look_is_not_the_same_as_finding_nothing(self):
        # A Python traceback exits with 1, and so does "there is none": the caller would skip the settings in silence.
        gone = self.base / "gone"
        gone.mkdir()
        code = "import os, runpy, sys; os.rmdir(os.getcwd()); sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
        result = subprocess.run([PYTHON, "-c", code, str(SCRIPT), PLUGIN], cwd=gone, env=self.env, capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("could not look for the settings file", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_worktrees_of_a_repository_without_a_main_checkout(self):
        top = self.repo()
        self.git("clone", "-q", "--bare", str(top), str(self.base / "bare.git"), cwd=self.base)
        self.settings(self.base / "bare.git")
        self.git("worktree", "add", "-q", str(self.base / "bwt"), "main", cwd=self.base / "bare.git")
        self.assert_none(self.base / "bwt", [self.base / "bwt"], new=self.base / "bwt")

    def test_a_submodule_is_a_repository_of_its_own(self):
        # git calls the submodule's folder inside the superproject's .git its main checkout.
        top, other = self.repo(), self.repo("other")
        self.settings(top)
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(other), "libs/sub", cwd=top)
        sub = top / "libs/sub"
        self.assert_none(sub / "svc", [sub / "svc", sub], new=sub)
        self.settings(sub)
        self.assert_found(sub / "svc", sub)

    def test_a_worktree_of_a_submodule_uses_the_submodules_file(self):
        top, other = self.repo(), self.repo("other")
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(other), "libs/sub", cwd=top)
        sub = top / "libs/sub"
        tree = self.worktree(sub)
        self.settings(top)  # another repository's
        self.assert_none(tree / "svc", [tree / "svc", tree, sub / "svc", sub], new=sub)
        self.settings(sub)
        self.assert_found(tree / "svc", sub)

    def test_the_file_is_never_printed(self):
        top = self.repo()
        self.settings(top)
        result = self.run_script(top)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("SECRET", result.stdout + result.stderr)

    def test_a_wrong_argument_is_refused(self):
        self.settings(self.base)
        for args in (("",), ("../x",), ("a/b",), ("mysql-client", "extra")):
            with self.subTest(args=args):
                result = self.run_script(self.base, *args)
                self.assertEqual((result.returncode, result.stdout), (2, ""))
                self.assertIn("usage:", result.stderr)

    def test_it_runs_on_the_system_python(self):
        # Run by path with whatever `python3` the host has: Ubuntu 20.04 ships 3.8, Amazon Linux 2023 has 3.9.
        self.assertNotIn("is_relative_to", SCRIPT.read_text())  # new in 3.9
        tree = ast.parse(SCRIPT.read_text(), feature_version=(3, 8))
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertLessEqual(imported, {"__future__", *sys.stdlib_module_names})


if __name__ == "__main__":
    unittest.main()
