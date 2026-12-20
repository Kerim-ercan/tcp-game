# TCP Game

A turn-based game on a simplified TCP-like protocol (Computer Networks term project).
Two programs talk over a TCP socket; each program is one player. Every packet carries
`seq`, `ack`, `rwnd` and `length`. The full design is described in `report/report.pdf`.

## Requirements

- Python 3.9 or newer
- Matplotlib (for the timeline graph)

```
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Running

The server program is player A (it listens and sends first); the client program is player B.
Start the server first, then the client, in two terminals.

Two-player mode (human vs. human):

```
python -m tcpgame --role server
python -m tcpgame --role client
```

Auto mode (human vs. machine). Either program can be the machine. Demo setting, with the
machine's deliberate impossible packets and pretended losses switched off:

```
python -m tcpgame --role server --player machine --no-traps --no-loss
python -m tcpgame --role client
```

### Demo setup: four terminals

Open these before the demo starts (the first two are auto mode, the last two two-player mode):

```
python -m tcpgame --role server --timeout 10
python -m tcpgame --role client --player machine --no-traps --no-loss
python -m tcpgame --role server --port 5051 --timeout 10
python -m tcpgame --role client --port 5051
```

- The time limit starts with the first packet, so the terminals can stay open as long as needed.
- The machine's longest packet can be set while the game runs: type `len 20` (or only `20`) in the
  **machine's** terminal. It is used from the machine's next packet on.
- rwnd = 0: the side whose window is closed sends nothing. The side that closed the window types its
  next packet whenever it wants; if it does not do so within the time limit, it loses the point.
- The time limit also runs while somebody explains something; a longer limit is set with `--timeout`
  on the **server** (its value is used by both programs).
- There is no undo: a mistyped packet is a real move. Type carefully.
- If the live graph window causes problems, start with `--no-graph` and type `graph` to save the PNG.

Without `--no-traps` / `--no-loss` the machine sometimes sends an impossible packet on purpose
and sometimes pretends that a packet was lost.

On another computer, use `--host <server IP>` on the client and `--host 0.0.0.0` on the server.

### Options

| Option | Meaning |
|---|---|
| `--timeout 60` | response time limit in seconds (Rule 3); the server's value is used by both programs |
| `--wait-grace` | seconds until the turn goes back by itself when your window is closed (default and maximum: the `--timeout` value); until then you can still send ERROR. The server's value is used |
| `--port 5050`, `--host 127.0.0.1` | connection address |
| `--machine-len 10`, `--machine-rwnd 100` | longest packet / window of the machine (the length can also be changed during the game) |
| `--seed N` | repeatable machine behaviour |
| `--no-graph` | no live timeline window (the PNG is still saved) |
| `--script FILE` | read this player's moves from a file (see `cases/`) |
| `--out DIR` | where game.log, events.json and timeline.png are written (default `runs/<time>-<side>`) |

### Commands in the game

| Input | Meaning |
|---|---|
| `10 20 100 5` | send a packet: seq ack rwnd length (also `seq=10 ack=20 rwnd=100 len=5`) |
| `ERROR` | the last packet was impossible (sent instead of a packet) |
| `len 20` | only in the machine's terminal: the longest packet the machine sends |
| `WAIT` | never needed: when your window is closed, give the turn back without waiting |
| `score`, `log`, `graph`, `help` | show the score / all events / save the timeline PNG / help |
| `quit` | end the game (both programs stop) |

The live timeline window shows the last packets as arrows between A and B. Validity is never
shown before a scenario is finished; then cancelled packets turn grey and dashed and the
outcome appears on the right.

## Browser interface (demo)

The easiest way to present the game: one page that starts both programs on this computer and shows
player A's controls, the shared packet timeline and player B's controls side by side.

```
python -m tcpgame.launcher
```

It opens `http://127.0.0.1:8765/` with three modes:

| Mode | What it starts |
|---|---|
| Two players | two-player mode, both sides played by people (all six cases) |
| Player vs machine | auto mode, A is a person and B is the machine (cases 1–5); traps and pretended loss off by default |
| Replay a case | one of the scripted games in `cases/`, step by step |

Each side has fields for seq, ack, rwnd and len, the buttons **Send packet**, **ERROR** and **WAIT**, the
score, whose turn it is with the remaining time, and the log. "Show my TCP state" displays the player's own
next sequence number, possible acks, the other side's window and the lowest allowed rwnd ("Fill next
packet" copies them into the fields). Validity is still never shown before a scenario is finished.

Without the launcher, add `--gui` to the normal commands; each program then opens its own page:

```
python -m tcpgame --role server --gui
python -m tcpgame --role client --gui
```

On two computers use `--host 0.0.0.0` on the server and `--host <server IP>` on the client, as above.
The browser interface uses only the Python standard library.

## Tests and scripted cases

```
pip install -r requirements-dev.txt
python -m pytest -q
```

`cases/two/*` and `cases/auto/*` contain scripted games for the six graded cases;
`cases/sample/` is one game that covers all six (used for the sample run in the report).
For example, case 4 (flow control, rwnd = 0, time penalty) in two terminals:

```
python -m tcpgame --role server --timeout 3 --wait-grace 1 --script cases/two/case4/A.txt
python -m tcpgame --role client --script cases/two/case4/B.txt
```

## Files

```
tcpgame/      the program (protocol, net, tcpstate, validator, game, machine, app, timeline, main,
              webui + web/player.html: browser interface, launcher + web/launcher.html: demo launcher)
tests/        unit, property and end-to-end tests
cases/        scripted games
report/       report.md, report.pdf, sample_run/
tools/        build_report.py (report.pdf), make_zip.py (submission zip)
```
