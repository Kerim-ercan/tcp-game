"""Command line entry point.

Two-player mode (two terminals):
    python -m tcpgame --role server
    python -m tcpgame --role client

Auto mode (human vs. machine), demo setting with both machine behaviours off:
    python -m tcpgame --role server --player machine --no-traps --no-loss
    python -m tcpgame --role client
(either side can be the machine)

Browser interface: add --gui to any of the commands above, or start the demo
launcher, which runs both programs on this computer:
    python -m tcpgame.launcher
"""

from __future__ import annotations

import argparse

from .app import App, Settings
from .machine import MachineConfig


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tcpgame", description="TCP Game: a turn-based game on a simplified TCP-like protocol")
    p.add_argument("--role", choices=["server", "client"], required=True,
                   help="server listens (player A, sends first); client connects (player B)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5050)
    p.add_argument("--player", choices=["human", "machine"], default="human",
                   help="machine = this program plays itself (auto mode)")
    p.add_argument("--timeout", type=float, default=60.0,
                   help="response time limit in seconds (Rule 3, default 60; the server's value is used)")
    p.add_argument("--wait-grace", type=float, default=None,
                   help="seconds before an automatic WAIT when your window is closed (default: the response "
                        "time limit, so the blocked player can still send ERROR; the server's value is used)")
    m = p.add_argument_group("machine player (auto mode)")
    m.add_argument("--no-traps", action="store_true", help="never send impossible packets on purpose")
    m.add_argument("--no-loss", action="store_true", help="never pretend that a packet was lost")
    m.add_argument("--trap-prob", type=float, default=0.15)
    m.add_argument("--loss-prob", type=float, default=0.2)
    m.add_argument("--machine-len", type=int, default=10, help="data length of the machine's packets")
    m.add_argument("--machine-rwnd", type=int, default=100, help="window the machine advertises (never below the allowed floor)")
    m.add_argument("--machine-delay", type=float, default=0.8, help="seconds the machine waits before moving")
    m.add_argument("--seed", type=int, default=None)
    o = p.add_argument_group("testing and output")
    o.add_argument("--script", help="read this player's moves from a file instead of the keyboard")
    o.add_argument("--script-delay", type=float, default=0.3)
    o.add_argument("--out", help="folder for game.log, events.json and timeline.png (default runs/<time>-<side>)")
    o.add_argument("--no-graph", action="store_true", help="no live timeline window (the PNG is still saved)")
    g = p.add_argument_group("browser interface")
    g.add_argument("--gui", action="store_true",
                   help="play in the web browser (buttons, live timeline); replaces the Matplotlib window")
    g.add_argument("--gui-port", type=int, default=0, help="port of the browser interface (default: any free port)")
    g.add_argument("--gui-host", default="127.0.0.1", help="address of the browser interface (default: this computer only)")
    g.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    return p


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive")
    machine = MachineConfig(
        traps=not args.no_traps, loss=not args.no_loss, trap_probability=args.trap_prob,
        loss_probability=args.loss_prob, length=args.machine_len, rwnd=args.machine_rwnd, seed=args.seed,
    )
    settings = Settings(
        role=args.role, host=args.host, port=args.port, player=args.player, timeout=args.timeout,
        wait_grace=args.wait_grace, machine=machine, machine_delay=args.machine_delay, script=args.script,
        script_delay=args.script_delay, out_dir=args.out, graph=not args.no_graph and not args.gui,
        gui=args.gui, gui_port=args.gui_port, gui_host=args.gui_host, open_browser=not args.no_browser,
    )
    App(settings).run()


if __name__ == "__main__":
    main()
