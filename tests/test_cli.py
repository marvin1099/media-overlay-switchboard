import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from media_overlay_switchboard import cli
from media_overlay_switchboard.client import resolve_target_suffix
from media_overlay_switchboard.config import Config
from media_overlay_switchboard.server import ServerInstanceConflict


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

    def test_config_set_parses_zero_and_one_as_integer_values(self) -> None:
        config = Config()
        stdout = io.StringIO()
        with (
            patch.object(cli.Config, "load", return_value=config),
            patch.object(config, "save"),
            contextlib.redirect_stdout(stdout),
        ):
            for key, value in (
                ("text_file", "null"),
                ("text_index", "1"),
                ("text_index", "0"),
                ("transparent_width", "1"),
                ("no_tray", "null"),
            ):
                args = cli.build_parser().parse_args(
                    ["config-set", key, value]
                )
                cli._run_config_set(args)

        self.assertEqual(config.text_index, 0)
        self.assertEqual(config.transparent_width, 1)
        self.assertEqual(config.text_file, "")
        self.assertFalse(config.no_tray)

    def test_single_nondefault_instance_is_selected(self) -> None:
        from pathlib import Path

        with patch(
            "media_overlay_switchboard.client.list_active_sockets",
            return_value=[("scene-a", Path("/tmp/scene-a.sock"))],
        ):
            self.assertEqual(resolve_target_suffix(), "scene-a")

    def test_server_retries_after_suffix_startup_race(self) -> None:
        args = cli.build_parser().parse_args(["server"])
        first_server, second_server = Mock(), Mock()
        first_server.wait_until_ready.side_effect = ServerInstanceConflict("raced")
        server_factory = Mock(side_effect=[first_server, second_server])
        threads = [Mock(), Mock()]

        with (
            patch.object(
                cli,
                "find_available_suffix",
                side_effect=["default", "default1"],
            ) as find_suffix,
            patch.object(cli.Config, "load", return_value=Config()),
            patch("media_overlay_switchboard.server.Server", server_factory),
            patch.object(cli.threading, "Thread", side_effect=threads),
            patch.object(cli, "_run_server_with_gui") as run_gui,
        ):
            cli._run_server(args)

        self.assertEqual(
            [call.args[1] for call in server_factory.call_args_list],
            ["default", "default1"],
        )
        self.assertEqual(find_suffix.call_count, 2)
        self.assertEqual([thread.start.call_count for thread in threads], [1, 1])
        run_gui.assert_called_once_with(second_server, "default1")


if __name__ == "__main__":
    unittest.main()
