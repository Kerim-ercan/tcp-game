"""Packet timeline graph, drawn like the segment exchange diagrams of the slides.

Two vertical lines (A = server, B = client), time runs downwards, every packet
is a slanted arrow labelled with its four values.
  black      normal packet
  blue       retransmission (seq below the highest byte sent before)
  purple     1-byte zero-window probe
  red        ERROR
  grey/dash  cancelled packet (shown only after its scenario is finished,
             so the graph never reveals an open trap)
A turn without a packet (WAIT: window closed) and TIMEOUT are written next to
the side's line; outcomes and score changes are written in the right margin.
"""

from __future__ import annotations

from typing import List, Optional

from .game import Event, GameEngine

X = {"A": 0.0, "B": 1.0}
SLANT = 0.75  # vertical drop of an arrow
STEP = 1.0  # vertical distance between events
LIVE_ROWS = 14  # events shown in the live window (the PNG shows all)


def _plt():
    import matplotlib.pyplot as plt

    return plt


class Timeline:
    def __init__(self, engine: GameEngine, me: Optional[str] = None, live: bool = True, title: str = "TCP Game"):
        self.engine = engine
        self.me = me
        self.title = title
        self.live = live
        self.fig = None
        self._drawn = -1
        self._drawn_state = None
        if live:
            plt = _plt()
            plt.ion()
            self.fig = plt.figure("TCP Game - packet timeline", figsize=(9, 9))
            self.refresh(force=True)
            plt.show(block=False)

    # ------------------------------------------------------------------
    def refresh(self, force: bool = False) -> None:
        """Redraw if something changed (new event, cancelled marks, score)."""
        if self.fig is None:
            return
        state = (self.engine.version, tuple(self.engine.score.items()))
        if force or state != self._drawn_state:
            self._drawn_state = state
            self.fig.clf()
            self.draw(self.fig, last=LIVE_ROWS)
            self.fig.canvas.draw_idle()
        self.fig.canvas.flush_events()

    def save(self, path: str) -> str:
        """Write the whole timeline to a PNG (off-screen, no window)."""
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        rows = max(len(self.engine.events), 4)
        fig = Figure(figsize=(9.5, 1.6 + 0.55 * rows))
        FigureCanvasAgg(fig)
        self.draw(fig, last=None)
        fig.savefig(path, dpi=130, bbox_inches="tight")
        return path

    # ------------------------------------------------------------------
    def draw(self, fig, last: Optional[int]) -> None:
        events: List[Event] = self.engine.events
        start = 0 if last is None or len(events) <= last else len(events) - last
        shown = events[start:]
        rows = max(len(shown), 4)
        ax = fig.add_axes([0.04, 0.02, 0.92, 0.9])
        top, bottom = 0.6, -(rows * STEP) - 0.4
        ax.set_xlim(-0.55, 2.05)
        ax.set_ylim(bottom, top)
        ax.axis("off")

        for side in ("A", "B"):
            label = f"{side}\n({'server' if side == 'A' else 'client'}{', you' if side == self.me else ''})"
            ax.plot([X[side], X[side]], [top - 0.3, bottom], color="#333333", linewidth=2)
            ax.text(X[side], top - 0.15, label, ha="center", va="bottom", fontsize=10, fontweight="bold")
        ax.text(1.75, top - 0.15, "outcome", ha="center", va="bottom", fontsize=9, color="#555555")

        turn = self.engine.must_send
        fig.suptitle(
            f"{self.title}   |   score  A {self.engine.score['A']} : {self.engine.score['B']} B   |   next: {turn}",
            fontsize=11,
        )
        if start:
            ax.text(0.5, top - 0.32, f"... {start} earlier event(s) ...", ha="center", fontsize=8, color="#777777")

        for row, event in enumerate(shown):
            y = -(row * STEP) - 0.1
            self._draw_event(ax, event, y)

    def _draw_event(self, ax, event: Event, y: float) -> None:
        x0 = X[event.side]
        x1 = X["B" if event.side == "A" else "A"]
        ax.text(-0.5, y - SLANT / 2, f"#{event.n}", fontsize=8, color="#777777", va="center")

        if event.kind in ("PKT", "ERROR"):
            if event.kind == "ERROR":
                color, style, width, label = "#d62728", "-", 2.2, "ERROR"
            else:
                p = event.packet
                label = f"seq={p.seq} ack={p.ack} rwnd={p.rwnd} len={p.length}"
                color, style, width = "black", "-", 1.4
                if event.retransmission:
                    color = "#1f77b4"
                    label += "  (retx)"
                if event.probe:
                    color = "#9467bd"
                    label += "  (probe)"
                if event.cancelled:
                    color, style = "#9a9a9a", "--"
            ax.annotate(
                "",
                xy=(x1, y - SLANT),
                xytext=(x0, y),
                arrowprops=dict(arrowstyle="-|>", color=color, linestyle=style, linewidth=width, shrinkA=0, shrinkB=0),
            )
            ax.text(
                0.5, y - SLANT / 2, label, ha="center", va="center", fontsize=8.5, color=color,
                fontweight="bold" if event.kind == "ERROR" else "normal",
                bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.9),
            )
            if event.cancelled:
                ax.text(x1 + (0.06 if x1 > x0 else -0.06), y - SLANT, "x", color="#d62728", fontsize=12,
                        ha="center", va="center", fontweight="bold")
        elif event.kind == "WAIT":
            ax.text(x0 + (0.04 if event.side == "A" else -0.04), y - SLANT / 2, "no packet (window closed)",
                    ha="left" if event.side == "A" else "right", va="center", fontsize=8, color="#8c564b",
                    style="italic")
        elif event.kind == "TIMEOUT":
            ax.plot([x0], [y - SLANT / 2], marker="o", color="#ff7f0e")
            ax.text(x0 + (0.04 if event.side == "A" else -0.04), y - SLANT / 2, "TIMEOUT -1",
                    ha="left" if event.side == "A" else "right", va="center", fontsize=8, color="#ff7f0e",
                    fontweight="bold")

        notes = []
        if event.impossible:
            notes.append("impossible: " + ", ".join(sorted({p.split(":")[0] for p in event.impossible})))
        if event.note:
            notes.append(_short_note(event.note))
        if notes:
            ax.text(1.18, y - SLANT / 2, "\n".join(notes), ha="left", va="center", fontsize=7.5,
                    color="#d62728" if event.impossible else "#333333")


def _short_note(note: str) -> str:
    if note.startswith("scenario"):
        head, _, rest = note.partition(":")
        return f"{head}: {rest.split(';')[-1].strip()}"
    if note.startswith("wrong ERROR"):
        return "wrong ERROR: " + note.split(";")[-1].strip()
    if "did not respond" in note:
        return "time penalty: " + note.split(";")[-1].strip()
    return note
