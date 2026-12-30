import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from media_overlay_switchboard.desktop_entry import _desktop_exec_quote


class PackagingTests(unittest.TestCase):
    def test_desktop_exec_quotes_paths_with_spaces_and_reserved_characters(self) -> None:
        path = '/home/user/Apps/My "stream" $show%2.AppImage'
        self.assertEqual(
            _desktop_exec_quote(path),
            '"/home/user/Apps/My \\"stream\\" \\$show%%2.AppImage"',
        )

    def test_desktop_exec_rejects_control_characters(self) -> None:
        with self.assertRaises(ValueError):
            _desktop_exec_quote("/tmp/app\nimage")

    def test_apprun_dispatches_gui_alias_to_server_command(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp_dir:
            app_dir = Path(temp_dir)
            app_run = app_dir / "AppRun"
            shutil.copy2(project_root / "AppRun", app_run)
            app_run.chmod(0o755)
            bundle = app_dir / "usr" / "lib" / "mo-switchboard" / "mo-switchboard"
            bundle.parent.mkdir(parents=True)
            bundle.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\"\n",
                encoding="utf-8",
            )
            bundle.chmod(0o755)
            bin_dir = app_dir / "usr" / "bin"
            bin_dir.mkdir(parents=True)
            gui_alias = bin_dir / "mo-switchboard-gui"
            gui_alias.symlink_to("../../AppRun")
            cli_alias = bin_dir / "mo-switchboard-cli"
            cli_alias.symlink_to("../../AppRun")

            gui_result = subprocess.run(
                [str(gui_alias), "--suffix", "scene-a"],
                check=True,
                capture_output=True,
                text=True,
            )
            cli_result = subprocess.run(
                [str(cli_alias), "status", "--suffix", "scene-a"],
                check=True,
                capture_output=True,
                text=True,
            )

        self.assertEqual(gui_result.stdout.strip(), "server --suffix scene-a")
        self.assertEqual(cli_result.stdout.strip(), "status --suffix scene-a")


if __name__ == "__main__":
    unittest.main()
