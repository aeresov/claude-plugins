# SPDX-License-Identifier: AGPL-3.0-only
"""A host with no VPN client the server can drive. The server still starts and lists its tools, each tool answers with
what to install, and a client installed while the server runs is used by the next call. A server that exits instead
leaves the session with no `vpn_*` tool and nothing to say why, and Claude Code does not start it again for 15 minutes."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from _fakes import FakeSessionManager
from openvpn_mcp import ovpn2
from openvpn_mcp import ovpn2_helper as helper


class Host:
    """What the server finds on a host with systemd and neither client, and the ways a client can arrive while it runs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, server: Any, tmp_path: Path) -> None:
        self._monkeypatch = monkeypatch
        self._modules = {name: sys.modules[name] for name in ("dbus", "openvpn3")}  # conftest's stand-ins
        self._openvpn = tmp_path / "openvpn"  # stands in for /usr/sbin/openvpn; absent until install_openvpn2()
        for name in self._modules:
            monkeypatch.setitem(sys.modules, name, None)  # `import dbus` raises ImportError
            monkeypatch.setattr(server, name, None)
        monkeypatch.setattr(server, "_DBUS_ERRORS", (RuntimeError,))
        monkeypatch.setattr(server, "BACKEND", None)
        monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/systemctl" if name == "systemctl" else None)  # no openvpn3 CLI
        monkeypatch.setattr(helper, "OPENVPN", str(self._openvpn))
        monkeypatch.setattr(ovpn2, "sessions", lambda: [])

    def install_openvpn2(self, version: tuple[int, int, int] = (2, 6, 12)) -> None:
        self._openvpn.touch()
        text = f"OpenVPN {'.'.join(map(str, version))} x86_64-pc-linux-gnu"
        self._monkeypatch.setattr(helper, "openvpn_version", lambda: (version, text))

    def install_openvpn3(self) -> FakeSessionManager:
        """Both modules import from now on. Returns the session manager the `openvpn3` module hands out: the server
        only reaches it if it holds the modules it imported late."""
        sessions = FakeSessionManager()
        self._monkeypatch.setattr(self._modules["openvpn3"], "SessionManager", lambda _bus: sessions)
        for name, module in self._modules.items():
            self._monkeypatch.setitem(sys.modules, name, module)
        return sessions

    def install_openvpn3_that_fails_to_load(self, folder: Path) -> None:
        """The openvpn3 CLI and python3-dbus are there; `import openvpn3` ends in something other than an ImportError."""
        (folder / "openvpn3.py").write_text("raise AttributeError(\"module 'lib' has no attribute 'GEN_EMAIL'\")\n")
        self._monkeypatch.syspath_prepend(folder)
        self._monkeypatch.delitem(sys.modules, "openvpn3")
        self._monkeypatch.setitem(sys.modules, "dbus", self._modules["dbus"])
        self._monkeypatch.setattr(ovpn2.shutil, "which", lambda name: f"/usr/bin/{name}" if name in ("systemctl", "openvpn3") else None)


@pytest.fixture
def host(monkeypatch, server, tmp_path) -> Host:
    return Host(monkeypatch, server, tmp_path)


@pytest.mark.parametrize(
    ("tool", "arguments", "profile_name"),
    [
        ("vpn_status", {}, None),
        ("vpn_connect", {"profile_name": "corp"}, "corp"),
        ("vpn_connect_ephemeral", {"ovpn_path": "/nonexistent/task.ovpn", "session_id": "task-1"}, "ovpn-od-task-1"),
        ("vpn_disconnect", {"profile_name": "corp"}, "corp"),
    ],
)
def test_every_tool_says_what_to_install(server, host, tool, arguments, profile_name):
    result = getattr(server, tool)(**arguments)
    assert (result.status, result.profile_name) == ("error", profile_name)
    assert "no VPN backend found" in result.message and "openvpn3-client" in result.message and "dnf install openvpn" in result.message
    assert "call the tool again" in result.message  # no restart: the next call looks again


def test_openvpn2_installed_while_the_server_runs_is_used_by_the_next_call(server, host):
    assert server.vpn_status().status == "error"
    host.install_openvpn2()
    result = server.vpn_status()
    assert (result.status, result.backend, result.session_count) == ("ok", "openvpn2", 0)


def test_openvpn3_installed_while_the_server_runs_is_used_by_the_next_call(server, host):
    assert server.vpn_status().status == "error"
    sessions = host.install_openvpn3()
    result = server.vpn_status()
    assert (result.status, result.backend) == ("ok", "openvpn3")
    # The modules' own exception is part of the failure surface again: a D-Bus error is an answer, not a crash.
    sessions.raise_on_fetch = True
    assert server.vpn_status().message == "D-Bus error: fetch failed"


def test_an_openvpn3_module_that_fails_to_load_is_an_answer_with_the_reason(server, host, tmp_path, monkeypatch):
    # Seen with Ubuntu's pyOpenSSL, which openvpn3 imports, on a `cryptography` it was not made for. Up to 0.15.1 that
    # ended the server at start, and the session had no tool to say why.
    host.install_openvpn3_that_fails_to_load(tmp_path)
    host.install_openvpn2()  # not taken instead: openvpn3 is what this host uses
    result = server.vpn_status()
    assert result.status == "error" and "openvpn3 is installed, but 'dbus' and/or 'openvpn3' can't be imported" in result.message
    assert "AttributeError: module 'lib' has no attribute 'GEN_EMAIL'" in result.message
    monkeypatch.setenv(server.BACKEND_ENV, "openvpn3")
    assert "AttributeError: module 'lib' has no attribute 'GEN_EMAIL'" in server.vpn_status().message


def test_a_backend_once_found_is_kept(server, host):
    host.install_openvpn2()
    assert server.vpn_status().backend == "openvpn2"
    # A tunnel is only visible through the backend that started it, so the server doesn't change sides while it runs.
    host.install_openvpn3()
    assert server.vpn_status().backend == "openvpn2"


def test_an_openvpn2_the_backend_cannot_drive_is_not_taken_for_a_client(server, host):
    # Ubuntu 22.04's openvpn is 2.5, and the helper refuses every connect with it. Taken for a backend it would also
    # be kept, and the openvpn3 the user installs next would never be looked for.
    host.install_openvpn2(version=(2, 5, 9))
    result = server.vpn_status()
    assert result.status == "error" and "no VPN backend found" in result.message
    assert "OpenVPN 2.5.9 is not a version this backend supports (2.6.x)" in result.message
    host.install_openvpn3()
    assert server.vpn_status().backend == "openvpn3"


def test_an_openvpn2_upgraded_to_a_supported_version_is_used_by_the_next_call(server, host):
    host.install_openvpn2(version=(2, 5, 9))
    assert server.vpn_status().status == "error"
    host.install_openvpn2(version=(2, 6, 12))
    assert server.vpn_status().backend == "openvpn2"


def test_forcing_openvpn2_onto_a_version_it_cannot_drive_names_the_version(server, host, monkeypatch):
    monkeypatch.setenv(server.BACKEND_ENV, "openvpn2")
    host.install_openvpn2(version=(2, 5, 9))
    result = server.vpn_status()
    assert result.status == "error" and f"{server.BACKEND_ENV}=openvpn2" in result.message
    assert "OpenVPN 2.5.9 is not a version this backend supports (2.6.x)" in result.message


# The interpreter the launcher starts, on a host with neither client; `openvpn` appears once the marker file exists.
SERVER_ON_A_HOST_WITHOUT_A_CLIENT = """
import os, pathlib, shutil, sys
sys.modules["dbus"] = None       # `import dbus` raises ImportError, as on a host without python3-dbus
sys.modules["openvpn3"] = None
installed = pathlib.Path(os.environ["OPENVPN_INSTALLED_MARKER"])
real_is_file, real_which = pathlib.Path.is_file, shutil.which
pathlib.Path.is_file = lambda self: installed.exists() if str(self) == "/usr/sbin/openvpn" else real_is_file(self)
shutil.which = lambda name, *a, **kw: {"systemctl": "/usr/bin/systemctl", "openvpn3": None}.get(name, real_which(name, *a, **kw))
from openvpn_mcp import ovpn2, server
ovpn2.sessions = lambda: []
ovpn2.helper.openvpn_version = lambda: ((2, 6, 12), "OpenVPN 2.6.12")
server.main()
"""


def test_server_starts_without_a_client_and_uses_one_installed_later(tmp_path: Path):
    # The whole path a session takes, over stdio with a real MCP client: nothing here is called directly.
    marker = tmp_path / "openvpn-installed"
    stderr_log = tmp_path / "stderr.log"
    env = {**os.environ, "OPENVPN_OD_BACKEND": "", "OPENVPN_INSTALLED_MARKER": str(marker)}
    params = StdioServerParameters(command=sys.executable, args=["-c", SERVER_ON_A_HOST_WITHOUT_A_CLIENT], env=env)

    async def status(client: ClientSession) -> dict[str, Any]:
        answer = await client.call_tool("vpn_status", {})
        assert isinstance(answer.content[0], TextContent)
        return json.loads(answer.content[0].text)

    async def session() -> tuple[list[str], dict[str, Any], dict[str, Any]]:
        with stderr_log.open("w") as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write), ClientSession(read, write) as client:
                await client.initialize()
                tools = sorted(tool.name for tool in (await client.list_tools()).tools)
                before = await status(client)
                marker.touch()
                return tools, before, await status(client)

    tools, before, after = asyncio.run(asyncio.wait_for(session(), timeout=60))
    assert tools == ["vpn_connect", "vpn_connect_ephemeral", "vpn_disconnect", "vpn_status"]
    assert before["status"] == "error" and "dnf install openvpn" in before["message"]
    assert after == {"status": "ok", "backend": "openvpn2", "session_count": 0, "sessions": []}
    # The client's log still says why there was no backend at start.
    assert "backend: none" in stderr_log.read_text() and "no VPN backend found" in stderr_log.read_text()
