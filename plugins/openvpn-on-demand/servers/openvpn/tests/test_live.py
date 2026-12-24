# SPDX-License-Identifier: AGPL-3.0-only
"""Opt-in: real tunnels, the way an assistant opens them. OPENVPN_OD_LIVE=openvpn2 (or openvpn3) picks the backend.

An MCP client starts launch.sh in a copy of this folder, as for an installed plugin, and has it connect to an OpenVPN
server in a network namespace of its own, so what gets through has been through the tunnel. Everything else in this suite
runs on fakes: only this notices that a new `mcp`, systemd or OpenVPN doesn't work with the plugin any more.

Needs root or passwordless sudo, uv, openssl, iproute2 and OpenVPN 2 (as the server, for both backends), and for openvpn3
its packages with a running system D-Bus. It uses 198.51.100.0/29 and 10.77.0.0/16, and leaves nothing behind.
"""

import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

import pytest
from mcp import ClientSession, McpError, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CancelledNotification, CancelledNotificationParams, ClientNotification

T = TypeVar("T")

BACKEND = os.environ.get("OPENVPN_OD_LIVE", "")
pytestmark = pytest.mark.skipif(not BACKEND, reason="opens real tunnels; set OPENVPN_OD_LIVE=openvpn2 or openvpn3")

ROOT = Path(__file__).resolve().parent.parent
NAMESPACE = "openvpn-od-live"
BEHIND_THE_VPN = ("10.77.5.5", 7777)
STORED = "od-live-stored"

SERVER = """\
dev tun
topology subnet
server 10.77.0.0 255.255.255.0
push "route 10.77.5.0 255.255.255.0"
local 198.51.100.6
port 1194
proto udp
dh none
ca ca.crt
cert server.crt
key server.key
keepalive 2 10
verb 3
writepid server.pid
"""
CLIENT = "client\ndev tun\nproto udp\nremote 198.51.100.6 1194\nnobind\nremote-cert-tls server\n"
# Says one word to whoever connects. It is random, so nothing but this server can have said it.
SERVICE = "import socket, sys\ns = socket.create_server((sys.argv[1], int(sys.argv[2])))\nwhile True:\n    c, _ = s.accept(); c.sendall(sys.argv[3].encode()); c.close()\n"


def sudo(*command: str, check: bool = True) -> str:
    done = subprocess.run([*([] if os.geteuid() == 0 else ["sudo", "-n"]), *command], capture_output=True, text=True, check=False)
    assert done.returncode == 0 or not check, f"{command}: {done.stderr}{done.stdout}"
    return done.stdout


def make_certificates(folder: Path) -> None:
    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)

    new_key = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes")
    openssl("req", "-x509", *new_key, "-keyout", "ca.key", "-out", "ca.crt", "-subj", "/CN=live test CA", "-days", "2")
    for name in ("server", "client"):
        (folder / f"{name}.ext").write_text(f"keyUsage=digitalSignature\nextendedKeyUsage={name}Auth\n")
        openssl("req", *new_key, "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", f"/CN={name}")
        openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-days", "2", "-extfile", f"{name}.ext", "-out", f"{name}.crt")


class Vpn:
    def __init__(self, folder: Path) -> None:
        self.profile = folder / "client.ovpn"
        self.log = folder / "server.log"
        self.pid = folder / "server.pid"
        self.plugin_log = folder / "plugin.log"
        self.word = secrets.token_hex(8)
        self.launcher = folder / "plugin" / "scripts" / "launch.sh"

    def reachable(self) -> bool:
        try:
            with socket.create_connection(BEHIND_THE_VPN, timeout=3) as conn:
                return conn.recv(100).decode() == self.word
        except OSError:
            return False

    def session(self, conversation: Callable[[ClientSession], Awaitable[T]]) -> T:
        async def talk() -> T:
            env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"} | {"OPENVPN_OD_BACKEND": BACKEND}
            with self.plugin_log.open("w") as log:
                async with stdio_client(StdioServerParameters(command="bash", args=[str(self.launcher)], env=env), errlog=log) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return await conversation(session)

        return asyncio.run(asyncio.wait_for(talk(), 180))

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """One tool call from a client of its own, like a session that finds the tunnel of an earlier one."""

        async def conversation(session: ClientSession) -> dict[str, Any]:
            answer = await session.call_tool(tool, arguments)
            assert not answer.isError and answer.structuredContent, answer
            return answer.structuredContent["result"]

        return self.session(conversation)

    def signal_server(self, signal: str) -> None:
        sudo("kill", f"-{signal}", sudo("cat", str(self.pid)).strip())

    def somebody_waits_for_the_server(self) -> bool:
        """Whether packets have come in that the server hasn't read."""
        socket_line = sudo("ip", "netns", "exec", NAMESPACE, "ss", "-H", "-u", "-a", "-n", "sport = :1194").split()
        return int(socket_line[1]) > 0

    def server_log(self) -> str:
        return sudo("cat", str(self.log), check=False)


@pytest.fixture(scope="module")
def vpn(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Vpn]:
    folder = tmp_path_factory.mktemp("live")
    vpn = Vpn(folder)
    shutil.copytree(ROOT, folder / "plugin", ignore=shutil.ignore_patterns(".venv", "tests", "__pycache__", ".*_cache"))
    make_certificates(folder)
    blocks = (("ca", "ca.crt"), ("cert", "client.crt"), ("key", "client.key"))
    vpn.profile.touch(mode=0o600)
    vpn.profile.write_text(CLIENT + "".join(f"<{tag}>\n{(folder / name).read_text()}</{tag}>\n" for tag, name in blocks))
    (folder / "server.conf").write_text(SERVER)
    inside = ("ip", "netns", "exec", NAMESPACE)
    service: subprocess.Popen[bytes] | None = None
    sudo("ip", "netns", "add", NAMESPACE)
    try:
        sudo("ip", "link", "add", "od-live0", "type", "veth", "peer", "name", "eth0", "netns", NAMESPACE)
        sudo("ip", "addr", "add", "198.51.100.1/30", "dev", "od-live0")
        sudo("ip", "link", "set", "od-live0", "up")
        addresses = ("addr add 198.51.100.6/32 dev lo", f"addr add {BEHIND_THE_VPN[0]}/32 dev lo")
        for command in ("addr add 198.51.100.2/30 dev eth0", "link set eth0 up", "link set lo up", *addresses):
            sudo("ip", "-n", NAMESPACE, *command.split())
        # Behind a gateway, like a real server: openvpn3 pins the way to its server to the best gateway it finds, and for
        # one on a network this machine is part of that is the default gateway, where the server isn't.
        sudo("ip", "route", "add", "198.51.100.4/30", "via", "198.51.100.2")
        sudo(*inside, "openvpn", "--cd", str(folder), "--config", "server.conf", "--daemon", "--log", str(vpn.log))
        command = [*inside, "/usr/bin/python3", "-I", "-c", SERVICE, BEHIND_THE_VPN[0], str(BEHIND_THE_VPN[1]), vpn.word]
        service = subprocess.Popen([*([] if os.geteuid() == 0 else ["sudo", "-n"]), *command])
        deadline = time.monotonic() + 20
        while "Initialization Sequence Completed" not in vpn.server_log():
            assert time.monotonic() < deadline, vpn.server_log()
            time.sleep(0.2)
        yield vpn
    finally:
        for pid in sudo("ip", "netns", "pids", NAMESPACE, check=False).split():
            sudo("kill", pid, check=False)
        if service:
            service.wait(timeout=10)
        sudo("ip", "link", "del", "od-live0", check=False)
        sudo("ip", "netns", "del", NAMESPACE)


@pytest.fixture
def stored_profile(vpn: Vpn) -> Iterator[str]:
    """A profile the user has set up under a name, as the README says to."""
    if BACKEND == "openvpn2":
        path = f"/etc/openvpn/client/{STORED}.conf"
        sudo("install", "-D", "-m", "600", "-o", "root", "-g", "root", str(vpn.profile), path)
        yield STORED
        sudo("rm", "-f", path)
    else:
        subprocess.run(["openvpn3", "config-import", "--config", str(vpn.profile), "--name", STORED, "--persistent"], check=True, capture_output=True)
        yield STORED
        subprocess.run(["openvpn3", "config-remove", "--config", STORED, "--force"], check=True, capture_output=True)


def assert_a_whole_round(vpn: Vpn, name: str, connect: Any) -> None:
    assert not vpn.reachable()
    try:
        up = connect()
        assert up["status"] == "connected", f"{up}\n{vpn.server_log()}"
        assert (up["backend"], up["profile_name"]) == (BACKEND, name)
        assert vpn.reachable(), f"{up}\n{vpn.server_log()}"
        assert [session["config_name"] for session in vpn.call("vpn_status")["sessions"]] == [name]
        assert connect()["status"] == "already_connected"
        assert vpn.reachable()
    finally:
        down = vpn.call("vpn_disconnect", profile_name=name)
    assert (down["status"], down["session_cleared"]) == ("disconnected", True), down
    assert not vpn.reachable()
    assert vpn.call("vpn_status")["sessions"] == []
    assert vpn.call("vpn_disconnect", profile_name=name)["status"] == "not_connected"


def test_a_profile_fetched_for_one_task(vpn: Vpn) -> None:
    assert_a_whole_round(vpn, "ovpn-od-live-1", lambda: vpn.call("vpn_connect_ephemeral", ovpn_path=str(vpn.profile), session_id="live-1"))


def test_a_stored_profile(vpn: Vpn, stored_profile: str) -> None:
    assert_a_whole_round(vpn, stored_profile, lambda: vpn.call("vpn_connect", profile_name=stored_profile))


def test_a_connect_cancelled_while_it_runs_leaves_no_tunnel(vpn: Vpn, stored_profile: str) -> None:
    async def conversation(session: ClientSession) -> None:
        connect = asyncio.create_task(session.call_tool("vpn_connect", {"profile_name": stored_profile}))
        deadline = time.monotonic() + 20
        while not vpn.somebody_waits_for_the_server():
            assert time.monotonic() < deadline and not connect.done(), connect
            await asyncio.sleep(0.1)
        # The client numbers its requests from 0, which was `initialize`.
        cancel = CancelledNotification(method="notifications/cancelled", params=CancelledNotificationParams(requestId=1))
        await session.send_notification(ClientNotification(cancel))
        with pytest.raises(McpError, match="Request cancelled"):
            await connect
        vpn.signal_server("CONT")
        status = await session.call_tool("vpn_status", {})  # has its turn once the connect is over
        assert status.structuredContent and status.structuredContent["result"]["sessions"] == [], status

    # Frozen until the call is cancelled, so that the connect can't be over before.
    vpn.signal_server("STOP")
    try:
        vpn.session(conversation)
        # It did open its tunnel; without that, the rest proves nothing.
        assert "its tunnel is closed again" in vpn.plugin_log.read_text(), f"{vpn.plugin_log.read_text()}\n{vpn.server_log()}"
        assert not vpn.reachable()
    finally:
        vpn.signal_server("CONT")
        vpn.call("vpn_disconnect", profile_name=stored_profile)
