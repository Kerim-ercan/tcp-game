"""Browser interface for one player program (python -m tcpgame ... --gui).

A small HTTP server (standard library only) runs in a background thread and
serves one page, web/player.html. The page polls /state and sends the
player's moves to /cmd. A move is handled exactly like a line typed in the
terminal (it goes into the same input queue), so the game logic is the same
in both interfaces.

Threads: the HTTP thread never touches the game engine. The main loop calls
update() on every pass and stores a fresh, read-only state dictionary; the
HTTP thread only serialises the latest one. Validity is never part of the
state before a scenario is resolved (the engine only marks events then).
"""

from __future__ import annotations

import json
import os
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from .game import other

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def read_page(name: str) -> bytes:
    with open(os.path.join(WEB_DIR, name), "rb") as fh:
        return fh.read()


class QuietHandler(BaseHTTPRequestHandler):
    """Common helpers for the player page and the launcher."""

    def log_message(self, *_args) -> None:  # no request log in the game terminal
        pass

    def send_body(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status: int = 200) -> None:
        self.send_body(json.dumps(data).encode(), "application/json", status)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            data = json.loads(self.rfile.read(length))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}


class WebUI:
    def __init__(self, app, host: str = "127.0.0.1", port: int = 0):
        self.app = app
        self.host = host
        self.port = port
        self.server: Optional[ThreadingHTTPServer] = None
        self.state: dict = {}
        self._events_version = -1
        self._events: list = []
        self._messages_count = -1
        self._messages: list = []

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{host}:{self.port}/"

    # ------------------------------------------------------------------
    def start(self, open_browser: bool = True) -> None:
        ui = self

        class Handler(QuietHandler):
            def do_GET(self):
                url = urlparse(self.path)
                if url.path in ("/", "/index.html"):
                    self.send_body(read_page("player.html"), "text/html; charset=utf-8")
                elif url.path == "/state":
                    seen = parse_qs(url.query).get("ev", ["-1"])[0]
                    state = ui.state
                    if str(state.get("ev")) == seen:  # events unchanged: do not send them again
                        state = {k: v for k, v in state.items() if k != "events"}
                    self.send_json(state)
                else:
                    self.send_body(b"not found", "text/plain", 404)

            def do_POST(self):
                url = urlparse(self.path)
                if url.path == "/cmd":
                    line = str(ui.read_line(self.read_json()))
                    if not ui.accepts_input():
                        self.send_json({"ok": False, "error": "this program is not played from the browser"}, 409)
                        return
                    ui.app.lines.put(line)
                    self.send_json({"ok": True})
                elif url.path == "/quit":
                    ui.app.quit_requested = True
                    self.send_json({"ok": True})
                else:
                    self.send_body(b"not found", "text/plain", 404)

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.update()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        if open_browser:
            webbrowser.open(self.url)

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()

    @staticmethod
    def read_line(data: dict) -> str:
        return str(data.get("line", "")).strip()[:200]

    def accepts_input(self) -> bool:
        return self.app.machine is None and not self.app.s.script

    # ------------------------------------------------------------------
    # state snapshot (main thread only)
    # ------------------------------------------------------------------
    def update(self) -> None:
        app = self.app
        engine = app.engine
        if engine.version != self._events_version:
            self._events_version = engine.version
            self._events = [e.to_dict() for e in engine.events]
        if app.message_count != self._messages_count:
            self._messages_count = app.message_count
            self._messages = list(app.messages)[-200:]

        me = app.me
        playing = app.status == "playing"
        my_turn = playing and engine.must_send == me
        now = time.monotonic()
        elapsed = now - app.turn_started

        timer = None
        timer_side = engine.timer_side() if playing else None
        if timer_side is not None and app.players.get(timer_side) != "machine":
            timer = {"side": timer_side, "left": max(0.0, app.s.timeout - elapsed), "total": app.s.timeout}
        wait_left = None
        if my_turn and engine.can_wait(me) and app.machine is None:
            wait_left = max(0.0, app.s.wait_grace - elapsed)

        if app.machine is not None:
            input_kind = "machine"
        elif app.s.script:
            input_kind = "script"
        else:
            input_kind = "human"

        self.state = {
            "me": me,
            "peer": other(me),
            "role": app.s.role,
            "mode": app.mode,
            "players": dict(app.players),
            "status": app.status,
            "input": input_kind,
            "score": dict(engine.score),
            "must_send": engine.must_send,
            "my_turn": my_turn,
            "can_wait": playing and engine.can_wait(me),
            "can_take_turn": playing and engine.can_take_turn(me),
            "probe": playing and engine.probe_allowed(me),
            "timer": timer,
            "wait_left": wait_left,
            "timeout": app.s.timeout,
            "wait_grace": app.s.wait_grace,
            "ev": engine.version,
            "events": self._events,
            "messages": self._messages,
            "msg_count": app.message_count,
            "assist": self.assist(),
            "out_dir": app.out_dir,
        }

    def assist(self) -> dict:
        """This player's own TCP state, and a packet that follows it.

        Only this side's sender/receiver view is shown (what a real TCP
        endpoint knows about itself); nothing says whether the peer's last
        packet was possible.
        """
        engine = self.app.engine
        me = engine.sides[self.app.me]
        usable = me.usable_window()
        choices = me.ack_choices()
        rwnd = max(me.rwnd_floor(), me.rwnd_sent if me.rwnd_sent > 0 else 100)
        length = max(1, min(10, usable)) if usable >= 1 else 1
        return {
            "next_seq": me.expected_seq(),
            "retransmit": me.retx_pending,
            "dup_acks": me.dup_count,
            "peer_ack": me.peer_ack,
            "peer_rwnd": me.peer_rwnd,
            "window_edge": me.window_edge(),
            "usable": usable,
            "ack_choices": choices,
            "rwnd_floor": me.rwnd_floor(),
            "suggest": {"seq": me.expected_seq(), "ack": choices[-1], "rwnd": rwnd, "len": length},
        }
