# SPDX-License-Identifier: AGPL-3.0-only
"""Settings discovery (user + project .local.md files, env, flags) and token resolution.

Precedence, highest first: CLI flags → environment → project file → user file. The project
file may only set `project`; `url` and `token_cmd` come from the user file or the environment.
Whatever the url comes from, the token goes only to the instance it was configured for.
The token is resolved by running `token_cmd` (a user-authored shell command line —
`shell=True` is deliberate) and lives only in this process's memory. `run_token_cmd` starts it
the way a secret-store CLI can be trusted to behave: from `/`, stdin `/dev/null`, a session of
its own, its whole process group killed on timeout; `resolve_token` lets one run at a time.
"""

from __future__ import annotations

import fcntl
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .errors import ConfigError

KNOWN_KEYS = ("url", "token_cmd", "project")
USER_FILE = Path(".claude") / "gitlab-client.local.md"  # relative to $HOME
PROJECT_FILE = Path(".claude") / "gitlab-client.local.md"  # relative to a folder of the project: find_settings.search
# A checkout's own file must not choose where the user's token goes or what runs to fetch it:
# `url` alone would send the user-level token to that host, and `token_cmd` would run inside gl,
# out of sight of Claude Code's per-command permission prompt.
PROJECT_FILE_IGNORED = ("url", "token_cmd")
ENV_URL = "GITLAB_CLIENT_URL"
ENV_TOKEN = "GITLAB_CLIENT_TOKEN"
TOKEN_CMD_TIMEOUT = 60
# Waiting plus running stays under two minutes (45 + 60 s), the default limit on a Claude Code
# shell command, so gl reports its own timeout rather than being killed mid-run.
TOKEN_LOCK_WAIT = 45
_LOCK_POLL = 0.1


def parse_frontmatter(text: str) -> dict[str, str]:
    """Parse the leading `---` block: `key: value` lines and `key: |` block scalars only."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    i = 1
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.strip() == "---":
            break
        if not line.strip() or line.lstrip().startswith("#") or line[0].isspace():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if value == "|":
            block: list[str] = []
            while i < len(lines) and (not lines[i].strip() or lines[i][0].isspace()):
                block.append(lines[i])
                i += 1
            while block and not block[-1].strip():
                block.pop()
            indent = min((len(b) - len(b.lstrip()) for b in block if b.strip()), default=0)
            value = "\n".join(b[indent:] for b in block)
        elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


Warn = Callable[[str], None]


def _stderr_warn(message: str) -> None:
    print(message, file=sys.stderr)


def read_file_settings(path: Path, warn: Warn = _stderr_warn) -> dict[str, str]:
    if not os.path.isfile(path):  # unlike Path.is_file, also for a folder that can't be looked into
        return {}
    data = parse_frontmatter(path.read_text(encoding="utf-8"))
    for key in data:
        if key not in KNOWN_KEYS:
            warn(f"gl: warning: {path}: unknown setting '{key}' ignored")
    return {k: v for k, v in data.items() if k in KNOWN_KEYS and v}


@dataclass
class Settings:
    url: str
    token_cmd: str | None = None
    project: str | None = None
    token: str | None = None  # from GITLAB_CLIENT_TOKEN; when set, token_cmd is never run
    sources: dict[str, str] = field(default_factory=dict)


# gl appends /api/v4 and the path it was given, and check_write_policy sees only that path. So the url must not bring an
# API route of its own: `--url …/api/v4/projects/1/merge_requests/5/merge#` sent the merge call, with the harmless path behind the `#`,
# and a route that takes any path behind it (…/packages/maven/x) needs no `#`. A GitLab under /gitlab or /api/x is fine.
URL_PICKS_THE_CALL = re.compile(r"[?#]|/.*%|/api/+v4(/|$)|/\.\.?(/|$)")


def _origin(url: str) -> tuple[str, str]:
    """Scheme and host, the two that decide where a request goes. Compared as they stand: with a user name, another
    port or a trailing dot it is another instance."""
    parts = urllib.parse.urlsplit(url)
    scheme, host = parts.scheme.lower(), parts.netloc.lower()
    return scheme, host.removesuffix({"http": ":80", "https": ":443"}.get(scheme, ""))


def _check_token_is_for(url: str, source: str, *, own: str | None, token: str) -> None:
    """Refuse a url that isn't on the instance the token was configured for (`own`).

    The assistant composes gl's command lines while it reads other people's comments and job logs, so `--url` must not
    be able to send the token away; and GITLAB_CLIENT_URL alone would send a second instance the first one's token.
    """
    if own and _origin(url) == _origin(own):
        return
    where = f"{url} (from {'--url' if source == 'flag' else ENV_URL})"
    if own:
        raise ConfigError(f"{token} is for {own}, not {where}; for a second instance set both {ENV_URL} and {ENV_TOKEN}")
    raise ConfigError(f"no instance is configured for {token}, so it isn't sent to {where}; set {ENV_URL}")


def load_settings(
    *,
    cwd: Path,
    home: Path,
    env: Mapping[str, str],
    url_flag: str | None = None,
    project_flag: str | None = None,
    warn: Warn = _stderr_warn,
) -> Settings:
    user_path = home / USER_FILE
    project_path = cwd / PROJECT_FILE
    # The two have the same name, so in a home folder, or anywhere below one that is a git repository, this is the user file.
    same = os.path.realpath(project_path) == os.path.realpath(user_path)
    project_file = {} if same else read_file_settings(project_path, warn)
    for key in PROJECT_FILE_IGNORED:
        if project_file.pop(key, None) is not None:
            warn(f"gl: warning: {project_path}: '{key}' ignored — a project file may only set 'project'")
    user_file = read_file_settings(user_path, warn)
    layers = [
        ("user file", user_file),
        ("project file", project_file),
        ("env", {"url": env[ENV_URL]} if env.get(ENV_URL) else {}),
        ("flag", {k: v for k, v in (("url", url_flag), ("project", project_flag)) if v}),
    ]
    merged: dict[str, str] = {}
    sources: dict[str, str] = {}
    for name, layer in layers:
        for key, value in layer.items():
            merged[key] = value
            sources[key] = name

    url = merged.get("url")
    if not url:
        raise ConfigError(f"no GitLab URL configured — run gitlab-client-setup to create {user_path} (or set {ENV_URL})")
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"url must start with http:// or https:// (got {url!r}, from {sources['url']})")
    if URL_PICKS_THE_CALL.search(url.partition("://")[2]):
        raise ConfigError(f"url must be the address of GitLab itself, without /api/v4, ?, # or % (got {url!r}, from {sources['url']})")

    token = env.get(ENV_TOKEN) or None
    token_cmd = None if token else merged.get("token_cmd")
    if not token and not token_cmd:
        raise ConfigError(f"no token_cmd configured in {user_path} — run gitlab-client-setup (or set {ENV_TOKEN})")
    # Each token has the instance that is set where it is set: the environment, or the user file.
    env_url, file_url = env.get(ENV_URL), user_file.get("url")
    own = (env_url or file_url) if token else (file_url or env_url)
    _check_token_is_for(url, sources["url"], own=own, token=ENV_TOKEN if token else "token_cmd's token")
    return Settings(
        url=url.rstrip("/"),
        token_cmd=token_cmd,
        project=merged.get("project") or None,
        token=token,
        sources=sources,
    )


Runner = Callable[[str, float], Optional[subprocess.CompletedProcess]]


def run_token_cmd(cmd: str, timeout: float) -> subprocess.CompletedProcess | None:
    """Run `cmd` through the shell; its output as bytes, or None if it didn't finish in `timeout` s.

    From `/`: gl runs inside a checkout, and some secret-store CLIs read their current directory
    first (Keeper Commander runs a file named like its command as a command script, and takes a
    `config.json` as its config). stdin `/dev/null` and a session of its own: nobody can answer a
    prompt inside gl, and without a controlling terminal a prompt that opens /dev/tty (getpass)
    fails at once. When gl stops waiting — the timeout, Ctrl-C, SIGTERM, SIGHUP — its process group
    is killed; a descendant that starts a session of its own (`setsid`) is out of reach.
    """
    with signals_raise():
        proc = subprocess.Popen(
            cmd,
            shell=True,
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True  # its .output may hold the token: let it go here, unreferenced
        finally:
            if proc.returncode is None:
                _kill_group(proc)
    if timed_out:
        return None
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _exit_on_signal(signum: int, frame: object) -> None:
    for sig in (signal.SIGTERM, signal.SIGHUP):  # systemd sends both: the second must not break into the cleanup
        signal.signal(sig, lambda *_: None)
    raise SystemExit(128 + signum)


@contextmanager
def signals_raise() -> Iterator[None]:
    """Turn SIGTERM and SIGHUP into SystemExit while there is something to clean up (Ctrl-C already raises).

    token_cmd is in a session of its own, so a signal to gl's process group no longer reaches it;
    raising lets run_token_cmd's cleanup kill it instead of leaving it running unbounded, and
    Client.download remove its unfinished file. A signal gl was told to ignore (nohup) stays
    ignored; signal handlers exist only in the main thread.
    """
    saved = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) is signal.SIG_DFL:
                saved[sig] = signal.signal(sig, _exit_on_signal)
    try:
        yield
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)


def _kill_group(proc: subprocess.Popen) -> None:
    # Only while the leader is unreaped does its pid still name the group start_new_session made.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()


@contextmanager
def _token_lock(path: Path | None) -> Iterator[None]:
    """Hold an exclusive lock on `path` while token_cmd runs, waiting up to TOKEN_LOCK_WAIT.

    Each Keeper Commander sign-in rotates its saved session, so two at once can cost one of them
    that session. A lock that can't be opened (no path, a sandbox that blocks the cache directory)
    or a file system without flock leaves the run unlocked rather than failing it.
    """
    fd = _open_lock(path)
    if fd is None:
        yield
        return
    try:
        deadline = time.monotonic() + TOKEN_LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ConfigError(f"waited {TOKEN_LOCK_WAIT}s for other gl calls' token_cmd to finish; gave up") from None
                time.sleep(_LOCK_POLL)
            except OSError:
                break
        yield
    finally:
        os.close(fd)


def _open_lock(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Never passed to token_cmd (non-inheritable, and Popen closes other fds): one that outlived gl
        # must not keep holding the lock.
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
    except OSError:
        os.close(fd)
        return None
    # Someone else's file (a shared XDG_CACHE_HOME), or a FIFO or device: anyone who can open it could
    # hold it and stall every gl call, so leave the run unlocked instead.
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        return None
    return fd


def resolve_token(settings: Settings, *, lock_path: Path | None = None, run: Runner = run_token_cmd) -> str:
    """Run token_cmd and return the single line it prints. Never includes stdout in errors."""
    if settings.token:
        return settings.token
    assert settings.token_cmd, "load_settings guarantees token or token_cmd"
    with _token_lock(lock_path):
        try:
            proc = run(settings.token_cmd, TOKEN_CMD_TIMEOUT)
        except OSError as e:
            raise ConfigError(f"could not start token_cmd: {e.strerror or e}") from None
    if proc is None:
        raise ConfigError(f"token_cmd timed out after {TOKEN_CMD_TIMEOUT}s")
    stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
    suffix = f"; stderr: {stderr}" if stderr else ""
    if proc.returncode != 0:
        raise ConfigError(f"token_cmd exited {proc.returncode}{suffix}")
    stdout = _utf8(proc.stdout or b"")
    if stdout is None:
        raise ConfigError(f"token_cmd printed something that is not UTF-8{suffix}")
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    if len(lines) != 1:
        raise ConfigError(f"token_cmd must print exactly one non-empty line (got {len(lines)}){suffix}")
    return lines[0]


def _utf8(data: bytes) -> str | None:
    # None rather than an exception: a UnicodeDecodeError's .object would be the token's bytes.
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None
