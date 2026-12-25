# SPDX-License-Identifier: AGPL-3.0-only
"""The user presses Esc, or a delegated agent is stopped: the client cancels a call the server is working on, or one that
waits behind it. Up to 0.15.2 that could end the server, and a connect cancelled while it waited opened its tunnel anyway.
Up to 0.15.3 a connect cancelled while it ran left its tunnel up, with nobody to close it.
The real server runs here on in-memory streams, so that each test decides when an answer is read."""

from __future__ import annotations

import math
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import anyio.from_thread
import pytest
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp.shared.message import SessionMessage
from mcp.types import JSONRPCMessage

from _fakes import FakeConfig, FakeConfigManager, FakeSession, FakeSessionManager


class Client:
    def __init__(self, to_server: MemoryObjectSendStream[Any], from_server: MemoryObjectReceiveStream[Any]) -> None:
        self._to_server, self._from_server = to_server, from_server

    async def send(self, method: str, request_id: int | None = None, **params: Any) -> None:
        message = {"jsonrpc": "2.0", "method": method, "params": params} | ({} if request_id is None else {"id": request_id})
        await self._to_server.send(SessionMessage(JSONRPCMessage.model_validate(message)))

    async def call(self, request_id: int, tool: str, **arguments: Any) -> None:
        await self.send("tools/call", request_id, name=tool, arguments=arguments)

    async def cancel(self, request_id: int) -> None:
        await self.send("notifications/cancelled", requestId=request_id)

    async def answer(self) -> tuple[int, str]:
        """The next answer: its request's id, and ``"result"`` or the error's message."""
        message = (await self._from_server.receive()).message.model_dump(exclude_none=True)
        return message["id"], message["error"]["message"] if "error" in message else "result"

    async def hang_up(self) -> None:
        await self._to_server.aclose()

    async def until_an_answer_waits_to_be_read(self) -> None:
        while not self._from_server.statistics().tasks_waiting_send:
            await anyio.sleep(0.001)


class SlowConnect:
    """Stands in for a connect that takes as long as the test wants. Gives up after 3 s, so a server that can't do
    anything else meanwhile fails a test instead of hanging it."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.started: list[str] = []
        self.release = threading.Event()

    def __call__(self, profile_name: str, *_args: Any, **_kwargs: Any) -> Any:
        self.started.append(profile_name)
        self.release.wait(3)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def until_started(self) -> None:
        while not self.started:
            await anyio.sleep(0.001)


def opened(server: Any, name: str) -> Any:
    return server.VpnConnectedOk(profile_name=name, session=server.SessionView(path="unit", config_name=name, status="CONNECTED"), overrides_applied={})


@pytest.fixture
def connect(server, monkeypatch) -> SlowConnect:
    slow = SlowConnect(server.VpnError(message="connect ended"))
    monkeypatch.setattr(server, "_backend", lambda: "openvpn2")
    monkeypatch.setattr(server, "_ovpn2_start", slow)
    monkeypatch.setattr(server, "_ovpn2_status", lambda: server.VpnStatusOk(session_count=0, sessions=[]))
    return slow


@pytest.fixture
def closed(server, connect, monkeypatch) -> list[tuple[str, int]]:
    """The tunnels that were closed, each with how many connects had started by then."""
    names: list[tuple[str, int]] = []

    def disconnect(profile_name: str) -> Any:
        names.append((profile_name, len(connect.started)))
        return server.VpnDisconnectedOk(profile_name=profile_name, session_cleared=True)

    monkeypatch.setattr(server, "_ovpn2_disconnect", disconnect)
    return names


@pytest.fixture
def talk(server) -> Callable[[Callable[[Client], Awaitable[None]]], None]:
    """Runs a conversation with the server; fails if the server ends before the client hangs up."""

    async def session(conversation: Callable[[Client], Awaitable[None]]) -> None:
        to_server, server_reads = anyio.create_memory_object_stream[Any](math.inf)
        server_writes, from_server = anyio.create_memory_object_stream[Any](0)
        lowlevel = server.mcp._mcp_server
        with anyio.fail_after(20):
            async with anyio.create_task_group() as tg, to_server, from_server:
                tg.start_soon(lowlevel.run, server_reads, server_writes, lowlevel.create_initialization_options())
                client = Client(to_server, from_server)
                await client.send("initialize", 0, protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "test", "version": "0"})
                assert await client.answer() == (0, "result")
                await client.send("notifications/initialized")
                await conversation(client)

    return lambda conversation: anyio.run(session, conversation)


def test_a_connect_cancelled_while_it_waits_is_never_started(connect, talk):
    async def conversation(client: Client) -> None:
        await client.call(1, "vpn_connect", profile_name="first")
        await connect.until_started()
        await client.call(2, "vpn_connect", profile_name="second")
        await client.send("ping", 3)
        assert await client.answer() == (3, "result")  # answered while the first connect is still at work
        await client.cancel(2)
        assert await client.answer() == (2, "Request cancelled")
        connect.release.set()
        assert await client.answer() == (1, "result")
        await client.call(4, "vpn_status")
        assert await client.answer() == (4, "result")

    talk(conversation)
    assert connect.started == ["first"]


def test_a_call_cancelled_as_its_turn_comes_is_not_started(server, connect, talk, monkeypatch):
    # A busy machine can take milliseconds to get the worker thread going; here it takes until the cancellation is answered.
    cancelled = threading.Event()
    check = anyio.from_thread.check_cancelled
    monkeypatch.setattr(anyio.from_thread, "check_cancelled", lambda: (cancelled.wait(3), check()))
    connect.release.set()

    async def conversation(client: Client) -> None:
        await client.call(1, "vpn_connect", profile_name="first")
        await client.send("ping", 2)
        assert await client.answer() == (2, "result")
        await client.cancel(1)
        assert await client.answer() == (1, "Request cancelled")
        cancelled.set()
        await client.call(3, "vpn_status")
        assert await client.answer() == (3, "result")

    talk(conversation)
    assert connect.started == []


@pytest.mark.parametrize("ends_in", ["an answer", "an exception"])
def test_cancelling_the_running_call_leaves_the_server_up(connect, talk, ends_in):
    if ends_in == "an exception":
        connect.answer = AttributeError("not foreseen")

    async def conversation(client: Client) -> None:
        await client.call(1, "vpn_connect", profile_name="first")
        await connect.until_started()
        await client.cancel(1)
        assert await client.answer() == (1, "Request cancelled")
        await client.call(2, "vpn_status")  # waits its turn: a connect is not stopped halfway
        connect.release.set()
        assert await client.answer() == (2, "result")

    talk(conversation)


async def cancel_while_running(client: Client, connect: SlowConnect, tool: str = "vpn_connect", **arguments: Any) -> None:
    await client.call(1, tool, **(arguments or {"profile_name": "first"}))
    await connect.until_started()
    await client.cancel(1)
    assert await client.answer() == (1, "Request cancelled")


@pytest.mark.parametrize("tool", ["vpn_connect", "vpn_connect_ephemeral"])
def test_a_connect_cancelled_while_it_runs_closes_the_tunnel_it_opened(server, connect, closed, talk, tmp_path, monkeypatch, tool):
    # Nobody gets the answer of a cancelled call, so nobody would know that this tunnel is theirs to close.
    monkeypatch.setattr(server, "_ovpn2_existing", lambda _name: None)
    (tmp_path / "a.ovpn").write_text("client\n")
    name, arguments = ("first", {"profile_name": "first"}) if tool == "vpn_connect" else ("ovpn-od-1", {"ovpn_path": str(tmp_path / "a.ovpn"), "session_id": "1"})
    connect.answer = opened(server, name)

    async def conversation(client: Client) -> None:
        await cancel_while_running(client, connect, tool, **arguments)
        await client.call(2, "vpn_connect", profile_name=name)  # for the same tunnel: must not find the one about to go
        connect.release.set()
        assert await client.answer() == (2, "result")

    talk(conversation)
    assert connect.started == [name, name]
    assert closed == [(name, 1)]  # before the second connect, whose own tunnel stays


def test_on_openvpn3_it_closes_its_own_session_only(server, talk, wire_managers, monkeypatch, capfd):
    # Up to version 25, openvpn3 runs several sessions from one profile: here the user starts one by hand after pressing Esc.
    connect, session, by_hand = SlowConnect(None), FakeSession(), FakeSession(path="/net/openvpn/v3/sessions/by-hand")
    monkeypatch.setattr(session, "Connect", lambda: connect("first"))
    monkeypatch.setattr(server, "_backend", lambda: "openvpn3")
    _, sessions = wire_managers(config_mgr=FakeConfigManager(configs_by_name={"first": [FakeConfig(name="first")]}), session_mgr=FakeSessionManager(new_tunnel_session=session))

    async def conversation(client: Client) -> None:
        await cancel_while_running(client, connect)
        sessions.sessions_by_name["first"].append(by_hand)
        connect.release.set()
        await client.call(2, "vpn_status")
        assert await client.answer() == (2, "result")

    talk(conversation)
    assert (session.disconnect_calls, by_hand.disconnect_calls) == (1, 0)
    assert "'first' was cancelled while it ran; its tunnel is closed again" in capfd.readouterr().err


def test_a_client_that_hangs_up_while_a_connect_runs_leaves_no_tunnel(server, connect, closed, talk):
    connect.answer = opened(server, "first")

    async def conversation(client: Client) -> None:
        await client.call(1, "vpn_connect", profile_name="first")
        await connect.until_started()
        await client.hang_up()
        connect.release.set()

    talk(conversation)
    assert closed == [("first", 1)]


def test_a_cancelled_connect_leaves_a_tunnel_alone_that_was_up_before(server, connect, closed, talk):
    connect.answer = server.VpnAlreadyConnected(profile_name="first", session=opened(server, "first").session)

    async def conversation(client: Client) -> None:
        await cancel_while_running(client, connect)
        connect.release.set()
        await client.call(2, "vpn_status")
        assert await client.answer() == (2, "result")

    talk(conversation)
    assert closed == []


@pytest.mark.parametrize(
    ("outcome", "logged"),
    [
        ({"status": "disconnected", "session_cleared": True}, "closed again"),
        ({"status": "disconnected", "session_cleared": False}, "still closing"),
        ({"status": "error", "message": "sudo refused"}, "still up: sudo refused"),
    ],
)
def test_the_log_says_what_became_of_the_tunnel(server, connect, talk, monkeypatch, capfd, outcome, logged):
    answer = server.VpnError if outcome["status"] == "error" else server.VpnDisconnectedOk
    monkeypatch.setattr(server, "_ovpn2_disconnect", lambda name: answer(profile_name=name, **outcome))
    connect.answer = opened(server, "first")

    async def conversation(client: Client) -> None:
        await cancel_while_running(client, connect)
        connect.release.set()
        await client.call(2, "vpn_status")
        assert await client.answer() == (2, "result")

    talk(conversation)
    assert f"'first' was cancelled while it ran; its tunnel is {logged}\n" in capfd.readouterr().err


def test_calls_run_one_at_a_time_in_the_order_they_came(connect, talk):
    async def conversation(client: Client) -> None:
        for request_id, name in enumerate(["first", "second", "third"], start=1):
            await client.call(request_id, "vpn_connect", profile_name=name)
        await connect.until_started()
        await client.send("ping", 9)
        assert await client.answer() == (9, "result")  # by now the server has read all three
        assert connect.started == ["first"]
        connect.release.set()
        assert [await client.answer() for _ in range(3)] == [(1, "result"), (2, "result"), (3, "result")]

    talk(conversation)
    assert connect.started == ["first", "second", "third"]


def test_cancelling_a_call_whose_answer_is_being_written_leaves_the_server_up(connect, talk):
    # mcp's own part: the cancellation left the request it belonged to and ended the server's task group.
    async def conversation(client: Client) -> None:
        await client.call(1, "vpn_status")
        await client.until_an_answer_waits_to_be_read()
        await client.cancel(1)
        await client.call(2, "vpn_status")
        answers = [await client.answer(), await client.answer()]
        assert (2, "result") in answers and {request_id for request_id, _ in answers} == {1, 2}

    talk(conversation)
