"""Self-contained schema-driven SOME/IP UDP board simulator for test/CI reproducibility.

Reads ``system_definition/someip/*.json`` dynamically at startup, offers every
defined SOME/IP service via ``someipy``, replays scheduled events from a JSON
``--input`` file, and answers every method call (``True`` for ``bool`` outputs,
zeros for numeric/struct outputs, ``E_MALFORMED_MESSAGE`` on malformed inputs).

Used automatically by :class:`tests.harness.simulator.SrpSimulatorProcess`
whenever a sibling ``srp-simulations`` checkout is absent or predates the
schema-driven CLI (``app/boards.py``), ensuring fresh clones and GitHub Actions
CI execute the exact same real-UDP SOME/IP protocol tests.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import ipaddress
import json
import logging
from pathlib import Path
import socket
import struct
import sys
import time
from typing import Any

from loguru import logger
from someipy import (
    EventGroup,
    MethodResult,
    ReturnCode,
    ServiceBuilder,
    TransportLayerProtocol,
    construct_server_service_instance,
)
from someipy._internal.someip_sd_header import SdEntryType, SomeIpSdHeader
from someipy._internal.utils import (
    DatagramAdapter,
    create_rcv_multicast_socket,
    create_udp_socket,
)
from someipy.logging import set_someipy_log_level
from someipy.service import Method
from someipy.service_discovery import ServiceDiscoveryProtocol

FORMATS: dict[str, str] = {
    "bool": "?",
    "uint8": "B",
    "uint16": "H",
    "uint32": "I",
    "uint64": "Q",
    "int8": "b",
    "int16": "h",
    "int32": "i",
    "int64": "q",
    "float32": "f",
    "float64": "d",
}
CASTS: dict[str, Any] = {"?": bool, "f": float, "d": float}

DEFAULT_MULTICAST_GROUP = "224.224.224.245"
DEFAULT_INTERFACE_IP = "127.0.0.2"
DEFAULT_SD_PORT = 30490
DEFAULT_FIRST_PORT = 30501
SERVICE_TTL_S = 5
CYCLIC_OFFER_DELAY_MS = 1000
PEER_TIMEOUT_S = 10.0


def _short(type_name: str) -> str:
    return type_name.rsplit(".", 1)[-1]


def load_definitions(root: Path) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    someip_root = root / "someip" if (root / "someip").is_dir() else root
    services: list[tuple[str, dict[str, Any]]] = []
    structs: dict[str, Any] = {}
    for path in sorted(someip_root.rglob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        structs.update(document.get("data_structure", {}))
        services.extend(document.get("someip", {}).items())
    return sorted(services, key=lambda item: item[1]["service_id"]), structs


class Codec:
    """Little-endian, fields back to back; a struct field ``[primitive, n]`` is n elements with no length field."""

    def __init__(self, structs: dict[str, Any]) -> None:
        self.structs = {
            name: {field: _field_type(ftype) for field, ftype in fields.items()}
            for name, fields in structs.items()
        }

    def _layout(self, type_name: str) -> tuple[dict[str, tuple[str, int | None]] | None, struct.Struct]:
        fields = self.structs.get(type_name)
        types = list(fields.values()) if fields else [] if type_name == "void" else [(type_name, None)]
        formats = (FORMATS[t] if n is None else f"{n}{FORMATS[t]}" for t, n in types)
        return fields, struct.Struct("<" + "".join(formats))

    def zero(self, type_name: str) -> Any:
        fields = self.structs.get(type_name)
        if fields:
            return {f: 0 if n is None else [0] * n for f, (_, n) in fields.items()}
        return type_name == "bool" or 0

    def encode(self, type_name: str, value: Any) -> bytes:
        fields, layout = self._layout(type_name)
        if not fields:
            values = [] if type_name == "void" else [CASTS.get(FORMATS[type_name], int)(value)]
            return layout.pack(*values)
        flat: list[Any] = []
        for f, (t, n) in fields.items():
            cast = CASTS.get(FORMATS[t], int)
            flat.extend(cast(v) for v in value[f]) if n is not None else flat.append(cast(value[f]))
        return layout.pack(*flat)

    def decode(self, type_name: str, payload: bytes) -> Any:
        fields, layout = self._layout(type_name)
        values = iter(layout.unpack_from(payload))
        if not fields:
            return next(values, None)
        return {f: next(values) if n is None else [next(values) for _ in range(n)] for f, (_, n) in fields.items()}


def _field_type(ftype: Any) -> tuple[str, int | None]:
    if isinstance(ftype, list):
        return _short(ftype[0]), int(ftype[1])
    return _short(ftype), None


def _payload_type(entry: dict[str, Any], direction: str) -> str:
    data = entry.get("data_structure", {}).get(direction)
    return _short(data["type"]) if data else "void"


async def _open_service_discovery(
    multicast_ip: str, sd_port: int, local_ip: str, multicast: bool = True
) -> ServiceDiscoveryProtocol:
    loop = asyncio.get_running_loop()
    sd = ServiceDiscoveryProtocol(multicast_ip, local_ip, sd_port)
    sd.unicast_transport, _ = await loop.create_datagram_endpoint(
        lambda: DatagramAdapter(target=sd),
        sock=create_udp_socket(local_ip, sd_port),
    )
    if multicast:
        sd.mcast_transport, _ = await loop.create_datagram_endpoint(
            lambda: DatagramAdapter(target=sd),
            sock=create_rcv_multicast_socket(multicast_ip, sd_port, local_ip),
        )
        sock = sd.unicast_transport.get_extra_info("socket")
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
    return sd


def _offer_to_finders(sd: ServiceDiscoveryProtocol) -> None:
    finders: dict[str, float] = {}
    receive, send_multicast = sd.datagram_received, sd.send_multicast

    def received(data: bytes, addr: tuple[str, int]) -> None:
        try:
            entries = SomeIpSdHeader.from_buffer(data).service_entries
        except Exception:
            entries = []
        if any(entry.sd_entry.type == SdEntryType.FIND_SERVICE for entry in entries):
            if addr[0] not in finders:
                logger.info(f"Unicast SD peer {addr[0]}")
            finders[addr[0]] = time.monotonic()
        receive(data, (addr[0], sd.sd_port))

    def send_offer(buffer: bytes) -> None:
        if sd.mcast_transport is not None:
            send_multicast(buffer)
        for ip, seen in finders.items():
            if time.monotonic() - seen < PEER_TIMEOUT_S:
                sd.unicast_transport.sendto(buffer, (ip, sd.sd_port))

    sd.datagram_received = received
    sd.send_multicast = send_offer


class Board:
    def __init__(
        self,
        name: str,
        body: dict[str, Any],
        port: int,
        codec: Codec,
        sd: ServiceDiscoveryProtocol,
        interface_ip: str,
    ) -> None:
        self.name = name
        self.port = port
        self.codec = codec
        self.sd = sd
        self.interface_ip = interface_ip
        self.service_id = body["service_id"]
        events = body.get("events", {}).items()
        self.events = {n: (e["id"], _payload_type(e, "out")) for n, e in events}
        self.event_group_id = min((i for i, _ in self.events.values()), default=None)

        builder = (
            ServiceBuilder()
            .with_service_id(self.service_id)
            .with_major_version(body.get("major_version", 1))
            .with_minor_version(body.get("minor_version", 0))
        )
        for method_name, entry in body.get("methods", {}).items():
            handler = self._handler(
                method_name, _payload_type(entry, "in"), _payload_type(entry, "out")
            )
            builder = builder.with_method(Method(id=entry["id"], method_handler=handler))
        if self.events and self.event_group_id is not None:
            ids = sorted(i for i, _ in self.events.values())
            builder = builder.with_eventgroup(EventGroup(id=self.event_group_id, event_ids=ids))
        self.builder = builder
        self.instance: Any = None

    def _handler(self, method: str, in_type: str, out_type: str):
        async def handle(payload: bytes, address: tuple[str, int]) -> MethodResult:
            result = MethodResult()
            try:
                value = self.codec.decode(in_type, payload)
            except struct.error as error:
                logger.warning(f"{self.name}.{method}: bad request {payload.hex()}: {error}")
                result.return_code = ReturnCode.E_MALFORMED_MESSAGE
                return result
            argument = "" if value is None else value
            logger.info(f"{self.name}.{method} payload {payload.hex()}")
            logger.info(f"{self.name}.{method}({argument}) called from {address[0]}")
            result.payload = self.codec.encode(out_type, self.codec.zero(out_type))
            return result

        return handle

    def send(self, event: str, value: Any) -> None:
        event_id, type_name = self.events[event]
        logger.info(f"{self.name}.{event} <- {value}")
        self.instance.send_event(self.event_group_id, event_id, self.codec.encode(type_name, value))

    async def start(self) -> None:
        self.instance = await construct_server_service_instance(
            service=self.builder.build(),
            instance_id=1,
            endpoint=(ipaddress.IPv4Address(self.interface_ip), self.port),
            ttl=SERVICE_TTL_S,
            sd_sender=self.sd,
            cyclic_offer_delay_ms=CYCLIC_OFFER_DELAY_MS,
            protocol=TransportLayerProtocol.UDP,
        )
        self.sd.attach(self.instance)
        self.instance.start_offer()
        logger.info(f"{self.name} (id {self.service_id}) offered at {self.interface_ip}:{self.port}")

    async def stop(self) -> None:
        if self.instance is not None:
            await self.instance.stop_offer()
            logger.info(f"{self.name} stopped")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Built-in SOME/IP schema-driven board simulator.")
    parser.add_argument("--system-definition-dir", required=True, help="Path to system_definition")
    parser.add_argument("--interface-ip", default=DEFAULT_INTERFACE_IP)
    parser.add_argument("--multicast-group", default=DEFAULT_MULTICAST_GROUP)
    parser.add_argument("--sd-port", type=int, default=DEFAULT_SD_PORT)
    parser.add_argument("--first-port", type=int, default=DEFAULT_FIRST_PORT)
    parser.add_argument("--no-multicast", action="store_true")
    parser.add_argument("--input", default="input.json")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--services", nargs="+", metavar="NAME")
    return parser.parse_args(argv)


def _load_events(
    json_path: str,
    services_by_name: dict[str, dict[str, Any]],
    active_services: list[str],
) -> list[tuple[float, str, str, Any]]:
    with open(json_path, encoding="utf-8") as fh:
        data = json.load(fh)
    events: list[tuple[float, str, str, Any]] = []
    for service_name, entries in data.items():
        if service_name not in services_by_name or service_name not in active_services:
            continue
        events_of = services_by_name[service_name].get("events", {})
        names = {name.lower(): name for name in events_of}
        for entry in entries:
            event = names.get(entry["event"].strip().lower())
            if event is None:
                continue
            events.append((float(entry["seconds_after_start"]), service_name, event, entry["value"]))
    return sorted(events, key=lambda e: e[0])


async def _run_events(
    managers: dict[str, Board],
    events: list[tuple[float, str, str, Any]],
    loop_forever: bool,
) -> None:
    if not events:
        return
    while True:
        start = asyncio.get_running_loop().time()
        for at, service_name, event, value in events:
            await asyncio.sleep(max(0.0, at - (asyncio.get_running_loop().time() - start)))
            try:
                managers[service_name].send(event, value)
            except Exception as error:
                logger.error(f"{service_name}.{event} <- {value!r} failed: {error}")
        if not loop_forever:
            return
        await asyncio.sleep(1.0)


@asynccontextmanager
async def _lifespan(
    definitions: list[tuple[str, dict[str, Any]]],
    structs: dict[str, Any],
    active_services: list[str],
    args: argparse.Namespace,
):
    multicast = not args.no_multicast
    sd = await _open_service_discovery(
        args.multicast_group, args.sd_port, args.interface_ip, multicast=multicast
    )
    _offer_to_finders(sd)
    mcast_label = args.multicast_group if multicast else "off"
    logger.info(f"SD on {args.interface_ip}:{args.sd_port}, multicast {mcast_label}")
    codec = Codec(structs)
    boards = {
        name: Board(name, body, port, codec, sd, args.interface_ip)
        for port, (name, body) in enumerate(definitions, start=args.first_port)
        if name in active_services
    }
    try:
        for board in boards.values():
            await board.start()
        yield boards
    finally:
        for board in boards.values():
            await board.stop()
        sd.close()


async def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    definitions, structs = load_definitions(Path(args.system_definition_dir))
    services_by_name = {name: body for name, body in definitions}
    active_services = args.services or list(services_by_name)
    unknown = set(active_services) - set(services_by_name)
    if unknown:
        raise SystemExit(f"Unknown service(s): {', '.join(sorted(unknown))}")

    try:
        events = _load_events(args.input, services_by_name, active_services)
    except FileNotFoundError:
        events = []

    set_someipy_log_level(logging.WARNING)
    async with _lifespan(definitions, structs, active_services, args) as managers:
        await _run_events(managers, events, args.loop)
        await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        sys.exit(f"error: {exc}")
