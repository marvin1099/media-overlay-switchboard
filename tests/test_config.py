import json
import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_overlay_switchboard.config import Config, ConfigError


def _save_config_section(config_home: str, suffix: str) -> None:
    os.environ["XDG_CONFIG_HOME"] = config_home
    config = Config()
    config.text_file = f"{suffix}.txt"
    config.save(suffix)


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config_dir = Path(self.temp_dir.name) / "media-overlay-switchboard"
        self.config_dir.mkdir()
        self.config_path = self.config_dir / "config.json"
        self.config_patch = patch(
            "media_overlay_switchboard.config.get_config_dir",
            return_value=self.config_dir,
        )
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def test_load_migrates_flat_config_and_falls_back_by_suffix(self) -> None:
        self.config_path.write_text(
            json.dumps({"text_file": "captions.txt", "ask_socket": False}),
            encoding="utf-8",
        )

        config = Config.load("scene-a")

        self.assertEqual(config.text_file, "captions.txt")
        self.assertFalse(config.ask_socket)
        self.assertTrue(config._used_fallback)
        self.assertIn("default", json.loads(self.config_path.read_text()))

    def test_invalid_config_is_reported_and_not_overwritten(self) -> None:
        invalid_json = '{"default":'
        self.config_path.write_text(invalid_json, encoding="utf-8")

        with self.assertRaises(ConfigError):
            Config.load()
        with self.assertRaises(ConfigError):
            Config().save()
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), invalid_json)

    def test_invalid_section_shape_is_rejected(self) -> None:
        self.config_path.write_text('{"default": []}', encoding="utf-8")
        with self.assertRaises(ConfigError):
            Config.load()

    def test_load_normalizes_values_from_legacy_config_set(self) -> None:
        self.config_path.write_text(
            json.dumps(
                {
                    "default": {
                        "text_file": None,
                        "images_folder": None,
                        "target_folder": None,
                        "text_separator": None,
                        "transparent_width": True,
                        "text_index": True,
                        "image_index": False,
                        "hide_to_tray_no_warn": None,
                        "no_tray": None,
                    }
                }
            ),
            encoding="utf-8",
        )

        config = Config.load()

        self.assertEqual(config.text_file, "")
        self.assertEqual(config.images_folder, "")
        self.assertEqual(config.target_folder, "")
        self.assertEqual(config.text_separator, "")
        self.assertEqual(config.transparent_width, 1)
        self.assertEqual(config.text_index, 1)
        self.assertEqual(config.image_index, 0)
        self.assertFalse(config.hide_to_tray_no_warn)
        self.assertFalse(config.no_tray)
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))["default"]
        self.assertEqual(saved["text_file"], "")
        self.assertEqual(saved["text_index"], 1)

    def test_load_normalizes_legacy_numeric_booleans_and_zero_dimensions(self) -> None:
        self.config_path.write_text(
            json.dumps(
                {
                    "default": {
                        "text_index": True,
                        "image_index": False,
                        "transparent_width": False,
                        "transparent_height": 0.0,
                        "no_tray": 1.0,
                        "ask_socket": 0.0,
                    }
                }
            ),
            encoding="utf-8",
        )

        config = Config.load()

        self.assertEqual(config.text_index, 1)
        self.assertEqual(config.image_index, 0)
        self.assertEqual(config.transparent_width, 1920)
        self.assertEqual(config.transparent_height, 1080)
        self.assertTrue(config.no_tray)
        self.assertFalse(config.ask_socket)

        saved = json.loads(self.config_path.read_text(encoding="utf-8"))["default"]
        self.assertIs(type(saved["text_index"]), int)
        self.assertIs(type(saved["image_index"]), int)
        self.assertIs(type(saved["no_tray"]), bool)
        self.assertIs(type(saved["ask_socket"]), bool)
        self.assertEqual(saved["transparent_width"], 1920)
        self.assertEqual(saved["transparent_height"], 1080)

    def test_values_are_typed_and_bounded(self) -> None:
        config = Config()
        with self.assertRaises(ConfigError):
            config.set_values({"transparent_width": "wide"})
        with self.assertRaises(ConfigError):
            config.set_values({"transparent_width": 4097})
        with self.assertRaises(ConfigError):
            config.set_values({"text_file": True})
        self.assertEqual(config.transparent_width, 1920)

    def test_concurrent_saves_preserve_each_suffix(self) -> None:
        config_home = str(Path(self.temp_dir.name) / "home")
        Path(config_home).mkdir()
        self.config_patch.stop()
        context = multiprocessing.get_context("fork")
        processes = [
            context.Process(target=_save_config_section, args=(config_home, suffix))
            for suffix in ("left", "right")
        ]
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=10)
            self.assertEqual(process.exitcode, 0)

        with patch.dict(os.environ, {"XDG_CONFIG_HOME": config_home}):
            self.assertEqual(Config.load("left").text_file, "left.txt")
            self.assertEqual(Config.load("right").text_file, "right.txt")


if __name__ == "__main__":
    unittest.main()
