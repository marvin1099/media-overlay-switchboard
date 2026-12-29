import json
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from media_overlay_switchboard.client import send_command
from media_overlay_switchboard.config import Config
from media_overlay_switchboard.server import Server


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.config_home = self.root / "config-home"
        self.runtime_home = self.root / "runtime-home"
        self.config_home.mkdir()
        self.runtime_home.mkdir()
        self.env_patch = patch.dict(
            os.environ,
            {
                "XDG_CONFIG_HOME": str(self.config_home),
                "XDG_RUNTIME_DIR": str(self.runtime_home),
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def _make_server(self, suffix: str, text_file: Path | None = None) -> Server:
        config = Config()
        config.set_values(
            {
                "target_folder": str(self.root / f"target-{suffix}"),
                "text_file": str(text_file) if text_file else "",
            }
        )
        return Server(config, suffix)

    def test_ipc_round_trip_handles_large_status_response(self) -> None:
        text_file = self.root / "entries.txt"
        long_text = "A" * 100_000
        text_file.write_text(long_text, encoding="utf-8")
        server = self._make_server("roundtrip", text_file)
        thread = threading.Thread(target=server.start, daemon=True)
        thread.start()
        server.wait_until_ready()
        try:
            self.assertEqual(send_command("roundtrip", "text-show")["status"], "ok")
            status = send_command("roundtrip", "status")
            self.assertEqual(status["status"], "ok")
            self.assertEqual(status["text_entry"], long_text)
        finally:
            server.stop()
            thread.join(timeout=5)

    def test_second_server_does_not_unlink_first_server_socket(self) -> None:
        first = self._make_server("shared")
        first_thread = threading.Thread(target=first.start, daemon=True)
        first_thread.start()
        first.wait_until_ready()

        second_target = self.root / "target-second-shared"
        second_config = Config()
        second_config.set_values({"target_folder": str(second_target)})
        second = Server(second_config, "shared")
        second_thread = threading.Thread(target=second.start, daemon=True)
        second_thread.start()
        with self.assertRaises(RuntimeError):
            second.wait_until_ready()
        second_thread.join(timeout=5)

        try:
            self.assertFalse((second_target / "overlay_text.txt").exists())
            self.assertEqual(send_command("shared", "status")["status"], "ok")
        finally:
            first.stop()
            first_thread.join(timeout=5)

    def test_server_accepts_complete_request_without_half_close(self) -> None:
        server = self._make_server("legacy-client")
        thread = threading.Thread(target=server.start, daemon=True)
        thread.start()
        server.wait_until_ready()
        try:
            path = Path(self.runtime_home) / "media-overlay-switchboard" / (
                "media-overlay-switchboard-legacy-client.sock"
            )
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(str(path))
                client.sendall(b'{"command":"status"}')
                response = json.loads(client.recv(65536).decode("utf-8"))
            self.assertEqual(response["status"], "ok")
        finally:
            server.stop()
            thread.join(timeout=5)

    def test_command_line_overrides_are_not_persisted(self) -> None:
        persisted = Config()
        persisted.text_file = "saved.txt"
        active = Config()
        active.text_file = "session-only.txt"
        active.target_folder = str(self.root / "target-overrides")
        server = Server(
            active,
            "overrides",
            persisted_config=persisted,
        )

        server.stop()

        self.assertEqual(Config.load("overrides").text_file, "saved.txt")

    def test_failed_config_reload_rolls_back_active_and_persisted_values(self) -> None:
        server = self._make_server("config-transaction")
        previous_target = server.config.target_folder
        server._persisted_config.save(server.suffix)

        with (
            patch.object(
                server,
                "reload",
                side_effect=[OSError("target is not writable"), None],
            ),
            self.assertRaises(OSError),
        ):
            server.update_config({"target_folder": str(self.root / "bad-target")})

        self.assertEqual(server.config.target_folder, previous_target)
        self.assertEqual(server._persisted_config.target_folder, previous_target)
        self.assertEqual(Config.load(server.suffix).target_folder, previous_target)


if __name__ == "__main__":
    unittest.main()
