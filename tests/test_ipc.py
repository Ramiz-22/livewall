"""Unit tests for Unix socket JSON-RPC IPC."""

import tempfile
import unittest
from pathlib import Path

from livewall.ipc import IpcServer, is_daemon_running, send_command


class TestIpc(unittest.TestCase):
    def test_roundtrip_and_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            sock = Path(tmp) / "test.sock"

            def handler(cmd, args):
                if cmd == "ping":
                    return {"pong": True}
                if cmd == "echo":
                    return {"msg": args.get("msg")}
                raise ValueError("bad cmd")

            srv = IpcServer(handler=handler, socket_path=sock)
            srv.start()
            try:
                self.assertTrue(is_daemon_running(sock))
                self.assertEqual(send_command("echo", {"msg": "hi"}, socket_path=sock)["msg"], "hi")
                with self.assertRaises(RuntimeError):
                    send_command("nope", socket_path=sock)
            finally:
                srv.stop()
            self.assertFalse(sock.exists())


if __name__ == "__main__":
    unittest.main()
