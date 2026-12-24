# SPDX-License-Identifier: AGPL-3.0-only
import json

import pytest

from gitlab_client.errors import GlError
from gitlab_client.http import Client, Response
from gitlab_client.log import (
    clean_line,
    fetch_trace,
    grep,
    head,
    header_line,
    parse_trace,
    section_body,
    sections_summary,
    tail,
)

TRACE = (
    "\x1b[0KRunning with gitlab-runner 15.11.0\x1b[0;m\n"
    'section_start:1700000000:prepare_executor\r\x1b[0KPreparing the "docker" executor\x1b[0;m\n'
    "Using Docker executor with image python:3.11 ...\n"
    "section_end:1700000004:prepare_executor\r\x1b[0K\n"
    "section_start:1700000004:step_script[collapsed=true]\r\x1b[0K\x1b[32;1m$ pytest -q\x1b[0;m\n"
    "section_start:1700000005:download_deps\r\x1b[0KDownloading  10%\rDownloading  55%\rDownloading 100%\n"
    "section_end:1700000008:download_deps\r\x1b[0K\n"
    "FAILED tests/test_x.py::test_y - AssertionError\n"
    "\x1b[31;1mERROR: Job failed: exit code 1\x1b[0;m\n"
    "section_end:1700000031:step_script\r\x1b[0K\n"
    "section_start:1700000031:cleanup\r\x1b[0K\n"
    "Cleaning up project directory\n"
)
CLEAN = [
    "Running with gitlab-runner 15.11.0",
    'Preparing the "docker" executor',
    "Using Docker executor with image python:3.11 ...",
    "$ pytest -q",
    "Downloading 100%",
    "FAILED tests/test_x.py::test_y - AssertionError",
    "ERROR: Job failed: exit code 1",
    "Cleaning up project directory",
]
JOB = {"id": 5, "name": "test", "stage": "test", "status": "failed", "duration": 31.2, "web_url": "https://g/j/5"}
PROJECT_JSON = {"id": 42, "path_with_namespace": "group/proj", "default_branch": "main", "web_url": "u"}


def test_clean_line():
    assert clean_line("\x1b[32;1mgreen\x1b[0;m") == "green"
    assert clean_line("a\rb\rc") == "c"
    assert clean_line("keep\r") == "keep"
    assert clean_line("\x1b]0;title\x07text") == "text"
    assert clean_line("\x1b[32;1mgreen\x1b[0;m", strip_ansi=False) == "\x1b[32;1mgreen\x1b[0;m"


def test_parse_trace_sections_and_cleanup():
    lines, sections = parse_trace(TRACE)
    assert lines == CLEAN
    assert [(s.name, s.start_line, s.end_line, s.duration) for s in sections] == [
        ("prepare_executor", 1, 3, 4),
        ("step_script", 3, 7, 27),
        ("download_deps", 4, 5, 3),  # nested inside step_script
        ("cleanup", 7, 8, None),
    ]
    assert sections_summary(sections) == [
        "prepare_executor · 2 lines · 4s",
        "step_script · 4 lines · 27s",
        "download_deps · 1 lines · 3s",
        "cleanup · 1 lines · unterminated",
    ]
    assert section_body(lines, sections, "step_script") == CLEAN[3:7]
    assert section_body(lines, sections, "nope") is None


# As the runner writes it when the script's last output has no newline: its next marker comes right behind.
UNTERMINATED = (
    "section_start:1:step_script\r\x1b[0K\x1b[0K\x1b[36;1mExecuting script\x1b[0;m\n"
    "$ curl --fail-with-body https://x\n"
    '\x1b[31m{"error":"permission denied for deploy key"}\x1b[0m'
    "section_end:2:step_script\r\x1b[0Ksection_start:2:cleanup_file_variables\r\x1b[0K\x1b[0K\x1b[36;1mCleaning up project directory\x1b[0;m\n"
    "section_end:3:cleanup_file_variables\r\x1b[0K\x1b[31;1mERROR: Job failed: exit code 22\n\x1b[0;m"
)


def test_blank_lines_are_kept():
    assert parse_trace("a\n\nb\n")[0] == ["a", "", "b"]


def test_the_last_output_survives_without_a_trailing_newline():
    lines, sections = parse_trace(UNTERMINATED)
    error = '{"error":"permission denied for deploy key"}'
    assert lines[:5] == ["Executing script", "$ curl --fail-with-body https://x", error, "Cleaning up project directory", "ERROR: Job failed: exit code 22"]
    assert section_body(lines, sections, "step_script") == lines[:3]
    assert section_body(lines, sections, "cleanup_file_variables") == ["Cleaning up project directory"]
    assert parse_trace(UNTERMINATED, strip_ansi=False)[0][2] == f"\x1b[31m{error}\x1b[0m"


def test_progress_bar_right_before_a_marker_keeps_its_last_state():
    lines, sections = parse_trace("section_start:1:a\r\x1b[0K\nDownloading 10%\rDownloading 100%\rsection_end:2:a\r\x1b[0K\n")
    assert lines == ["Downloading 100%"] == section_body(lines, sections, "a")


def test_a_marker_only_quoted_in_the_output_is_text():
    # GitLab takes it for a marker only with \\r ESC[0K behind it; `set -x` and `cat` show the source of one.
    quoted = "+ echo -e '\\e[0Ksection_start:1:my_section\\r\\e[0KMy header'"
    lines, sections = parse_trace(quoted + "\n\x1b[0Ksection_start:1:my_section\r\x1b[0KMy header\n\x1b[0Ksection_end:4:my_section\r\x1b[0K\n")
    assert lines == [quoted, "My header"]
    assert [(s.name, s.start_line, s.end_line, s.duration) for s in sections] == [("my_section", 1, 2, 3)]


def test_parse_trace_raw_keeps_ansi():
    lines, sections = parse_trace(TRACE, strip_ansi=False)
    assert "\x1b[32;1m$ pytest -q" in lines[3]
    assert [s.name for s in sections] == ["prepare_executor", "step_script", "download_deps", "cleanup"]


def test_views():
    lines = [f"l{i}" for i in range(10)]
    assert tail(lines, 3) == ["l7", "l8", "l9"] and tail(lines, 0) == lines
    assert head(lines, 2) == ["l0", "l1"] and head(lines, 0) == lines
    assert grep(lines, "L[28]", context=1) == ["2: l1", "3: l2", "4: l3", "--", "8: l7", "9: l8", "10: l9"]
    assert grep(lines, "zzz") == []


def test_fetch_trace_caches_terminal_jobs(client, opener, tmp_path):
    cache = tmp_path / "c"
    opener.add(200, JOB).add(200, b"line1\nline2\n")
    job, path, size = fetch_trace(client, 42, 5, cache)
    assert job == JOB and path == cache / "job-5.final.log" and size == 12 and path.read_bytes() == b"line1\nline2\n"
    assert opener.requests[0].full_url.endswith("/projects/42/jobs/5")
    assert opener.requests[1].full_url.endswith("/projects/42/jobs/5/trace")
    assert opener.requests[1].get_header("Accept") is None

    opener.add(200, JOB)  # cached: only the job lookup happens
    assert fetch_trace(client, 42, 5, cache)[2] == 12
    assert len(opener.requests) == 3

    opener.add(200, JOB).add(200, b"new\n")
    assert fetch_trace(client, 42, 5, cache, refresh=True)[2] == 4

    opener.add(200, dict(JOB, status="running")).add(200, b"partial\n")
    assert fetch_trace(client, 42, 5, cache)[2] == 8


def test_trace_read_while_running_is_not_served_once_the_job_failed(client, opener, tmp_path):
    cache = tmp_path / "c"
    opener.add(200, dict(JOB, status="running")).add(200, b"line1\n")
    fetch_trace(client, 42, 5, cache)

    opener.add(200, JOB).add(200, b"line1\nfatal: boom\n")
    _, path, size = fetch_trace(client, 42, 5, cache)
    assert path.read_bytes() == b"line1\nfatal: boom\n" and size == 18


def test_skipped_job_that_ran_later_is_downloaded_again(client, opener, tmp_path):
    # Retrying an earlier job makes GitLab run a skipped one under the id it already has.
    opener.add(200, dict(JOB, status="skipped")).add(200, b"")
    fetch_trace(client, 42, 5, tmp_path)

    opener.add(200, JOB).add(200, b"fatal: boom\n")
    assert fetch_trace(client, 42, 5, tmp_path)[2] == 12


def test_trace_cached_by_0_3_0_is_not_trusted(client, opener, tmp_path):
    # Up to 0.3.0 a running job's trace went into the same job-<id>.log a finished job was served from.
    (tmp_path / "job-5.log").write_bytes(b"line1\n")
    opener.add(200, JOB).add(200, b"line1\nfatal: boom\n")
    assert fetch_trace(client, 42, 5, tmp_path)[2] == 18


def test_failed_download_is_not_cached_as_the_log(client, opener, tmp_path):
    opener.add(200, JOB).add(500, b"oops")
    with pytest.raises(GlError):
        fetch_trace(client, 42, 5, tmp_path)
    assert list(tmp_path.iterdir()) == []

    opener.add(200, JOB).add(200, b"line1\nfatal: boom\n")
    assert fetch_trace(client, 42, 5, tmp_path)[2] == 18


def test_download_that_was_cut_off_is_an_error_and_not_cached(client, opener, tmp_path):
    opener.add(200, JOB).add(200, b"line1\n", {"Content-Length": "18"})
    with pytest.raises(GlError, match="cut off after 6 of 18 bytes"):
        fetch_trace(client, 42, 5, tmp_path)

    opener.add(200, JOB).add(200, b"line1\nfatal: boom\n", {"Content-Length": "18"})
    assert fetch_trace(client, 42, 5, tmp_path)[2] == 18


def test_two_readers_of_one_job_each_get_the_whole_log(tmp_path):
    # `gl log 5 --sections` and `gl log 5 --grep x` side by side, the second starting while the first still downloads.
    class Overlapping(Client):
        second = None

        def request(self, method, path, **kwargs):
            if not path.endswith("/trace"):
                return Response(200, {}, json.dumps(JOB).encode())
            out = kwargs["stream_to"]
            out.write(b"line1\n")
            out.flush()
            assert list(tmp_path.glob("*.part"))  # next to the log, so the rename never crosses file systems
            if self.second is None:
                self.second = ()
                self.second = fetch_trace(self, 42, 5, tmp_path)
            out.write(b"fatal: boom\n")
            return Response(200, {"content-length": "18"}, b"", bytes_written=18)

    client = Overlapping("https://gitlab.example.com", "tok")
    assert fetch_trace(client, 42, 5, tmp_path) == client.second == (JOB, tmp_path / "job-5.final.log", 18)
    assert [p.name for p in tmp_path.iterdir()] == ["job-5.final.log"]
    assert (tmp_path / "job-5.final.log").read_bytes() == b"line1\nfatal: boom\n"


def test_unwritable_cache_dir_is_a_clean_error(run_gl, opener, tmp_path):
    # A sandboxed client may allow the network but not ~/.cache: say where and what to do, no traceback.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    opener.add(200, PROJECT_JSON).add(200, JOB)
    code, _, err = run_gl("log", "5", "--project", "group/proj", env={"XDG_CACHE_HOME": str(blocker)})
    assert code == 2
    assert str(blocker / "gitlab-client") in err and "XDG_CACHE_HOME" in err


def test_header_line():
    assert header_line(JOB, 12) == "job 5 test · stage test · failed · 31s · 12 bytes · https://g/j/5"
    assert header_line({"id": 5, "name": "t", "stage": "s", "status": "running", "duration": None, "web_url": "u"}, 0) == "job 5 t · stage s · running · - · 0 bytes · u"


def test_gl_log_cli(run_gl, opener):
    # First call downloads and caches (status=failed is terminal).
    opener.add(200, PROJECT_JSON).add(200, JOB).add(200, TRACE.encode())
    code, out, err = run_gl("log", "5", "--project", "group/proj", "--sections")
    assert code == 0, err
    assert out.splitlines()[0] == f"job 5 test · stage test · failed · 31s · {len(TRACE.encode())} bytes · https://g/j/5"
    assert "step_script · 4 lines · 27s" in out

    opener.add(200, PROJECT_JSON).add(200, JOB)  # served from cache from here on
    code, out, _ = run_gl("log", "5", "--project", "group/proj", "--section", "step_script", "--grep", "failed")
    assert code == 0 and out.splitlines()[1:] == ["3: FAILED tests/test_x.py::test_y - AssertionError", "4: ERROR: Job failed: exit code 1"]

    opener.add(200, PROJECT_JSON).add(200, JOB)
    code, out, _ = run_gl("log", "5", "--project", "group/proj", "--tail", "2")
    assert out.splitlines()[1:] == ["ERROR: Job failed: exit code 1", "Cleaning up project directory"]

    opener.add(200, PROJECT_JSON).add(200, JOB)
    code, out, _ = run_gl("log", "5", "--project", "group/proj")
    assert code == 0 and out.splitlines()[1:] == CLEAN  # fewer than 150 lines → whole log

    opener.add(200, PROJECT_JSON).add(200, JOB)
    code, out, err = run_gl("log", "5", "--project", "group/proj", "--tail", "0")
    assert code == 0 and "printing the whole log" in err

    opener.add(200, PROJECT_JSON).add(200, JOB)
    code, out, err = run_gl("log", "5", "--project", "group/proj", "--head", "0")
    assert code == 0 and "printing the whole log" in err and out.splitlines()[1:] == CLEAN

    opener.add(200, PROJECT_JSON).add(200, JOB)
    code, out, err = run_gl("log", "5", "--project", "group/proj", "--section", "nope")
    assert code == 1 and "no section named 'nope'" in err


def test_log_rejects_head_with_tail(run_gl):
    code, _, err = run_gl("log", "5", "--head", "2", "--tail", "3", "--project", "group/proj")
    assert code == 2 and "--head and --tail are mutually exclusive" in err
