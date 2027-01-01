"""Unit tests for LiveWall performance profile resolution."""

import unittest

from livewall.mpv_bindings import compute_performance_settings


class TestPerformanceProfiles(unittest.TestCase):
    def test_profiles_are_distinct(self):
        eco = compute_performance_settings("eco", 0)
        bal = compute_performance_settings("balanced", 0)
        ult = compute_performance_settings("ultra", 0)

        self.assertNotEqual(eco, bal)
        self.assertNotEqual(bal, ult)
        self.assertNotEqual(eco, ult)

    def test_eco_caps_fps_at_30_even_when_fps_cap_is_60(self):
        self.assertEqual(compute_performance_settings("eco", 0)["effective_fps"], 30)
        self.assertEqual(compute_performance_settings("eco", 60)["effective_fps"], 30)
        self.assertEqual(compute_performance_settings("eco", 30)["effective_fps"], 30)
        self.assertEqual(compute_performance_settings("eco", 24)["effective_fps"], 24)

    def test_balanced_and_ultra_respect_fps_cap(self):
        for profile in ("balanced", "ultra"):
            self.assertEqual(compute_performance_settings(profile, 0)["effective_fps"], 0)
            self.assertEqual(compute_performance_settings(profile, 60)["effective_fps"], 60)
            self.assertEqual(compute_performance_settings(profile, 30)["effective_fps"], 30)
            self.assertEqual(compute_performance_settings(profile, 24)["effective_fps"], 24)

    def test_ultra_enables_dither_and_deband(self):
        ult = compute_performance_settings("ultra", 60)
        self.assertEqual(ult["dither"], "fruit")
        self.assertEqual(ult["deband"], "yes")
        self.assertEqual(ult["scale"], "spline36")
        self.assertEqual(ult["dscale"], "ewa_lanczos")

    def test_unknown_profile_falls_back_to_balanced(self):
        self.assertEqual(
            compute_performance_settings("unknown", 60),
            compute_performance_settings("balanced", 60),
        )


if __name__ == "__main__":
    unittest.main()
