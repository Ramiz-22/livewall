"""Line-delimited JSON-RPC IPC over a user-private Unix domain socket."""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
from pathlib import Path
from typing import Any, Callable

from .constants import SOCKET_PATH

logger = logging.getLogger("livewall.ipc")

Handler = Callable[[str, dict[str, Any]], dict[str, Any]]


class IpcServer:
    """Multi-threaded Unix socket server supporting RPC commands and event broadcasts."""

    def __init__(self, handler: Handler, socket_path: Path | None = None) -> None:
        self.socket_path = socket_path or SOCKET_PATH
        self._handler = handler
        self._sock: socket.socket | None = None
        self._running = False
        self._accept_thread: threading.Thread | None = None
        self._sub_lock = threading.Lock()
        self._subscribers: list[socket.socket] = []

    def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            # Remove stale socket file if nothing listens on it
            if self._can_connect():
                raise RuntimeError("LiveWall daemon is already running")
            self.socket_path.unlink(missing_ok=True)

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        srv.listen(16)
        srv.settimeout(0.5)
        self._sock = srv
        self._running = True
        self._accept_thread = threading.Thread(target=self._accept_loop, name="livewall-ipc", daemon=True)
        self._accept_thread.start()

    def _can_connect(self) -> bool:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                s.connect(str(self.socket_path))
                return True
        except OSError:
            return False

    def stop(self) -> None:
        self._running = False
        with self._sub_lock:
            for sub in self._subscribers:
                try:
                    sub.close()
                except OSError:
                    pass
            self._subscribers.clear()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        try:
            self.socket_path.unlink(missing_ok=True)
        except OSError:
            pass

    def broadcast_event(self, event: str, data: dict[str, Any]) -> None:
        payload = (json.dumps({"event": event, "data": data}, ensure_ascii=False) + "\n").encode("utf-8")
        dead: list[socket.socket] = []
        with self._sub_lock:
            for conn in self._subscribers:
                try:
                    conn.sendall(payload)
                except OSError:
                    dead.append(conn)
            for conn in dead:
                try:
                    conn.close()
                except OSError:
                    pass
                self._subscribers.remove(conn)

    def _accept_loop(self) -> None:
        while self._running and self._sock:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(conn,), daemon=True)
            t.start()

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(30.0)
            fh = conn.makefile("r", encoding="utf-8")
            line = fh.readline()
            if not line:
                return
            req = json.loads(line)
            cmd = str(req.get("cmd", ""))
            args = req.get("args") or {}
            if not isinstance(args, dict):
                args = {}

            if cmd == "subscribe":
                conn.settimeout(None)
                ack = json.dumps({"ok": True, "subscribed": True}) + "\n"
                conn.sendall(ack.encode("utf-8"))
                with self._sub_lock:
                    self._subscribers.append(conn)
                # Keep connection open until peer disconnects
                try:
                    while self._running and conn.recv(1):
                        pass
                except OSError:
                    pass
                finally:
                    with self._sub_lock:
                        if conn in self._subscribers:
                            self._subscribers.remove(conn)
                    try:
                        conn.close()
                    except OSError:
                        pass
                return

            result = self._handler(cmd, args)
            resp = {"ok": True, "result": result}
        except Exception as exc:
            logger.debug("IPC request error: %s", exc)
            resp = {"ok": False, "error": str(exc)}

        try:
            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


def send_command(
    cmd: str,
    args: dict[str, Any] | None = None,
    socket_path: Path | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Send one JSON-RPC request to the running daemon."""
    path = socket_path or SOCKET_PATH
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(path))
        payload = json.dumps({"cmd": cmd, "args": args or {}}, ensure_ascii=False) + "\n"
        s.sendall(payload.encode("utf-8"))
        fh = s.makefile("r", encoding="utf-8")
        raw = fh.readline()
        if not raw:
            raise RuntimeError("Empty response from LiveWall daemon")
        resp = json.loads(raw)
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error", "Unknown IPC error"))
        return resp.get("result") or {}


def is_daemon_running(socket_path: Path | None = None) -> bool:
    try:
        res = send_command("ping", socket_path=socket_path, timeout=0.5)
        return bool(res.get("pong"))
    except Exception:
        return False


def subscribe_events(
    on_event: Callable[[str, dict[str, Any]], None],
    stop_event: threading.Event,
    socket_path: Path | None = None,
) -> None:
    """Blocking loop reading daemon events, reconnecting automatically if daemon restarts."""
    path = socket_path or SOCKET_PATH
    while not stop_event.is_set():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(1.0)
                s.connect(str(path))
                s.sendall((json.dumps({"cmd": "subscribe"}) + "\n").encode("utf-8"))
                fh = s.makefile("r", encoding="utf-8")
                ack = fh.readline()
                if not ack:
                    stop_event.wait(1.0)
                    continue
                while not stop_event.is_set():
                    try:
                        line = fh.readline()
                    except socket.timeout:
                        continue
                    if not line:
                        break
                    try:
                        msg = json.loads(line)
                        ev = msg.get("event")
                        data = msg.get("data") or {}
                        if ev:
                            on_event(str(ev), data)
                    except json.JSONDecodeError:
                        continue
        except OSError:
            pass
        if not stop_event.is_set():
            stop_event.wait(1.0)
