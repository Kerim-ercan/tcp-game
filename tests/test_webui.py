"""Browser interface: two real programs with --gui, driven through HTTP the
way the page drives them (GET /state, POST /cmd, POST /quit)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

from tcpgame.launcher import CASES, Runner
from tests.test_integration import ROOT, free_port


def get_state(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/state", timeout=2) as r:
        return json.loads(r.read())


def post(port: int, path: str, data: dict) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(data).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read())


def wait_for(port: int, check, seconds: float = 10.0) -> dict:
    deadline = time.monotonic() + seconds
    last = None
    while time.monotonic() < deadline:
        try:
            last = get_state(port)
            if check(last):
                return last
        except OSError:
            pass
        time.sleep(0.05)
    raise AssertionError(f"state not reached: {last}")


def start(tmp_path, side: str, game_port: int, gui_port: int, extra=()) -> subprocess.Popen:
    role = "server" if side == "A" else "client"
    cmd = [sys.executable, "-m", "tcpgame", "--role", role, "--port", str(game_port), "--gui", "--no-browser",
           "--gui-port", str(gui_port), "--out", str(tmp_path / side)] + list(extra)
    env = dict(os.environ, MPLBACKEND="Agg")
    return subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)


def test_two_player_through_the_browser_interface(tmp_path):
    game, pa, pb = free_port(), free_port(), free_port()
    a = start(tmp_path, "A", game, pa)
    wait_for(pa, lambda s: s["status"] == "waiting")
    b = start(tmp_path, "B", game, pb)
    try:
        st = wait_for(pa, lambda s: s["status"] == "playing")
        assert st["mode"] == "two-player" and st["my_turn"] and st["input"] == "human"

        # not B's turn: the program refuses the move and says why
        assert post(pb, "/cmd", {"line": "0 0 100 10"})["ok"]
        wait_for(pb, lambda s: any("not your turn" in m for m in s["messages"]))

        assert post(pa, "/cmd", {"line": "0 0 100 10"})["ok"]
        wait_for(pb, lambda s: s["my_turn"] and len(s["events"]) == 1)
        post(pb, "/cmd", {"line": "0 10 100 20"})
        wait_for(pa, lambda s: s["my_turn"] and len(s["events"]) == 2)

        # an impossible packet (ack 25 > 20 bytes sent) is not revealed to anyone ...
        post(pa, "/cmd", {"line": "10 25 100 10"})
        st_b = wait_for(pb, lambda s: len(s["events"]) == 3)
        st_a = get_state(pa)
        for st in (st_a, st_b):
            assert not any("impossible" in e or e.get("cancelled") for e in st["events"])
            assert st["score"] == {"A": 0, "B": 0}
        # ... until B claims ERROR (scenario 1)
        post(pb, "/cmd", {"line": "ERROR"})
        st_a = wait_for(pa, lambda s: s["score"] == {"A": 0, "B": 1})
        bad = st_a["events"][2]
        assert bad["cancelled"] and bad["impossible"][0].startswith("V4")
        assert "scenario 1" in st_a["events"][3]["note"]

        # the TCP state panel shows the next valid packet for A
        assert st_a["assist"]["suggest"] == {"seq": 10, "ack": 20, "rwnd": 100, "len": 10}

        post(pa, "/quit", {})
        a.wait(timeout=10)
        b.wait(timeout=10)
    finally:
        for p in (a, b):
            if p.poll() is None:
                p.kill()
    with open(tmp_path / "A" / "events.json") as fa, open(tmp_path / "B" / "events.json") as fb:
        assert json.load(fa) == json.load(fb)


def test_machine_side_does_not_take_browser_moves(tmp_path):
    game, pa, pb = free_port(), free_port(), free_port()
    a = start(tmp_path, "A", game, pa)
    b = start(tmp_path, "B", game, pb, ["--player", "machine", "--no-traps", "--no-loss", "--machine-delay", "0.05"])
    try:
        wait_for(pb, lambda s: s["status"] == "playing")
        assert post(pb, "/cmd", {"line": "0 0 100 10"})["ok"] is False
        post(pa, "/cmd", {"line": "0 0 100 10"})
        st = wait_for(pa, lambda s: len(s["events"]) == 2)
        assert st["mode"] == "auto" and st["events"][1]["side"] == "B"
        post(pa, "/cmd", {"line": "quit"})
        a.wait(timeout=10)
        b.wait(timeout=10)
    finally:
        for p in (a, b):
            if p.poll() is None:
                p.kill()


def test_launcher_replays_a_case(tmp_path):
    runner = Runner()
    case = next(c for c in CASES if c["id"] == "two/case5")
    st = runner.start({"mode": "case", "case": case["id"], "speed": 0.05})
    try:
        assert st["running"]
        deadline = time.monotonic() + 30
        while runner.status()["running"] and time.monotonic() < deadline:
            time.sleep(0.2)
        st = runner.status()
        assert not st["running"]
        assert st["sides"]["A"]["exit"] == 0 and st["sides"]["B"]["exit"] == 0
    finally:
        runner.stop()


def test_launcher_commands():
    runner = Runner()
    runner.ports = {"A": 1, "B": 2}
    cmds = runner.commands({"mode": "auto", "timeout": "15", "wait_grace": "2", "machine_len": "50", "seed": "7"})
    assert cmds["A"][cmds["A"].index("--timeout") + 1] == "15.0"
    assert "--player" in cmds["B"] and "--no-traps" in cmds["B"] and "--no-loss" in cmds["B"]
    assert cmds["B"][cmds["B"].index("--machine-len") + 1] == "50"
    assert cmds["B"][cmds["B"].index("--seed") + 1] == "7"
    two = runner.commands({"mode": "two"})
    assert "--player" not in two["B"]


def test_launcher_wait_grace_defaults_to_the_time_limit():
    runner = Runner()
    runner.ports = {"A": 1, "B": 2}
    for cfg in ({"mode": "two", "timeout": "45"}, {"mode": "auto", "timeout": "45", "wait_grace": ""}):
        a = runner.commands(cfg)["A"]
        assert a[a.index("--wait-grace") + 1] == "45.0"
