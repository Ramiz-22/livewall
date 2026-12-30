"""Unit tests for library scanning, title formatting, cache keys, and path traversal checks."""

import tempfile
import unittest
from pathlib import Path

from livewall.library import (
    LibraryManager,
    cache_key_for_file,
    format_display_title,
    resolve_safe_thumb_path,
)


class TestLibrary(unittest.TestCase):
    def test_format_display_title_real_filenames(self):
        cases = {
            "45ef4bf3ff_samurai-torii-gate-sunset-live-wallpaper-wallsflow-com.mp4": "Samurai Torii Gate Sunset",
            "0a721ebb28_zero-two-toyota-gr-86-4k-live.mp4": "Zero Two Toyota GR 86 4K",
            "futuristic-hud-interface-moewalls-com.mp4": "Futuristic HUD Interface",
            "umbrella-kazuha-in-the-rain-genshin-impact-moewalls-com.mp4": "Umbrella Kazuha in the Rain Genshin Impact",
            "638e9c6226_akame-ga-kill-live-wallpaper_wallsflow-com.mp4": "Akame Ga Kill",
            "02b53936ba_hatsune-miku-china-dress-free-wallsflow-com.mp4": "Hatsune Miku China Dress",
        }
        for raw, expected in cases.items():
            self.assertEqual(format_display_title(raw), expected)

    def test_cache_key_changes_with_metadata(self):
        k1 = cache_key_for_file("/tmp/a.mp4", 100, 1000)
        k2 = cache_key_for_file("/tmp/a.mp4", 101, 1000)
        k3 = cache_key_for_file("/tmp/a.mp4", 100, 1001)
        self.assertNotEqual(k1, k2)
        self.assertNotEqual(k1, k3)
        self.assertEqual(len(k1), 40)

    def test_resolve_safe_thumb_path_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            valid_name = "a" * 40 + ".jpg"
            (tdir / valid_name).write_bytes(b"jpgdata")
            self.assertIsNotNone(resolve_safe_thumb_path(valid_name, thumbs_dir=tdir))
            self.assertIsNone(resolve_safe_thumb_path("../../etc/passwd", thumbs_dir=tdir))
            self.assertIsNone(resolve_safe_thumb_path("not-a-hash.jpg", thumbs_dir=tdir))

    def test_multi_folder_scan_deduplicates_and_filters_ext(self):
        with tempfile.TemporaryDirectory() as tmp:
            d1 = Path(tmp) / "d1"
            d2 = Path(tmp) / "d2"
            d1.mkdir()
            d2.mkdir()
            (d1 / "clip.mp4").write_bytes(b"0" * 100)
            (d1 / "notes.txt").write_text("ignore")
            link = d2 / "clip_link.mp4"
            link.symlink_to(d1 / "clip.mp4")

            mgr = LibraryManager(thumbs_dir=Path(tmp) / "thumbs", meta_cache_file=Path(tmp) / "meta.json")
            try:
                items = mgr.scan([str(d1), str(d2)], background_enrich=False)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["title"], "Clip")
            finally:
                mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
