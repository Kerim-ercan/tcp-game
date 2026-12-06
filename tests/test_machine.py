"""Property tests: the machine never breaks the rules when its switches are off,
and the engine survives long random games (traps, losses, closed windows)."""

from __future__ import annotations

import random

import pytest

from tcpgame.game import GameEngine
from tcpgame.machine import MachineConfig, MachinePlayer
from tcpgame.protocol import Packet


def run(engine, players, steps):
    for _ in range(steps):
        side = engine.must_send
        kind, packet = players[side].decide(engine)
        if kind == "PKT":
            engine.send_packet(side, packet)
        elif kind == "WAIT":
            engine.send_wait(side)
        else:
            engine.send_error(side)


@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("rwnd", [100, 30, 0])
def test_machine_without_traps_and_loss_is_always_valid(seed, rwnd):
    engine = GameEngine()
    cfg = dict(traps=False, loss=False, seed=seed, rwnd=rwnd, length=7 + seed)
    players = {s: MachinePlayer(s, MachineConfig(**cfg)) for s in "AB"}
    run(engine, players, 400)
    assert engine.score == {"A": 0, "B": 0}
    assert all(not e.cancelled and e.kind in ("PKT", "WAIT") for e in engine.events)


@pytest.mark.parametrize("seed", range(10))
def test_random_game_with_traps_and_losses(seed):
    engine = GameEngine()
    players = {
        s: MachinePlayer(s, MachineConfig(traps=True, loss=True, seed=seed * 2 + i, rwnd=[100, 20, 0][seed % 3]))
        for i, s in enumerate("AB")
    }
    run(engine, players, 600)
    # every trap was caught by the other machine (scenario 1)
    caught = [e for e in engine.events if e.kind == "ERROR"]
    assert sum(engine.score.values()) == len(caught)
    assert all(v >= 0 for v in engine.score.values())


@pytest.mark.parametrize("seed", range(20))
def test_engine_survives_random_human_moves(seed):
    """A careless human: random packets, random ERRORs. The engine must never crash,
    and the score must change only by the documented amounts."""
    rng = random.Random(seed)
    engine = GameEngine()
    machine = MachinePlayer("B", MachineConfig(seed=seed))
    for _ in range(300):
        side = engine.must_send
        before = sum(engine.score.values())
        if side == "B":
            kind, packet = machine.decide(engine)
            if kind == "PKT":
                engine.send_packet("B", packet)
            elif kind == "WAIT":
                engine.send_wait("B")
            else:
                engine.send_error("B")
        else:
            if engine.can_wait("A") and rng.random() < 0.7:
                engine.send_wait("A")
            elif rng.random() < 0.08:
                engine.send_error("A")
            else:
                me = engine.sides["A"]
                good = Packet(me.expected_seq(), rng.choice(me.ack_choices()), max(me.rwnd_floor(), 100),
                              max(1, min(10, me.usable_window())))
                if rng.random() < 0.3:
                    good = Packet(good.seq + rng.randint(-5, 5), good.ack + rng.randint(-5, 5), good.rwnd, good.length)
                engine.send_packet("A", good)
        assert sum(engine.score.values()) - before in (-2, -1, 0, 1)
