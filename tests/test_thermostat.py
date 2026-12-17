"""Independent loopback peer. Never discover or contact the user's LAN."""

import asyncio
from contextlib import suppress
from hashlib import sha256
import struct
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from support import client, protocol


class Peer(asyncio.DatagramProtocol):
    """Test firmware, with its own keys and frame implementation."""

    def __init__(self):
        self.private = X25519PrivateKey.generate()
        self.token = bytes(range(16))
        self.snapshot = {1: b"\x07", 2: b"\x19\x32", 7: b"\x00", 20: b"\x19\x0a"}
        self.writes = []
        self.acks = []
        self.sessions = 0
        self.ignored = False
        self.seq = 0

    def connection_made(self, transport):
        self.transport = transport
        self.endpoint = client.Endpoint(
            *transport.get_extra_info("sockname"),
            self.private.public_key().public_bytes_raw()[::-1],
            "1.56",
        )

    def cipher(self, seq, transmit):
        key, iv = self.halves if transmit else reversed(self.halves)
        i, j = seq % 16, seq // 16
        return Cipher(algorithms.AES((key * 2)[i:i + 16]), modes.CBC((iv * 2)[j:j + 16]))

    def emit(self, body, ack_seq=None):
        seq = self.seq if ack_seq is None else ack_seq
        raw = bytes([seq]) + body
        n = 16 - len(raw) % 16
        encrypted = self.cipher(seq, True).encryptor().update(raw + bytes([n]) * n)
        frame = struct.pack("<BBH", seq, int(bool(body)), len(encrypted)) + encrypted
        self.transport.sendto(frame, self.addr)
        if ack_seq is None:
            self.seq = (seq + 1) % 256
        return frame

    def datagram_received(self, packet, addr):
        seq, kind, size = struct.unpack_from("<BBH", packet)
        assert size == len(packet) - 4
        if size == 49 and packet[4] == 0:
            self.addr = addr
            public = X25519PublicKey.from_public_bytes(packet[5:37][::-1])
            digest = sha256(self.private.exchange(public)[::-1]).digest()
            self.halves = digest[:16], digest[16:]
            if self.cipher(0, False).decryptor().update(packet[37:]) != self.token:
                self.transport.sendto(bytes([0, 255, 0, 0]), addr)
                return
            self.sessions += 1
            self.emit(b"", 0)
            for cmd, value in self.snapshot.items():
                self.emit(bytes([cmd]) + value)
            return
        plain = self.cipher(seq, False).decryptor().update(packet[4:])
        assert plain[0] == seq and plain.endswith(bytes([plain[-1]]) * plain[-1])
        body = plain[1:-plain[-1]]
        if not kind:
            assert body == b""
            self.acks.append(seq)
            return
        self.writes.append(body)
        self.emit(b"", seq)
        if not self.ignored:
            self.snapshot[body[0]] = body[1:]
            self.emit(body)


class LocalUDP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peer = await self.peer_on_loopback()
        self.states = []

        self.device = client.Thermostat(
            lambda: client.connect(self.peer.endpoint, self.peer.token), self.states.append
        )
        self.worker = asyncio.create_task(self.device.run())
        await self.until(lambda: self.states and self.states[-1] is not None)

    async def peer_on_loopback(self):
        transport, peer = await asyncio.get_running_loop().create_datagram_endpoint(
            Peer, local_addr=("127.0.0.1", 0)
        )
        self.addCleanup(transport.close)
        return peer

    async def asyncTearDown(self):
        self.worker.cancel()
        with suppress(asyncio.CancelledError):
            await self.worker

    async def until(self, condition):
        async with asyncio.timeout(4):
            while not condition():
                await asyncio.sleep(.01)

    async def test_closed_link_rejects_full_queue_and_further_writes(self):
        link = client._Link(self.peer.endpoint)
        for _ in range(link._queue.maxsize):
            link.datagram_received(b"invalid", None)
        link.stop()
        with self.assertRaises(protocol.SyncleoError):
            await asyncio.wait_for(link.receive(), 0.1)
        with self.assertRaises(protocol.SyncleoError):
            link.send(b"\x01\x07")

    async def test_close_before_waiting_reader_resumes_discards_packet(self):
        link = client._Link(self.peer.endpoint)
        with patch.object(link.codec, "decode", return_value=None) as decode:
            reader = asyncio.create_task(link.receive())
            await asyncio.sleep(0)
            link.datagram_received(b"pending", None)
            link.stop()
            with self.assertRaises(protocol.SyncleoError):
                await asyncio.wait_for(reader, 0.1)
            decode.assert_not_called()

    async def test_temperature_round_trip_and_new_session(self):
        self.assertEqual(self.states[-1], protocol.State(7, 25.5, 25.1, 0))
        self.assertEqual(self.peer.writes, [])
        await self.device.set(target=26)
        self.assertEqual(self.states[-1].target, 26)
        await self.device.set(target=25.5)
        self.assertEqual(self.peer.writes, [bytes.fromhex("021a00"), bytes.fromhex("021932")])
        async with client.connect(self.peer.endpoint, self.peer.token) as other:
            self.assertEqual(other.state.target, 25.5)
            self.assertEqual(other.state.mode, 7)

    async def test_wrong_token_never_writes(self):
        other = await self.peer_on_loopback()
        with self.assertRaises(protocol.Rejected):
            async with client.connect(other.endpoint, b"x" * 16):
                self.fail("Invalid token accepted")
        self.assertEqual(other.writes, [])

    async def test_incomplete_state_never_enables_control(self):
        other = await self.peer_on_loopback()
        del other.snapshot[7]
        with patch.object(client, "START_TIMEOUT", .15):
            with self.assertRaises(TimeoutError):
                async with client.connect(other.endpoint, other.token):
                    self.fail("Incomplete snapshot accepted")
        self.assertFalse(other.writes)

    async def test_idle_renews_session_without_writing(self):
        with patch.object(client, "IDLE_TIMEOUT", .12):
            self.peer.emit(b"\x14\x19\x28")
            await self.until(lambda: self.peer.sessions >= 2 and len(self.states) >= 3)
        self.assertNotIn(None, self.states)
        self.assertEqual(self.states[-1].current, 25.1)
        self.assertEqual(self.peer.writes, [])

    async def test_cancel_never_replays_current_or_queued_write(self):
        self.peer.ignored = True
        first = asyncio.create_task(self.device.set(target=26))
        await self.until(lambda: self.peer.writes)
        second = asyncio.create_task(self.device.set(target=27))
        await asyncio.sleep(0)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        with self.assertRaises(protocol.SyncleoError):
            await second
        await self.until(lambda: self.peer.sessions == 2 and self.states[-1] is not None)
        self.assertEqual(len(self.peer.writes), 1)

    async def test_unrelated_pushes_and_ack_are_not_confirmation(self):
        self.peer.ignored = True
        with patch.object(client, "COMMAND_TIMEOUT", .15):
            pending = asyncio.create_task(self.device.set(target=26))
            await self.until(lambda: self.peer.writes)
            self.peer.emit(b"\x14\x1a\x00")
            with self.assertRaises(protocol.SyncleoError):
                await pending
        await self.until(lambda: self.peer.sessions == 2 and self.states[-1] is not None)
        self.assertEqual(self.states[-1].target, 25.5)
        self.assertEqual(len(self.peer.writes), 1)
        self.assertIn(None, self.states)

    async def test_mode_writes_are_explicit(self):
        await self.device.set(heat=False)
        self.assertEqual(self.states[-1].mode, 0)
        with self.assertRaises(protocol.SyncleoError):
            await self.device.set(target=24)
        with self.assertRaises(ValueError):
            await self.device.set(heat=True, target=25.3)
        await self.device.set(heat=True, target=24)
        self.assertEqual(self.peer.writes, [b"\x01\x00", b"\x01\x07", b"\x02\x18\x00"])

    async def test_auto_turn_on_with_no_reported_target(self):
        self.peer.snapshot[1] = b"\x00"
        del self.peer.snapshot[2]
        self.device._link.stop()
        await self.until(lambda: self.states[-1] and self.states[-1].mode == 0)
        self.assertIsNone(self.states[-1].target)
        with self.assertRaises(ValueError):
            await self.device.set(target=25.3, auto_turn_on=True)
        with self.assertRaises(ValueError):
            await self.device.set(heat=False, target=25, auto_turn_on=True)
        with self.assertRaises(protocol.SyncleoError):
            await self.device.set(target=25, auto_turn_on=False)
        self.assertFalse(self.peer.writes)
        await self.device.set(target=23.5, auto_turn_on=True)
        await self.device.set(target=24, auto_turn_on=True)
        self.assertEqual(self.peer.writes, [b"\x01\x07", b"\x02\x17\x32", b"\x02\x18\x00"])
        self.assertEqual(self.states[-1].target, 24)

    async def test_auto_turn_on_waits_for_confirmed_mode_and_never_replays(self):
        await self.device.set(heat=False)
        self.peer.ignored = True
        with patch.object(client, "COMMAND_TIMEOUT", .15):
            with self.assertRaises(protocol.SyncleoError):
                await self.device.set(target=24, auto_turn_on=True)
        await self.until(lambda: self.peer.sessions == 2 and self.states[-1] is not None)
        self.assertEqual(self.states[-1].mode, protocol.OFF)
        self.assertEqual(self.peer.writes, [b"\x01\x00", b"\x01\x07"])

    async def test_auto_turn_on_preserves_program_and_respects_errors(self):
        self.peer.emit(b"\x01\x03")
        await self.until(lambda: self.states[-1].mode == 3)
        with self.assertRaises(protocol.SyncleoError):
            await self.device.set(target=24, auto_turn_on=True)
        self.peer.emit(b"\x01\x00")
        self.peer.emit(b"\x07\x03")
        await self.until(lambda: self.states[-1].error == 3)
        with self.assertRaises(protocol.SyncleoError):
            await self.device.set(target=24, auto_turn_on=True)
        self.assertFalse(self.peer.writes)

    async def test_incoming_changes_and_duplicate_packet(self):
        stale = self.peer.emit(b"\x02\x19\x00")
        self.peer.emit(b"\x02\x1a\x00")
        self.peer.transport.sendto(stale, self.peer.addr)
        self.peer.emit(b"\x42\x0a\x01")
        self.peer.emit(b"\x07\x03")
        await self.until(lambda: self.states[-1].error == 3 and len(self.peer.acks) >= 9)
        self.assertEqual(self.states[-1].target, 26)
        self.assertEqual(self.states[-1].program_10, 1)
        with self.assertRaises(protocol.SyncleoError):
            await self.device.set(target=25)
        self.assertFalse(self.peer.writes)

    async def test_changed_address_port_and_key_after_disconnect(self):
        first = self.peer
        self.peer = await self.peer_on_loopback()
        self.peer.snapshot[2] = b"\x0f\x00"
        self.device._link.stop()
        await self.until(lambda: self.states[-1] and self.states[-1].target == 15)
        self.assertFalse(first.writes)
        self.assertFalse(self.peer.writes)
        await self.device.set(target=16)
        self.assertFalse(first.writes)
        self.assertEqual(self.peer.writes, [b"\x02\x10\x00"])

    async def test_serialized_commands_across_iv_rotation(self):
        await asyncio.gather(*(self.device.set(target=t) for t in range(10, 31)))
        self.assertEqual(self.states[-1].target, 30)
        self.assertEqual(len(self.peer.writes), 21)

    async def test_only_one_of_five(self):
        peers = [self.peer] + [await self.peer_on_loopback() for _ in range(4)]
        workers = []
        others = []
        for i, peer in enumerate(peers[1:]):
            peer.token = bytes([i + 1]) * 16
            peer.snapshot[2] = bytes([15 + i, 0])
            device = client.Thermostat(
                lambda p=peer: client.connect(p.endpoint, p.token), others.append
            )
            workers.append(asyncio.create_task(device.run()))
        try:
            await self.until(lambda: len(others) >= 4)
            self.assertEqual({s.target for s in others}, {15, 16, 17, 18})
            await self.device.set(target=26)
            self.assertEqual([len(p.writes) for p in peers], [1, 0, 0, 0, 0])
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)


class WireFormat(unittest.TestCase):
    def test_strict_setpoints(self):
        self.assertEqual(protocol.encode_target(5), b"\x05\x00")
        self.assertEqual(protocol.encode_target(45), b"\x2d\x00")
        for value in (float("nan"), 4.5, 45.5, float("inf"), 25.1):
            with self.assertRaises(ValueError):
                protocol.encode_target(value)

    def test_bad_fields_do_not_mutate_valid_state(self):
        state = protocol.State(7, 25.5, 25.1, 0)
        for cmd, payload in [(1, b""), (2, b"\x19\xff"), (20, b"\xff\x01"), (7, b"")]:
            self.assertIs(state.update(cmd, payload), state)

    def test_broken_datagrams(self):
        key = X25519PrivateKey.generate().public_key().public_bytes_raw()[::-1]
        codec = protocol.Codec(key)
        for packet in [b"", b"\x01", bytes(10), b"\0\1\x10\0" + bytes(16)]:
            self.assertIsNone(codec.decode(packet))
