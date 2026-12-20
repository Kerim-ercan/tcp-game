"""The machine player of auto mode.

The machine uses the same engine as the background check, so it always
knows whether the human's packet is impossible:
  * the human sent an impossible packet          -> ERROR (scenario 1)
  * its own trap was answered normally            -> ERROR (scenario 2)
  * its window into the human is closed           -> nothing is sent (WAIT: the turn goes back)
  * otherwise                                     -> a valid packet

Two behaviours can be switched off (the demo runs with both off):
  traps  : now and then send an impossible packet on purpose
  loss   : now and then pretend a valid packet was lost (repeat the old ack)
With both off the machine accepts every packet and always sends valid ones.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional, Tuple

from .game import GameEngine, other
from .protocol import Packet


@dataclass
class MachineConfig:
    traps: bool = True
    loss: bool = True
    trap_probability: float = 0.15
    loss_probability: float = 0.2
    length: int = 10  # data per packet (less if the window is smaller)
    rwnd: int = 100  # the window it advertises (never below the allowed floor)
    seed: Optional[int] = None


class MachinePlayer:
    def __init__(self, side: str, config: MachineConfig):
        self.side = side
        self.config = config
        self.rng = random.Random(config.seed)
        self.trap_reason = ""

    def decide(self, engine: GameEngine) -> Tuple[str, Optional[Packet]]:
        """Return ("ERROR", None), ("WAIT", None) or ("PKT", packet)."""
        pending = engine.pending
        if pending is not None:
            if pending.stage == 1 and pending.sender != self.side:
                return "ERROR", None  # catch the human's impossible packet
            if pending.stage == 2 and pending.sender == self.side:
                return "ERROR", None  # the human missed our trap: report it
        if engine.can_wait(self.side):
            return "WAIT", None
        packet = self.valid_packet(engine)
        if self.config.traps and self.rng.random() < self.config.trap_probability:
            packet = self.make_trap(engine, packet)
        return "PKT", packet

    def valid_packet(self, engine: GameEngine) -> Packet:
        me = engine.sides[self.side]
        seq = me.expected_seq()
        choices = me.ack_choices()
        ack = choices[-1]  # accept every in-order byte
        if self.config.loss and len(choices) > 1 and self.rng.random() < self.config.loss_probability:
            ack = choices[0]  # pretend the new data was lost: repeat the old ack
        rwnd = max(me.rwnd_floor(), self.config.rwnd)
        usable = me.usable_window()
        # The machine sends nothing into a closed window: decide() returns WAIT. It gets here with
        # usable < 1 only if the human handed the turn back because the machine's own window is
        # closed too (impossible with the demo settings, rwnd 100 and no pretended loss); then the
        # 1-byte probe carries its window update.
        length = max(1, min(self.config.length, usable))
        packet = Packet(seq, ack, rwnd, length)
        assert engine.check(self.side, packet) == [], (packet, engine.check(self.side, packet))
        return packet

    def make_trap(self, engine: GameEngine, valid: Packet) -> Packet:
        """Change one value of a valid packet so that it becomes impossible."""
        me = engine.sides[self.side]
        peer = engine.sides[other(self.side)]
        options = [
            ("sequence number jumps ahead", Packet(valid.seq + self.rng.randint(1, 15), valid.ack, valid.rwnd, valid.length)),
            ("ack beyond the data the human sent", Packet(valid.seq, peer.snd_max + self.rng.randint(1, 10), valid.rwnd, valid.length)),
            ("length 0", Packet(valid.seq, valid.ack, valid.rwnd, 0)),
            ("data beyond the human's window", Packet(valid.seq, valid.ack, valid.rwnd, me.usable_window() + self.rng.randint(1, 10))),
        ]
        if me.rwnd_floor() > 0:
            options.append(("rwnd shrinks too much", Packet(valid.seq, valid.ack, self.rng.randint(0, me.rwnd_floor() - 1), valid.length)))
        if me.ack_sent > 0:
            options.append(("ack moves backwards", Packet(valid.seq, me.ack_sent - 1, valid.rwnd, valid.length)))
        self.rng.shuffle(options)
        for reason, packet in options:
            if engine.check(self.side, packet):
                self.trap_reason = reason
                return packet
        return valid
