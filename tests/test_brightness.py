"""Unit tests for LiveWall brightness parsing, scaling, sysfs discovery, and coalescing."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from livewall.brightness import (
    BrightnessController,
    clamp_percent,
    discover_sysfs_backlights,
    parse_ddcutil_detect,
    parse_ddcutil_vcp,
    percent_to_raw,
    raw_to_percent,
)


SAMPLE_DETECT = """
Invalid display
   I2C bus:  /dev/i2c-1
   DRM connector:           card1-DP-1

Display 1
   I2C bus:  /dev/i2c-3
   DRM connector:           card1-HDMI-A-1
   EDID synopsis:
      Mfg id:               SAM - Samsung Electric Company
      Model:                S24RF625
   VCP version:         2.2

Display 2
   I2C bus:  /dev/i2c-4
   DRM connector:           card1-DP-2
   EDID synopsis:
      Mfg id:               DEL - Dell Inc.
      Model:                U2723QE
"""


class TestBrightnessHelpers(unittest.TestCase):
    def test_clamp_and_scaling(self):
        self.assertEqual(clamp_percent(-12), 0)
        self.assertEqual(clamp_percent(140), 100)
        self.assertEqual(clamp_percent("42.6"), 43)
        self.assertEqual(clamp_percent("bad", fallback=25), 25)
        self.assertEqual(raw_to_percent(128, 256), 50)
        self.assertEqual(percent_to_raw(50, 255), 128)
        self.assertEqual(percent_to_raw(100, 100), 100)
        self.assertEqual(percent_to_raw(0, 100), 0)

    def test_parse_ddcutil_detect_skips_invalid(self):
        found = parse_ddcutil_detect(SAMPLE_DETECT)
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0]["id"], "ddc:1")
        self.assertEqual(found[0]["name"], "Samsung S24RF625")
        self.assertEqual(found[0]["connector"], "HDMI-A-1")
        self.assertEqual(found[1]["id"], "ddc:2")
        self.assertEqual(found[1]["name"], "Dell U2723QE")
        self.assertEqual(found[1]["connector"], "DP-2")

    def test_parse_ddcutil_vcp_formats(self):
        self.assertEqual(
            parse_ddcutil_vcp("VCP code 0x10 (Brightness): current value =    15, max value =   100"),
            (15, 100),
        )
        self.assertEqual(parse_ddcutil_vcp("VCP 10 C 64 255\n"), (64, 255))
        self.assertIsNone(parse_ddcutil_vcp("Unsupported feature code"))

    def test_discover_sysfs_backlights(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = Path(tmp) / "intel_backlight"
            dev.mkdir()
            (dev / "max_brightness").write_text("400\n", encoding="utf-8")
            (dev / "brightness").write_text("100\n", encoding="utf-8")
            found = discover_sysfs_backlights(base_dir=Path(tmp))
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["id"], "sysfs:intel_backlight")
            self.assertEqual(found[0]["brightness"], 25)

    def test_coalesced_writes_and_step(self):
        writes: list[tuple[str, int]] = []
        gate = threading.Event()

        def fake_apply(self, d, pct):
            gate.wait(timeout=1.0)
            writes.append((d["id"], pct))
            return True, None

        ctrl = BrightnessController(auto_detect=False)
        ctrl._displays = [
            {
                "id": "ddc:1",
                "display_num": 1,
                "backend": "ddcutil",
                "name": "Test Monitor",
                "connector": "HDMI-A-1",
                "max_value": 100,
                "brightness": 20,
            }
        ]
        ctrl._initialized = True
        try:
            with mock.patch.object(BrightnessController, "_apply_one", fake_apply):
                ctrl.set_brightness(30)
                ctrl.set_brightness(50)
                ctrl.set_brightness(80)
                p = ctrl.step_brightness(10)
                self.assertEqual(p["primary"], 90)
                time.sleep(0.05)
                gate.set()
                self.assertTrue(ctrl.wait_idle(timeout=2.0))
                # Rapid slider changes coalesce so only the newest target is flushed last
                self.assertEqual(writes[-1], ("ddc:1", 90))
                self.assertLessEqual(len(writes), 2)
        finally:
            gate.set()
            ctrl.shutdown()


if __name__ == "__main__":
    unittest.main()
