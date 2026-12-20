"""End-to-end tests: two real programs over a localhost socket, driven by the
case scripts in cases/. Both programs must end with the same, expected score."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = os.path.join(ROOT, "cases")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_game(tmp_path, server_extra, client_extra, timeout=60):
    port = str(free_port())
    common = [sys.executable, "-m", "tcpgame", "--port", port, "--no-graph"]
    env = dict(os.environ, MPLBACKEND="Agg")
    server = subprocess.Popen(common + ["--role", "server", "--out", str(tmp_path / "A")] + server_extra,
                              cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    client = subprocess.Popen(common + ["--role", "client", "--out", str(tmp_path / "B")] + client_extra,
                              cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    out_a, _ = server.communicate(timeout=timeout)
    out_b, _ = client.communicate(timeout=timeout)
    results = {}
    for side in "AB":
        with open(tmp_path / side / "events.json") as fh:
            results[side] = json.load(fh)
    assert "!!" not in out_a and "!!" not in out_b, out_a + out_b
    assert results["A"] == results["B"], "both programs must record the same game"
    return results["A"], out_a, out_b


def script(*parts):
    return ["--script", os.path.join(CASES, *parts), "--script-delay", "0.05"]


FAST = ["--timeout", "3", "--wait-grace", "1"]


@pytest.mark.parametrize(
    "case, expected",
    [
        ("case1", {"A": 0, "B": 0}),
        ("case2-3", {"A": 0, "B": 0}),
        ("case4", {"A": -1, "B": 0}),
        ("case5", {"A": 0, "B": 0}),
        ("case6", {"A": 0, "B": -1}),
    ],
)
def test_two_player_cases(tmp_path, case, expected):
    game, out_a, _ = run_game(tmp_path, script("two", case, "A.txt") + FAST, script("two", case, "B.txt"))
    assert game["score"] == expected, out_a


def test_two_player_case2_3_retransmission_order(tmp_path):
    game, _, _ = run_game(tmp_path, script("two", "case2-3", "A.txt"), script("two", "case2-3", "B.txt"))
    a_seqs = [e["seq"] for e in game["events"] if e["side"] == "A"]
    assert a_seqs == [0, 10, 20, 30, 10, 20, 30, 40]


def test_two_player_case4_penalty_and_wait(tmp_path):
    game, _, _ = run_game(tmp_path, script("two", "case4", "A.txt") + FAST, script("two", "case4", "B.txt"))
    kinds = [(e["kind"], e["side"]) for e in game["events"]]
    assert ("WAIT", "B") in kinds and ("TIMEOUT", "A") in kinds


def test_auto_cases_1_3_machine_retransmits(tmp_path):
    game, out_a, _ = run_game(
        tmp_path, script("auto", "case1-3", "A.txt"),
        ["--player", "machine", "--no-traps", "--no-loss", "--machine-delay", "0.05"],
    )
    assert game["score"] == {"A": 0, "B": 0}, out_a
    b_seqs = [e["seq"] for e in game["events"] if e["side"] == "B"]
    assert b_seqs == [0, 10, 20, 0, 10, 20, 30]  # retransmit after the 3rd duplicate, then Go-Back-N


def test_auto_cases_4_5(tmp_path):
    game, out_a, _ = run_game(
        tmp_path, script("auto", "case4-5", "A.txt") + FAST,
        ["--player", "machine", "--no-traps", "--no-loss", "--machine-delay", "0.05", "--machine-len", "50"],
    )
    assert game["score"] == {"A": -2, "B": 1}, out_a
    machine_packets = [e for e in game["events"] if e["side"] == "B" and e["kind"] == "PKT"]
    assert machine_packets[-2]["len"] == 30  # respected the reopened 30-byte window


def test_sample_run_covers_all_six_cases(tmp_path):
    game, out_a, _ = run_game(tmp_path, script("sample", "A.txt") + FAST, script("sample", "B.txt"))
    assert game["score"] == {"A": -1, "B": -1}, out_a
    notes = " ".join(e.get("note", "") for e in game["events"])
    for needle in ("scenario 1", "scenario 2", "scenario 3", "wrong ERROR", "did not respond"):
        assert needle in notes
    assert any(e.get("retransmission") for e in game["events"])
    assert any(e["kind"] == "WAIT" for e in game["events"])


def test_blocked_player_keeps_the_whole_limit_for_error(tmp_path):
    """A closes B's window with an impossible rwnd = 0 (the floor is 90). B, a human,
    answers ERROR after 6 s: later than the old fixed 5 s automatic WAIT, but within the
    8 s limit. The automatic WAIT must not take that ERROR away (Scenario 1, B +1)."""
    import queue

    a_script = tmp_path / "A.txt"
    a_script.write_text("0 0 100 10\n10 10 0 10\n10 10 100 10\n")
    port = str(free_port())
    common = [sys.executable, "-m", "tcpgame", "--port", port, "--no-graph"]
    env = dict(os.environ, MPLBACKEND="Agg")
    server = subprocess.Popen(common + ["--role", "server", "--out", str(tmp_path / "A"), "--timeout", "8",
                                        "--script", str(a_script), "--script-delay", "0.05"],
                              cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    client = subprocess.Popen(common + ["--role", "client", "--out", str(tmp_path / "B")],
                              cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, bufsize=1)
    lines: "queue.Queue[str]" = queue.Queue()
    seen = []
    threading.Thread(target=lambda: [lines.put(l) for l in client.stdout], daemon=True).start()

    def wait_for(text):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                continue
            seen.append(line)
            if text in line:
                return
        raise AssertionError(f"no {text!r} in:\n" + "".join(seen))

    def type_line(text):
        client.stdin.write(text + "\n")
        client.stdin.flush()

    try:
        wait_for("-- your turn (B)")
        type_line("0 10 100 10")
        wait_for("window is closed")
        time.sleep(6)
        type_line("ERROR")
        wait_for("scenario 1")
        wait_for("-- your turn (B)")  # A sent again from the last valid state
        type_line("quit")
        out_a, _ = server.communicate(timeout=20)
        client.wait(timeout=20)
    finally:
        for p in (server, client):
            if p.poll() is None:
                p.kill()
    events = {}
    for side in "AB":
        with open(tmp_path / side / "events.json") as fh:
            events[side] = json.load(fh)
    assert events["A"] == events["B"]
    assert "!!" not in "".join(seen) and "!!" not in out_a, "".join(seen) + out_a
    assert events["A"]["score"] == {"A": 0, "B": 1}
    assert not any(e["kind"] == "WAIT" for e in events["A"]["events"])


class Player:
    """One real program, typed into like a terminal."""

    def __init__(self, tmp_path, side, port, *extra):
        self.out = tmp_path / side
        self.lines = []  # (time, text)
        self.changed = threading.Condition()
        role = "server" if side == "A" else "client"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "tcpgame", "--port", port, "--no-graph", "--role", role, "--out", str(self.out), *extra],
            cwd=ROOT, env=dict(os.environ, MPLBACKEND="Agg"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            with self.changed:
                self.lines.append((time.monotonic(), line.rstrip()))
                self.changed.notify_all()

    def text(self):
        return "\n".join(line for _, line in self.lines)

    def type(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def wait(self, text, count=1, seconds=20):
        """Time at which `text` was printed for the count-th time."""
        deadline = time.monotonic() + seconds
        with self.changed:
            while True:
                found = [t for t, line in self.lines if text in line]
                if len(found) >= count:
                    return found[count - 1]
                left = deadline - time.monotonic()
                assert left > 0, f"no {text!r} (x{count}) in:\n" + self.text()
                self.changed.wait(left)


@pytest.fixture
def play_live(tmp_path):
    players = []

    def start(server=(), client=()):
        port = str(free_port())
        players.append(Player(tmp_path, "A", port, *server))
        players.append(Player(tmp_path, "B", port, *client))
        for p in players:
            p.wait("connected.")
        return players

    def finish():
        players[0].type("quit")
        games = []
        for p in players:
            p.proc.wait(timeout=20)
            with open(p.out / "events.json") as fh:
                games.append(json.load(fh))
        assert games[0] == games[1], "both programs must record the same game"
        return games[0]

    start.finish = finish
    yield start
    for p in players:
        if p.proc.poll() is None:
            p.proc.kill()


def move(player, number, line):
    """Type a move and wait until it is event number `number` in the player's own log."""
    player.type(line)
    player.wait(f"#{number:<3} ")


def test_time_limit_starts_with_the_first_packet(play_live):
    """The terminals are open long before the demo starts: nobody may lose points for that."""
    a, b = play_live(server=["--timeout", "2"])
    time.sleep(5)  # more than two limits
    move(a, 1, "0 0 100 10")
    sent = b.wait("#1 ")
    penalty = b.wait("TIMEOUT: B did not respond")  # from now on the limit runs
    game = play_live.finish()
    assert 1.8 <= penalty - sent <= 3.0
    assert not any(e["side"] == "A" and e["kind"] == "TIMEOUT" for e in game["events"])


def close_b_window(a, b):
    """A accepts 100 bytes and advertises rwnd 0 (packet 5)."""
    move(a, 1, "0 0 100 10")
    b.wait("#1 ")
    move(b, 2, "0 10 100 60")
    a.wait("#2 ")
    move(a, 3, "10 60 40 10")
    b.wait("#3 ")
    move(b, 4, "60 20 100 40")
    a.wait("#4 ")
    move(a, 5, "20 100 0 10")


def test_rwnd_zero_penalty_comes_after_one_limit(play_live):
    """With the default settings the side that closed the window loses the point after one
    time limit, not two."""
    a, b = play_live(server=["--timeout", "3"])
    close_b_window(a, b)
    closed = a.wait("#5 ")
    penalty = a.wait("TIMEOUT: A did not respond")
    a.type("30 100 50 10")  # A can still reopen its window
    b.wait("seq=30 ack=100 rwnd=50")
    game = play_live.finish()
    assert 2.8 <= penalty - closed <= 4.0, a.text()
    assert game["score"] == {"A": -1, "B": 0}


def test_rwnd_zero_closer_types_its_next_packet_at_once(play_live):
    """No WAIT has to be typed by anyone, and the blocked side can still answer with ERROR."""
    a, b = play_live(server=["--timeout", "30"])
    close_b_window(a, b)
    a.type("30 100 0 10")  # still closed
    b.wait("seq=30 ack=100 rwnd=0")
    a.type("45 100 50 10")  # impossible: seq must be 40
    b.wait("seq=45 ack=100 rwnd=50")
    b.type("ERROR")
    a.wait("scenario 1")
    a.type("40 100 50 10")
    b.wait("seq=40 ack=100 rwnd=50")
    b.type("100 50 100 50")
    a.wait("seq=100 ack=50 rwnd=100 len=50")
    game = play_live.finish()
    assert "!!" not in a.text() + b.text(), a.text() + b.text()
    assert game["score"] == {"A": 0, "B": 1}


def test_packet_out_of_turn_is_still_rejected(play_live):
    a, b = play_live()
    b.type("0 0 100 10")
    b.wait("not your turn")
    move(a, 1, "0 0 100 10")
    a.type("10 0 100 10")
    a.wait("not your turn")
    assert len(play_live.finish()["events"]) == 1


def test_machine_length_is_set_while_the_game_runs(play_live):
    a, b = play_live(server=["--timeout", "30"], client=["--player", "machine", "--no-traps", "--no-loss",
                                                         "--machine-delay", "0.05"])
    b.type("len 30")
    b.wait("longest packet: 30 bytes, from")
    move(a, 1, "0 0 100 10")
    a.wait("seq=0 ack=10 rwnd=100 len=30")
    b.type("0 0 100 10")  # nobody can play for the machine
    b.wait("played by the machine")
    b.type("70")
    b.wait("longest packet: 70 bytes, from")
    move(a, 3, "10 30 70 100")
    a.wait("seq=30 ack=110 rwnd=100 len=70")
    move(a, 5, "110 100 0 100")  # fills the machine's window and closes its own: both are closed
    a.wait("#6 ")
    a.type("210 100 25 1")
    a.wait("seq=100 ack=211 rwnd=100 len=25")  # min(70, 25)
    game = play_live.finish()
    assert game["events"][5]["kind"] == "WAIT"  # the machine sent nothing
    assert game["score"] == {"A": 0, "B": 0}
