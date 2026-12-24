#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Fail when a plugin changed but its version didn't: users who have the plugin installed would never get the change.

    scripts/check-version-bump.py [base]    compare the working tree with `base`, default origin/main

Files that don't reach users are left out: tests, maintainer notes, and the development setup of the script projects.
A server's do reach them, since it is installed from these on their machine.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

NOT_SHIPPED = re.compile(r"(^|/)tests/|(^|/)(CLAUDE\.md|Makefile)$|^scripts/.*/(pyproject\.toml|uv\.lock|\.python-version)$")
MANIFEST = ".claude-plugin/plugin.json"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def version(manifest: str) -> tuple[int, ...]:
    return tuple(int(part) for part in json.loads(manifest)["version"].split("."))


def only_the_version_differs(start: str, path: str) -> bool:
    try:
        before, now = json.loads(git("show", f"{start}:{path}")), json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, subprocess.CalledProcessError):  # it is new, or gone
        return False
    return {**before, "version": ""} == {**now, "version": ""}


def main(base: str) -> int:
    os.chdir(git("rev-parse", "--show-toplevel").rstrip("\n"))
    start = git("merge-base", base, "HEAD").strip()
    changed = git("diff", "--name-only", "--no-renames", "-z", start, "--", "plugins") + git("ls-files", "--others", "--exclude-standard", "-z", "--", "plugins")
    plugins: dict[str, list[str]] = {}
    for path in sorted(filter(None, changed.split("\0"))):
        name, _, inside = path.removeprefix("plugins/").partition("/")
        if inside and not NOT_SHIPPED.search(inside) and not (inside == MANIFEST and only_the_version_differs(start, path)):
            plugins.setdefault(name, []).append(inside)
    released = git("ls-tree", "-r", "--name-only", "-z", base, "--", "plugins").split("\0")
    missing = 0
    for name, files in plugins.items():
        manifest = f"plugins/{name}/{MANIFEST}"
        if manifest not in released or not Path(manifest).is_file():  # a new plugin, or one that was removed
            continue
        before = version(git("show", f"{base}:{manifest}"))
        if version(Path(manifest).read_text(encoding="utf-8")) <= before:
            missing += 1
            more = f" and {len(files) - 3} more" if len(files) > 3 else ""
            print(f"{name}: changed ({', '.join(files[:3])}{more}), but its version isn't higher than {'.'.join(map(str, before))}, the one in {base}", file=sys.stderr)
    if not missing:
        print(f"OK — {len(plugins)} changed plugin(s), each with a new version")
    return 1 if missing else 0


if __name__ == "__main__":
    try:
        sys.exit(main(*(sys.argv[1:] or ["origin/main"])))
    except subprocess.CalledProcessError as exc:
        print(f"{' '.join(exc.cmd)}: {exc.stderr.strip()}", file=sys.stderr)
        sys.exit(2)
