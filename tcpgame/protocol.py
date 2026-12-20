"""Packets and the wire format exchanged by the two programs.

Every message is one JSON object on one line (newline-delimited JSON over
the TCP socket). Message types:

    HELLO    {"type":"HELLO","version":2,"player":"human","timeout":60.0,"wait_grace":60.0}
    PKT      {"type":"PKT","n":7,"seq":30,"ack":10,"rwnd":100,"len":10}
    ERROR    {"type":"ERROR","n":8}
    WAIT     {"type":"WAIT","n":9}                  (plus "requested":true as the answer to TURN)
    TURN     {"type":"TURN","n":9}                  (creates no event; see below)
    TIMEOUT  {"type":"TIMEOUT","n":10,"side":"B"}
    RESULT   {"type":"RESULT","n":10,"score":{"A":1,"B":0},"hash":"..."}
    BYE      {"type":"BYE"}

`n` is the number of the game event the message creates (1, 2, 3, ...).
Both programs count events the same way, so a wrong `n` means the two
sides are out of step.

TURN: the sender closed the other side's window (rwnd = 0) and its player has
already entered the next packet. The blocked side answers with WAIT, so the
packet can be sent at once. Only the side that holds the turn creates events;
that is why the two programs can never create the same event number.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

PROTOCOL_VERSION = 2

MESSAGE_TYPES = {"HELLO", "PKT", "ERROR", "WAIT", "TURN", "TIMEOUT", "RESULT", "BYE"}


@dataclass(frozen=True)
class Packet:
    """One segment of the game protocol. Every packet carries all four values."""

    seq: int
    ack: int
    rwnd: int
    length: int

    def short(self) -> str:
        return f"seq={self.seq} ack={self.ack} rwnd={self.rwnd} len={self.length}"

    def to_fields(self) -> dict:
        return {"seq": self.seq, "ack": self.ack, "rwnd": self.rwnd, "len": self.length}

    @staticmethod
    def from_fields(fields: dict) -> "Packet":
        return Packet(int(fields["seq"]), int(fields["ack"]), int(fields["rwnd"]), int(fields["len"]))


class ProtocolError(Exception):
    """A message that cannot be understood (bad JSON, unknown type, missing field)."""


def encode(message: dict) -> bytes:
    if message.get("type") not in MESSAGE_TYPES:
        raise ProtocolError(f"unknown message type: {message.get('type')!r}")
    return (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")


def decode(line: str | bytes) -> dict:
    if isinstance(line, bytes):
        line = line.decode("utf-8")
    try:
        message = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"bad JSON: {line!r}") from exc
    if not isinstance(message, dict) or message.get("type") not in MESSAGE_TYPES:
        raise ProtocolError(f"unknown message: {line!r}")
    if message["type"] == "PKT":
        for key in ("n", "seq", "ack", "rwnd", "len"):
            if not isinstance(message.get(key), int):
                raise ProtocolError(f"PKT without integer {key!r}: {line!r}")
    if message["type"] in ("ERROR", "WAIT", "TURN", "TIMEOUT") and not isinstance(message.get("n"), int):
        raise ProtocolError(f"{message['type']} without event number: {line!r}")
    return message


def packet_message(n: int, packet: Packet) -> dict:
    return {"type": "PKT", "n": n, **packet.to_fields()}


_NUMBER = re.compile(r"-?\d+")


def parse_packet_input(text: str) -> Packet:
    """Parse what a human typed for a packet.

    Accepts "10 20 100 5", "10,20,100,5" or "seq=10 ack=20 rwnd=100 len=5"
    (values in the order seq, ack, rwnd, length). Negative numbers are
    accepted on purpose: an impossible packet is a legal move (a trap).
    """
    named = dict(re.findall(r"(seq|ack|rwnd|len|length)\s*=\s*(-?\d+)", text.lower()))
    if named:
        named.setdefault("len", named.get("length"))
        missing = [k for k in ("seq", "ack", "rwnd", "len") if named.get(k) is None]
        if missing:
            raise ValueError(f"missing value(s): {', '.join(missing)}")
        return Packet(int(named["seq"]), int(named["ack"]), int(named["rwnd"]), int(named["len"]))
    numbers = _NUMBER.findall(text)
    leftover = _NUMBER.sub("", text).replace(",", " ").strip()
    if len(numbers) != 4 or leftover:
        raise ValueError("enter four integers: seq ack rwnd length")
    seq, ack, rwnd, length = (int(x) for x in numbers)
    return Packet(seq, ack, rwnd, length)
