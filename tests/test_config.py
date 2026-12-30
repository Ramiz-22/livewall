"""Unit tests for LiveWall configuration validation and atomic persistence."""

import json
import tempfile
import unittest
from pathlib import Path

from livewall.config import ConfigStore, validate_config


class TestConfig(unittest.TestCase):
    def test_defaults_and_clamping(self):
        cfg = validate_config({
            "volume": 250,
            "speed": 9.0,
            "fade_duration_sec": -1.0,
            "static_blur_radius": 99,
            "fit_mode": "invalid",
            "perf_profile": "turbo",
            "hwdec": "magic",
            "fps_cap": 47,
        })
        self.assertEqual(cfg["volume"], 100)
        self.assertEqual(cfg["speed"], 2.0)
        self.assertEqual(cfg["fade_duration_sec"], 0.0)
        self.assertEqual(cfg["static_blur_radius"], 24)
        self.assertEqual(cfg["fit_mode"], "cover")
        self.assertEqual(cfg["perf_profile"], "balanced")
        self.assertEqual(cfg["hwdec"], "auto")
        self.assertEqual(cfg["fps_cap"], 0)

    def test_atomic_save_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            store = ConfigStore(path=p)
            store.update({"volume": 35, "fit_mode": "contain", "is_mute": True})
            reloaded = ConfigStore(path=p)
            self.assertEqual(reloaded.get("volume"), 35)
            self.assertEqual(reloaded.get("fit_mode"), "contain")
            self.assertTrue(reloaded.get("is_mute"))

    def test_malformed_json_recovers_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_text("{not valid json", encoding="utf-8")
            store = ConfigStore(path=p)
            self.assertEqual(store.get("volume"), 50)
            self.assertEqual(store.get("perf_profile"), "balanced")


if __name__ == "__main__":
    unittest.main()
