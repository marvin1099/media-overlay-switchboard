import contextlib
import io
import unittest
from unittest.mock import patch

from media_overlay_switchboard import cli
from media_overlay_switchboard.client import resolve_target_suffix


class CliTests(unittest.TestCase):
    def test_client_command_leaves_unspecified_suffix_unresolved(self) -> None:
        args = cli.build_parser().parse_args(["status"])
        with (
            patch.object(cli, "resolve_target_suffix", return_value="scene-a") as resolve,
            patch.object(
                cli,
                "send_command",
                return_value={
                    "status": "ok",
                    "suffix": "scene-a",
                    "text_index": -1,
                    "text_total": 0,
                    "text_hidden": True,
                    "image_index": -1,
                    "image_total": 0,
                    "image_hidden": True,
                },
            ) as send,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli._run_client_command(args)

        resolve.assert_called_once_with(None, no_ask=False)
        send.assert_called_once_with("scene-a", "status")

    def test_explicit_suffix_is_validated_by_argparse(self) -> None:
        with self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["status", "--suffix", "../escape"])

    def test_client_errors_are_written_to_stderr(self) -> None:
        args = cli.build_parser().parse_args(["text-next"])
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "resolve_target_suffix", return_value="default"),
            patch.object(
                cli,
                "send_command",
                return_value={"status": "error", "message": "no server"},
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit),
        ):
            cli._run_client_command(args)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("no server", stderr.getvalue())

    def test_single_nondefault_instance_is_selected(self) -> None:
        from pathlib import Path

        with patch(
            "media_overlay_switchboard.client.list_active_sockets",
            return_value=[("scene-a", Path("/tmp/scene-a.sock"))],
        ):
            self.assertEqual(resolve_target_suffix(), "scene-a")


if __name__ == "__main__":
    unittest.main()
