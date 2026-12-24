# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise shared shell recipes without database, VPN or network access."""

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("check_marketplaces", ROOT / "scripts/check-marketplaces.py")
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for directory in (".agents/plugins", ".claude-plugin"):
            shutil.copytree(ROOT / directory, self.root / directory)
        for plugin in (ROOT / "plugins").glob("*/plugin.json"):
            shutil.copytree(plugin.parent, self.root / "plugins" / plugin.parent.name, ignore=shutil.ignore_patterns(".venv", "__pycache__", ".pytest_cache", ".ruff_cache"))

    def catalog(self):
        return self.root / ".agents/plugins/marketplace.json"

    def change_catalog(self, edit):
        path = self.catalog()
        data = json.loads(path.read_text())
        edit(data)
        path.write_text(json.dumps(data))

    def test_shared_packages_are_valid_and_every_plugin_is_listed(self):
        CHECKER.check(self.root)
        names = {p["name"] for p in json.loads(self.catalog().read_text())["plugins"]}
        self.assertEqual(names, {"mysql-client", "pytest-httpchain", "openvpn-on-demand", "gitlab-client"})

    def test_metadata_drift_is_rejected(self):
        self.change_catalog(lambda data: data["plugins"][0].update(version="99.0.0"))
        with self.assertRaisesRegex(ValueError, "version differs"):
            CHECKER.check(self.root)

    def test_missing_catalog_entry_is_rejected(self):
        self.change_catalog(lambda data: data["plugins"].pop())
        with self.assertRaisesRegex(ValueError, "exactly the plugins"):
            CHECKER.check(self.root)

    def test_source_cannot_escape_marketplace(self):
        self.change_catalog(lambda data: data["plugins"][0]["source"].update(path="./../outside"))
        with self.assertRaisesRegex(ValueError, "escaping package path"):
            CHECKER.check(self.root)

    def test_missing_procedure_is_rejected(self):
        (self.root / "plugins/mysql-client/skills/mysql-client/references/investigation.md").unlink()
        with self.assertRaisesRegex(ValueError, "missing or escaping reference"):
            CHECKER.check(self.root)

    def test_missing_portable_mcp_manifest_is_rejected(self):
        (self.root / "plugins/openvpn-on-demand/mcp.json").unlink()
        with self.assertRaisesRegex(ValueError, "MCP manifests must be present for both clients"):
            CHECKER.check(self.root)

    def test_missing_claude_mcp_manifest_is_rejected(self):
        (self.root / "plugins/openvpn-on-demand/.mcp.json").unlink()
        with self.assertRaisesRegex(ValueError, "MCP manifests must be present for both clients"):
            CHECKER.check(self.root)

    def grant(self, rule):
        path = self.root / "plugins/mysql-client/commands/doctor.md"
        original = (ROOT / "plugins/mysql-client/commands/doctor.md").read_text()
        path.write_text(original.replace("Bash(mysql --version)", f"Bash(mysql --version), Bash({rule})" if rule else "Bash"))

    def test_grants_that_run_or_overwrite_anything_are_rejected(self):
        for rule in (
            "python3 -c *",
            "python3 *",
            "python* -B -m pytest_httpchain.cli validate *",
            "*/bin/python* -B -m pytest_httpchain.cli validate *",
            "./.venv/bin/python -c *",
            "sed -n *",
            "sort *",
            "*",
            "",
            "python3.13 *",
            "X=1 python3 *",
            "timeout 5 python3 *",
            "make *",
            "git *",
            "python3:*",
        ):
            with self.subTest(rule=rule):
                self.grant(rule)
                with self.assertRaisesRegex(ValueError, "mysql-client.*too broad"):
                    CHECKER.check(self.root)

    def test_grants_in_a_yaml_list_are_checked_in_every_quoting(self):
        path = self.root / "plugins/pytest-httpchain/commands/doctor.md"
        original = path.read_text()
        for item in ("Bash(sed -n *)", '"Bash(sed -n *)"', "'Bash(sed -n *)'", "Bash(sed -n *) # probe", "Bash", "Bash()"):
            with self.subTest(item=item):
                path.write_text(original.replace("  - Read\n", f"  - {item}\n  - Read\n"))
                with self.assertRaisesRegex(ValueError, "pytest-httpchain.*too broad"):
                    CHECKER.check(self.root)

    def test_grants_in_a_one_line_list_are_checked_in_every_spelling(self):
        # Claude Code takes each of these forms, and ran `python3 -c ...` without asking under every one.
        path = self.root / "plugins/mysql-client/commands/doctor.md"
        original = path.read_text()
        line = next(line for line in original.splitlines() if line.startswith("allowed-tools:"))
        for grants in (
            "allowed-tools: Read Bash(git status) Bash(python3 *)",
            "allowed-tools: Bash(python3 *) Read Glob",
            "allowed-tools: Read Bash Glob",
            "allowed-tools: [Read, Bash(python3 *)]",
            'allowed-tools: ["Read", "Bash(python3 *)"]',
            '"allowed-tools": Bash(python3 *), Read',
        ):
            with self.subTest(grants=grants):
                path.write_text(original.replace(line, grants))
                with self.assertRaisesRegex(ValueError, "mysql-client.*too broad"):
                    CHECKER.check(self.root)

    def test_a_command_without_grants_is_named_in_the_error(self):
        path = self.root / "plugins/mysql-client/commands/doctor.md"
        path.write_text("".join(line for line in path.read_text().splitlines(True) if not line.startswith("allowed-tools:")))
        with self.assertRaisesRegex(ValueError, "mysql-client/commands/doctor.md: no allowed-tools"):
            CHECKER.check(self.root)

    def test_a_description_may_mention_bash(self):
        path = self.root / "plugins/mysql-client/commands/doctor.md"
        path.write_text(path.read_text().replace("description: ", "description: Runs Bash, reads files. ", 1))
        CHECKER.check(self.root)

    def test_grants_for_one_command_are_accepted(self):
        for rule in (
            "python3 --version",
            "python3 -I -c 'import dbus'",
            'python3 "${CLAUDE_PLUGIN_ROOT}/setup-checklist.md" *',
            "test -f *",
            "grep *",
        ):
            with self.subTest(rule=rule):
                self.grant(rule)
                CHECKER.check(self.root)


class RecipeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CLAUDE_PLUGIN_ROOT"):
            self.env.pop(key, None)
        self.env["XDG_RUNTIME_DIR"] = self.env["HOME"] = str(self.directory)
        self.env.pop("MYSQL_TEST_LOGIN_FILE", None)

    def recipe(self, plugin, skill, placeholder, command, document=None):
        text = (ROOT / "plugins" / plugin / (document or f"skills/{skill}/SKILL.md")).read_text()
        block = next(block for block in re.findall(r"```bash\n(.*?)\n\s*```", text, re.S) if placeholder in block)
        self.project = self.directory / "it is a project"  # the folder whose .claude/ holds the settings file
        self.project.mkdir(exist_ok=True)
        filled = textwrap.dedent(block).replace(placeholder, command).replace("<plugin-root>", str(ROOT / "plugins" / plugin))
        self.assertIn("<project>", filled)
        return filled.replace("<project>", str(self.project))

    def run_recipe(self, recipe):
        return subprocess.run(["bash", "-c", recipe], cwd=self.directory, env=self.env, capture_output=True, text=True)

    def mysql_recipe(self, command, document=None):
        return self.recipe("mysql-client", "mysql-client", "{ <connection_cmd> ; }", f"{{ {command} ; }}", document)

    def fields(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split("=", 1) for line in result.stdout.splitlines())

    def test_mysql_files_are_private_distinct_and_do_not_print_credentials(self):
        recipe = self.mysql_recipe("printf '%s' 'mysql://reader:test-password@localhost/demo'")
        results = [self.run_recipe(recipe), self.run_recipe(recipe)]
        paths = []
        for result in results:
            self.assertNotIn("test-password", result.stdout + result.stderr)
            path = Path(self.fields(result)["cnf"])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            paths.append(path)
        self.assertNotEqual(*paths)
        paths[0].unlink()
        self.assertTrue(paths[1].is_file())

    def test_mysql_failed_provisioning_removes_its_files(self):
        result = self.run_recipe(self.mysql_recipe("printf '%s' 'not-a-url'"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list((self.directory / "mysql-client").iterdir()), [])

    def test_mysql_command_runs_in_the_folder_of_its_settings_file(self):
        # `make mysql-url` finds no Makefile in a subfolder, and files git ignores (.env) aren't in a worktree.
        command = "echo note >&2; cat url.txt | tr -d '\\n'"
        recipe = self.mysql_recipe(command)
        (self.project / "url.txt").write_text("mysql://reader:test-password@db.example/demo\n")
        result = self.run_recipe(recipe + '\necho "cwd=$PWD"')
        fields = self.fields(result)
        self.assertIn("host=db.example", Path(fields["cnf"]).read_text())
        self.assertEqual(fields["cwd"], os.path.realpath(self.directory), "the shell itself must stay where it was")
        self.assertEqual(result.stderr, "")

    def test_a_cd_that_prints_does_not_end_up_in_the_output(self):
        # Claude Code loads the user's shell functions, and a `cd` that lists the folder is a popular one.
        noisy = 'cd() { builtin cd "$@" && ls; }\n'
        mysql = self.mysql_recipe("printf '%s' 'mysql://reader:pw@db.example/demo'")
        (self.project / "listed").touch()
        mysql = self.run_recipe(noisy + mysql)
        self.assertEqual(mysql.returncode, 0, mysql.stderr)
        vpn = self.recipe("openvpn-on-demand", "vpn-on-demand", "<provision-cmd>", "printf client")
        vpn = self.run_recipe(noisy + vpn)
        self.assertEqual(Path(self.fields(vpn)["ovpn"]).read_text(), "client")

    def test_mysql_call_keeps_the_users_login_file_out(self):
        # MySQL's client reads ~/.mylogin.cnf after --defaults-file, so a login stored there took the query to another
        # server. The guard is a variable in front, which a permission rule for `mysql` doesn't match: only where needed.
        client = self.directory / "bin/mysql"
        client.parent.mkdir()
        client.write_text('#!/bin/sh\necho "login=$MYSQL_TEST_LOGIN_FILE"; echo "args=$*"\n')
        client.chmod(0o755)
        self.env["PATH"] = f"{client.parent}:{self.env['PATH']}"
        login = self.directory / ".mylogin.cnf"
        elsewhere = self.directory / "elsewhere"
        elsewhere.write_text("x")

        def call(document):
            fields = self.fields(self.run_recipe(self.mysql_recipe("echo mysql://reader:pw@h/d", document)))
            seen = self.fields(self.run_recipe(fields["call"] + " -e 'SELECT 1'"))
            self.assertEqual(seen["args"], f"--defaults-file={fields['cnf']} --safe-updates -e SELECT 1")
            return seen["login"]

        for document in ("skills/mysql-client/SKILL.md", "setup-checklist.md"):
            with self.subTest(document=document):
                self.assertEqual(call(document), "")
                login.touch()  # empty, as `mysql_config_editor reset` leaves it
                self.assertEqual(call(document), "")
                login.write_text("x")
                self.assertEqual(call(document), "/dev/null")
                login.unlink()
                self.env["MYSQL_TEST_LOGIN_FILE"] = str(elsewhere)
                self.assertEqual(call(document), "/dev/null")
                del self.env["MYSQL_TEST_LOGIN_FILE"]

    def test_mysql_command_does_not_run_elsewhere_when_that_folder_is_gone(self):
        recipe = self.mysql_recipe("touch ran; printf '%s' 'mysql://reader:pw@h/d'")
        self.project.rmdir()
        result = self.run_recipe(recipe)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.project), result.stdout + result.stderr)
        self.assertFalse((self.directory / "ran").exists())

    def test_gitlab_settings_probe_prints_key_names_and_never_a_value(self):
        checklist = (ROOT / "plugins/gitlab-client/setup-checklist.md").read_text()
        probe = next(line for line in re.findall(r"`(grep .*?)`(?: |$)", checklist, re.M) if "token_cmd" in line)
        settings = self.directory / "settings.md"

        def run(text):
            settings.write_bytes(text.encode())
            result = self.run_recipe(probe.replace("FILE", str(settings)))
            self.assertNotRegex(result.stdout + result.stderr, "SECRET|gitlab.example")
            return [line.rstrip() for line in result.stdout.splitlines()]

        body = "\nNote: SECRET free text\n"
        self.assertEqual(
            run(f"---\nurl: https://gitlab.example.com/SECRET\ntoken_cmd: echo SECRET\n---\n{body}"),
            ["1:---", "2:url: https://", "3:token_cmd:", "4:---", "6:Note:"],
        )
        self.assertEqual(
            run(f"---\n# comment\nurl: gitlab.example.com\ntoken_cmd: |\n  echo SECRET\n---\n{body}"),
            ["1:---", "3:url:", "4:token_cmd:", "6:---", "8:Note:"],
        )
        # `gl` strips the lines it reads, so CRLF files and a `---` with trailing spaces are fine.
        self.assertEqual(
            run("--- \r\nurl: https://gitlab.example.com\r\ntoken_cmd: echo SECRET\r\n---\r\n"),
            ["1:---", "2:url: https://", "3:token_cmd:", "4:---"],
        )
        # An empty token_cmd is listed a second time.
        self.assertEqual(run("---\nurl: 'https://gitlab.example.com'\ntoken_cmd: \n---\n"), ["1:---", "2:url: 'https://", "3:token_cmd:", "4:---", "3:token_cmd:"])

    def test_vpn_fallback_identifiers_are_unique_and_private(self):
        recipe = self.recipe("openvpn-on-demand", "vpn-on-demand", "<provision-cmd>", "printf '%s' 'test-vpn-config'")
        identifiers = []
        for _ in range(2):
            result = self.run_recipe(recipe)
            self.assertEqual(result.returncode, 0, result.stderr)
            fields = dict(line.split("=", 1) for line in result.stdout.splitlines())
            identifiers.append(uuid.UUID(fields["task_id"]))
            self.assertNotIn("test-vpn-config", result.stdout + result.stderr)
            self.assertEqual(stat.S_IMODE(Path(fields["ovpn"]).stat().st_mode), 0o600)
        self.assertNotEqual(*identifiers)

    def test_vpn_failed_provisioning_leaves_no_profile_text_and_needs_no_approval(self):
        recipe = self.recipe("openvpn-on-demand", "vpn-on-demand", "<provision-cmd>", "printf '%s' 'partial-secret'; false")
        result = self.run_recipe(recipe)
        self.assertNotEqual(result.returncode, 0)
        files = list((self.directory / "openvpn-on-demand").iterdir())
        self.assertEqual([path.stat().st_size for path in files], [0])
        self.assertNotIn("partial-secret", result.stdout + result.stderr)
        self.assertIn(f"ovpn={files[0]}", result.stderr)
        # Claude Code's built-in check refuses `rm` on a path built from shell variables unless a person approves it;
        # in an unattended session nobody can, and the whole provisioning call is denied. The recipe must not need one.
        self.assertNotRegex(recipe, r"\brm\b[^\n]*\$")

    def test_vpn_command_runs_in_the_folder_of_its_settings_file(self):
        recipe = self.recipe("openvpn-on-demand", "vpn-on-demand", "<provision-cmd>", "cat my.ovpn")
        (self.project / "my.ovpn").write_text("test-vpn-config")
        result = self.run_recipe(recipe + "\npwd")
        self.assertEqual(result.returncode, 0, result.stderr)
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines()[:2])
        self.assertEqual(Path(fields["ovpn"]).read_text(), "test-vpn-config")
        self.assertEqual(result.stdout.splitlines()[2], os.path.realpath(self.directory), "the shell itself must stay where it was")

    def test_vpn_preserves_either_client_identity(self):
        recipe = self.recipe("openvpn-on-demand", "vpn-on-demand", "<provision-cmd>", "printf '%s' 'test-vpn-config'")
        for key in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
            with self.subTest(client=key):
                self.env[key] = "test-thread-123"
                result = self.run_recipe(recipe)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("task_id=test-thread-123\n", result.stdout)
                self.env.pop(key)


if __name__ == "__main__":
    unittest.main()
