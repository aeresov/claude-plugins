#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Find a plugin's `.claude/<plugin>.local.md` for the project in the current folder.

The file is gitignored, so a git worktree doesn't have it, and work in a subfolder doesn't see it either. Looked at, in
this order: the current folder and its parents up to the top of the checkout, then the same folders of the repository's
main checkout. Never further: the file holds commands that get run, so one lying around in `/tmp` or in somebody else's
folder must not be picked up. git draws that line. It refuses a repository that belongs to another user, unless told to
trust it (`safe.directory`); without git, or outside a repository, only the current folder counts.

    python3 find_settings.py <plugin>

Exit 0, found:  project=<folder>             run the file's commands there
                settings=<file>
                ignored=<answer>             does git ignore the file: yes, no, tracked (it gets committed whatever
                                             .gitignore says), or unknown (no repository, or no git)
Exit 1, none:   none: <where it looked>
                new=<folder>                 a file here is found from every subfolder and worktree (without a main
                                             checkout, as with a bare repository, only from this worktree)
Exit 2:         it could not look; the reason is on stderr

The file itself is not read. mysql-client, openvpn-on-demand and gitlab-client (whose `gl` imports `search`) ship the
same copy, because each plugin is installed on its own; scripts/tests/test_find_settings.py compares and tests them. Runs
under the host's `python3`: stdlib only, and nothing newer than 3.8.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys
from pathlib import Path


def git(folder: Path, *args: str) -> tuple[int, str]:
    """Exit code and output of git in `folder`; -1 if git didn't run."""
    try:
        done = subprocess.run(["git", "-C", str(folder), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    return done.returncode, os.fsdecode(done.stdout)


def toplevel(folder: Path) -> Path | None:
    code, out = git(folder, "rev-parse", "--show-toplevel")
    return Path(out.rstrip("\n")) if code == 0 and out.strip() else None


def checkouts(cwd: Path) -> list[Path]:
    """The top folder of the checkout `cwd` is in, then that of the repository's main checkout if it is another one."""
    top = toplevel(cwd)
    if top is None or top not in (cwd, *cwd.parents):
        return []
    first = git(cwd, "worktree", "list", "--porcelain")[1].partition("\n")[0]
    # For a submodule git names the repository folder inside the superproject here, whose settings lead to the main
    # checkout. A bare or split repository has none, and one that belongs to somebody else than the worktree doesn't count.
    # Asking git about the folder it named settles all three.
    main = toplevel(Path(first[len("worktree ") :])) if first else None
    return [top, main] if main and main != top else [top]


def search(cwd: Path) -> tuple[list[Path], Path]:
    """The folders to look in, the first file wins, and the one where a new file is found from all of them."""
    tops = checkouts(cwd)
    folders = [cwd]
    for top in tops:
        here = top / cwd.relative_to(tops[0])
        folders += [f for f in (here, *here.parents) if f not in folders and top in (f, *f.parents)]
    return folders, (tops or [cwd])[-1]


def ignored(folder: Path, name: str) -> str:
    code = git(folder, "check-ignore", "-q", "--", name)[0]
    if code == 1 and git(folder, "ls-files", "--error-unmatch", "--", name)[0] == 0:
        return "tracked"
    return {0: "yes", 1: "no"}.get(code, "unknown")


def main(args: list[str]) -> int:
    if len(args) != 1 or not re.fullmatch(r"[a-z0-9-]+", args[0]):
        print("usage: find_settings.py <plugin>", file=sys.stderr)
        return 2
    name = f".claude/{args[0]}.local.md"
    folders, new = search(Path.cwd())
    for folder in folders:
        if os.path.isfile(folder / name):
            print(f"project={folder}\nsettings={folder / name}\nignored={ignored(folder, name)}")
            return 0
    print(f"none: no {name} in {', '.join(map(str, folders))}\nnew={new}")
    return 1


if __name__ == "__main__":
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="surrogateescape")  # a folder name that isn't UTF-8 comes out as it is
    try:
        code = main(sys.argv[1:])
    except Exception as exc:  # an uncaught one would exit with 1, which says that there is no file
        print(f"could not look for the settings file: {exc}", file=sys.stderr)
        code = 2
    sys.exit(code)
