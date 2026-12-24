#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Print the `connection_cmd` of a `.claude/mysql-client.local.md`, without a password that is written into it.

The assistant puts the command into its own shell call, where the user sees what gets run. So it has to know the command,
and `echo 'mysql://app:<password>@db/shop'` is one: reading the file would put that password in the transcript, and
typing the command in the process list as well.

    python3 connection_cmd.py <settings file>         the command to run. For a literal URL that is the next line:
    python3 connection_cmd.py --url <settings file>   the URL itself, meant for the pipe into the converter

Exit 1: there is no connection_cmd. Exit 2: it can't be printed; stderr says why and never quotes it. A password in the
middle of a longer command is such a case: it can't be shown, and running it unseen would go around the permission
prompt. Runs under the host's `python3`: stdlib only, nothing newer than 3.9.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

URL = re.compile(r"(?:mysql|mariadb)://", re.IGNORECASE)
PASSWORD = re.compile(URL.pattern + r"[^\s:@/]*:(\S*)@", re.IGNORECASE)
# $PW, ${PW}, $(command), `command`, printf's %s, in any quotes: the password is somewhere else.
REFERENCE = re.compile(r"""(?:\$\w+|\$\{\w+(?::?\?[^}]*)?\}|\$\([^)]*\)|`[^`]*`|%s|['"])*""")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "/": "/", " ": " "}


class Refused(Exception):
    """The command can't be printed; the message says why."""


def words(command: str) -> list[str] | None:
    try:
        return shlex.split(command)
    except ValueError:  # an unclosed quote
        return None


def uncommented(line: str) -> str:
    """A YAML comment starts at ` #`, but `echo 'a #b'` is one command: only a cut outside its quotes counts."""
    for mark in re.finditer(r"(?:^|\s)#", line):
        if words(line[: mark.start()]) is not None:
            return line[: mark.start()].rstrip()
    return line.rstrip()


def value(first: str, more: list[str]) -> str:
    """The YAML scalar that starts with `first`, the rest of the key's line, and goes on in the indented lines `more`."""
    if re.fullmatch(r"[|>][-+0-9]*(\s+#.*)?", first):
        indent = min((len(line) - len(line.lstrip()) for line in more if line.strip()), default=0)
        text = "\n".join(line[indent:] for line in more).strip("\n")
        return text if first[0] == "|" else re.sub(r"\n(\n*)", lambda m: m[1] or " ", text)
    text = " ".join([first, *(line.strip() for line in more if line.strip())])
    if text[:1] == "'" and (quoted := re.fullmatch(r"'((?:[^']|'')*)'(?:\s+#.*)?", text)):
        return quoted[1].replace("''", "'")
    if text[:1] == '"' and (quoted := re.fullmatch(r'"((?:[^"\\]|\\[ntr0"\\/ ])*)"(?:\s+#.*)?', text)):
        return re.sub(r"\\(.)", lambda m: ESCAPES[m[1]], quoted[1])
    if text[:1] in ("'", '"'):
        raise Refused("connection_cmd is quoted in a way this script can't read; write it without the outer quotes, or below `connection_cmd: |`")
    return " ".join(filter(None, map(uncommented, [first, *(line.strip() for line in more)])))


def connection_cmd(text: str) -> str:
    """The setting in the file's frontmatter, or an empty string."""
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        return ""
    end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), len(lines))
    for i, line in enumerate(lines[:end]):
        if found := re.fullmatch(r"connection_cmd\s*:(?:\s+(.*))?", line):
            after = next((j for j in range(i + 1, end) if lines[j].strip() and not lines[j][0].isspace()), end)
            return value((found[1] or "").strip(), lines[i + 1 : after]).strip()
    return ""


def literal(command: str) -> str | None:
    """The URL, if the command does nothing but print one."""
    # What the shell would act on: `$` and backticks outside single quotes, the other signs outside any quotes.
    live = re.sub(r"""'[^']*'|"(?:[^"\\]|\\.)*\"""", lambda m: "" if m[0][0] == "'" else "".join(re.findall(r"[$`]", m[0])), command)
    args = words(command)
    if not args or re.search(r"[$`|&;<>()\n]", live):
        return None
    if args[0] == "echo":
        while args[1:2] and re.fullmatch(r"-[neE]+", args[1]):
            del args[1]
        del args[0]
    elif args[0] == "printf" and args[1:2] and re.fullmatch(r"%s(\\n)?", args[1]):
        del args[:2]
    elif args[0] == "printf":
        args = [re.sub(r"(\\n)+$", "", arg).replace("%%", "%") for arg in args[1:]]
    return args[0] if len(args) == 1 and URL.match(args[0]) else None


def main(argv: list[str]) -> str:
    """What to print."""
    want_url = argv[:1] == ["--url"]
    if len(argv) != 1 + want_url or argv == ["--url"]:
        raise Refused("usage: connection_cmd.py [--url] <settings file>")
    path = os.path.abspath(argv[-1])
    command = connection_cmd(Path(path).read_text(encoding="utf-8-sig"))
    if not command:
        print(f"no connection_cmd in {path}", file=sys.stderr)
        sys.exit(1)
    url = literal(command)
    if want_url:
        if url is None:
            raise Refused(f"no literal URL in {path}")
        return url
    if url is not None:
        return shlex.join(["python3", os.path.abspath(__file__), "--url", path])
    if any(not REFERENCE.fullmatch(password) for password in PASSWORD.findall(command)):
        raise Refused(
            f"connection_cmd in {path} holds a password inside a longer command, so it is not shown here. Move the URL to a file of its own"
            " and let connection_cmd read that file: see 'A URL you have' in references/local-settings.md"
        )
    return command


if __name__ == "__main__":
    try:
        output = main(sys.argv[1:])
    except (Refused, OSError, UnicodeDecodeError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
    sys.stdout.buffer.write(output.encode() + b"\n")
