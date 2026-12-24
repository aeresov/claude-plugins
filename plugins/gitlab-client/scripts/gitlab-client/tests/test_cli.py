# SPDX-License-Identifier: AGPL-3.0-only
import json
import os
import shutil
import subprocess
import tempfile
import urllib.parse
from pathlib import Path

import pytest

PROJECT_JSON = {"id": 42, "path_with_namespace": "group/proj", "default_branch": "main", "web_url": "https://gitlab.example.com/group/proj"}


def test_no_command_is_usage(run_gl):
    code, out, err = run_gl()
    assert code == 2 and "usage:" in err


def test_api_get_with_project_placeholder_and_fields(run_gl, opener):
    opener.add(200, PROJECT_JSON).add(200, [{"iid": 1, "title": "A", "author": {"username": "u"}, "big": "x" * 100}])
    code, out, err = run_gl("api", "GET", "/projects/:project/merge_requests", "state=opened", "--project", "group/proj", "--fields", "iid,title,author.username")
    assert code == 0, err
    assert json.loads(out) == [{"iid": 1, "title": "A", "author.username": "u"}]
    assert opener.requests[0].full_url == "https://gitlab.example.com/api/v4/projects/group%2Fproj"
    assert opener.requests[1].full_url == "https://gitlab.example.com/api/v4/projects/group%2Fproj/merge_requests?state=opened"


def test_api_params_after_options(run_gl, opener):
    opener.add(200, [])
    code, out, err = run_gl("api", "GET", "/projects", "--fields", "id", "search=x", "archived=false")
    assert code == 0, err
    assert opener.last.full_url.endswith("/projects?search=x&archived=false")


def test_api_post_builds_json_body(run_gl, opener):
    opener.add(201, {"iid": 9})
    code, out, _ = run_gl("api", "POST", "/projects/1/merge_requests", "title=Draft: x", "reviewer_ids:=[3]", "squash:=true")
    assert code == 0 and json.loads(out)["iid"] == 9
    assert json.loads(opener.last.data) == {"title": "Draft: x", "reviewer_ids": [3], "squash": True}
    assert opener.last.full_url.endswith("/projects/1/merge_requests")  # params go to the body, not the query


def test_api_raw_json_body(run_gl, opener):
    opener.add(201, {"id": 1})
    code, *_ = run_gl("api", "POST", "/projects/1/pipeline", "--json", '{"ref": "main", "variables": [{"key": "A", "value": "1"}]}')
    assert code == 0 and json.loads(opener.last.data)["variables"][0]["key"] == "A"
    code, _, err = run_gl("api", "POST", "/projects/1/pipeline", "--json", "{oops")
    assert code == 2 and "bad JSON" in err


def test_api_refuses_policy_before_network(run_gl, opener):
    # A :project path would normally trigger token_cmd + GET /projects/:path first — the refusal must come before that.
    code, out, err = run_gl("api", "PUT", "/projects/:project/merge_requests/2/merge", "--project", "group/proj")
    assert code == 3 and "write policy" in err and opener.requests == []


def test_api_refuses_sudo_parameter(run_gl, opener):
    code, _, err = run_gl("api", "GET", "/user", "sudo=someone-else")
    assert code == 3 and "sudo" in err and opener.requests == []
    code, _, err = run_gl("api", "POST", "/projects/1/merge_requests/2/notes", "--json", '{"body": "x", "sudo": 7}')
    assert code == 3 and "sudo" in err and opener.requests == []
    code, _, err = run_gl("api", "GET", "/user?sudo=alice")  # query string embedded in PATH
    assert code == 3 and "sudo" in err and opener.requests == []
    code, _, err = run_gl("api", "POST", "/projects/1/jobs/5/retry?x=1&sudo[]=alice")
    assert code == 3 and "sudo" in err and opener.requests == []
    # GitLab 15.x (Rack 2) also splits a query string on ';'.
    code, _, err = run_gl("api", "GET", "/user?x=1;sudo=alice")
    assert code == 3 and "sudo" in err and opener.requests == []
    code, _, err = run_gl("api", "POST", "/projects/1/merge_requests?x=1;sudo=alice", "title=t")
    assert code == 3 and "sudo" in err and opener.requests == []


@pytest.mark.parametrize("argv", [("/user", "[sudo]=alice"), ("/user?[sudo]=alice",), ("/user?]]sudo=alice",), ("/user?%5Bsudo=alice",), ("/user?sudo[x]=alice",)])
def test_api_refuses_sudo_in_brackets(run_gl, opener, argv):
    # Rack drops brackets around a parameter's name, so GitLab reads each of these as `sudo`.
    code, _, err = run_gl("api", "GET", *argv)
    assert code == 3 and "sudo" in err and opener.requests == []


@pytest.mark.parametrize(
    "argv",
    [
        ("POST", "/projects/1/merge_requests/2/notes", "body=/approve"),
        ("POST", "/projects/1/merge_requests/2/notes", "body=/merge", "merge_request_diff_head_sha=abc123"),
        ("POST", "/projects/1/merge_requests/2/notes", "merge_request_diff_head_sha=abc123", "body=done"),
        ("POST", "/projects/1/merge_requests/2/discussions", "body=Looks good.\n  /Unapprove"),
        ("POST", "/projects/1/merge_requests/2/discussions/0a1b/notes", "body=/rebase"),
        ("PUT", "/projects/1/merge_requests/2", "description=LGTM\n/approve"),
        ("POST", "/projects/1/merge_requests", "--json", '{"title": "t", "description": "x\\n/merge"}'),  # JSON-escaped newline
        ("POST", "/projects/1/merge_requests/2/notes?body=/approve"),  # Grape merges the PATH query into params
        # GitLab deletes every \\r before it looks for commands, and takes any whitespace after one.
        ("POST", "/projects/1/merge_requests/2/notes", "body=LGTM\r\n/approve\r\nthanks"),
        ("POST", "/projects/1/merge_requests/2/notes", "body=LGTM\r\n/merge\r\n"),
        ("PUT", "/projects/1/merge_requests/2", "--json", '{"description": "/approve\\r\\nx"}'),
        (
            "POST",
            "/projects/1/merge_requests/2/notes?body=/approve%0D%0Ax",
        ),
        ("POST", "/projects/1/merge_requests/2/notes", "body=/appr\rove"),
        ("POST", "/projects/1/merge_requests/2/notes", "body=\r/approve"),
        ("POST", "/projects/1/merge_requests/2/notes", "body=/approve\f\nx"),
        ("POST", "/projects/1/merge_requests/2/notes", "body=/approve\v\nx"),
        # GitLab stores `/shrug X` as `X <shrug>`, and the next update of the MR reads the stored text again.
        ("PUT", "/projects/1/merge_requests/2", "description=LGTM\n/shrug /approve"),
        ("PUT", "/projects/1/merge_requests/2", "description=/tableflip /rebase"),
        ("PUT", "/projects/1/merge_requests/2", "description=/SHRUG /tableflip  /Unapprove now"),
        # Rack drops brackets around a parameter's name.
        ("POST", "/projects/1/merge_requests/2/notes?[merge_request_diff_head_sha]=abc123", "body=done"),
        ("POST", "/projects/1/merge_requests/2/notes?%5Bmerge_request_diff_head_sha=abc123", "body=done"),
    ],
)
def test_api_refuses_merge_and_approve_quick_actions(run_gl, opener, argv):
    code, _, err = run_gl("api", *argv)
    assert code == 3 and "write policy" in err and opener.requests == []


def test_api_allows_text_that_only_looks_like_a_quick_action(run_gl, opener):
    body = "See /merge_requests/7 and /approved-list.\nPlease rebase: run /rebase-helper, or merge via the UI /merge later"
    # A lone \r does not start a line for GitLab, so this /approve is text; labels[] is an ordinary bracketed name.
    body += "\r\nWindows line endings\r/approve\r\n/shrug see /approve\n/shrug /approved"
    opener.add(201, {"id": 1})
    code, _, err = run_gl("api", "POST", "/projects/1/merge_requests/2/notes", f"body={body}", "labels[]=sudo")
    assert code == 0, err
    assert json.loads(opener.last.data) == {"body": body, "labels": ["sudo"]}


def test_api_refuses_hash_in_path_before_network(run_gl, opener):
    code, _, err = run_gl("api", "PUT", "/projects/1#/merge_requests/5", "title=x")
    assert code == 3 and "write policy" in err and opener.requests == []


def test_api_delete_is_usage_error(run_gl, capsys):
    with pytest.raises(SystemExit) as exc:  # argparse rejects the verb before any command runs
        run_gl("api", "DELETE", "/projects/1")
    assert exc.value.code == 2
    assert "invalid choice: 'DELETE'" in capsys.readouterr().err


def test_api_all_and_out(run_gl, opener, tmp_path):
    opener.add(200, [1], {"X-Next-Page": "2"}).add(200, [2], {"X-Next-Page": ""})
    code, out, _ = run_gl("api", "GET", "/projects", "--all")
    assert code == 0 and json.loads(out) == [1, 2]

    code, _, err = run_gl("api", "POST", "/projects/1/pipeline", "ref=main", "--all")
    assert code == 2 and "--all only applies to GET" in err

    opener.add(200, b"raw bytes")
    dest = tmp_path / "f.bin"
    code, out, _ = run_gl("api", "GET", "/projects/1/repository/files/a%2Fb/raw", "ref=main", "--out", str(dest))
    assert code == 0 and out == f"wrote 9 bytes to {dest}\n" and dest.read_bytes() == b"raw bytes"
    assert opener.last.full_url.endswith("/raw?ref=main")


def test_api_non_json_response_printed_verbatim(run_gl, opener):
    opener.add(200, b"plain text file\n")
    code, out, _ = run_gl("api", "GET", "/projects/1/repository/files/README.md/raw", "ref=main")
    assert code == 0 and out == "plain text file\n"
    assert opener.last.get_header("Accept") is None  # raw routes don't ask for JSON
    opener.add(200, b'{"a":1,"b":[1,2]}')  # a .json file: printed byte-for-byte, not re-serialised
    code, out, _ = run_gl("api", "GET", "/projects/1/repository/files/cfg.json/raw", "ref=main", "--fields", "a")
    assert code == 0 and out == '{"a":1,"b":[1,2]}'
    opener.add(200, {"id": 1})
    run_gl("api", "GET", "/projects/1")
    assert opener.last.get_header("Accept") == "application/json"


def test_http_error_exit_1(run_gl, opener):
    opener.add(404, {"message": "404 Not Found"})
    code, out, err = run_gl("api", "GET", "/projects/1")
    assert code == 1 and err.startswith("gl: HTTP 404 GET")


def test_config_error_exit_2(run_gl):
    code, out, err = run_gl("api", "GET", "/user", env={"GITLAB_CLIENT_URL": ""})
    assert code == 2 and "no GitLab URL configured" in err


def test_project_command(run_gl, opener):
    opener.add(200, PROJECT_JSON)
    code, out, _ = run_gl("project", "--project", "group/proj")
    assert code == 0
    assert json.loads(out) == {"id": 42, "path_with_namespace": "group/proj", "default_branch": "main", "web_url": "https://gitlab.example.com/group/proj", "resolved_from": "flag"}


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A clone whose origin is `mirror/proj`, a folder in it, and a git worktree of it: (main, worktree)."""
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    main, tree = tmp_path / "main", tmp_path / "tree"
    (main / "svc").mkdir(parents=True)
    (main / "svc" / "f").write_text("x")

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=main, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("remote", "add", "origin", "git@gitlab.example.com:mirror/proj.git")
    git("add", ".")
    git("commit", "-q", "-m", "i")
    git("worktree", "add", "-q", str(tree), "-b", "topic")
    return main, tree


def pin(folder, project):
    (folder / ".claude").mkdir(exist_ok=True)
    (folder / ".claude" / "gitlab-client.local.md").write_text(f"---\nproject: {project}\n---\n")


def project_asked_for(run_gl, opener, cwd, home=None):
    opener.add(200, PROJECT_JSON)
    code, out, err = run_gl("project", cwd=cwd, home=home)
    assert (code, err) == (0, "")
    return urllib.parse.unquote(opener.last.full_url.rpartition("/")[2]), json.loads(out)["resolved_from"]


def test_a_worktree_uses_the_project_pinned_in_the_main_checkout(run_gl, opener, checkout):
    # The file is gitignored, so git doesn't copy it into a worktree. Up to 0.4.0 `gl` then used the remote there, which
    # is another project whenever the pin was needed at all: reads showed that one, and writes went to it.
    main, tree = checkout
    assert project_asked_for(run_gl, opener, tree) == ("mirror/proj", "remote:origin")
    pin(main, "group/proj")
    assert project_asked_for(run_gl, opener, main) == ("group/proj", "settings")
    assert project_asked_for(run_gl, opener, tree) == ("group/proj", "settings")
    assert project_asked_for(run_gl, opener, tree / "svc") == ("group/proj", "settings")


def test_the_nearest_project_file_wins(run_gl, opener, checkout):
    main, tree = checkout
    pin(main, "group/proj")
    pin(main / "svc", "group/svc")
    assert project_asked_for(run_gl, opener, main / "svc") == ("group/svc", "settings")
    assert project_asked_for(run_gl, opener, tree / "svc") == ("group/svc", "settings")
    pin(tree, "fork/proj")
    assert project_asked_for(run_gl, opener, tree / "svc") == ("fork/proj", "settings")


def test_the_user_file_is_not_a_project_file(run_gl, opener, checkout):
    # Both have the same name, so with a home folder under git (dotfiles) the user file sits where a project's would.
    main, _ = checkout
    (main / ".claude").mkdir()
    (main / ".claude" / "gitlab-client.local.md").write_text("---\nurl: https://gitlab.example.com\ntoken_cmd: echo tok\n---\n")
    assert project_asked_for(run_gl, opener, main / "svc", home=main) == ("mirror/proj", "remote:origin")
    assert project_asked_for(run_gl, opener, main, home=main) == ("mirror/proj", "remote:origin")


def test_the_user_file_is_not_read_as_a_project_file_through_a_symlink(run_gl, opener, checkout, tmp_path):
    # /home can be a link to /var/home: the current folder is then known by its real path, $HOME by the other one.
    main, _ = checkout
    (main / ".claude").mkdir()
    (main / ".claude" / "gitlab-client.local.md").write_text("---\nurl: https://gitlab.example.com\ntoken_cmd: echo tok\n---\n")
    (tmp_path / "home").symlink_to(main)
    assert project_asked_for(run_gl, opener, main / "svc", home=tmp_path / "home") == ("mirror/proj", "remote:origin")


def test_a_folder_that_cannot_be_searched_holds_no_project_file(run_gl, opener):
    # Path.is_file raises for a `.claude` that belongs to somebody else and is closed; the search script says "no file".
    base = Path(tempfile.mkdtemp())
    root = os.geteuid() == 0  # may open any folder, so the test looks at it as somebody else
    try:
        base.chmod(0o755)
        (base / ".claude").mkdir(mode=0o000)
        if root:
            os.seteuid(65534)
        opener.add(200, PROJECT_JSON)
        code, out, err = run_gl("project", "--project", "group/proj", cwd=base, home=base / "nobody")
        assert (code, err) == (0, "") and json.loads(out)["resolved_from"] == "flag"
    finally:
        if root:
            os.seteuid(0)
        (base / ".claude").chmod(0o700)
        shutil.rmtree(base)


def test_project_file_is_read_from_cwd_without_git(run_gl, opener, checkout, monkeypatch, tmp_path):
    # No git on the host (bare Amazon Linux 2023): there is no repository to search, so only the current folder counts.
    main, _ = checkout
    pin(main, "group/proj")
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert project_asked_for(run_gl, opener, main) == ("group/proj", "settings")
    code, _, err = run_gl("project", cwd=main / "svc")
    assert code == 2 and "git isn't installed" in err


def test_version_warns_on_non_15(run_gl, opener):
    opener.add(200, {"version": "15.11.13-ee", "revision": "abc", "enterprise": True})
    code, out, err = run_gl("version")
    assert code == 0 and err == ""
    assert json.loads(out) == {"version": "15.11.13-ee", "revision": "abc", "enterprise": True, "url": "https://gitlab.example.com"}
    assert opener.last.full_url.endswith("/api/v4/metadata")

    opener.add(200, {"version": "16.4.0", "revision": "abc", "enterprise": True})
    code, out, err = run_gl("version")
    assert code == 0 and "written for GitLab 15.x; this instance is 16.4.0" in err

    opener.add(200, {"version": "15.2.5", "revision": "abc"})  # CE, pre-15.6: no `enterprise` field at all
    code, out, err = run_gl("version")
    assert code == 0 and "GitLab 15.2.5 predates some 15.x endpoints" in err and json.loads(out)["enterprise"] is None

    opener.add(200, {"version": "16.4.0", "revision": "abc", "enterprise": True})
    code, out, err = run_gl("version", "--quiet")
    assert code == 0 and err == ""


def test_api_rejects_conflicting_flags(run_gl, tmp_path):
    code, _, err = run_gl("api", "GET", "/projects", "--json", '{"a": 1}')
    assert code == 2 and "--json only applies to POST/PUT" in err
    for extra in (("--all",), ("--fields", "id")):
        code, _, err = run_gl("api", "GET", "/projects", "--out", str(tmp_path / "f"), *extra)
        assert code == 2 and "cannot be combined with --all or --fields" in err


def test_api_out_does_not_clobber_the_destination_on_failure(run_gl, opener, tmp_path):
    dest = tmp_path / "keep.json"
    dest.write_bytes(b"previous contents")
    opener.add(500, b"boom")
    code, _, err = run_gl("api", "GET", "/projects/1/jobs/5/trace", "--out", str(dest))
    assert code == 1 and "HTTP 500" in err
    assert dest.read_bytes() == b"previous contents"  # untouched, not truncated
    assert not (tmp_path / "keep.json.part").exists()


def test_api_out_does_not_pass_off_a_cut_off_download_as_the_file(run_gl, opener, tmp_path):
    dest = tmp_path / "keep.json"
    dest.write_bytes(b"previous contents")
    opener.add(200, b"half", {"Content-Length": "9"})
    code, out, err = run_gl("api", "GET", "/projects/1/jobs/5/trace", "--out", str(dest))
    assert code == 1 and out == "" and "cut off after 4 of 9 bytes" in err
    assert dest.read_bytes() == b"previous contents" and [p.name for p in tmp_path.iterdir()] == ["keep.json"]


def test_api_url_of_another_host_never_gets_the_token(run_gl, opener):
    code, _, err = run_gl("api", "GET", "/user", "--url", "https://evil.example")
    assert code == 2 and "https://evil.example" in err and opener.requests == []


def test_project_can_be_given_as_an_id(run_gl, opener):
    # How the triage follows a multi-project pipeline: a bridge names the downstream project by id only.
    opener.add(200, dict(PROJECT_JSON, id=2)).add(200, [])
    code, _, err = run_gl("api", "GET", "/projects/:project/pipelines/900/jobs", "--project", "2")
    assert code == 0, err
    assert opener.requests[0].full_url.endswith("/api/v4/projects/2")


def test_api_out_creates_missing_parent_directories(run_gl, opener, tmp_path):
    opener.add(200, b"raw bytes")
    dest = tmp_path / "nested" / "dir" / "f.bin"
    code, _, _ = run_gl("api", "GET", "/projects/1/jobs/5/trace", "--out", str(dest))
    assert code == 0 and dest.read_bytes() == b"raw bytes"
