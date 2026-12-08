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


class Host:
    """What the server finds on a host with neither client, and the two ways one can arrive while it runs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, server: Any) -> None:
        self._monkeypatch = monkeypatch
        self._modules = {name: sys.modules[name] for name in ("dbus", "openvpn3")}  # conftest's stand-ins
        monkeypatch.delenv(server.BACKEND_ENV, raising=False)
        for name in self._modules:
            monkeypatch.setitem(sys.modules, name, None)  # `import dbus` raises ImportError
            monkeypatch.setattr(server, name, None)
        monkeypatch.setattr(server, "_DBUS_ERRORS", (RuntimeError,))
        monkeypatch.setattr(server, "BACKEND", None)
        monkeypatch.setattr(server.shutil, "which", lambda name: None)  # no openvpn3 CLI either
        monkeypatch.setattr(ovpn2, "available", lambda: False)
        monkeypatch.setattr(ovpn2, "sessions", lambda: [])

    def install_openvpn2(self) -> None:
        self._monkeypatch.setattr(ovpn2, "available", lambda: True)

    def install_openvpn3(self) -> None:
        for name, module in self._modules.items():
            self._monkeypatch.setitem(sys.modules, name, module)


@pytest.fixture
def host(monkeypatch, server) -> Host:
    return Host(monkeypatch, server)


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


def test_openvpn3_installed_while_the_server_runs_is_used_by_the_next_call(server, host, wire_managers):
    _, sessions = wire_managers(session_mgr=FakeSessionManager())
    assert server.vpn_status().status == "error"
    host.install_openvpn3()
    result = server.vpn_status()
    assert (result.status, result.backend) == ("ok", "openvpn3")
    # The modules' own exception is part of the failure surface again: a D-Bus error is an answer, not a crash.
    sessions.raise_on_fetch = True
    assert server.vpn_status().message == "D-Bus error: fetch failed"


def test_a_backend_once_found_is_kept(server, host):
    host.install_openvpn2()
    assert server.vpn_status().backend == "openvpn2"
    # A tunnel is only visible through the backend that started it, so the server doesn't change sides while it runs.
    host.install_openvpn3()
    assert server.vpn_status().backend == "openvpn2"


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
