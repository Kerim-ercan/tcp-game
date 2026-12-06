"""Socket layer: one TCP connection between the server program and the client program.

The server program listens and accepts exactly one connection; the client
program connects to it. There is no separate game server. A background
thread reads newline-delimited JSON messages and puts them in a queue, so
the main loop never blocks on the socket.
"""

from __future__ import annotations

import queue
import socket
import threading
import time

from .protocol import ProtocolError, decode, encode

CLOSED = "__closed__"


class Connection:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.incoming: "queue.Queue[dict]" = queue.Queue()
        self._send_lock = threading.Lock()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    @staticmethod
    def listen(host: str, port: int, on_listening=None) -> "Connection":
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(1)
        if on_listening:
            on_listening(server.getsockname())
        conn, _addr = server.accept()
        server.close()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return Connection(conn)

    @staticmethod
    def connect(host: str, port: int, retry_seconds: float = 30.0) -> "Connection":
        deadline = time.monotonic() + retry_seconds
        while True:
            try:
                sock = socket.create_connection((host, port), timeout=5)
                sock.settimeout(None)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return Connection(sock)
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)

    def send(self, message: dict) -> None:
        data = encode(message)
        with self._send_lock:
            self.sock.sendall(data)

    def _read_loop(self) -> None:
        buffer = b""
        try:
            while True:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        self.incoming.put(decode(line))
                    except ProtocolError as exc:
                        self.incoming.put({"type": "__bad__", "error": str(exc)})
        except OSError:
            pass
        self.incoming.put({"type": CLOSED})

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
