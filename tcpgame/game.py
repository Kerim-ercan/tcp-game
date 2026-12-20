"""GameEngine: turns, ERROR scenarios, cancelling, scoring and time penalties.

Both programs run this same deterministic engine on the same ordered list of
events (every local move is sent to the peer and applied on both sides in
the same order). That is how both programs always show the same score; the
RESULT message only confirms it.

Sides are "A" (the server program, sends first) and "B" (the client program).
The engine has no I/O: it only returns announcements for the user interface.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .protocol import Packet
from .tcpstate import SideState
from .validator import check_packet

SIDES = ("A", "B")


def other(side: str) -> str:
    return "B" if side == "A" else "A"


@dataclass
class Event:
    n: int
    kind: str  # PKT, ERROR, WAIT, TIMEOUT
    side: str
    packet: Optional[Packet] = None
    retransmission: bool = False
    probe: bool = False
    requested: bool = False  # WAIT only: the other side asked for the turn (see send_wait)
    cancelled: bool = False  # set when a scenario is resolved
    impossible: List[str] = field(default_factory=list)  # revealed when a scenario is resolved
    note: str = ""  # outcome text, set when the event resolves something

    def to_dict(self) -> dict:
        data = {"n": self.n, "kind": self.kind, "side": self.side}
        if self.packet is not None:
            data.update(self.packet.to_fields())
        if self.retransmission:
            data["retransmission"] = True
        if self.probe:
            data["probe"] = True
        if self.requested:
            data["requested"] = True
        if self.cancelled:
            data["cancelled"] = True
        if self.impossible:
            data["impossible"] = self.impossible
        if self.note:
            data["note"] = self.note
        return data


@dataclass
class Pending:
    """An impossible packet that was sent and whose scenario is not finished."""

    sender: str
    stage: int  # 1: waiting for the receiver's answer, 2: waiting for the sender's next move
    event_index: int  # index in events of the impossible packet
    problems: List[str]
    snapshot: dict  # state before the impossible packet


class IllegalMove(Exception):
    """A move that the rules do not allow at all right now (not your turn, WAIT
    while your window is open...). The user interface rejects it before it is
    sent; if one arrives from the peer, the programs are out of step."""


class GameEngine:
    def __init__(self) -> None:
        self.sides: Dict[str, SideState] = {s: SideState() for s in SIDES}
        self.must_send = "A"
        self.score = {"A": 0, "B": 0}
        self.events: List[Event] = []
        self.pending: Optional[Pending] = None
        self.version = 0  # bumped by every move, so views redraw only after a change

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    @property
    def next_n(self) -> int:
        return len(self.events) + 1

    def blocked(self, side: str) -> bool:
        return self.sides[side].blocked()

    def can_wait(self, side: str) -> bool:
        """This side's window into the peer is closed: it sends nothing and the turn
        goes back to the side that closed the window. Only exception: the peer has
        just handed the turn back itself (both windows are closed); then this side
        must reopen its own window, otherwise the turn would go round for ever."""
        return self.blocked(side) and not self._turn_came_back(side)

    def _turn_came_back(self, side: str) -> bool:
        """The last move that still counts is a WAIT of the other side."""
        for event in reversed(self.events):
            if event.kind in ("PKT", "WAIT") and not event.cancelled:
                return event.kind == "WAIT" and event.side != side
        return False

    def can_take_turn(self, side: str) -> bool:
        """`side` closed the window and the blocked peer holds the turn: the next
        packet can only come from `side`, so it may send it without waiting."""
        return side != self.must_send and self.can_wait(self.must_send)

    def probe_allowed(self, side: str) -> bool:
        """This side's window into the peer is closed: like TCP's persist timer,
        it may send a 1-byte zero-window probe. Nobody has to: normally the blocked
        side sends nothing. When both windows are closed, the probe is the packet
        that carries the window update."""
        return self.blocked(side)

    def timer_side(self) -> Optional[str]:
        """The side that loses a point if it does not respond in time (Rule 3).

        The time limit runs after a packet arrives, so nobody is timed before
        the first packet of the game. Normally the side that must send is timed.
        When that side's window is closed (rwnd = 0 or full window) it cannot
        send data, so it is never penalized: the side that closed the window
        must send a window update and gets the time penalty.
        """
        if not any(event.kind == "PKT" for event in self.events):
            return None
        if self.can_wait(self.must_send):
            return other(self.must_send)
        return self.must_send

    def check(self, side: str, packet: Packet) -> List[str]:
        """Validity of a packet that `side` would send now (empty list = valid)."""
        return check_packet(self.sides[side], self.sides[other(side)], packet, self.probe_allowed(side))

    def history_hash(self) -> str:
        data = [e.to_dict() for e in self.events]
        blob = json.dumps({"events": data, "score": self.score}, sort_keys=True).encode()
        return hashlib.sha1(blob).hexdigest()[:12]

    def score_text(self) -> str:
        return f"A {self.score['A']} : {self.score['B']} B"

    # ------------------------------------------------------------------
    # moves; each returns a list of announcements (empty while a scenario
    # is still open, so nothing about validity leaks to the players)
    # ------------------------------------------------------------------
    def _require_turn(self, side: str, what: str) -> None:
        if side != self.must_send:
            raise IllegalMove(f"{what} from {side}, but it is {self.must_send}'s turn")

    def send_packet(self, side: str, packet: Packet) -> List[str]:
        self.version += 1
        self._require_turn(side, "packet")
        sender, receiver = self.sides[side], self.sides[other(side)]
        event = Event(self.next_n, "PKT", side, packet)
        event.retransmission = packet.seq < sender.snd_max
        event.probe = self.probe_allowed(side) and packet.length == 1
        notes: List[str] = []

        if self.pending is None:
            problems = self.check(side, packet)
            if problems:
                self.pending = Pending(side, 1, len(self.events), problems, self._snapshot())
        elif self.pending.stage == 2 and self.pending.sender == side:
            # Scenario 3: the sender did not report its own impossible packet either.
            self.events.append(event)
            self._apply_packet(side, packet)
            return self._resolve(3)
        elif self.pending.stage == 1 and self.pending.sender != side:
            self.pending.stage = 2  # the receiver answered normally: it missed the error

        self.events.append(event)
        self._apply_packet(side, packet)
        return notes

    def send_wait(self, side: str, requested: bool = False) -> List[str]:
        """The side to move sends nothing because the peer's window is closed.

        requested: the peer already has its next packet ready and asked for the
        turn. `side` did not use its turn then, so an open scenario does not
        move on: `side` can still answer with ERROR after that packet.
        """
        self.version += 1
        self._require_turn(side, "WAIT")
        if not self.can_wait(side):
            raise IllegalMove(f"WAIT from {side}, but its window is open (or both windows are closed and the turn came back)")
        self.events.append(Event(self.next_n, "WAIT", side, requested=requested))
        if self.pending is not None and not requested:
            if self.pending.stage == 1 and self.pending.sender != side:
                self.pending.stage = 2  # answered without ERROR
            elif self.pending.stage == 2 and self.pending.sender == side:
                return self._resolve(3)
        self.must_send = other(side)
        return []

    def send_error(self, side: str) -> List[str]:
        self.version += 1
        self._require_turn(side, "ERROR")
        event = Event(self.next_n, "ERROR", side)
        self.events.append(event)
        if self.pending is not None:
            if self.pending.stage == 1 and self.pending.sender != side:
                return self._resolve(1)
            if self.pending.stage == 2 and self.pending.sender == side:
                return self._resolve(2)
        # Wrong ERROR: nothing impossible is open. The ERROR is void, the same
        # player must now send a proper packet.
        self.score[side] -= 1
        event.note = f"wrong ERROR by {side}: no impossible packet was sent; {side} -1"
        return [event.note + f"  | score {self.score_text()}"]

    def timeout(self, side: str) -> List[str]:
        """Rule 3: `side` did not respond in time."""
        self.version += 1
        self._require_turn(side, "TIMEOUT")
        if side != self.timer_side():
            raise IllegalMove(f"TIMEOUT for {side}, but {self.timer_side()} is the side that is timed")
        self.score[side] -= 1
        event = Event(self.next_n, "TIMEOUT", side, note=f"{side} did not respond in time; {side} -1")
        self.events.append(event)
        return [event.note + f"  | score {self.score_text()}"]

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _apply_packet(self, side: str, packet: Packet) -> None:
        self.sides[side].on_send(packet.seq, packet.ack, packet.rwnd, packet.length)
        self.sides[other(side)].on_receive(packet.seq, packet.ack, packet.rwnd, packet.length)
        # the peer answers next; if its window is closed the turn comes back (WAIT)
        self.must_send = other(side)

    def _snapshot(self) -> dict:
        return {"sides": copy.deepcopy(self.sides), "must_send": self.must_send}

    def _resolve(self, scenario: int) -> List[str]:
        pending = self.pending
        assert pending is not None
        a = pending.sender
        b = other(a)
        if scenario == 1:
            self.score[b] += 1
            outcome = f"scenario 1: {b} caught the impossible packet with ERROR; {b} +1"
        elif scenario == 2:
            self.score[a] += 1
            outcome = f"scenario 2: {b} missed it, {a} reported it with ERROR; {a} +1"
        else:
            self.score[a] -= 1
            self.score[b] -= 1
            outcome = "scenario 3: nobody noticed the impossible packet; both -1"

        bad = self.events[pending.event_index]
        bad.impossible = list(pending.problems)
        last = self.events[-1]
        for event in self.events[pending.event_index:]:
            if event.kind in ("PKT", "WAIT") and not (scenario != 3 and event is last):
                event.cancelled = True
        if scenario == 3:
            last.cancelled = True
        last.note = outcome

        self.sides = pending.snapshot["sides"]
        self.must_send = pending.snapshot["must_send"]
        self.pending = None
        reason = "; ".join(pending.problems)
        return [
            f"packet #{bad.n} from {a} was impossible: {reason}",
            f"{outcome}  | score {self.score_text()}",
            f"packets from #{bad.n} on are cancelled; {a} sends again from the last valid state",
        ]
