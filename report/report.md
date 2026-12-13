# TCP Game - Project Report

Computer Networks - Term Project

Group members: Emre Uludaşdemir, Aksel Uğur, Erkan Öztürk, Kerim Ercan

## 1. Introduction & Architecture

The TCP Game is a turn-based game played on a simplified TCP-like protocol. Two programs talk over one TCP socket; each program is one player. Every packet carries four values: seq, ack, rwnd and length. Each side is at the same time a sender (of its own byte stream) and a receiver (of the other side's stream), exactly like a full-duplex TCP connection.

**Client-server.** The same program takes one of two roles. The server program (player A) listens for one connection; the client program (player B) connects to it. There is no separate game server and both programs can run on localhost. A sends the first packet.

**Modes.** Both modes are mandatory and both are supported:

- Two-player mode: both programs are driven by humans (`--player human` on both sides).
- Auto mode: one program is the machine (`--player machine`). The machine's deliberate impossible packets and its pretended losses can be switched off with `--no-traps` and `--no-loss`; the demo uses both switches.

**Modules.** The game logic and the TCP-like mechanisms are kept in separate modules:

| Module | Responsibility |
|---|---|
| protocol.py | Packet type, message encoding (one JSON object per line), parsing of typed input |
| net.py | Socket connection; a reader thread puts incoming messages in a queue |
| tcpstate.py | TCP state of one side: sequence numbers, cumulative acks, duplicate ACKs, windows |
| validator.py | Background validity check: the list of rules V1-V7 (Section 3) |
| game.py | Game engine: turns, ERROR scenarios, cancelling, scoring, time penalties, rwnd = 0 |
| machine.py | The machine player of auto mode |
| app.py | Main loop: text interface, network, timers, live timeline |
| timeline.py | Packet timeline graph (Matplotlib), live window and PNG |
| webui.py, web/player.html | Optional browser interface of one program: packet fields, ERROR / WAIT buttons, score, timer and a live packet timeline |
| launcher.py, web/launcher.html | Demo launcher: starts both programs on this computer and shows A's controls, the shared timeline and B's controls on one page |

**One engine, two copies.** Both programs run the same deterministic engine. Every local move is sent to the other program and applied locally; every received move is applied in the same way. Because the game is turn-based there is one total order of moves, so both engines always hold the same history, state and score (see Section 5).

**Main loop.** The main thread runs the loop (Matplotlib needs the main thread). In each round it reads messages from the socket queue, reads typed lines from the keyboard queue (or a script file), lets the machine move, checks the response timer and refreshes the live graph.

**How to run.** Python 3.9 or newer; `pip install -r requirements.txt` (Matplotlib). In two terminals:

```
python -m tcpgame --role server            # player A
python -m tcpgame --role client            # player B
```

Auto mode in the demo setting (either side may be the machine):

```
python -m tcpgame --role server --player machine --no-traps --no-loss
python -m tcpgame --role client
```

Useful options: `--timeout 60` (response time limit, adjustable; the server's value is used by both), `--host`, `--port`, `--no-graph`, `--script FILE`. A human types `seq ack rwnd len` (for example `10 20 100 5`), `ERROR`, `WAIT`, `score`, `log`, `graph`, `help` or `quit`. At the end each program writes game.log, events.json and timeline.png.

**Browser interface.** The same programs can also be played from a web page (Python standard library only). `python -m tcpgame.launcher` opens one page that starts both programs on this computer, in two-player mode, auto mode (traps and pretended losses off by default) or as a replay of a scripted case, and shows player A's controls, the live packet timeline and player B's controls side by side. Alternatively, `--gui` added to the commands above gives each program its own page. The browser interface only sends the same typed commands to the program; the game logic, the validity checks and the messages are exactly the same as in the text interface, and validity is still never shown before a scenario is finished.

## 2. Message Format

Messages are JSON objects, one per line, sent over the TCP connection. `n` is the number of the game event the message creates; both programs count events identically, so a wrong `n` shows that the programs are out of step.

| Message | Example | Meaning |
|---|---|---|
| HELLO | `{"type":"HELLO","version":1,"player":"human","timeout":60.0,"wait_grace":60.0}` | First message of both programs: player kind and time settings (the server's settings are used) |
| PKT | `{"type":"PKT","n":7,"seq":30,"ack":10,"rwnd":100,"len":10}` | A game packet with all four values |
| ERROR | `{"type":"ERROR","n":8}` | ERROR notification, sent instead of a packet; carries no seq, ack, rwnd or length |
| WAIT | `{"type":"WAIT","n":9}` | The other side's window is closed, this side cannot send data and hands the turn back (Section 4) |
| TIMEOUT | `{"type":"TIMEOUT","n":10,"side":"A"}` | Sent by the program of the player who did not respond in time (Rule 3) |
| RESULT | `{"type":"RESULT","n":10,"score":{"A":-1,"B":0},"hash":"3f1c..."}` | Confirmation of the score and of a hash of the whole history after every score change (plus `reject` with the reason when a message was not applied) |
| BYE | `{"type":"BYE"}` | End of the game |

A message that cannot be parsed, or a move that arrives when it is not the sender's turn, is not applied: the program logs it and answers with a RESULT message carrying the reason, so the game continues (FAQ Q4). In a correct run this never happens.

## 3. Validity Rules

A packet is an error only if it is definitely impossible in TCP given the packets exchanged so far; an unusual but possible packet is valid. Every program checks every outgoing and incoming packet in the background against the history. For each side the program keeps: snd_next (the sequence number the side must use next), snd_max (one past the highest byte it ever sent), the last ack and rwnd it received, its duplicate-ACK counter, and as a receiver the last ack and rwnd it sent and the packets that arrived since it last sent.

The checks for a packet from X to Y are:

| Rule | Check | TCP reasoning |
|---|---|---|
| V1 | length >= 1; seq, ack and rwnd are not negative | Fixed rule of the game: every packet carries data. Sequence numbers, acks and windows are unsigned in TCP. |
| V2 | seq must equal X's next sequence number. After exactly three duplicate ACKs, seq must equal the duplicated ack (fast retransmit); afterwards seq continues from there (Go-Back-N) | TCP numbers bytes: a segment starts where the previous one ended, so a jump or a repeat is impossible. Without a retransmission timeout, the only legal retransmission is fast retransmit after the third duplicate ACK - a retransmission before it, or new data after it, is impossible. Go-Back-N then resends everything from the missing byte, one packet per turn. |
| V3 | ack >= the previous ack sent by X | The ack is cumulative: it says "all bytes before this one were received". It can never move backwards. |
| V4 | ack <= Y's snd_max | A receiver cannot acknowledge bytes that were never sent. |
| V5 | ack is either X's previous ack, or the end of an in-order segment that arrived since X last sent | Go-Back-N receiver: in-order data is accepted and acknowledged cumulatively, out-of-order data is discarded and the old ack is repeated. Repeating the old ack for in-order data is a pretended loss - legal, no points. An ack in the middle of a segment is impossible. |
| V6 | rwnd >= previous rwnd - bytes that arrived since X last sent (and rwnd >= 0) | Fixed rule of the game (flow control): the free buffer can only shrink by the data just received; it may grow by any amount when the application reads. |
| V7 | seq + length <= Y's last ack + Y's last rwnd | Flow control: the sender may not send beyond the right edge of the advertised window. Only exception: a 1-byte zero-window probe when the window is closed (Section 4). |

**Duplicate ACKs.** X counts a packet from Y as a duplicate ACK when its ack equals the previous ack from Y, X still has unacknowledged data, and the packet answers a packet of X. When the counter reaches three (the same ack received four times) the next packet of X must be the retransmission. A new, larger ack resets the counter, and so does the retransmission. A packet that Y sends twice in a row because X could not send (rwnd = 0) is a window update, not a duplicate (as in TCP, RFC 5681).

**Verification.** The ten-packet example of the project document is valid under these rules from start to end, and the impossible packet of the slide example (rwnd = 50 after receiving 20 bytes with rwnd 100; the minimum is 80) is rejected by V6. Both are automated tests, together with tests for every rule.

## 4. rwnd = 0

**What can happen.** Length must be at least 1, so a side whose usable window into the other side is zero (the other side advertised rwnd = 0, or the advertised window is already full) cannot send any new data. Under the normal turn order this side would be the one that "must send", and it would lose a point for something it is not allowed to do.

**What our program does.**

- When it is X's turn but X's window into Y is closed, X cannot send new data. X has two legal moves: WAIT (the turn goes back to Y, the side that closed the window) or a 1-byte zero-window probe, as a TCP sender in the persist state does (rule V7 allows exactly one byte beyond a closed window). A human can also type ERROR (if the last packet looks impossible); otherwise the WAIT is sent automatically after a grace period (`--wait-grace`). By default the grace period equals the response time limit: a blocked player is never penalized, so there is no reason to take away any of the time it has to decide whether the packet that closed the window was impossible. The machine sends WAIT at once.
- After a probe Y answers as usual: it may drop the probe byte (repeat its ack) or accept it, and may reopen its window.
- After a WAIT, Y must send again (two packets in a row are allowed because the rules make it necessary). Y's next packet is its window update: Y received nothing new, so by V6 its rwnd may not shrink (any rwnd >= 0 only if its last rwnd was 0), but it may grow by any amount, so Y can reopen its window.
- **Penalty.** The response timer does not run for the blocked side X. It runs for Y: if Y does not send within the time limit, Y loses the point. If Y keeps rwnd = 0, the same thing repeats.
- **Both windows closed.** If X is blocked and Y is blocked too, a WAIT would only move the problem around, so WAIT is not allowed. Then the side whose turn it is must send the 1-byte zero-window probe and is timed as usual.

**Why.** In TCP the receiver that advertised a zero window is responsible for opening it again with a window update when its application frees buffer space; the blocked sender only waits (persist state) and occasionally probes. The player who closed the window is therefore the one that must act, and it is fair that it, and not the blocked player, receives the time penalty. The "normal" rule (the side that just received a packet must answer) changes exactly in this case.

## 5. Scoring

**Rules implemented.**

| What happens | Points |
|---|---|
| You catch an impossible packet with ERROR (scenario 1) | +1 |
| Your impossible packet is missed and you report it with ERROR (scenario 2) | +1 |
| An impossible packet is missed and nobody reports it (scenario 3) | -1 each |
| You send ERROR, but no impossible packet was sent (wrong ERROR) | -1 |
| You do not respond within the time limit (Rule 3) | -1 |
| You pretend that a packet was lost | 0 |

**How a scenario is decided.** When the engine sees the first impossible packet P from X, it saves the state from before P and opens a scenario. Nothing is shown to anyone, not even to X. If Y answers with ERROR, scenario 1 ends. If Y answers normally (or with WAIT), the scenario waits for X's next move: ERROR ends scenario 2, a normal move ends scenario 3. In all three cases every packet from P onward is marked cancelled, the saved state is restored and X sends again from the last valid state. Only then do both programs print which packet was impossible, which rule it broke, the scenario and the new score. A wrong ERROR is void: the score changes and the same player must still send a proper packet.

**Keeping both sides in agreement.** Both programs apply the same moves in the same order to the same deterministic engine, so they compute the same score independently. After every score change each program also sends RESULT with its score and a hash of the whole history; the receiver compares it with its own value for the same event number. If they ever differed, both programs would print a warning and the client would take the server's score. In all tests the hashes match.

**Time limit.** The default limit is 60 s and is adjustable (`--timeout`). Both engines compute the same "side that must send"; that side's program runs the timer, applies the penalty and sends TIMEOUT so the other program applies it too. The timer restarts, so a player who stays silent loses one point per period. The time limit is a game penalty, not a TCP timer: there is no retransmission timeout.

## 6. Auto Mode

The machine player uses the same engine as the background check, so it always knows whether a packet is impossible.

**Detecting errors.** If the human's last packet is impossible, the machine answers with ERROR (scenario 1); it never misses one. A wrong ERROR from the human is handled by the engine like any other. If the human missed one of the machine's traps, the machine reports it with ERROR (scenario 2).

**Building packets.** seq is the value rule V2 requires (new data, or the fast retransmission and Go-Back-N resends after three duplicate ACKs). ack accepts all in-order data (the largest value V5 allows). rwnd is a configured value (100) but never below the floor of V6. length is the configured length (10, `--machine-len`) reduced to the usable window. If its window is closed it sends WAIT, or the 1-byte probe when both windows are closed. Every packet it builds is checked by the validator before it is sent.

**Traps and pretended losses (normal play).** With probability 15 % it changes one value of a valid packet so that it becomes impossible: a sequence jump, an ack beyond the human's data, length 0, data beyond the human's window, an rwnd below the floor, or an ack that moves backwards. With probability 20 % it pretends that the human's new data was lost and repeats its old ack. Both behaviours are switched off with `--no-traps` and `--no-loss`; then the machine receives every packet correctly and always sends valid packets, as in the demo.

**Testing.** Property tests let two machines play thousands of moves with different window sizes: with both switches off no packet is ever impossible and the score stays 0 : 0; with traps on every trap is caught.

## 7. Sample Run

The game below covers all six graded cases in one two-player game. It was produced by the submitted program itself (both programs driven by the scripts cases/sample/A.txt and B.txt, time limit shortened to 3 s for the recording). Final score: A -1 : -1 B.

| Case | Events | What happens |
|---|---|---|
| 1 Normal data exchange | #1-#5 | seq, ack and rwnd advance on both sides, score unchanged |
| 2 Three duplicate ACKs | #6-#11 | B pretends A's bytes 20-29 were lost and repeats ack 20 three times (#6, #8, #10); A keeps sending new data and retransmits exactly after the third duplicate (#11) |
| 3 Go-Back-N | #11-#16 | A resends bytes 20-29, 30-39 and 40-49 one per turn; B's ack advances only as they arrive (30, 40, 50) |
| 4 Flow control | #17-#25 | A advertises a small window (rwnd 40, #19), B sends exactly 40 bytes (#20), A advertises rwnd 0 (#21), B sends WAIT (#22), A does not reopen in time and loses 1 point (#23), A reopens with rwnd 50 (#24) and B sends exactly 50 bytes (#25) |
| 5 Declaring ERROR | #26-#30 | A's ack 215 is impossible (B sent only 210 bytes, V4); B answers ERROR: B +1 (#27). B's ERROR after a valid packet is wrong: B -1 (#29), B then sends a proper packet (#30) |
| 6 Missed error | #31-#38 | Scenario 2: A's ack goes backwards (V3, #31), B misses it, A reports it: A +1 (#33). Scenario 3: B sends length 0 (V1, #35), A misses it, B continues: both -1 (#37); B sends again from the last valid state (#38) |

![Timeline of the sample run](sample_run/A/timeline.png)

Log of player A (game.log; player B's log shows the same events and the same scores):

```
@@SAMPLE_LOG@@
```

## 8. Member Contributions

| Member | Contribution |
|---|---|
| Emre Uludaşdemir | TCP state and validity rules (tcpstate.py, validator.py): sequence/ack checks, duplicate ACKs, fast retransmit and Go-Back-N, rwnd rules; report sections 3 and 4 |
| Aksel Uğur | Game engine (game.py): turns, ERROR scenarios 1-3, cancelling, scoring, rwnd = 0 handling and the response time limit; report section 5 |
| Erkan Öztürk | Machine player and auto mode (machine.py), packet timeline graph (timeline.py); report sections 6 and 7 (sample run) |
| Kerim Ercan | Protocol and socket layer (protocol.py, net.py), message format, main program and text interface (app.py, main.py), browser interface and demo launcher (webui.py, launcher.py), tests and scripted cases; report sections 1 and 2 |
