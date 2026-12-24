# SPDX-License-Identifier: AGPL-3.0-only
"""The user presses Esc, or a delegated agent is stopped: the client cancels a call the server is working on, or one that
waits behind it. Up to 0.15.2 that could end the server, and a connect cancelled while it waited opened its tunnel anyway.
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


@pytest.fixture
def connect(server, monkeypatch) -> SlowConnect:
    slow = SlowConnect(server.VpnError(message="connect ended"))
    monkeypatch.setattr(server, "_backend", lambda: "openvpn2")
    monkeypatch.setattr(server, "_ovpn2_start", slow)
    monkeypatch.setattr(server, "_ovpn2_status", lambda: server.VpnStatusOk(session_count=0, sessions=[]))
    return slow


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
