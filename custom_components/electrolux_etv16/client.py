"""One local UDP connection per ETV-16. No cloud requests or queued writes."""

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from .protocol import MANUAL, MODE, OFF, TARGET, Codec, State, SyncleoError, degrees, encode_target

START_TIMEOUT = 6
COMMAND_TIMEOUT = 4
IDLE_TIMEOUT = 45


@dataclass(frozen=True, slots=True)
class Endpoint:
    host: str
    port: int
    public_key: bytes
    firmware: str
    source: str = "mdns"


class _Link(asyncio.DatagramProtocol):
    """The connected socket only accepts datagrams from the selected peer."""

    def __init__(self, endpoint: Endpoint) -> None:
        self.endpoint = endpoint
        self.codec = Codec(endpoint.public_key)
        self.state = State()
        self._queue = asyncio.Queue[bytes | None](maxsize=96)
        self._closed = False
        self._recent = deque(maxlen=32)
        self._sequence = 0

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if not self._closed and not self._queue.full() and len(data) <= 4096:
            self._queue.put_nowait(data)

    def error_received(self, exc):
        self.stop()

    def connection_lost(self, exc):
        self.stop()

    def stop(self):
        self._closed = True
        if self._queue.empty():
            self._queue.put_nowait(None)

    async def receive(self) -> None:
        """Acknowledge every valid push, but never reapply retransmissions."""
        while not self._closed:
            packet = await self._queue.get()
            # stop() may run after delivery but before the waiting reader resumes.
            if self._closed or packet is None:
                break
            message = self.codec.decode(packet)
            if message is None:
                continue
            seq, body = message
            self.transport.sendto(self.codec.frame(seq))
            if packet in self._recent:
                continue
            self._recent.append(packet)
            self.state = self.state.update(body[0], body[1:])
            return
        raise SyncleoError

    def send(self, body: bytes) -> None:
        if self._closed:
            raise SyncleoError
        self._sequence = (self._sequence + 1) & 255
        self.transport.sendto(self.codec.frame(self._sequence, body))


@asynccontextmanager
async def connect(endpoint: Endpoint, token: bytes):
    """Authenticate and wait for an actual snapshot, including the error field."""
    link = _Link(endpoint)
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: link, remote_addr=(endpoint.host, endpoint.port)
    )
    try:
        transport.sendto(link.codec.hello(token))
        async with asyncio.timeout(START_TIMEOUT):
            while not link.state.ready:
                await link.receive()
        yield link
    finally:
        # A closed session must not flush queued datagrams into a later session.
        transport.abort()


class Thermostat:
    """Keep reading even during a service call. Never replay a command on reconnect."""

    def __init__(
        self,
        open_session: Callable[[], AbstractAsyncContextManager[_Link]],
        publish: Callable[[State | None], None],
    ) -> None:
        self._open_session = open_session
        self._publish = publish
        self._link: _Link | None = None
        self._lock = asyncio.Lock()
        self._changed = asyncio.Event()
        self.endpoint: Endpoint | None = None

    async def run(self) -> None:
        delay = 1
        while True:
            try:
                async with self._open_session() as link:
                    self._link = link
                    self.endpoint = link.endpoint
                    delay = 1
                    self._publish(link.state)
                    while True:
                        before = link.state
                        try:
                            async with asyncio.timeout(IDLE_TIMEOUT):
                                await link.receive()
                        except TimeoutError:
                            # Quiet device: refresh the session before declaring it offline.
                            break
                        if link.state != before:
                            self._publish(link.state)
                            self._changed.set()
                continue
            except (SyncleoError, OSError, ValueError):
                self._publish(None)
            finally:
                self._link = None
                self._changed.set()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _command(self, link: _Link, cmd: int, data: bytes) -> None:
        if self._link is not link:
            raise SyncleoError
        if link.state.error and not (cmd == MODE and data == bytes([OFF])):
            raise SyncleoError

        def confirmed() -> bool:
            if cmd == MODE:
                return link.state.mode == data[0]
            return link.state.mode == MANUAL and link.state.target == degrees(data)

        if confirmed():
            return

        link.send(bytes([cmd]) + data)
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                while self._link is link:
                    if confirmed():
                        return
                    self._changed.clear()
                    await self._changed.wait()
        except (TimeoutError, asyncio.CancelledError) as exc:
            # Unknown outcome. Get a fresh snapshot; do not resend the write.
            if self._link is link:
                self._link = None
            link.stop()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise SyncleoError from exc
        raise SyncleoError

    async def set(
        self, *, heat: bool | None = None, target: float | None = None, auto_turn_on: bool = False
    ) -> None:
        """Only switch from off automatically, preserving active programs."""
        encoded = encode_target(target) if target is not None else None
        if heat is False and encoded is not None:
            raise ValueError("Cannot set temperature and turn off together")
        link = self._link
        async with self._lock:
            if link is None or self._link is not link:
                raise SyncleoError
            if heat is None and encoded is not None and auto_turn_on and link.state.mode == OFF:
                heat = True
            if heat is not None:
                await self._command(link, MODE, bytes([MANUAL if heat else OFF]))
            if encoded is not None:
                if link.state.mode != MANUAL:
                    raise SyncleoError
                await self._command(link, TARGET, encoded)
