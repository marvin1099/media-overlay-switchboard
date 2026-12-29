import unittest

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


if __name__ == "__main__":
    unittest.main()
