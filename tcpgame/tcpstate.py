"""The TCP-like state of one side of the connection.

Each side is both a sender (of its own byte stream) and a receiver (of the
peer's byte stream). Both programs keep the state of BOTH sides, because
both see every packet; this is what lets each program check every packet
in the background.

Sender part (this side's own stream)
    snd_next     the sequence number this side must use next. It is the end
                 of the last segment sent; a fast retransmit moves it back
                 (Go-Back-N).
    snd_max      one past the highest byte ever sent.
    peer_ack     the last cumulative ack received from the peer.
    peer_rwnd    the last window advertised by the peer.
    dup_count    duplicate acks received for peer_ack.
    retx_pending True after the third duplicate ack: the next packet must be
                 the retransmission of the missing data.
Receiver part (the peer's stream)
    ack_sent     the last ack this side sent = next byte expected from the
                 peer (Go-Back-N receiver: only in-order data is accepted).
    rwnd_sent    the last window this side advertised.
    inbox        (seq, length) of the peer's packets that arrived since this
                 side last sent a packet.
    sent_since_peer  this side sent a packet after the peer's last packet,
                 so the peer's next packet is an answer to it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple

INITIAL_RWND = 100


@dataclass
class SideState:
    snd_next: int = 0
    snd_max: int = 0
    peer_ack: int = 0
    peer_rwnd: int = INITIAL_RWND
    dup_count: int = 0
    retx_pending: bool = False
    ack_sent: int = 0
    rwnd_sent: int = INITIAL_RWND
    inbox: List[Tuple[int, int]] = field(default_factory=list)
    sent_since_peer: bool = False

    # ----- sender view -------------------------------------------------
    def expected_seq(self) -> int:
        """The only sequence number this side may use for its next packet."""
        return self.peer_ack if self.retx_pending else self.snd_next

    def window_edge(self) -> int:
        """Right edge of the peer's receive window: bytes up to here may be sent."""
        return self.peer_ack + self.peer_rwnd

    def usable_window(self) -> int:
        """How many new bytes this side may send now (flow control)."""
        return self.window_edge() - self.expected_seq()

    def blocked(self) -> bool:
        """True if this side cannot send even one byte (length must be >= 1)."""
        return self.usable_window() < 1

    # ----- receiver view -----------------------------------------------
    def ack_choices(self) -> List[int]:
        """All acks this side may send next (Go-Back-N cumulative ack).

        The first value is the old ack (nothing new accepted, or a pretended
        loss). Then, walking through the packets that arrived since this side
        last sent, each in-order packet extends the accepted data; the first
        out-of-order packet stops the walk because a Go-Back-N receiver
        discards it.
        """
        choices = [self.ack_sent]
        expected = self.ack_sent
        for seq, length in self.inbox:
            if length < 1:
                break
            end = seq + length
            if seq <= expected < end:
                expected = end
                choices.append(expected)
            elif end <= expected:
                continue  # an old duplicate: nothing new, ack stays
            else:
                break  # a gap: out of order, discarded
        return choices

    def bytes_received(self) -> int:
        """Data that arrived since this side last sent (for the rwnd rule)."""
        return sum(max(length, 0) for _seq, length in self.inbox)

    def rwnd_floor(self) -> int:
        """rwnd may shrink only by the amount of data just received."""
        return max(0, self.rwnd_sent - self.bytes_received())

    # ----- applying packets --------------------------------------------
    def on_send(self, seq: int, ack: int, rwnd: int, length: int) -> None:
        if self.retx_pending and seq == self.peer_ack:
            self.retx_pending = False
            self.dup_count = 0
        self.snd_next = seq + max(length, 0)
        self.snd_max = max(self.snd_max, self.snd_next)
        self.ack_sent = ack
        self.rwnd_sent = rwnd
        self.inbox = []
        self.sent_since_peer = True

    def on_receive(self, seq: int, ack: int, rwnd: int, length: int) -> None:
        self.inbox.append((seq, length))
        if ack > self.peer_ack:
            self.peer_ack = ack
            self.dup_count = 0
            self.retx_pending = False
            self.snd_next = max(self.snd_next, ack)
        elif ack == self.peer_ack and self.snd_max > ack and self.sent_since_peer:
            # same cumulative ack again, with data still unacknowledged, as an
            # answer to our packet: a duplicate ACK
            self.dup_count += 1
            if self.dup_count >= 3:
                self.retx_pending = True
        self.peer_rwnd = rwnd
        self.sent_since_peer = False
