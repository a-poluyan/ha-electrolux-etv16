"""Bind a Hommyn share to one advertised ETV-16. Never open the URL."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Network
import re
import socket
from urllib.parse import parse_qs, unquote, urlsplit

from zeroconf import DNSIncoming, DNSService, DNSText, IPVersion, ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

from .client import Endpoint, connect
from .protocol import Rejected, SyncleoError

SERVICE = "_syncleo._udp.local."
LAN_NETWORKS = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def _mac(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-f]{2}([:-]?)[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}", value, re.I
    ):
        raise ValueError
    return value.lower().replace(":", "").replace("-", "")


def identity(properties: dict) -> str:
    """Use the Syncleo MAC, not the router's potentially different Wi-Fi MAC."""
    if (
        properties.get("vendor") != "RusClimate"
        or properties.get("devtype") != "67"
        or properties.get("protocol") != "2"
    ):
        raise ValueError
    return _mac(properties.get("macaddr") or "")


def credentials(value: str, expected: str | None) -> tuple[str, str]:
    """Accept a bare token only when an mDNS device has already been selected."""
    value = value.strip()
    if expected and re.fullmatch(r"[a-fA-F0-9]{32}", value):
        return expected, value.lower()
    if len(value) > 4096:
        raise ValueError
    url = urlsplit(value)
    match = re.search(r"/rusclimate/67/([^/]+)/?$", unquote(url.path), re.I)
    tokens = parse_qs(url.query, keep_blank_values=True).get("token", [])
    if not match or len(tokens) != 1 or not re.fullmatch("[a-fA-F0-9]{32}", tokens[0]):
        raise ValueError
    mac = _mac(match[1])
    if expected and mac != expected:
        raise ValueError
    return mac, tokens[0].lower()


def _local(host: str) -> bool:
    ip = IPv4Address(host)
    return any(ip in net for net in LAN_NETWORKS)


def _endpoint(host, port, props):
    key = props.get("public") or ""
    if not isinstance(key, str) or not re.fullmatch("[a-fA-F0-9]{64}", key):
        raise SyncleoError
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise SyncleoError
    return Endpoint(host, port, bytes.fromhex(key), props.get("firmware") or "")


def _direct_info(host, records):
    ports = {r.name: r.port for r in records if isinstance(r, DNSService)}
    for r in records:
        if not isinstance(r, DNSText) or r.name not in ports or not r.name.endswith("." + SERVICE):
            continue
        props = {}
        raw = r.text
        while raw:
            size = raw[0] + 1
            if size > len(raw):
                raise SyncleoError
            key, _, value = raw[1:size].partition(b"=")
            if key in (b"macaddr", b"vendor", b"devtype", b"protocol", b"public", b"firmware"):
                field = key.decode()
                if field in props:
                    raise SyncleoError
                props[field] = value.decode()
            raw = raw[size:]
        return identity(props), r.name, _endpoint(host, ports[r.name], props)
    raise SyncleoError


async def direct(host: str) -> tuple[str, str, Endpoint]:
    """Unicast PTR for HA running behind a VM NAT. Never scan the subnet."""
    if not _local(host):
        raise ValueError
    query = b"\0\0\0\0\0\1" + bytes(6) + b"\x08_syncleo\x04_udp\x05local\0\0\x0c\0\1"
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        await loop.sock_connect(sock, (host, 5353))
        for _ in range(2):
            await loop.sock_sendall(sock, query)
            try:
                async with asyncio.timeout(1.5):
                    packet = await loop.sock_recv(sock, 9000)
                response = DNSIncoming(packet)
                if response.valid:
                    return _direct_info(host, response.answers())
            except (TimeoutError, SyncleoError):
                continue
    raise SyncleoError


async def resolve(azc: AsyncZeroconf, name: str, mac: str) -> Endpoint:
    """Resolve the current service, even when a previous IP is known."""
    async with asyncio.timeout(3):
        info = await azc.async_get_service_info(SERVICE, name)
    if not info or identity(info.decoded_properties) != mac:
        raise SyncleoError
    for host in info.parsed_addresses(IPVersion.V4Only):
        if _local(host):
            return _endpoint(host, info.port, info.decoded_properties)
    raise SyncleoError


@asynccontextmanager
async def session(azc: AsyncZeroconf, name: str, mac: str, host: str, token: bytes):
    """Fallback only during setup, never replay a command or retry rejected credentials."""
    async with AsyncExitStack() as stack:
        try:
            endpoint = await resolve(azc, name, mac)
            link = await stack.enter_async_context(connect(endpoint, token))
        except Rejected:
            raise
        except (SyncleoError, OSError, ValueError):
            if not host:
                raise
            actual, _, endpoint = await direct(host)
            if actual != mac:
                raise SyncleoError
            link = await stack.enter_async_context(
                connect(replace(endpoint, source="saved_ip"), token)
            )
        yield link


async def find_service(azc: AsyncZeroconf, mac: str) -> str:
    """Manual setup by link. Only discovery is performed for other devices."""
    names: set[str] = set()

    def changed(*, name, state_change, **kwargs):
        if state_change == ServiceStateChange.Removed:
            names.discard(name)
        else:
            names.add(name)

    async with AsyncServiceBrowser(azc.zeroconf, SERVICE, handlers=[changed]):
        await asyncio.sleep(2)

    async def matches(name):
        try:
            await resolve(azc, name, mac)
        except (ValueError, SyncleoError, OSError):
            return None
        return name

    matches_found = await asyncio.gather(*(matches(name) for name in names))
    selected = [name for name in matches_found if name]
    if len(selected) != 1:
        raise SyncleoError
    return selected[0]
