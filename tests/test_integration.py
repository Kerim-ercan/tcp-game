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
