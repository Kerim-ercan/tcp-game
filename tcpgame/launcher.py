"""Demo launcher: start both player programs on this computer from one page.

    python -m tcpgame.launcher            (opens http://127.0.0.1:8765/)

The page offers three modes:
  * two players  - both programs are played by people (for example one of us
                   and the instructor), each with its own controls
  * vs machine   - player A is a person, player B is the machine (auto mode)
  * replay       - one of the scripted cases in cases/ is played slowly
It starts the two programs (python -m tcpgame --role server/client --gui) as
separate processes that talk over a real TCP socket, exactly as when they are
started by hand in two terminals, and shows player A's controls, the shared
timeline and player B's controls side by side.
"""

from __future__ import annotations

import argparse
import atexit
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer
from typing import Dict, List, Optional
from urllib.parse import urlparse

from .webui import QuietHandler, read_page

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAST = ["--timeout", "3", "--wait-grace", "1"]
MACHINE = ["--player", "machine", "--no-traps", "--no-loss"]


def case_title(path: str) -> str:
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        first = fh.readline().lstrip("#").strip()
    return first


def build_cases() -> List[dict]:
    """The scripted cases, with the settings the end-to-end tests use for them."""
    cases = []
    for name in ("case1", "case2-3", "case4", "case5", "case6"):
        a = f"cases/two/{name}/A.txt"
        cases.append({"id": f"two/{name}", "group": "two-player", "title": case_title(a), "server": ["--script", a] + FAST,
                      "client": ["--script", f"cases/two/{name}/B.txt"]})
    cases.append({"id": "auto/case1-3", "group": "auto", "title": case_title("cases/auto/case1-3/A.txt"),
                  "server": ["--script", "cases/auto/case1-3/A.txt"], "client": MACHINE})
    cases.append({"id": "auto/case4-5", "group": "auto", "title": case_title("cases/auto/case4-5/A.txt"),
                  "server": ["--script", "cases/auto/case4-5/A.txt"] + FAST, "client": MACHINE + ["--machine-len", "50"]})
    cases.append({"id": "sample", "group": "sample", "title": "Sample run: all six cases in one game (report section 7)",
                  "server": ["--script", "cases/sample/A.txt"] + FAST, "client": ["--script", "cases/sample/B.txt"]})
    return cases


CASES = build_cases()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def number(value, default: float, low: float, high: float) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return default
    return min(max(x, low), high)


class Runner:
    """Starts, watches and stops the two player programs."""

    def __init__(self) -> None:
        self.procs: Dict[str, subprocess.Popen] = {}
        self.ports: Dict[str, int] = {}
        self.config: dict = {}
        self.lock = threading.Lock()

    def commands(self, cfg: dict) -> Dict[str, List[str]]:
        mode = cfg.get("mode", "two")
        game_port = str(free_port())
        stamp = time.strftime("%Y%m%d-%H%M%S")
        common = [sys.executable, "-m", "tcpgame", "--port", game_port, "--gui", "--no-browser"]
        server = common + ["--role", "server", "--gui-port", str(self.ports["A"]), "--out", f"runs/{stamp}-A"]
        client = common + ["--role", "client", "--gui-port", str(self.ports["B"]), "--out", f"runs/{stamp}-B"]
        if mode == "case":
            case = next((c for c in CASES if c["id"] == cfg.get("case")), CASES[0])
            delay = str(number(cfg.get("speed"), 1.2, 0.05, 2.0))  # below the 3 s limit of the fast cases
            server += case["server"] + ["--script-delay", delay]
            client += case["client"] + (["--script-delay", delay] if "--script" in case["client"] else
                                        ["--machine-delay", delay])
            return {"A": server, "B": client}
        limit = number(cfg.get("timeout"), 60, 1, 600)
        # an empty "auto WAIT after" field means: the same as the time limit
        server += ["--timeout", str(limit), "--wait-grace", str(number(cfg.get("wait_grace"), limit, 0.5, limit))]
        if mode == "auto":
            client += ["--player", "machine", "--machine-len", str(int(number(cfg.get("machine_len"), 10, 1, 1000))),
                       "--machine-delay", str(number(cfg.get("machine_delay"), 1.0, 0.05, 10))]
            if not cfg.get("traps"):
                client.append("--no-traps")
            if not cfg.get("loss"):
                client.append("--no-loss")
            if str(cfg.get("seed", "")).strip().lstrip("-").isdigit():
                client += ["--seed", str(int(cfg["seed"]))]
        return {"A": server, "B": client}

    def start(self, cfg: dict) -> dict:
        with self.lock:
            self._stop()
            self.ports = {"A": free_port(), "B": free_port()}
            self.config = cfg
            cmds = self.commands(cfg)
            os.makedirs(os.path.join(ROOT, "runs"), exist_ok=True)
            for side in ("A", "B"):
                log = open(os.path.join(ROOT, "runs", f"launcher-{side}.txt"), "w", encoding="utf-8")
                env = dict(os.environ, MPLBACKEND="Agg", PYTHONUNBUFFERED="1")
                self.procs[side] = subprocess.Popen(cmds[side], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                                    stdout=log, stderr=subprocess.STDOUT)
                log.close()
                self._wait_for_page(side)  # the server listens before the client connects
        return self.status()

    def _wait_for_page(self, side: str, seconds: float = 8.0) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.procs[side].poll() is not None:
                return
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.ports[side]}/state", timeout=0.5).read()
                return
            except OSError:
                time.sleep(0.1)

    def stop(self) -> dict:
        with self.lock:
            self._stop()
        return self.status()

    def _stop(self) -> None:
        for side, proc in self.procs.items():
            if proc.poll() is None:
                try:  # ask the program to end the game properly (BYE, logs saved)
                    req = urllib.request.Request(f"http://127.0.0.1:{self.ports[side]}/quit", data=b"{}", method="POST")
                    urllib.request.urlopen(req, timeout=1).read()
                except OSError:
                    pass
        deadline = time.monotonic() + 4
        for proc in self.procs.values():
            try:
                proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
        self.procs = {}

    def status(self) -> dict:
        running = {side: p.poll() is None for side, p in self.procs.items()}
        return {
            "running": any(running.values()),
            "sides": {side: {"running": running[side], "exit": self.procs[side].returncode,
                             "url": f"http://127.0.0.1:{self.ports[side]}/"} for side in self.procs},
            "config": self.config,
        }


def serve(port: int, open_browser: bool) -> None:
    runner = Runner()
    atexit.register(runner.stop)

    class Handler(QuietHandler):
        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self.send_body(read_page("launcher.html"), "text/html; charset=utf-8")
            elif path == "/api/cases":
                self.send_json([{k: c[k] for k in ("id", "group", "title")} for c in CASES])
            elif path == "/api/status":
                self.send_json(runner.status())
            else:
                self.send_body(b"not found", "text/plain", 404)

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/api/start":
                self.send_json(runner.start(self.read_json()))
            elif path == "/api/stop":
                self.send_json(runner.stop())
            else:
                self.send_body(b"not found", "text/plain", 404)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # port in use: take any free one
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"TCP Game demo launcher: {url}   (Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop()
        server.server_close()


def main(argv: Optional[List[str]] = None) -> None:
    p = argparse.ArgumentParser(prog="tcpgame.launcher", description="TCP Game demo launcher (browser)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    serve(args.port, not args.no_browser)


if __name__ == "__main__":
    main()
