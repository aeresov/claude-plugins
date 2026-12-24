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

What counts as a password: literal text in a URL's password part, also where a variable, printf or echo of the same
command puts it there, and what is assigned to a name like DB_PASSWORD. A password that a program gets in some other way
(`fetch-url s3cret`) looks like any other word, so the docs ask for commands without one.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/", " ": " "}
SCHEME = re.compile(r"[a-z\0][\w+.\0-]*://", re.IGNORECASE)
VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)|\d|[@*#?$!-])")
ASSIGNMENT = re.compile(r"-*([A-Za-z_][\w-]*)=(.*)", re.DOTALL)
SECRET_NAME = re.compile(r"(.*[_-])?(pw|pass|token|(access|api)[_-]key)|.+[_-]pwd|.*(password|passwd)", re.IGNORECASE)
SWITCH = re.compile(r"\d?|true|false|yes|no|on|off", re.IGNORECASE)  # SHOW_PASSWORD=1
SHELLS = ("sh", "bash", "dash", "zsh")
PATTERN_TOOLS = ("grep", "egrep", "rg", "sed")  # their arguments are programs even if a URL is all there is in one
# In a program for jq, sed, awk, python and so on, what stands for a value: \(.password), {pw} and #{pw}, $2, `pw`, \1,
# %s, " + pw + ", and in a regular expression [^@]+ and .*
TEMPLATE = re.compile(
    r"""\\\((?:[^()]|\([^()]*\))*\)|[$\#]?\{\{?[^{}]*\}?\}|\$\((?:[^()]|\([^()]*\))*\)|\$\w+|`[^`]*`|\\\w|%(?:\(\w+\))?s"""
    r"""|(['"])\s*\+.*?\+\s*\1|\[\^?[^]]*\][+*]?|\.[+*]""",
)


class Refused(Exception):
    """The command can't be printed; the message says why."""


@dataclass
class Word:
    """A word of a shell command, as the program gets it. Each part that only the shell knows is a \\0 in the text."""

    text: str = ""
    parts: list[str | Word] = field(default_factory=list)  # what the \0 stand for
    exact: bool = True  # False: the shell makes something else of it, in a way not worked out here

    def cut(self, start: int, end: int) -> Word:
        before = self.text.count("\0", 0, start)
        text = self.text[start:end]
        return Word(text, self.parts[before : before + text.count("\0")])


class Sign(str):
    """What stands between words: | && ; ( > and the like, and the end of a line."""


def closing(text: str, i: int, end: str) -> int:
    """Where the first `end` from `i` on is that isn't quoted or part of something inside."""
    while text[i] != end:  # an IndexError means that it is missing
        if text[i] == "\\":
            i += 2
        elif text[i] == "'" and end != '"':
            i = text.index("'", i + 1) + 1
        elif text[i] in '"`':
            i = closing(text, i + 1, text[i]) + 1
        elif text[i] == "(" and end == ")":
            i = closing(text, i + 1, ")") + 1
        elif text[i : i + 2] in ("$(", "${"):
            i = closing(text, i + 2, ")" if text[i + 1] == "(" else "}") + 1
        else:
            i += 1
    return i


def read_part(text: str, i: int, word: Word) -> int:
    """Take the `$` or backtick at `i`, and what belongs to it, into the word. Returns where the text goes on."""
    if text[i : i + 2] in ("$(", "${") or text[i] == "`":
        end = closing(text, i + 1, "`") if text[i] == "`" else closing(text, i + 2, ")" if text[i + 1] == "(" else "}")
    elif found := VARIABLE.match(text, i):
        end = found.end() - 1
    else:
        word.text += "$"
        return i + 1
    word.text += "\0"
    word.parts.append(text[i : end + 1])
    return end + 1


def shell(text: str) -> list[Word | Sign]:
    """The words and signs of a command. ValueError if it can't be read, for one with an unclosed quote."""
    items: list[Word | Sign] = []
    word: Word | None = None
    i = 0
    try:
        while i < len(text):
            char = text[i]
            if char.isspace() or char in "|&;<>()":
                sign = re.compile(r"\n|[^\S\n]+|<<<|[|&;]+|[<>&]+|[()]").match(text, i)
                assert sign
                word, i = None, sign.end()
                if sign[0].strip() or char == "\n":
                    items.append(Sign(sign[0]))
                continue
            if char == "#" and word is None:
                end = text.find("\n", i)
                i = len(text) if end < 0 else end
                continue
            if text[i : i + 2] == "\\\n":
                i += 2
                continue
            if word is None:
                word = Word()
                items.append(word)
            if char == "\\":
                word.text += text[i + 1]
                i += 2
            elif char == "'":
                end = text.index("'", i + 1)
                word.text += text[i + 1 : end]
                i = end + 1
            elif text[i : i + 2] == "$'":
                end = i + 2
                while text[end] != "'":
                    end += 2 if text[end] == "\\" else 1
                word.text += text[i + 2 : end]
                word.exact = False
                i = end + 1
            elif char == '"' or text[i : i + 2] == '$"':
                i = text.index('"', i) + 1
                end = closing(text, i, '"')
                while i < end:
                    if text[i] in "$`":
                        i = read_part(text, i, word)
                    elif text[i] == "\\" and text[i + 1] in '$`"\\\n':
                        word.text += text[i + 1].strip("\n")
                        i += 2
                    else:
                        word.text += text[i]
                        i += 1
                i = end + 1
            elif char in "$`":
                i = read_part(text, i, word)
            else:
                word.exact = word.exact and char != "{"  # {a,b}
                word.text += char
                i += 1
    except (IndexError, ValueError):
        raise ValueError("not a complete command") from None
    return items


def readable(text: str) -> bool:
    try:
        shell(text)
    except ValueError:
        return False
    return True


def uncommented(line: str) -> str:
    """A YAML comment starts at ` #`, but `echo 'a #b'` is one command: only a cut outside its quotes counts."""
    for mark in re.finditer(r"(?:^|\s)#", line):
        if readable(line[: mark.start()]):
            return line[: mark.start()].rstrip()
    return line.rstrip()


def folded(lines: list[str]) -> str:
    """Lines below a `>`: a line break is a space, unless a line beside it is indented further or empty."""
    text, before = "", ""
    breaks = 0
    for line in lines:
        breaks += 1
        if line.strip():
            kept = breaks if before[:1].isspace() or line[0].isspace() else breaks - 1
            text += ("\n" * kept or " ") + line
            before, breaks = line, 0
    return text


def value(first: str, more: list[str]) -> str:
    """The YAML scalar that starts with `first`, the rest of the key's line, and goes on in the indented lines `more`."""
    if style := re.fullmatch(r"([|>])[-+]?(\d?)[-+]?(?:\s+#.*)?", first):
        indent = int(style[2] or min((len(line) - len(line.lstrip()) for line in more if line.strip()), default=0))
        lines = [line[indent:] for line in more]
        return "\n".join(lines) if style[1] == "|" else folded(lines)
    text = folded([line.strip() for line in [first, *more]]).strip()
    if text[:1] == "'" and (quoted := re.fullmatch(r"'((?:[^']|'')*)'(?:\s+#.*)?", text)):
        return quoted[1].replace("''", "'")
    if text[:1] == '"' and (quoted := re.fullmatch(r'"((?:[^"\\]|\\[ntr"\\/ ])*)"(?:\s+#.*)?', text)):
        return re.sub(r"\\(.)", lambda m: ESCAPES[m[1]], quoted[1])
    if text[:1] in ("'", '"'):
        raise Refused("connection_cmd is quoted in a way this script can't read; write it without the outer quotes, or below `connection_cmd: |`")
    return folded([uncommented(line.strip()) for line in [first, *more]])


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
    if SCHEME.match(command) and "\n" not in command:  # just the URL, which is no command, so nothing in it is shell
        if re.search(r"\$[({]", command):
            raise Refused('connection_cmd is a URL with a command in it, but has to be a command: echo "<the URL>"')
        return command
    try:
        items = shell(command)
    except ValueError:
        return None
    while items and isinstance(items[-1], Sign) and items[-1] in (";", "\n"):
        items.pop()
    words = [item for item in items if isinstance(item, Word)]
    if not words or len(words) < len(items) or any(word.parts or not word.exact for word in words):
        return None
    name, *args = [word.text for word in words]
    if name == "echo":
        while args and re.fullmatch(r"-[neE]+", args[0]):
            if "e" in args.pop(0) and "\\" in "".join(args):
                return None
    elif name == "printf" and re.fullmatch(r"%s(\\n)?", "".join(args[:1])):
        del args[0]
    elif name == "printf":
        args = [re.sub(r"(\\n)+$", "", arg) for arg in args]
        if re.search(r"\\|%(?!%)", "".join(args).replace("%%", "")):
            return None
        args = [arg.replace("%%", "%") for arg in args]
    else:
        return None
    return args[0] if len(args) == 1 and SCHEME.match(args[0]) else None


def substituted(part: str | Word) -> str:
    """The command in a `$(...)` or in backticks."""
    if isinstance(part, Word):
        return ""
    return part[2:-1] if part[:2] == "$(" else part[1:-1] if part[0] == "`" else ""


def commands(text: str) -> Iterator[list[Word | Sign]]:
    """The simple commands of a command, also those inside `$(...)`, backticks and `sh -c '...'`."""
    simple: list[Word | Sign] = []
    for item in [*shell(text), Sign("\n")]:
        if isinstance(item, Sign) and re.fullmatch(r"[|&;()\n]+", item):
            yield simple
            simple = []
            continue
        if isinstance(item, Word):
            inside = [*map(substituted, item.parts)]
            before = [word.text for word in simple if isinstance(word, Word)]
            if before and re.fullmatch(r"-\w*c", before[-1]) and any(os.path.basename(word) in SHELLS for word in before):
                inside.append(item.text.replace("\0", "$_"))
            for part in filter(readable, inside):
                yield from commands(part)
        simple.append(item)


class Search:
    """Looks for a password written into a command."""

    def __init__(self, command: str) -> None:
        self.simple = [*commands(command)]
        self.assigned: dict[str, Word] = {}  # variables that get a literal value
        for word in self.words():
            if found := ASSIGNMENT.fullmatch(word.text):
                given = word.cut(found.start(2), found.end(2))
                if self.written(given):
                    self.assigned[found[1]] = given

    def words(self) -> Iterator[Word]:
        return (item for simple in self.simple for item in simple if isinstance(item, Word))

    def written(self, word: Word) -> bool:
        """Is any of it literal text, here or where a part of it comes from?"""
        return bool(re.search(r"""[^\0\s'".,+()]""", word.text)) or any(map(self.brings_text, word.parts))

    def brings_text(self, part: str | Word) -> bool:
        if isinstance(part, Word):
            return self.written(part)
        if found := re.fullmatch(r"\$\{?(\w+)(?:(:?[-=+])(.*)|\W.*)?\}?", part, re.DOTALL):
            default = (found[3] or "").rstrip("}")
            return found[1] in self.assigned or (readable(default) and any(isinstance(item, Word) and self.written(item) for item in shell(default)))
        inside = substituted(part)
        return readable(inside) and any(self.written(word) for simple in commands(inside) for word in printed(simple))

    def found(self) -> bool:
        for simple in self.simple:
            words = with_printf_filled_in(simple)
            for word in words:
                assigned = ASSIGNMENT.fullmatch(word.text)
                if assigned and SECRET_NAME.fullmatch(assigned[1]) and not SWITCH.fullmatch(assigned[2]) and self.written(word.cut(assigned.start(2), assigned.end(2))):
                    return True
                if any(map(self.written, url_passwords(word, program=words[0].text in PATTERN_TOOLS))):
                    return True
        return False


def printed(simple: list[Word | Sign]) -> Iterator[Word]:
    """What an echo or printf prints, and what `<<<` passes on."""
    words = [item for item in simple if isinstance(item, Word)]
    name = words[0].text if words else ""
    for before, item in zip([Sign(), *simple], simple):
        if not isinstance(item, Word) or item is words[0]:
            continue
        if before == "<<<" or (name == "echo" and not re.fullmatch(r"-[neE]+", item.text)):
            yield item
        elif name == "printf":
            text = re.sub(r"%[-.\d]*\w|\\\w", "", item.text) if item is words[1] else item.text
            yield Word(text, item.parts)


def with_printf_filled_in(simple: list[Word | Sign]) -> list[Word]:
    """The words of a command. In printf's format, the arguments stand where they go."""
    words = [item for item in simple if isinstance(item, Word)]
    if len(words) < 2 or words[0].text != "printf":
        return words
    form, args = words[1], iter(words[2:])
    filled = Word()
    parts = iter(form.parts)
    for piece in re.split(r"(\0|%%|%[-.\d]*[a-z])", form.text):
        if piece == "\0" or re.fullmatch(r"%[-.\d]*[a-z]", piece):
            filled.text += "\0"
            filled.parts.append(next(parts) if piece == "\0" else next(args, Word()))
        else:
            filled.text += piece
    return [filled, *words[2:]]


def url_passwords(word: Word, program: bool = False) -> Iterator[Word]:
    """What stands in the password's place of the URLs in a word: between the first `:` and the last `@`, as the converter reads it."""
    text = word.text
    whole = not program and re.match(r"(?:-*[\w-]+=)?" + SCHEME.pattern, text, re.IGNORECASE)
    if not whole:  # a program or a sentence with URLs in it: what stands for a value there is not literal either
        text = re.sub(r"""(['"])\s*\+\s*\1""", "", text)
        word = Word(TEMPLATE.sub(lambda m: "\0" * max(1, m[0].count("\0")), text), word.parts)
        text = word.text
    starts = [m.end() for m in SCHEME.finditer(text)][: 1 if whole else None]
    for start, following in zip(starts, [*(m.start() for m in SCHEME.finditer(text))][1:] + [len(text)]):
        end = len(text) if whole else next((i for i in range(start, following) if text[i].isspace()), following)
        database = whole or re.search(r"mysql|maria|\0", text[:start].rpartition(" ")[2], re.IGNORECASE)
        at = text.rfind("@", start, end)
        if not database or at < 0:
            # Without an @ this is a host and its port, or the start of a URL that goes on somewhere else
            host = re.compile(r"[^\s:@/]*:([^\s@/?'\"]*)(@?)").match(text, start, end)
            if host and (host[2] or (database and not re.match(r"\d+(?!\w)", host[1]))):
                yield word.cut(host.start(1), host.end(1))
            continue
        colon = text.find(":", start, at)
        if colon >= 0 and not (text[colon + 1 : at] == "&" and not whole):  # sed's & is what it found
            yield word.cut(colon + 1, at)


def holds_password(command: str) -> bool:
    if readable(command):
        found = Search(command).found()
    else:  # the shell won't run it either, so it may be anything
        found = any(map(Search("").written, url_passwords(Word(" " + command))))
    return found or any(holds_password(comment[1]) for comment in re.finditer(r"(?m)(?:^|\s)#(.*)", command))


def main(argv: list[str]) -> str:
    """What to print."""
    want_url = argv[:1] == ["--url"]
    if len(argv) != 1 + want_url or argv == ["--url"]:
        raise Refused("usage: connection_cmd.py [--url] <settings file>")
    path = os.path.abspath(argv[-1])
    command = connection_cmd(Path(path).read_text(encoding="utf-8-sig").replace("\0", " "))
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
    if holds_password(command):
        raise Refused(
            f"connection_cmd in {path} seems to hold a password that can't be taken out of it, so it is not shown here. Move the URL to a file of"
            " its own and let connection_cmd read that file: see 'A URL you have' in references/local-settings.md. If there is no password in the"
            " command, put it into a script of yours and let connection_cmd run that"
        )
    return command


if __name__ == "__main__":
    try:
        output = main(sys.argv[1:])
    except (Refused, OSError, UnicodeDecodeError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
    except Exception as exc:  # an uncaught one would exit with 1, which says that there is no command
        print(f"connection_cmd can't be read ({type(exc).__name__})", file=sys.stderr)
        sys.exit(2)
    sys.stdout.buffer.write(output.encode() + b"\n")
