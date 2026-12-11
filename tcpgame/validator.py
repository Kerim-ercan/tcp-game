"""Background validity check: is a packet definitely impossible in TCP?

A packet is an error only if it is definitely impossible given the packets
exchanged so far. Every check below names the TCP mechanism it comes from;
the same text is used in the report.

The function is pure: it reads the state of both sides and returns the list
of broken rules (an empty list means the packet is valid).
"""

from __future__ import annotations

from typing import List

from .protocol import Packet
from .tcpstate import SideState

RULES = {
    "V1": "length must be at least 1 (fixed game rule); seq, ack and rwnd cannot be negative",
    "V2": "sequence number: the next segment starts where the last one ended (byte stream); "
    "after exactly three duplicate ACKs it must be the fast retransmission of the missing data, "
    "and after that Go-Back-N resends everything from that point in order",
    "V3": "cumulative acknowledgment: an ack never moves backwards",
    "V4": "an ack cannot acknowledge bytes the other side never sent",
    "V5": "Go-Back-N receiver: the ack is the old ack (nothing new accepted, or a pretended loss) "
    "or the end of the in-order data just received; out-of-order data is discarded",
    "V6": "flow control (fixed game rule): rwnd may shrink only by the amount of data just received",
    "V7": "flow control: the sender may not send beyond the receiver's advertised window (ack + rwnd); "
    "only exception: a 1-byte zero-window probe when the window is closed",
}


def check_packet(sender: SideState, receiver: SideState, packet: Packet, probe_allowed: bool = False) -> List[str]:
    """Return a list of "Vn: explanation" strings; empty if the packet is valid.

    sender    state of the side that sends the packet (before sending)
    receiver  state of the side that receives it (before receiving)
    probe_allowed  the sender's window is closed: a 1-byte zero-window probe is legal
    """
    problems: List[str] = []
    seq, ack, rwnd, length = packet.seq, packet.ack, packet.rwnd, packet.length

    # V1 -- basic field ranges
    if length < 1:
        problems.append(f"V1: length {length} < 1")
    for name, value in (("seq", seq), ("ack", ack), ("rwnd", rwnd)):
        if value < 0:
            problems.append(f"V1: {name} {value} is negative")

    # V2 -- sequence number
    expected_seq = sender.expected_seq()
    if seq != expected_seq:
        if sender.retx_pending:
            problems.append(
                f"V2: three duplicate ACKs (ack={sender.peer_ack}) were received, so this packet must "
                f"retransmit from seq={expected_seq}, not seq={seq}"
            )
        elif seq < sender.snd_max and seq == sender.peer_ack:
            problems.append(
                f"V2: retransmission of seq={seq} is not allowed yet: only {sender.dup_count} duplicate "
                f"ACK(s) so far, fast retransmit needs exactly three"
            )
        else:
            problems.append(f"V2: seq must be {expected_seq}, got {seq}")

    # V3 / V4 / V5 -- acknowledgment number (the sender is the receiver of the peer's stream)
    if ack < sender.ack_sent:
        problems.append(f"V3: ack {ack} is smaller than the previous ack {sender.ack_sent}")
    elif ack > receiver.snd_max:
        problems.append(f"V4: ack {ack} acknowledges bytes never sent (the other side sent bytes 0..{receiver.snd_max - 1})")
    else:
        choices = sender.ack_choices()
        if ack not in choices:
            allowed = " or ".join(str(c) for c in choices)
            problems.append(f"V5: ack must be {allowed} (cumulative ack of in-order data), got {ack}")

    # V6 -- rwnd may shrink only by the data just received
    floor = sender.rwnd_floor()
    if rwnd >= 0 and rwnd < floor:
        problems.append(
            f"V6: rwnd {rwnd} < {floor}: the last rwnd was {sender.rwnd_sent} and only "
            f"{sender.bytes_received()} byte(s) arrived since"
        )

    # V7 -- respect the receiver's window
    if length >= 1:
        edge = sender.window_edge()
        if seq + length > edge:
            is_probe = probe_allowed and length == 1 and seq == expected_seq
            if not is_probe:
                problems.append(
                    f"V7: bytes {seq}..{seq + length - 1} exceed the advertised window "
                    f"(ack {sender.peer_ack} + rwnd {sender.peer_rwnd} = up to byte {edge - 1})"
                )
    return problems
