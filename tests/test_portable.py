"""Unit tests for multi-GPU hwdec resolution, multi-DE detection, CLI, and safety guards."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from livewall import __version__
from livewall.config import validate_config
from livewall.library import LibraryManager
from livewall.mpv_bindings import resolve_hwdec_string
from livewall.wallpaper_window import detect_desktop_env, render_blurred_wallpaper
from PIL import Image


class TestPortabilityAndSafety(unittest.TestCase):
    def test_hwdec_resolution_multi_gpu(self):
        self.assertEqual(
            resolve_hwdec_string("auto"),
            "nvdec,vaapi,nvdec-copy,vaapi-copy,auto-safe",
        )
        for mode in ("nvdec", "nvdec-copy", "vaapi", "vaapi-copy", "vdpau", "no"):
            self.assertEqual(resolve_hwdec_string(mode), mode)
        self.assertEqual(resolve_hwdec_string("unknown"), "nvdec,vaapi,nvdec-copy,vaapi-copy,auto-safe")

    def test_config_accepts_vaapi_modes(self):
        self.assertEqual(validate_config({"hwdec": "vaapi"})["hwdec"], "vaapi")
        self.assertEqual(validate_config({"hwdec": "vaapi-copy"})["hwdec"], "vaapi-copy")

    def test_detect_desktop_env(self):
        self.assertEqual(detect_desktop_env("X-Cinnamon"), "cinnamon")
        self.assertEqual(detect_desktop_env("ubuntu:GNOME"), "gnome")
        self.assertEqual(detect_desktop_env("MATE"), "mate")
        self.assertEqual(detect_desktop_env("XFCE"), "xfce")
        self.assertEqual(detect_desktop_env("i3"), "other")

    def test_trash_guard_rejects_outside_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            watched = Path(tmp) / "watched"
            outside = Path(tmp) / "outside"
            watched.mkdir()
            outside.mkdir()
            secret = outside / "keep.mp4"
            secret.write_bytes(b"1234")
            mgr = LibraryManager(thumbs_dir=Path(tmp) / "thumbs", meta_cache_file=Path(tmp) / "meta.json")
            try:
                with self.assertRaises(PermissionError):
                    mgr.trash_wallpaper(str(secret), [str(watched)])
                self.assertTrue(secret.exists())
            finally:
                mgr.shutdown()

    def test_render_blurred_wallpaper(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src.png"
            dst = Path(tmp) / "out.jpg"
            Image.new("RGB", (640, 360), (40, 80, 160)).save(src)
            out = render_blurred_wallpaper(src, blur_radius=6, target_w=320, target_h=180, out_path=dst)
            self.assertIsNotNone(out)
            self.assertTrue(dst.is_file())
            with Image.open(dst) as im:
                self.assertEqual(im.size, (320, 180))

    def test_cli_version_flag(self):
        bin_path = Path(__file__).resolve().parent.parent / "bin" / "livewall"
        res = subprocess.run([sys.executable, str(bin_path), "--version"], capture_output=True, text=True, check=True)
        self.assertIn(__version__, res.stdout)


if __name__ == "__main__":
    unittest.main()
