"""End-to-end tests: two real programs over a localhost socket, driven by the
case scripts in cases/. Both programs must end with the same, expected score."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys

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
    import threading
    import time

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


def test_first_turn_is_timed_from_the_connection(tmp_path):
    """The server waits 4 s for the client, longer than the 3 s limit. A's first turn must be
    timed from the connection, not from the start of the server program: no TIMEOUT for A."""
    import time

    port = str(free_port())
    common = [sys.executable, "-m", "tcpgame", "--port", port, "--no-graph"]
    env = dict(os.environ, MPLBACKEND="Agg")
    server = subprocess.Popen(common + ["--role", "server", "--out", str(tmp_path / "A"), "--timeout", "3"],
                              cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, bufsize=1)
    client = None
    try:
        time.sleep(4)
        client = subprocess.Popen(common + ["--role", "client", "--out", str(tmp_path / "B")],
                                  cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True)
        out = []
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            line = server.stdout.readline()
            out.append(line)
            if "connected." in line:
                break
        time.sleep(1)  # A is thinking, well within the 3 s limit
        server.stdin.write("quit\n")
        server.stdin.flush()
        rest, _ = server.communicate(timeout=20)
        client.communicate(timeout=20)
    finally:
        for p in (server, client):
            if p is not None and p.poll() is None:
                p.kill()
    with open(tmp_path / "A" / "events.json") as fh:
        events = json.load(fh)["events"]
    assert not any(e["kind"] == "TIMEOUT" for e in events), "".join(out) + rest
