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

This is a safety net, not a guarantee; the docs ask for commands without a password. What counts as one: literal text in
a URL's password part, also where a variable, printf or echo of the same command puts it there, and what is assigned to
a name like DB_PASSWORD. Not seen is one that
- a program gets or works out in some other way: `fetch-url s3cret`, `-ps3cret`, `quote("s3cret")`, `getenv("PW") || "s3cret"`
- goes through a function, a loop, `read`, an array or `$1`, or that sed or `${URL/x/y}` puts in without a DB_PASSWORD=
- looks like a placeholder: `{s3cret}`, `%s`
A command that can't be read here isn't shown either.

How it looks: the shell's words are read, everything the command itself tells is put into them (`Search.filled`), and
what only shows when it runs becomes a placeholder. A password is whatever is left in a password's place then.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/", " ": " "}
# Placeholders: \0 stands for what only the shell knows, \1 for what only the program that gets the word knows.
SCHEME = re.compile(r"(?<![\w+.\0-])[\w+.\0-]+://")
VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)|\d|[@*#?$!-])")
ASSIGNMENT = re.compile(r"-*([A-Za-z_][\w-]*)\+?=(.*)", re.DOTALL)
SECRET = r"password|passwd|pass|pwd|pw"
ROLE = r"(?:reader|writer|app|admin|root|user|main|replica|(?:url_?)?enc(?:oded)?)"  # DB_PASSWORD_READER
SECRET_NAME = re.compile(
    rf"(?!(?-i:(?:OLD)?PWD)$)(?:.*(?:{SECRET})(?:[_-]?(?:dev|test|qa|stag\w*|prod\w*|local|r[ow]|\d+)|[_-]{ROLE})?|(?:.*[_.-])?(?:token|(?:access|api)[_-]?key))",
    re.IGNORECASE,
)
SWITCH = re.compile(r"\d?|true|false|yes|no|on|off", re.IGNORECASE)  # SHOW_PASSWORD=1
ELSEWHERE = r"-|(?:file|env):[\w./~\0-]+|[~\0]/[\w./\0-]+|/(?:run|var|etc|usr|srv|home|opt|mnt|tmp|root|secrets|proc|dev|Users)/[\w./\0-]+"  # says where it is
STAND_IN = re.compile(rf"\*+|\.{{3,}}|[xX]{{3,}}|[A-Z_]*(?:{SECRET.upper()})[A-Z_]*|<[\w -]*(?i:{SECRET})[\w -]*>|{ELSEWHERE}")  # user:PASSWORD@host
EXAMPLE = re.compile(rf"://user(?:name)?:(?:{SECRET}|secret)@host", re.IGNORECASE)
OP_REFERENCE = r"op://[^@\s\"']+"  # 1Password puts the password there
# What another program fills in, anywhere: {{ .pw }}, {.data.pw}, {pw}, #{pw}, {}, %s
FIELD = r"""[$\#]?\{\{[^{}]*\}\}|[$\#]?\{(?:[^{}@]*|(?:[^{}@'"]|'[^'{}]*'|"[^"{}]*")*)\}|%(?:\(\w+\))?[-.\d]*s|""" + OP_REFERENCE
# In a program for jq, sed, awk, python and so on also \(.password), $(get), `pw`, \1, " + pw + ", and [^@]+ and .*
TEMPLATE = re.compile(
    FIELD + r"""|\\\((?:[^()]|\([^()]*\))*\)|\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`|\\\w"""
    r"""|(['"])\s*[+.](?:(?!\1\s*[+.]).)*?[+.]\s*\1|(?:\[\^[^]]*\][+*]?|\[[^]]*\][+*]|\.[+*])\??""",
    re.DOTALL,
)
PROGRAM_VARIABLE = re.compile(r"\$(\w+)(?:->\w+|(?:->)?(?:\{[^{}]*\}|\[[^][]*\]))*")
PRINTING = re.compile(r"echo|printf|cat|tee")  # what they get is text, neither a program nor a script
PATTERN, AWK = r"[ef]?grep|rg|g?sed", r"[gmn]?awk"
INTERPRETER = r"i?python[\d.]*|pypy[\d.]*|node|tsx|ts-node|bun|deno|ruby|perl|php|lua"
DATABASE = r"mysql|mariadb|psql|sqlite3|duckdb"
KINDS = {  # programs whose arguments can be programs themselves
    "pattern": re.compile(PATTERN),
    "awk": re.compile(AWK),
    "perl": re.compile("perl"),
    "xargs": re.compile("xargs"),
    "program": re.compile(rf"{PATTERN}|{AWK}|[a-z]*q|{INTERPRETER}|{DATABASE}"),
}
SHELL = re.compile(r"(?:ba|da|k|z)?sh")
RUNS_IT = re.compile(rf"{SHELL.pattern}|ssh|{DATABASE}|redis-cli|console|credential")  # what they read are commands
KEYWORDS = ("if", "then", "elif", "else", "while", "until", "do", "!", "{", "time")


HEREDOC = re.compile(r"""(?<!<)<<(-?)[^\S\n]*(['"\\]?)([A-Za-z_][\w-]*)['"]?""")


class Refused(Exception):
    """The command can't be printed; the message says why."""


@dataclass
class Word:
    """A word of a shell command, as the program gets it. Each part that only the shell knows is a \\0 in the text."""

    text: str = ""
    parts: list[str | Word] = field(default_factory=list)  # what the \0 stand for
    exact: bool = True  # False: the shell makes something else of it, in a way not worked out here


class Sign(str):
    """What stands between words: | && ; ( > and the like, and the end of a line. A heredoc is read as a `<<<`."""


def closing(text: str, i: int, end: str) -> int:
    """Where the first `end` from `i` on is that isn't quoted or part of something inside."""
    start = i
    heredocs: list[tuple[str, str]] = []
    while text[i] != end or (end == ")" and len(re.findall(r"\bcase\s\S+\sin\s", text[start:i])) > len(re.findall(r"\sesac\b", text[start:i]))):
        if text[i] == "\\":  # an IndexError here means that the end is missing
            i += 2
        elif text[i] == "'" and end != '"':
            i = text.index("'", i + 1) + 1
        elif text[i] in '"`':
            i = closing(text, i + 1, text[i]) + 1
        elif text[i] == "(" and end == ")":
            i = closing(text, i + 1, ")") + 1
        elif text[i] == "#" and end == ")" and (text[i - 1].isspace() or text[i - 1] in ";&|("):
            i = text.index("\n", i)
        elif text[i] == "<" and end == ")" and (found := HEREDOC.match(text, i)):
            heredocs.append((found[1], found[3]))
            i = found.end()
        elif text[i] == "\n" and heredocs:
            tabs, name = heredocs.pop(0)
            body = re.compile("\n" + "\t*" * len(tabs) + re.escape(name) + r"(?=[\n)])").search(text, i)
            i = body.end() if body else len(text)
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
        word.exact = word.exact and text[i + 1 : i + 2] != "["  # an old way to write $((...))
        return i + 1
    word.text += "\0"
    word.parts.append(text[i : end + 1])
    return end + 1


def read_quoted(text: str, i: int, end: int, word: Word, escapes: str = '$`"\\\n') -> None:
    """Take what stands between double quotes, or in a heredoc, into the word."""
    while i < end:
        if text[i] in "$`":
            i = read_part(text, i, word)
        elif text[i] == "\\" and text[i + 1 : i + 2] and text[i + 1] in escapes:
            word.text += text[i + 1].strip("\n")
            i += 2
        else:
            word.text += text[i]
            i += 1


def read_heredocs(text: str, i: int, items: list[Word | Sign], opened: list[tuple[int, bool]]) -> int:
    """`i` is behind the line with the `<<`. Returns where the text goes on behind the bodies."""
    for at, quoted in opened:
        start, body, tabs = i, Word(), items[at] == "<<-"
        end = after = len(text)
        while i < len(text):
            line = text[i:].partition("\n")[0]
            if (line.lstrip("\t") if tabs else line) == getattr(items[at + 1], "text", ""):
                end, after = i, i + len(line) + 1
                break
            i += len(line) + 1
        if quoted:
            body.text = text[start:end]
        else:
            read_quoted(text, start, end, body, "$`\\\n")
        items[at : at + 2] = [Sign("<<<"), body]
        i = min(after, len(text))
    opened.clear()
    return i


def shell(text: str) -> list[Word | Sign]:
    """The words and signs of a command. ValueError if it can't be read, for one with an unclosed quote."""
    items: list[Word | Sign] = []
    word: Word | None = None
    opened: list[tuple[int, bool]] = []  # heredocs whose text is still to come: where the << is, and if it is taken as it is
    i = 0
    try:
        while i < len(text):
            char = text[i]
            if char.isspace() or char in "|&;<>()":
                sign = re.compile(r"\n|[^\S\n]+|<<<|<<-?|[|&;]+|[<>&]+|[()]").match(text, i)
                assert sign
                word, i = None, sign.end()
                if sign[0].strip() or char == "\n":
                    items.append(Sign(sign[0]))
                if char == "\n" and opened:
                    i = read_heredocs(text, i, items, opened)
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
                if items and items[-1] in ("<<", "<<-") and isinstance(items[-1], Sign):
                    opened.append((len(items) - 1, bool(re.match(r"[^\s|&;<>()]*[\\'\"]", text[i:]))))
                items.append(word)
            if char == "\\":
                word.text += text[i + 1 : i + 2] or char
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
                read_quoted(text, i, end, word)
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
    text = "\n".join([first, *more])
    if first[:1] == '"':  # a backslash at the end joins two lines without a space
        text = re.sub(r"(?<!\\)((?:\\\\)*)\\\n\s*", r"\1", text)
    text = folded([line.strip() for line in text.split("\n")]).strip()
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
    settings = [(i, found) for i, line in enumerate(lines[:end]) if (found := re.fullmatch(r"connection_cmd\s*:(?:\s+(.*))?", line))]
    if len(settings) > 1:
        raise Refused("connection_cmd is in the file more than once; keep one of them and put a # in front of the others")
    for i, found in settings:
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


def set_by_default(word: Word) -> Iterator[tuple[str, Word]]:
    """The variables that a `${NAME:=value}` in the word sets."""
    for part in word.parts:
        if isinstance(part, str) and (found := re.fullmatch(r"\$\{(\w+):?=(.*)\}", part, re.DOTALL)):
            yield found[1], Word("\0", ["${_:-" + found[2] + "}"])


def substituted(part: str | Word) -> str:
    """The command in a `$(...)` or in backticks."""
    if isinstance(part, Word):
        return ""
    return part[2:-1] if part[:2] == "$(" else part[1:-1] if part[0] == "`" else ""


@dataclass
class Simple:
    """One command of a command line, up to the next `|`, `;` or the like."""

    items: list[Word | Sign]
    piped: Simple | None = None  # the command whose output it reads

    @cached_property
    def words(self) -> list[Word]:
        """Its words, without the files it reads and writes."""
        return [item for before, item in zip([Sign(), *self.items], self.items) if isinstance(item, Word) and not (isinstance(before, Sign) and re.search("[<>]", before))]

    @cached_property
    def variables(self) -> list[Word]:
        """The words that set a variable of the shell, or of this command."""
        first = next((i for i, word in enumerate(self.words) if not ASSIGNMENT.fullmatch(word.text)), len(self.words))
        return self.words if self.names[0] in ("export", "declare", "typeset", "local", "readonly") else self.words[:first]

    @cached_property
    def given(self) -> list[Word]:
        """What `<<<` or a heredoc passes to it."""
        return [item for before, item in zip([Sign(), *self.items], self.items) if isinstance(item, Word) and isinstance(before, Sign) and before == "<<<"]

    @cached_property
    def names(self) -> list[str]:
        """Its words without a folder in front, to see which program gets a word: the first is not enough for `docker exec app php`."""
        return [os.path.basename(word.text) for word in self.words if not ASSIGNMENT.fullmatch(word.text)] or [""]

    @cached_property
    def uses(self) -> set[str]:
        """Which of the KINDS are among them."""
        return {kind for kind, name in KINDS.items() if any(map(name.fullmatch, self.names))}

    @cached_property
    def only_prints(self) -> bool:
        return bool(PRINTING.fullmatch(self.names[0])) and "program" not in self.uses

    @cached_property
    def passes_on(self) -> bool:
        """Can what it prints be the text it reads? A shell, a database or `python3 -` runs that text, and `xargs pass show` looks it up."""
        if any(map(RUNS_IT.fullmatch, self.names)):
            return False
        if any(re.fullmatch(INTERPRETER, name) for name in self.names):
            return any(re.match(r"-\w*[cenpr]", name) for name in self.names)
        return "xargs" not in self.uses or any(map(PRINTING.fullmatch, self.names))

    def printed(self) -> list[Word]:
        """What an echo or printf prints, and what is passed on by one that only gets text."""
        args = self.words[1:]
        if any(sign in (">", ">>", ">&") and isinstance(sign, Sign) and getattr(to, "text", "") in ("2", "/dev/stderr") for sign, to in zip(self.items, self.items[1:])):
            return []
        if self.names[0] == "echo":
            return [word for word in args if not re.fullmatch(r"-[neE]+", word.text)]
        if self.names[0] == "printf":
            return self.formatted()[-1:]
        return self.given if self.passes_on else []

    def fed(self) -> list[Word]:
        """What the commands in front of it in the pipeline print."""
        return [*self.piped.printed(), *(self.piped.fed() if self.piped.passes_on else [])] if self.piped else []

    def formatted(self) -> list[Word]:
        """The words of a printf, but the arguments stand in the format, where they go."""
        words = self.words[1:]
        at = 0
        while at < len(words) and words[at].text in ("-v", "--"):
            at += 2 if words[at].text == "-v" else 1
        form, args = (words[at : at + 1] or [Word()])[0], words[at + 1 :]
        filled = Word()
        while True:
            parts, before = iter(form.parts), len(args)
            for piece in re.split(r"(\0|%%|%[-.\d]*[a-z]|\\\w)", form.text):
                if piece == "\0" or re.fullmatch(r"%[-.\d]*[a-z]", piece):
                    filled.text += "\0"
                    filled.parts.append(next(parts) if piece == "\0" else args.pop(0) if args else Word("\1"))
                elif not re.fullmatch(r"\\\w", piece):
                    filled.text += piece.replace("%%", "%")
            if not args or len(args) == before:  # printf starts again as long as there are arguments
                return [*words[:at], *args, filled]

    @cached_property
    def scripts(self) -> list[Word]:
        """The words that a shell runs, as in `sh -c '...'` or `ssh host '...'`."""
        scripts = []
        in_shell, before = False, ""
        for word in [*self.words[len(self.variables) :], *self.given]:
            if in_shell or SHELL.fullmatch(os.path.basename(word.text)):
                script = in_shell and (bool(re.fullmatch(r"-\w*c", before)) or word in self.given)
                in_shell = True
            else:
                script = bool(re.search(r"\s", word.text)) and not (word.text[0] == "-" or WHOLE.match(word.text) or self.only_prints or "program" in self.uses)
            if script and readable(word.text.replace("\0", "$_")):
                scripts.append(word)
            before = word.text
        return scripts

    def is_program(self, word: Word) -> bool:
        """Is it the text of a program for sed, jq, python and so on, not an argument or the input of one?"""
        at = next((i for i, one in enumerate(self.words) if one is word), None)
        before = [os.path.basename(one.text) for one in self.words[:at]]
        if (start := next((i for i, name in enumerate(before) if re.fullmatch(INTERPRETER, name)), None)) is None:
            return at is not None and any(map(KINDS["program"].fullmatch, before))
        if at is None:
            return all(text[:1] == "-" for text in before[start + 1 :])
        return bool(re.fullmatch(r"-\w*[cenprE]|--(?:eval|print|execute|command)|eval", before[-1]))

    def is_plain(self, word: Word) -> bool:
        """Is a NAME=value in it a name and a value, and nothing more?"""
        return any(word is one for one in self.variables) or not (self.is_program(word) or any(word is one for one in self.scripts))


def commands(text: str, inside: bool = True) -> Iterator[Simple]:
    """The simple commands of a command, with `inside` also those in `$(...)` and backticks."""
    simple = Simple([])
    for item in [*shell(text), Sign("\n")]:
        if not isinstance(item, Sign) or not re.fullmatch(r"[|&;()\n]+", item):
            simple.items.append(item)
        elif simple.items or item != "\n":
            while simple.items and isinstance(simple.items[0], Word) and simple.items[0].text in KEYWORDS:
                del simple.items[0]
            yield simple
            for word in [*simple.words, *simple.given]:
                if inside:
                    for part in filter(None, map(substituted, word.parts)):
                        yield from commands(part)
            for script in simple.scripts:
                yield from commands(script.text.replace("\0", "$_"))
            simple = Simple([], simple if item in ("|", "|&") else None)


class Search:
    """Looks for a password written into a command. ValueError if the command can't be read."""

    def __init__(self, command: str) -> None:
        self.simple = [*commands(command)]
        self.told: dict[str, str] = {}  # what is known of a variable, a default or a `$(...)`
        self.assigned: dict[str, list[Word]] = {}  # all values, since only the shell knows which `if` or `case` it takes
        for simple in self.simple:
            for word in simple.words:
                if (found := ASSIGNMENT.fullmatch(word.text)) and not any(word is script for script in simple.scripts):
                    self.assign(found[1], Word(found[2], word.parts[word.text.count("\0", 0, found.start(2)) :]))
                for name, default in set_by_default(word):
                    self.assign(name, default)
            if simple.names[0] == "printf" and "-v" in simple.names[:-1]:
                self.assign(simple.names[simple.names.index("-v") + 1], simple.formatted()[-1])

    def assign(self, name: str, word: Word) -> None:
        if written(self.filled(word)):
            self.assigned.setdefault(name, []).append(word)
            self.told.clear()

    def filled(self, word: Word) -> str:
        """The word's text with everything the command itself tells in it."""
        parts = iter(word.parts)
        text = re.sub("\0", lambda _: self.known(next(parts, "")), word.text)
        if len(text) > 200_000:
            raise ValueError("too long")
        return text

    def known(self, part: str | Word) -> str:
        if isinstance(part, Word):
            return self.filled(part)
        if part not in self.told:
            self.told[part] = "\0"  # as long as it is being looked up: A=$A
            self.told[part] = self.look_up(part)
        return self.told[part]

    def look_up(self, part: str) -> str:
        if found := re.fullmatch(r"\$(?:\{[!#]?)?(\w+)(?:(:?[-=+])(.*)\}|\W.*)?", part, re.DOTALL):
            if written(value := "\0".join(map(self.filled, self.assigned.get(found[1], [])))):
                return value
            default = found[3] or ""
            return (" ".join(self.filled(word) for word in shell(default) if isinstance(word, Word)) if readable(default) else default) or "\0"
        simples = [*commands(substituted(part), inside=False)]
        read = [simple.piped for simple in simples if not simple.passes_on]
        texts = [self.filled(word) for simple in simples if not any(simple is one for one in read) for word in simple.printed()]
        return " ".join(texts) if any(map(written, texts)) else "\0"

    def found(self) -> bool:
        for simple in self.simple:
            if any(self.option_with_password(simple)):
                return True
            fed = [*simple.fed(), *(simple.given if simple.passes_on or "xargs" in simple.uses else [])]
            for word in [*simple.words, *simple.given, *(simple.printed() if simple.names[0] == "printf" else [])]:
                text = self.filled(word)
                if "xargs" in simple.uses:
                    text = text.replace(self.replaced_by_xargs(simple), "\1")
                if assigns_password(text, simple, simple.is_plain(word), simple.is_program(word)) or any(map(written, url_passwords(text, simple))):
                    return True
                if any(SECRET_NAME.fullmatch(name) and written(self.filled(default)) for name, default in set_by_default(word)):
                    return True
                brought = (self.filled(other) for other in fed if other is not word)
                if any("\1" in password for password in url_passwords(text, simple)) and any(re.search(r"\w", re.sub(r'"[^"]*"\s*:|\\\w', "", text)) for text in brought):
                    return True
        return False

    def option_with_password(self, simple: Simple) -> Iterator[bool]:
        """`--db-password s3cret`, and jq's `--arg password s3cret`."""
        for before, option, word in zip([Word(), *simple.words], simple.words, simple.words[1:]):
            name = option.text[2:] if option.text[:2] == "--" else option.text if before.text == "--arg" else ""
            if "=" not in name and SECRET_NAME.fullmatch(name) and not re.match("(?:no|show|print|get|ask|prompt)-", name) and "lpass" not in simple.names and word.text[:1] != "-":
                value = self.filled(word)
                yield written(value) and not SWITCH.fullmatch(value)

    @staticmethod
    def replaced_by_xargs(simple: Simple) -> str:
        """What xargs puts its input in the place of."""
        options = re.search(r"\0-I(?:\0?)([^\0]+)", "\0" + "\0".join(simple.names))
        return options[1] if options else "{}"


def written(text: str) -> bool:
    """Is any of it literal text, and not one that only stands for something, like *** or PASSWORD?"""
    return bool(re.search(r"""[^\0\1\s'".,+()]""", text)) and not STAND_IN.fullmatch(text)


def masked(text: str, simple: Simple, whole: bool = False) -> str:
    """The text with a \1 for each part that the program works out."""
    text = PROGRAM_VARIABLE.sub(lambda m: m[0] if (whole or simple.only_prints) and not SECRET_NAME.fullmatch(m[1]) else "\1", text)
    text = re.sub(FIELD, "\1", text) if whole else TEMPLATE.sub("\1", text)
    return text.replace("&", "\1") if "pattern" in simple.uses else text


WHOLE = re.compile(r"(?:-*[\w-]+=)?" + SCHEME.pattern)


def url_passwords(text: str, simple: Simple) -> Iterator[str]:
    """What stands in the password's place of the URLs in a word: between the first `:` and the last `@`, as the converter reads it."""
    text = EXAMPLE.sub("://***:***@host", text)
    whole = bool(WHOLE.match(text)) and "pattern" not in simple.uses  # in a sed or grep command even that is a program
    if not whole:
        text = re.sub(r"\\([@/])", r"\1", text)
        text = re.sub(r"""['"`]\s*[+.]\s*['"`]""", "", text)  # "a" + "b"
        if found := re.fullmatch(r"(?:-*\w[\w-]*=)?[\w.%-]+:(?!//)([^\s@]+)@(?!sha\d+:)(?=\D|\d+(?:\.\d+){3})[\w.\0\1(-]+[^\s@]*", text):  # a URL without its scheme
            yield masked(found[1], simple)
    for scheme in SCHEME.finditer(text):
        rest = text[scheme.end() :] if whole else text[scheme.end() : scheme.end() + 5000]
        if "awk" in simple.uses:  # "a" "b", and "a" name "b"
            rest = re.sub(r'"\s*(?:\$?\w+(?:\[[^][]*\])?|\$\([^()]*\))\s*"', "\1", re.sub(r'"\s*"', "", rest))
        rest = masked(rest, simple, whole)
        if not whole:
            rest = rest[: url_end(text[: scheme.start()], rest, simple)]
        web = re.search("http|ssh|git", scheme[0])
        before, at, _ = (re.split("[/?#]", rest)[0] if web else rest).rpartition("@")
        if at:
            yield before.partition(":")[2]
        # Without an @ this is a host and its port, or the start of a URL that goes on somewhere else
        elif re.search(r"mysql|maria|\0", scheme[0], re.IGNORECASE) and (host := re.match(r"(?:\[[^]]*\]|[^\s:@/]*):([^\s@/?'\"]*)", rest)):
            if re.search(r"\w", host[1]) and not re.match(r"\d+(?!\w)", host[1]):
                yield host[1]
        if whole and not web:
            break


def url_end(before: str, rest: str, simple: Simple) -> int:
    """Where a URL in a program or a sentence ends: at a space, the next URL, a quote that closes it, or the end of sed's s#...#...#."""
    ends = [r"\s", r"""['"`](?=[\s,;)\]}]|$)""", rf"(?<!:){SCHEME.pattern}"]
    if simple.uses & {"pattern", "perl"} and (marks := re.findall(r"(?:^|[\s;{}\d$/!])s([^\w\s\\{(\[])", before)):
        ends.append(re.escape(marks[-1]))
    return min((found.start() for end in ends if (found := re.search(end, rest))), default=len(rest))


def in_string(text: str, at: int) -> bool:
    """Does the quote at `at` close a string that starts on the same line?"""
    line = text[text.rfind("\n", 0, at) + 1 : at]
    return re.sub(r"""\\.|(['"])(?:\\.|(?!\1).)*\1""", "", line).count(text[at]) % 2 == 1


def assigns_password(text: str, simple: Simple, plain: bool = False, program: bool = False) -> bool:
    """Is there a DB_PASSWORD=... or a "password": "..." in it, with a value that is written there?"""
    if program and "pattern" in simple.uses:  # what sed writes in place of something else is text again
        new = [re.sub(r"\\[\w&]|&", "\1", found[2]) for found in re.finditer(r"(?:^|[\s;/}])s([^\w\s\\])(?:(?!\1).)*\1((?:(?!\1).)*)\1", text)]
        return any(assigns_password(one, Simple([])) for one in new)
    hidden = re.sub(r"\$\((?:[^()]|\([^()]*\))*\)|\$\{[^{}]*\}|\[\^[^]]*\][+*]?", "\1", text)
    quoted = re.finditer(r"""(?<![\w-])([A-Za-z_][\w.-]*)['"]?[]}]?\s*(?:=>|:|(?:\|\|?|\?\?|//)?=)\s*(['"])(.*?)\2""", hidden, re.DOTALL)
    values = [(found[1], masked(found[3], simple)) for found in quoted if SECRET_NAME.fullmatch(found[1]) and not in_string(hidden, found.start(2))]
    for found in re.finditer(r"(?:^|(?<=[\s=,&;?]))-*([A-Za-z_][\w.-]*)\+?=", text):
        value = text[found.end() :]
        if plain and not found.start():
            values.append((found[1], masked(value, simple, whole=True) if SECRET_NAME.fullmatch(found[1]) else ""))
        elif program and (found.start() or re.search(r"[\s;()\[\]]", value)):
            break  # python's password=os.environ["PW"]
        elif SECRET_NAME.fullmatch(found[1]):
            values.append((found[1], re.split(r"[\s;&,]", masked(value, simple))[0] if value[:1] != "=" else ""))
    if not program:  # password: s3cret, and password = s3cret, at the end of a line; not in {pw: Parameter.Value}
        for found in re.finditer(r"""(?<![\w.-])([A-Za-z_][\w.-]*)(?::[^\S\n]+|[^\S\n]+=[^\S\n]+)([^\s,;'"]+)(?=[^\S\n]*(?:[\n,;(]|$))""", text):
            if "{" not in text[text.rfind("\n", 0, found.start()) + 1 : found.start()]:
                values.append((found[1], masked(found[2], simple)))
    return any(SECRET_NAME.fullmatch(name) and not SWITCH.fullmatch(value) and written(value) for name, value in values)


def holds_password(command: str) -> bool:
    """ValueError if the command can't be read."""
    if Search(command).found():
        return True
    for comment in re.finditer(r"(?m)(?:^|\s)#(.*)", command):
        text = comment[1].replace(":password@", ":***@")  # says what a URL looks like
        sentence = Simple([])
        if assigns_password(text, sentence) or any(map(written, url_passwords(" " + text, sentence))) or (readable(text) and holds_password(text)):
            return True
    return False


def main(argv: list[str]) -> str:
    """What to print."""
    want_url = argv[:1] == ["--url"]
    if len(argv) != 1 + want_url or argv == ["--url"]:
        raise Refused("usage: connection_cmd.py [--url] <settings file>")
    path = os.path.abspath(argv[-1])
    command = connection_cmd(Path(path).read_text(encoding="utf-8-sig").translate({0: " ", 1: " "}))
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
    try:
        refused = "seems to hold a password that can't be taken out of it" if holds_password(command) else ""
    except (ValueError, RecursionError):
        refused = "can't be read here (is a quote missing?) and may hold a password"
    if refused:
        raise Refused(
            f"connection_cmd in {path} {refused}, so it is not shown here. If there is a password in it, move the URL to a file of its own and let"
            " connection_cmd read that file: see 'A URL you have' in references/local-settings.md. If there is none, put the command into a script"
            " of yours and let connection_cmd run that"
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
