# SPDX-License-Identifier: AGPL-3.0-only
"""Job log (trace) handling: download to a cache file, strip ANSI, parse runner sections,
and expose bounded views. The full log is never returned to the caller as one blob.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .http import Client

# CSI sequences (colours, erase-line, cursor moves) and OSC sequences (titles).
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# section_start:<unix ts>:<name>[collapsed=true]  /  section_end:<unix ts>:<name>, each followed by \r ESC[0K. Without
# that GitLab doesn't take it for a marker either (Gitlab::Regex.build_trace_section_regex): it is a script being shown.
SECTION_RE = re.compile(r"section_(start|end):(\d+):([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\r\x1b\[0K")
# Not "skipped": retrying an earlier job makes GitLab run a skipped one, under the id it already has.
TERMINAL = {"success", "failed", "canceled"}
DEFAULT_TAIL = 150


@dataclass
class Section:
    name: str
    start_ts: int
    end_ts: int | None
    start_line: int  # index into the cleaned lines (first body line)
    end_line: int  # exclusive

    @property
    def duration(self) -> int | None:
        return None if self.end_ts is None else self.end_ts - self.start_ts


def clean_line(raw: str, *, strip_ansi: bool = True) -> str:
    text = ANSI_RE.sub("", raw) if strip_ansi else raw
    if "\r" in text:
        segments = [s for s in text.split("\r") if s]  # terminal overwrite: last non-empty wins
        text = segments[-1] if segments else ""
    return text.rstrip("\n")


def parse_trace(raw: str, *, strip_ansi: bool = True) -> tuple[list[str], list[Section]]:
    """The cleaned lines, and the runner's sections as ranges of them.

    The runner writes a marker right behind whatever the script printed last. With no newline there, that output
    shares a raw line with the next section's banner, so a raw line is taken apart at its markers: each piece is a
    line of its own, in the section open at that point.
    """
    lines: list[str] = []
    sections: list[Section] = []
    open_sections: dict[str, Section] = {}
    # Split on "\n" only: str.splitlines() would also split on the bare "\r" that clean_line must see.
    raw_lines = raw.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines.pop()  # a trailing newline, not an empty last line
    for raw_line in raw_lines:
        pos = 0
        for m in SECTION_RE.finditer(raw_line):
            if clean_line(raw_line[pos : m.start()]).strip():
                lines.append(clean_line(raw_line[pos : m.start()], strip_ansi=strip_ansi))
            pos = m.end()
            kind, ts, name = m.group(1), int(m.group(2)), m.group(3)
            if kind == "start":
                sec = Section(name, ts, None, len(lines), len(lines))
                open_sections[name] = sec
                sections.append(sec)
            elif name in open_sections:
                sec = open_sections.pop(name)
                sec.end_ts, sec.end_line = ts, len(lines)
        if pos == 0 or clean_line(raw_line[pos:]).strip():  # else nothing follows the last marker
            lines.append(clean_line(raw_line[pos:], strip_ansi=strip_ansi))
    for sec in open_sections.values():
        sec.end_line = len(lines)
    return lines, sections


def tail(lines: list[str], n: int) -> list[str]:
    return lines[-n:] if n else lines


def head(lines: list[str], n: int) -> list[str]:
    return lines[:n] if n else lines


def grep(lines: list[str], pattern: str, context: int = 0) -> list[str]:
    rx = re.compile(pattern, re.IGNORECASE)
    keep: set[int] = set()
    for i, line in enumerate(lines):
        if rx.search(line):
            keep.update(range(max(0, i - context), min(len(lines), i + context + 1)))
    out: list[str] = []
    prev: int | None = None
    for i in sorted(keep):
        if prev is not None and i != prev + 1:
            out.append("--")
        out.append(f"{i + 1}: {lines[i]}")
        prev = i
    return out


def sections_summary(sections: list[Section]) -> list[str]:
    return [f"{s.name} · {s.end_line - s.start_line} lines · " + (f"{s.duration}s" if s.duration is not None else "unterminated") for s in sections]


def section_body(lines: list[str], sections: list[Section], name: str) -> list[str] | None:
    for s in sections:
        if s.name == name:
            return lines[s.start_line : s.end_line]
    return None


def cache_path(cache_dir: Path, job_id: int, *, final: bool) -> Path:
    """A trace read before the job ended has a name of its own, so it can't pass for the whole log later.
    `job-<id>.log`, the one name both had up to 0.3.0, is never read: it may hold a partial trace."""
    return cache_dir / f"job-{job_id}.{'final' if final else 'partial'}.log"


def fetch_trace(client: Client, project_id: int, job_id: int, cache_dir: Path, *, refresh: bool = False) -> tuple[dict, Path, int]:
    """Return (job json, cached log path, size). Terminal jobs are cached; others re-download."""
    job = client.request("GET", f"/projects/{project_id}/jobs/{job_id}").json() or {}
    final = job.get("status") in TERMINAL
    path = cache_path(cache_dir, job_id, final=final)
    if refresh or not final or not path.is_file():
        client.download(f"/projects/{project_id}/jobs/{job_id}/trace", path)
    return job, path, path.stat().st_size


def header_line(job: dict[str, Any], size: int) -> str:
    duration = job.get("duration")
    dur = f"{duration:.0f}s" if isinstance(duration, (int, float)) else "-"
    return f"job {job.get('id')} {job.get('name')} · stage {job.get('stage')} · {job.get('status')} · {dur} · {size} bytes · {job.get('web_url')}"
