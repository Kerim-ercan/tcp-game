"""One player program: text interface, socket, timers, machine player, timeline.

The main loop runs on the main thread (Matplotlib needs it). It polls:
  * messages from the peer (socket reader thread -> queue)
  * lines typed by the human (stdin reader thread -> queue) or a script
  * the response timer (Rule 3) and the WAIT grace period
  * the live timeline window
Every local move is sent to the peer and applied to the local engine; every
peer move is applied the same way, so both engines stay identical.
"""

from __future__ import annotations

import json
import os
import queue
import re
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional

from .game import GameEngine, IllegalMove, other
from .machine import MachineConfig, MachinePlayer
from .net import CLOSED, Connection
from .protocol import PROTOCOL_VERSION, Packet, packet_message, parse_packet_input

HELP = """\
commands
  seq ack rwnd len   send a packet, e.g.  10 20 100 5   (or seq=10 ack=20 rwnd=100 len=5)
  ERROR              claim that the last packet was impossible (instead of a packet)
  score              show the score          log     show all events
  graph              save the timeline PNG  help    this text
  quit               end the game (both programs stop)
rwnd = 0: the side whose window is closed sends nothing; the program gives the turn back to
the side that closed the window. That side can type its next packet at once, and the time
limit runs for it. (Typing WAIT gives the turn back without waiting; it is never needed.)
script-only: "sleep N" pauses N seconds before the next line (to test the time limit)
"""

MACHINE_HELP = """\
commands of the machine's terminal
  len N              longest packet the machine sends, from its next packet on (or only: N)
  score, log, graph, help, quit
"""


def _move_for_closed_window(line: str) -> bool:
    """Script lines that are possible while the other side's window is closed:
    ERROR, WAIT or a 1-byte zero-window probe."""
    if line.strip().upper() in ("ERROR", "WAIT"):
        return True
    try:
        return parse_packet_input(line).length == 1
    except ValueError:
        return False


@dataclass
class Settings:
    role: str  # server | client
    host: str = "127.0.0.1"
    port: int = 5050
    player: str = "human"  # human | machine
    timeout: float = 60.0
    # seconds before an automatic WAIT when this side's window is closed; None = the
    # response time limit, so a blocked player still has the whole limit to send ERROR.
    # Never more than the limit: the penalty for the side that closed the window is not delayed.
    wait_grace: Optional[float] = None
    machine: MachineConfig = field(default_factory=MachineConfig)
    machine_delay: float = 0.8
    script: Optional[str] = None
    script_delay: float = 0.3
    out_dir: Optional[str] = None
    graph: bool = True
    gui: bool = False  # browser interface (see webui.py)
    gui_port: int = 0  # 0 = any free port
    gui_host: str = "127.0.0.1"
    open_browser: bool = True


class App:
    def __init__(self, settings: Settings):
        self.s = settings
        if settings.wait_grace is None:
            settings.wait_grace = settings.timeout
        self.me = "A" if settings.role == "server" else "B"
        self.peer = other(self.me)
        self.engine = GameEngine()
        self.conn: Optional[Connection] = None
        self.machine = MachinePlayer(self.me, settings.machine) if settings.player == "machine" else None
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.script: Deque[str] = deque()
        self.hold_until = 0.0
        self.ready: Optional[Packet] = None  # entered while the blocked peer holds the turn
        self.ready_n = 0  # the event number the peer had to fill when `ready` was entered
        self.turn_started = time.monotonic()
        self.prompted_for = -1
        self.hash_at: Dict[int, str] = {0: self.engine.history_hash()}
        self.running = True
        self.timeline = None
        self.mode = "?"
        self.players: Dict[str, str] = {self.me: settings.player}
        self.status = "starting"  # starting, waiting, playing, over
        self.messages: Deque[str] = deque(maxlen=400)  # recent output, for the browser interface
        self.message_count = 0
        self.quit_requested = False
        self.ui = None
        out_dir = settings.out_dir or os.path.join("runs", time.strftime("%Y%m%d-%H%M%S") + f"-{self.me}")
        os.makedirs(out_dir, exist_ok=True)
        self.out_dir = out_dir
        self.log_file = open(os.path.join(out_dir, "game.log"), "w", encoding="utf-8")

    # ------------------------------------------------------------------
    # output
    # ------------------------------------------------------------------
    def say(self, text: str = "") -> None:
        print(text, flush=True)
        self.messages.append(text)
        self.message_count += 1
        self.log_file.write(text + "\n")
        self.log_file.flush()

    def describe(self, n: int, side: str, kind: str, packet: Optional[Packet] = None) -> str:
        arrow = f"{side} -> {other(side)}"
        who = " (you)" if side == self.me else ""
        if kind == "PKT":
            body = packet.short()
        elif kind == "WAIT":
            body = "no packet (window closed)"
        elif kind == "ERROR":
            body = "ERROR"
        else:
            body = kind
        return f"#{n:<3} {arrow}{who:6}  {body:38}  [score {self.engine.score_text()}]"

    # ------------------------------------------------------------------
    # setup
    # ------------------------------------------------------------------
    def connect(self) -> None:
        self.status = "waiting"
        if self.ui is not None:
            self.ui.update()
        if self.s.role == "server":
            self.say(f"[server / player A] listening on {self.s.host}:{self.s.port} ...")
            self.conn = Connection.listen(self.s.host, self.s.port)
        else:
            self.say(f"[client / player B] connecting to {self.s.host}:{self.s.port} ...")
            self.conn = Connection.connect(self.s.host, self.s.port)
        hello = {"type": "HELLO", "version": PROTOCOL_VERSION, "player": self.s.player,
                 "timeout": self.s.timeout, "wait_grace": self.s.wait_grace}
        self.conn.send(hello)
        peer_hello = self.conn.incoming.get(timeout=30)
        if peer_hello.get("type") != "HELLO":
            raise SystemExit(f"expected HELLO, got {peer_hello}")
        if self.s.role == "client":  # the server's time settings are used by both sides
            self.s.timeout = float(peer_hello["timeout"])
            self.s.wait_grace = float(peer_hello["wait_grace"])
        self.s.wait_grace = min(self.s.wait_grace, self.s.timeout)
        players = {self.me: self.s.player, self.peer: peer_hello.get("player", "human")}
        self.players = players
        self.status = "playing"
        self.mode = "auto" if "machine" in players.values() else "two-player"
        self.say(f"connected. mode: {self.mode}  (A: {players['A']}, B: {players['B']})")
        self.say(f"you are player {self.me}. response time limit: {self.s.timeout:g} s, "
                 f"from the first packet on. A sends first.")
        if self.machine:
            self.say(f"machine switches: traps={'on' if self.s.machine.traps else 'off'}, "
                     f"pretend loss={'on' if self.s.machine.loss else 'off'}")
            self.say(f"machine's longest packet: {self.s.machine.length} bytes  (type 'len N' here to change it)")
        self.say(f"start: seq=0 ack=0 rwnd=100 on both sides, score {self.engine.score_text()}")
        self.say("type 'help' for commands")

    def start_input(self) -> None:
        if self.s.script:
            with open(self.s.script, encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.split("#", 1)[0].strip()
                    if line:
                        self.script.append(line)
        elif sys.stdin is not None and (sys.stdin.isatty() or not self.s.gui):
            def reader():
                for line in sys.stdin:
                    self.lines.put(line.strip())
                # the machine plays on without a keyboard; in --gui mode the browser is the input
                # (on Windows a NUL stdin reports isatty() == True and hits EOF at once)
                if not self.machine and not self.s.gui:
                    self.lines.put("quit")
            threading.Thread(target=reader, daemon=True).start()

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------
    def run(self) -> None:
        if self.s.gui:
            from .webui import WebUI
            self.ui = WebUI(self, self.s.gui_host, self.s.gui_port)
            self.ui.start(open_browser=self.s.open_browser)
            self.say(f"browser interface: {self.ui.url}")
        self.connect()
        self.start_input()
        if self.s.graph:
            from .timeline import Timeline
            self.timeline = Timeline(self.engine, me=self.me, live=True, title=f"TCP Game ({self.mode})")
        self.turn_started = time.monotonic()  # the time limit itself starts with the first packet
        try:
            while self.running:
                if self.quit_requested:
                    self.say("game ended from the browser interface")
                    self.send({"type": "BYE"})
                    break
                self.poll_network()
                if not self.running:
                    break
                self.poll_ready()
                self.poll_input()
                self.poll_turn()
                self.poll_timer()
                if self.timeline is not None:
                    self.timeline.refresh()
                if self.ui is not None:
                    self.ui.update()
                time.sleep(0.03)
        except KeyboardInterrupt:
            self.say("interrupted")
            self.send({"type": "BYE"})
        finally:
            self.finish()

    def finish(self) -> None:
        self.say(f"game over. final score {self.engine.score_text()}")
        with open(os.path.join(self.out_dir, "events.json"), "w", encoding="utf-8") as fh:
            json.dump({"score": self.engine.score, "events": [e.to_dict() for e in self.engine.events]}, fh, indent=1)
        try:
            from .timeline import Timeline
            path = Timeline(self.engine, me=self.me, live=False).save(os.path.join(self.out_dir, "timeline.png"))
            self.say(f"timeline saved: {path}")
        except Exception as exc:  # the game result must never be lost because of the graph
            self.say(f"could not save the timeline: {exc}")
        self.say(f"log saved: {os.path.join(self.out_dir, 'game.log')}")
        self.log_file.close()
        if self.conn:
            self.conn.close()
        if self.ui is not None:
            self.status = "over"
            self.ui.update()
            time.sleep(1.5)  # let open pages fetch the final state
            self.ui.stop()

    def send(self, message: dict) -> None:
        try:
            if self.conn:
                self.conn.send(message)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # applying moves (local and remote use the same path)
    # ------------------------------------------------------------------
    def apply(self, side: str, kind: str, packet: Optional[Packet] = None, requested: bool = False) -> None:
        n = self.engine.next_n
        if kind == "PKT":
            notes = self.engine.send_packet(side, packet)
        elif kind == "ERROR":
            notes = self.engine.send_error(side)
        elif kind == "WAIT":
            notes = self.engine.send_wait(side, requested)
        else:
            notes = self.engine.timeout(side)
        if kind == "TIMEOUT":
            self.say(f"#{n:<3} TIMEOUT: {side} did not respond within {self.s.timeout:g} s")
        else:
            self.say(self.describe(n, side, kind, packet))
        for note in notes:
            self.say("   >>> " + note)
        self.hash_at[len(self.engine.events)] = self.engine.history_hash()
        if notes:
            self.send({"type": "RESULT", "n": len(self.engine.events), "score": self.engine.score,
                       "hash": self.engine.history_hash()})
        if kind != "WAIT":  # nothing was sent: the limit still runs from the last packet
            self.turn_started = time.monotonic()

    def local_move(self, kind: str, packet: Optional[Packet] = None, requested: bool = False) -> None:
        n = self.engine.next_n
        if kind == "PKT":
            message = packet_message(n, packet)
        elif kind == "TIMEOUT":
            message = {"type": "TIMEOUT", "n": n, "side": self.me}
        else:
            message = {"type": kind, "n": n}
            if requested:
                message["requested"] = True
        self.send(message)
        self.apply(self.me, kind, packet, requested)

    # ------------------------------------------------------------------
    def poll_network(self) -> None:
        while True:
            try:
                msg = self.conn.incoming.get_nowait()
            except queue.Empty:
                return
            kind = msg["type"]
            if kind in (CLOSED, "BYE"):
                self.say(f"the other player ended the game." if kind == "BYE" else "connection closed.")
                self.running = False
                return
            if kind == "__bad__":
                self.reject(f"unreadable message ignored: {msg['error']}")
                continue
            if kind == "RESULT":
                self.check_result(msg)
                continue
            if kind == "HELLO":
                continue
            if kind == "TURN":
                self.give_turn(msg["n"])
                continue
            if msg.get("n") != self.engine.next_n:
                self.reject(f"out-of-step message ignored (event #{msg.get('n')}, expected #{self.engine.next_n})")
                continue
            try:
                if kind == "PKT":
                    self.apply(self.peer, "PKT", Packet.from_fields(msg))
                elif kind in ("ERROR", "WAIT"):
                    self.apply(self.peer, kind, requested=kind == "WAIT" and msg.get("requested") is True)
                elif kind == "TIMEOUT":
                    self.apply(msg.get("side", self.peer), "TIMEOUT")
            except IllegalMove as exc:
                # FAQ: should not happen in a turn-based game; handle it gracefully
                self.reject(f"move not allowed now, ignored: {exc}")

    def reject(self, reason: str) -> None:
        """Handle a bad message gracefully: do not apply it, tell the other program why."""
        self.say(f"!! {reason}")
        self.send({"type": "RESULT", "n": len(self.engine.events), "score": self.engine.score,
                   "hash": self.engine.history_hash(), "reject": reason})

    def check_result(self, msg: dict) -> None:
        if "reject" in msg:
            self.say(f"!! the other program could not read one of our messages: {msg['reject']}")
        local = self.hash_at.get(msg["n"])
        if local is None or local == msg["hash"]:
            return
        self.say(f"!! score/state mismatch after event #{msg['n']}: other side {msg['score']}, here {self.engine.score}")
        if self.s.role == "client":
            self.engine.score = {"A": msg["score"]["A"], "B": msg["score"]["B"]}
            self.say(f"   score taken from the server: {self.engine.score_text()}")

    # ------------------------------------------------------------------
    # rwnd = 0: the side that closed the window sends its next packet at once
    # ------------------------------------------------------------------
    def take_turn(self, packet: Packet) -> None:
        """The blocked peer holds the turn but cannot send data. Ask it for the turn and
        keep the packet until the answer arrives (the machine needs no request: it gives
        the turn back, or answers ERROR, by itself)."""
        if self.ready is not None:
            self.say("!! your next packet is already on its way")
            return
        self.ready, self.ready_n = packet, self.engine.next_n
        if self.players.get(self.peer) != "machine":
            self.send({"type": "TURN", "n": self.ready_n})

    def give_turn(self, n: int) -> None:
        """The peer asks for the turn. An old request (we have already moved) is ignored."""
        if n != self.engine.next_n or not self.my_turn() or not self.engine.can_wait(self.me):
            return
        if self.machine or (self.script and _move_for_closed_window(self.script[0])):
            return  # the machine or the script is about to move itself
        self.local_move("WAIT", requested=True)

    def poll_ready(self) -> None:
        if self.ready is None or self.engine.next_n == self.ready_n:
            return
        packet, self.ready = self.ready, None
        if self.my_turn() and self.engine.next_n == self.ready_n + 1 and self.engine.events[-1].kind == "WAIT":
            self.local_move("PKT", packet)
        else:
            self.say(f"!! your packet was not sent: {self.peer} moved first")

    # ------------------------------------------------------------------
    def my_turn(self) -> bool:
        return self.engine.must_send == self.me

    def poll_turn(self) -> None:
        if not self.running:
            return
        if not self.my_turn():
            if self.engine.can_take_turn(self.me) and not self.machine and self.prompted_for != self.engine.next_n:
                self.prompted_for = self.engine.next_n
                self.say(f"-- {self.peer}'s window is closed, it cannot send data. You ({self.me}) send the next "
                         f"packet; the time limit runs for you")
            return
        if self.machine:
            if time.monotonic() - self.turn_started >= self.s.machine_delay:
                kind, packet = self.machine.decide(self.engine)
                self.local_move(kind, packet)
            return
        if self.prompted_for != self.engine.next_n:
            self.prompted_for = self.engine.next_n
            if self.engine.can_wait(self.me):
                self.say(f"-- your turn ({self.me}): the window is closed, send nothing (or ERROR if the last packet "
                         f"was impossible). {self.peer} must send the next packet")
            elif self.engine.probe_allowed(self.me):
                self.say(f"-- your turn ({self.me}): both windows are closed and the turn came back to you: reopen your "
                         f"window with a 1-byte packet, or ERROR")
            else:
                self.say(f"-- your turn ({self.me}): enter seq ack rwnd len, or ERROR")
        if self.engine.can_wait(self.me) and time.monotonic() - self.turn_started >= self.s.wait_grace:
            if not (self.script and _move_for_closed_window(self.script[0])):
                self.local_move("WAIT")

    def poll_input(self) -> None:
        if self.s.script and not self.script and self.my_turn() and not self.engine.can_wait(self.me):
            self.say("(script finished)")
            self.send({"type": "BYE"})
            self.running = False
            return
        if self.script:
            if not self.my_turn() or time.monotonic() < self.hold_until:
                return
            if time.monotonic() - self.turn_started < self.s.script_delay:
                return
            if self.engine.can_wait(self.me) and not _move_for_closed_window(self.script[0]):
                return  # window closed: the automatic WAIT comes after the grace period
            line = self.script.popleft()
            if line.lower().startswith("sleep"):
                self.hold_until = time.monotonic() + float(line.split()[1])
                self.say(f"   (script: no response for {line.split()[1]} s)")
                return
            self.say(f"> {line}")
            self.handle_line(line)
            return
        while True:
            try:
                line = self.lines.get_nowait()
            except queue.Empty:
                return
            if line:
                self.log_file.write(f"> {line}\n")
                self.handle_line(line)

    def handle_line(self, line: str) -> None:
        word = line.strip().lower()
        if word in ("help", "?"):
            self.say(MACHINE_HELP if self.machine else HELP)
        elif word == "score":
            self.say(f"score {self.engine.score_text()}   next to send: {self.engine.must_send}")
        elif word == "log":
            for e in self.engine.events:
                self.say("   " + json.dumps(e.to_dict()))
        elif word == "graph":
            from .timeline import Timeline
            path = Timeline(self.engine, me=self.me, live=False).save(os.path.join(self.out_dir, "timeline.png"))
            self.say(f"timeline saved: {path}")
        elif word in ("quit", "exit"):
            self.send({"type": "BYE"})
            self.running = False
        elif self.machine:
            self.set_machine_length(word)
        elif not self.my_turn():
            if word in ("error", "wait") or not self.engine.can_take_turn(self.me):
                self.say(f"!! not your turn: waiting for {self.peer}")
                return
            try:
                packet = parse_packet_input(line)
            except ValueError as exc:
                self.say(f"!! {exc}   (type 'help')")
                return
            self.take_turn(packet)
        elif word == "error":
            self.local_move("ERROR")
        elif word == "wait":
            if self.engine.can_wait(self.me):
                self.local_move("WAIT")
            else:
                self.say("!! WAIT is only possible when the other side's window is closed")
        else:
            try:
                packet = parse_packet_input(line)
            except ValueError as exc:
                self.say(f"!! {exc}   (type 'help')")
                return
            self.local_move("PKT", packet)

    def set_machine_length(self, word: str) -> None:
        """The machine's terminal: "len 20" or "20" sets the longest packet it sends."""
        match = re.fullmatch(r"(?:len(?:gth)?\s*=?\s*)?(\d+)", word)
        if match is None or int(match.group(1)) < 1:
            self.say("!! this side is played by the machine; type 'len N' (N >= 1) to set its longest packet, or 'help'")
            return
        self.machine.config.length = int(match.group(1))
        self.say(f"machine's longest packet: {self.machine.config.length} bytes, from its next packet on")

    def poll_timer(self) -> None:
        # only the side that holds the turn creates events; while the blocked peer holds it,
        # the peer's automatic WAIT at the end of the limit comes first
        if not self.running or self.machine or not self.my_turn() or self.engine.timer_side() != self.me:
            return
        if time.monotonic() - self.turn_started >= self.s.timeout:
            self.local_move("TIMEOUT")
