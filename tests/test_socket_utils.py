import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_overlay_switchboard.socket_utils import (
    find_available_suffix,
    get_socket_path,
    validate_suffix,
)


class SocketUtilsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.runtime_dir = Path(self.temp_dir.name)
        self.runtime_patch = patch(
            "media_overlay_switchboard.socket_utils.get_runtime_dir",
            return_value=self.runtime_dir,
        )
        self.runtime_patch.start()
        self.addCleanup(self.runtime_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def test_suffix_rejects_path_components_and_unexpected_characters(self) -> None:
        for invalid in ("../escape", "/absolute", "bad suffix", "", ".hidden"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_suffix(invalid)
        self.assertEqual(validate_suffix("scene-a_2.v1"), "scene-a_2.v1")

    def test_socket_path_rejects_paths_over_unix_limit(self) -> None:
        long_runtime_dir = Path("/") / ("r" * 60)
        with (
            patch(
                "media_overlay_switchboard.socket_utils.get_runtime_dir",
                return_value=long_runtime_dir,
            ),
            self.assertRaisesRegex(ValueError, "socket path is too long"),
        ):
            get_socket_path("x" * 40)

    def test_regular_file_collision_is_not_removed_or_reused(self) -> None:
        path = get_socket_path("default")
        path.write_text("not a socket", encoding="utf-8")

        self.assertEqual(find_available_suffix("default"), "default1")
        self.assertEqual(path.read_text(encoding="utf-8"), "not a socket")

    def test_stale_socket_path_is_reusable(self) -> None:
        path = get_socket_path("default")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.close()

        self.assertEqual(find_available_suffix("default"), "default")
        self.assertTrue(path.exists())

    def test_active_socket_gets_next_suffix(self) -> None:
        path = get_socket_path("default")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen()
        try:
            self.assertEqual(find_available_suffix("default"), "default1")
        finally:
            listener.close()
            path.unlink()


if __name__ == "__main__":
    unittest.main()
