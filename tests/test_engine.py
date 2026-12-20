"""Unit tests for the validity rules and the game engine (no sockets)."""

from __future__ import annotations

import pytest

from tcpgame.game import GameEngine, IllegalMove
from tcpgame.protocol import Packet, parse_packet_input

P = Packet

# The example from the project document / slide 2-16 (all ten packets are valid).
DOC_EXAMPLE = [
    ("A", P(0, 0, 100, 10)),
    ("B", P(0, 10, 100, 20)),
    ("A", P(10, 20, 100, 10)),
    ("B", P(20, 10, 100, 5)),  # B pretends packet 3 was lost: 1st duplicate
    ("A", P(20, 25, 100, 10)),
    ("B", P(25, 10, 100, 5)),  # out of order: 2nd duplicate
    ("A", P(30, 30, 100, 10)),
    ("B", P(30, 10, 100, 5)),  # 3rd duplicate
    ("A", P(10, 35, 100, 10)),  # fast retransmit
    ("B", P(35, 20, 100, 5)),  # accepted
]


def play(engine: GameEngine, moves) -> list:
    notes = []
    for side, packet in moves:
        assert engine.must_send == side, f"expected {side} to move, it is {engine.must_send}'s turn"
        notes += engine.send_packet(side, packet)
    return notes


def test_document_example_is_valid():
    engine = GameEngine()
    for side, packet in DOC_EXAMPLE:
        assert engine.check(side, packet) == [], (side, packet)
        engine.send_packet(side, packet)
    assert engine.pending is None
    assert engine.score == {"A": 0, "B": 0}


def test_go_back_n_continues_after_retransmission():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE)
    # A must now resend the data of packets 5 and 7: seq 20, then 30
    assert engine.check("A", P(40, 40, 100, 10))  # new data is impossible
    assert engine.check("A", P(20, 40, 100, 10)) == []
    engine.send_packet("A", P(20, 40, 100, 10))
    engine.send_packet("B", P(40, 30, 100, 5))  # B's ack advances only with the retransmitted data
    assert engine.check("A", P(30, 45, 100, 10)) == []
    assert engine.check("A", P(40, 45, 100, 10))


def test_retransmission_too_early_and_too_late():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:6])  # two duplicates so far
    early = engine.check("A", P(10, 30, 100, 10))
    assert early and early[0].startswith("V2") and "not allowed yet" in early[0]
    play(engine, DOC_EXAMPLE[6:8])  # third duplicate
    late = engine.check("A", P(40, 35, 100, 10))
    assert late and late[0].startswith("V2") and "three duplicate" in late[0]


def test_slide_11_rwnd_shrinks_too_much():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:2])
    problems = engine.check("A", P(10, 20, 50, 10))
    assert any(p.startswith("V6") for p in problems)
    assert engine.check("A", P(10, 20, 80, 10)) == []


@pytest.mark.parametrize(
    "packet, rule",
    [
        (P(10, 20, 100, 0), "V1"),  # length 0
        (P(15, 20, 100, 10), "V2"),  # seq jump
        (P(10, 25, 100, 10), "V4"),  # ack beyond data B sent (B sent bytes 0..19)
        (P(10, 15, 100, 10), "V5"),  # ack in the middle of a segment
        (P(10, 20, 100, 101), "V7"),  # beyond B's window (ack 10 + rwnd 100 = 110)
    ],
)
def test_impossible_packets(packet, rule):
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:2])
    problems = engine.check("A", packet)
    assert any(p.startswith(rule) for p in problems), problems


def test_ack_cannot_go_backwards():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:3])  # B already acknowledged 10
    problems = engine.check("B", P(20, 5, 100, 5))
    assert any(p.startswith("V3") for p in problems), problems


def test_pretended_loss_is_valid_and_scores_nothing():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:3])
    assert engine.check("B", P(20, 10, 100, 5)) == []
    assert engine.check("B", P(20, 20, 100, 5)) == []  # accepting is valid too


def test_scenario_1_receiver_catches():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:2])
    assert engine.send_packet("A", P(10, 20, 50, 10)) == []  # nothing is revealed
    notes = engine.send_error("B")
    assert engine.score == {"A": 0, "B": 1}
    assert "scenario 1" in notes[1]
    assert engine.events[2].cancelled and engine.events[2].impossible
    # A sends again from the last valid state
    assert engine.must_send == "A"
    assert engine.check("A", P(10, 20, 80, 10)) == []


def test_scenario_2_sender_reports():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:2])
    engine.send_packet("A", P(10, 20, 50, 10))
    assert engine.send_packet("B", P(20, 20, 100, 5)) == []
    notes = engine.send_error("A")
    assert engine.score == {"A": 1, "B": 0}
    assert "scenario 2" in notes[1]
    assert engine.must_send == "A"
    assert [e.cancelled for e in engine.events] == [False, False, True, True, False]


def test_scenario_3_nobody_notices():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:2])
    engine.send_packet("A", P(10, 20, 50, 10))
    engine.send_packet("B", P(20, 20, 100, 5))
    notes = engine.send_packet("A", P(20, 25, 100, 10))
    assert engine.score == {"A": -1, "B": -1}
    assert "scenario 3" in notes[1]
    assert engine.must_send == "A"
    assert all(e.cancelled for e in engine.events[2:])
    assert engine.check("A", P(10, 20, 100, 10)) == []  # state is back after packet 2


def test_wrong_error():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE[:1])
    notes = engine.send_error("B")
    assert engine.score == {"A": 0, "B": -1}
    assert "wrong ERROR" in notes[0]
    assert engine.must_send == "B"  # B must now send a proper packet
    assert engine.check("B", P(0, 10, 100, 20)) == []


def test_turn_order_enforced():
    engine = GameEngine()
    with pytest.raises(IllegalMove):
        engine.send_packet("B", P(0, 0, 100, 10))


def test_rwnd_cannot_drop_without_data():
    engine = GameEngine()
    play(engine, [("A", P(0, 0, 100, 10))])
    engine.send_packet("B", P(0, 10, 0, 20))  # B received 10 bytes: rwnd must stay >= 90
    assert engine.pending is not None and engine.pending.problems[0].startswith("V6")


def test_rwnd_zero_turn_goes_back_and_closer_is_timed():
    engine = GameEngine()
    play(engine, [("A", P(0, 0, 100, 10)), ("B", P(0, 10, 100, 100))])  # B fills A's buffer
    engine.send_packet("A", P(10, 100, 0, 10))  # A received 100 bytes: rwnd 0 is legal
    assert engine.pending is None
    assert engine.must_send == "B" and engine.blocked("B") and engine.can_wait("B")
    assert engine.timer_side() == "A"  # the side that closed the window is timed, not the blocked side
    assert engine.check("B", P(100, 20, 100, 2))  # data beyond the closed window: impossible
    assert engine.check("B", P(100, 20, 100, 1)) == []  # a 1-byte zero-window probe is legal
    engine.send_wait("B")
    assert engine.must_send == "A"
    assert engine.timer_side() == "A"
    engine.timeout("A")
    assert engine.score == {"A": -1, "B": 0}
    # A sends again and reopens its window; it received nothing new, so any rwnd >= 0 is fine
    assert engine.check("A", P(20, 100, 50, 10)) == []
    engine.send_packet("A", P(20, 100, 50, 10))
    assert engine.must_send == "B" and not engine.blocked("B")
    assert engine.check("B", P(100, 30, 100, 50)) == []  # B respects the 50-byte window
    assert engine.check("B", P(100, 30, 100, 51))


def test_wait_not_allowed_with_open_window():
    engine = GameEngine()
    with pytest.raises(IllegalMove):
        engine.send_wait("A")


def test_no_time_limit_before_the_first_packet():
    """Rule 3: the limit runs after a packet arrives."""
    engine = GameEngine()
    assert engine.timer_side() is None
    with pytest.raises(IllegalMove):
        engine.timeout("A")
    engine.send_error("A")  # a wrong ERROR is not a packet either
    assert engine.timer_side() is None
    engine.send_packet("A", P(0, 0, 100, 10))
    assert engine.timer_side() == "B"


def test_side_that_closed_the_window_can_take_the_turn():
    engine = GameEngine()
    play(engine, [("A", P(0, 0, 100, 10)), ("B", P(0, 10, 100, 100))])
    assert not engine.can_take_turn("B")  # A's window is open: normal turn order
    engine.send_packet("A", P(10, 100, 0, 10))
    assert engine.can_take_turn("A") and not engine.can_take_turn("B")
    engine.send_wait("B", requested=True)
    engine.send_packet("A", P(20, 100, 50, 10))
    assert engine.pending is None and engine.must_send == "B"


@pytest.mark.parametrize("requested, expected", [(True, {"A": 0, "B": 1}), (False, {"A": -1, "B": -1})])
def test_requested_wait_does_not_take_the_error_away(requested, expected):
    """A closes B's window with an impossible packet (rwnd floor 90) and sends again.
    If A asked for the turn, B has not answered yet and can still say ERROR (scenario 1).
    If B let the whole limit pass, it has missed the packet and A's next packet ends
    scenario 3."""
    engine = GameEngine()
    play(engine, [("A", P(0, 0, 100, 10)), ("B", P(0, 10, 100, 10))])
    engine.send_packet("A", P(10, 10, 0, 10))
    assert engine.pending is not None
    engine.send_wait("B", requested=requested)
    engine.send_packet("A", P(20, 10, 100, 10))
    if requested:
        engine.send_error("B")
    assert engine.score == expected and engine.pending is None and engine.must_send == "A"


def test_mutual_block_turn_goes_back_once():
    """Both windows are closed: B sends nothing, A (who closed its window last) is timed and
    must reopen it. A cannot hand the turn back again."""
    engine = GameEngine()
    play(engine, [("A", P(0, 0, 100, 10)), ("B", P(0, 10, 100, 100)), ("A", P(10, 100, 0, 100))])
    assert engine.blocked("A") and engine.blocked("B")
    assert engine.can_wait("B") and engine.timer_side() == "A"
    engine.send_wait("B")
    assert engine.must_send == "A" and engine.timer_side() == "A" and not engine.can_wait("A")
    engine.timeout("A")
    assert engine.score == {"A": -1, "B": 0} and not engine.can_wait("A")
    with pytest.raises(IllegalMove):
        engine.send_wait("A")
    engine.send_packet("A", P(110, 100, 50, 1))  # the 1-byte probe carries the window update
    assert engine.pending is None and not engine.blocked("B")


def test_mutual_block_allows_one_byte_probe():
    engine = GameEngine()
    play(engine, [("A", P(0, 0, 100, 10)), ("B", P(0, 10, 100, 100))])
    engine.send_packet("A", P(10, 100, 0, 100))  # A fills B's window (10..109) and closes its own
    assert engine.pending is None
    assert engine.blocked("B") and engine.blocked("A")
    assert engine.must_send == "B" and engine.probe_allowed("B")
    assert engine.check("B", P(100, 110, 0, 2))  # more than one byte: impossible
    assert engine.check("B", P(100, 110, 0, 1)) == []  # 1-byte zero-window probe
    engine.send_packet("B", P(100, 110, 60, 1))  # probe that also reopens B's window
    assert engine.events[-1].probe
    assert not engine.blocked("A")


def test_one_side_blocked_may_probe_instead_of_wait():
    engine = GameEngine()
    play(engine, [("A", P(0, 0, 100, 10)), ("B", P(0, 10, 100, 100)), ("A", P(10, 100, 0, 10))])
    assert engine.can_wait("B") and engine.probe_allowed("B")
    assert engine.timer_side() == "A"  # the blocked side is not timed
    engine.send_packet("B", P(100, 20, 100, 1))  # zero-window probe (persist timer)
    assert engine.pending is None and engine.events[-1].probe
    assert engine.must_send == "A" and engine.timer_side() == "A"
    # A may drop the probe byte (ack stays 100) or accept it (ack 101); its window stays closed or reopens
    assert engine.check("A", P(20, 100, 0, 10)) == []
    assert engine.check("A", P(20, 101, 50, 10)) == []


def test_three_duplicates_exactly_and_count_reset():
    engine = GameEngine()
    play(engine, DOC_EXAMPLE)
    assert engine.sides["A"].dup_count == 0 and not engine.sides["A"].retx_pending


def test_parse_packet_input():
    assert parse_packet_input("10 20 100 5") == P(10, 20, 100, 5)
    assert parse_packet_input("seq=1, ack=2, rwnd=3, len=4") == P(1, 2, 3, 4)
    assert parse_packet_input("-1 0 100 0") == P(-1, 0, 100, 0)
    with pytest.raises(ValueError):
        parse_packet_input("10 20 100")
    with pytest.raises(ValueError):
        parse_packet_input("ten 20 100 5")
