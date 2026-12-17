"""Syncleo v2 wire format, adapted from samoswall/Syncleo (see LICENSE)."""

from dataclasses import dataclass, replace
from hashlib import sha256
from math import isfinite
from struct import Struct

from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

HEADER = Struct("<BBH")
ACK, MESSAGE, NAK = 0, 1, 255
MODE, TARGET, ERROR, CURRENT, PROGRAM = 1, 2, 7, 20, 66
OFF, MANUAL = 0, 7
MIN_TEMP, MAX_TEMP = 5, 45


class SyncleoError(Exception):
    """No usable response from this device."""


class Rejected(SyncleoError):
    """Negative acknowledgement from the peer."""


def encode_target(value: float) -> bytes:
    if not isfinite(value) or not MIN_TEMP <= value <= MAX_TEMP or value % 0.5:
        raise ValueError("Invalid ETV-16 target")
    return bytes((int(value), 50 if value % 1 else 0))


def degrees(data: bytes) -> float:
    """ETV-16 uses separate bytes for whole degrees and hundredths."""
    return data[0] + data[1] / 100


@dataclass(frozen=True, slots=True)
class State:
    """Only fields actually reported in the current encrypted session."""

    mode: int | None = None
    target: float | None = None
    current: float | None = None
    error: int | None = None
    program_10: int | None = None

    @property
    def ready(self) -> bool:
        return (
            self.mode is not None
            and self.error is not None
            and (self.current is not None or self.error != 0)
            and (self.target is not None or self.mode == OFF)
        )

    def update(self, cmd: int, data: bytes) -> "State":
        if cmd == MODE and len(data) == 1 and data[0] <= MANUAL:
            return replace(self, mode=data[0])
        if cmd == ERROR and len(data) == 1:
            return replace(self, error=data[0])
        if cmd == PROGRAM and len(data) == 2 and data[0] == 10:
            return replace(self, program_10=data[1])
        if cmd in (TARGET, CURRENT) and len(data) == 2 and data[1] < 100:
            value = degrees(data)
            if cmd == CURRENT and value < 100:
                return replace(self, current=value)
            if cmd == TARGET and MIN_TEMP <= value <= MAX_TEMP:
                return replace(self, target=value)
        return self


def _rotate(value: bytes, shift: int) -> bytes:
    return value[shift:] + value[:shift]


def _cipher(key: bytes, iv: bytes, seq: int) -> Cipher:
    return Cipher(algorithms.AES(_rotate(key, seq & 15)), modes.CBC(_rotate(iv, seq >> 4)))


class Codec:
    """Ephemeral keys for one peer and one UDP session."""

    def __init__(self, public_key: bytes) -> None:
        secret = X25519PrivateKey.generate()
        peer = X25519PublicKey.from_public_bytes(public_key[::-1])
        digest = sha256(secret.exchange(peer)[::-1]).digest()
        self._iv, self._key = digest[:16], digest[16:]
        self._public = secret.public_key().public_bytes_raw()[::-1]

    def hello(self, token: bytes) -> bytes:
        if len(token) != 16:
            raise ValueError("Invalid token length")
        enc = _cipher(self._key, self._iv, 0).encryptor()
        return HEADER.pack(0, MESSAGE, 49) + b"\0" + self._public + enc.update(token) + enc.finalize()

    def frame(self, seq: int, body: bytes = b"") -> bytes:
        pad = PKCS7(128).padder()
        plain = pad.update(bytes([seq]) + body) + pad.finalize()
        enc = _cipher(self._key, self._iv, seq).encryptor()
        payload = enc.update(plain) + enc.finalize()
        return HEADER.pack(seq, MESSAGE if body else ACK, len(payload)) + payload

    def decode(self, packet: bytes) -> tuple[int, bytes] | None:
        """Return a device message. ACK alone never confirms a setting."""
        if len(packet) < HEADER.size:
            return None
        seq, kind, size = HEADER.unpack_from(packet)
        if size != len(packet) - HEADER.size:
            return None
        if kind == NAK:
            raise Rejected
        if kind != MESSAGE or not size or size % 16:
            return None
        # The device uses the opposite direction's IV as its AES key.
        dec = _cipher(self._iv, self._key, seq).decryptor()
        unpad = PKCS7(128).unpadder()
        try:
            raw = dec.update(packet[HEADER.size:]) + dec.finalize()
            raw = unpad.update(raw) + unpad.finalize()
        except ValueError:
            return None
        if len(raw) < 2 or raw[0] != seq:
            return None
        return seq, raw[1:]
