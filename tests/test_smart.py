"""Unit tests for Smart Pause window coverage and PipeWire audio parsing."""

import unittest

from livewall.smart_monitor import classify_window_coverage, parse_pactl_sink_inputs


class TestSmartMonitor(unittest.TestCase):
    def test_window_coverage_rules(self):
        wa = (0, 0, 1920, 1040)
        # Maximized normal window on current workspace -> paused
        self.assertEqual(
            classify_window_coverage(
                win_xid=10,
                ignored_xids={99},
                win_types={"_NET_WM_WINDOW_TYPE_NORMAL"},
                win_states={"_NET_WM_STATE_MAXIMIZED_HORZ", "_NET_WM_STATE_MAXIMIZED_VERT"},
                win_desktop=0,
                current_desktop=0,
                geom=None,
                workarea=wa,
            ),
            (True, False),
        )
        # Fullscreen -> (True, True)
        self.assertEqual(
            classify_window_coverage(
                win_xid=11,
                ignored_xids=set(),
                win_types={"_NET_WM_WINDOW_TYPE_NORMAL"},
                win_states={"_NET_WM_STATE_FULLSCREEN"},
                win_desktop=0,
                current_desktop=0,
                geom=None,
                workarea=wa,
            ),
            (True, True),
        )
        # Maximized on DIFFERENT workspace -> ignored
        self.assertEqual(
            classify_window_coverage(
                win_xid=12,
                ignored_xids=set(),
                win_types={"_NET_WM_WINDOW_TYPE_NORMAL"},
                win_states={"_NET_WM_STATE_MAXIMIZED_HORZ", "_NET_WM_STATE_MAXIMIZED_VERT"},
                win_desktop=2,
                current_desktop=0,
                geom=None,
                workarea=wa,
            ),
            (False, False),
        )
        # Minimized -> ignored
        self.assertEqual(
            classify_window_coverage(
                win_xid=13,
                ignored_xids=set(),
                win_types={"_NET_WM_WINDOW_TYPE_NORMAL"},
                win_states={"_NET_WM_STATE_HIDDEN", "_NET_WM_STATE_FULLSCREEN"},
                win_desktop=0,
                current_desktop=0,
                geom=None,
                workarea=wa,
            ),
            (False, False),
        )
        # nemo-desktop -> ignored
        self.assertEqual(
            classify_window_coverage(
                win_xid=14,
                ignored_xids=set(),
                win_types={"_NET_WM_WINDOW_TYPE_DESKTOP"},
                win_states=set(),
                win_desktop=0,
                current_desktop=0,
                geom=(0, 0, 1920, 1040),
                workarea=wa,
            ),
            (False, False),
        )
        # Small window -> not covering
        self.assertEqual(
            classify_window_coverage(
                win_xid=15,
                ignored_xids=set(),
                win_types={"_NET_WM_WINDOW_TYPE_NORMAL"},
                win_states=set(),
                win_desktop=0,
                current_desktop=0,
                geom=(100, 100, 800, 600),
                workarea=wa,
            ),
            (False, False),
        )

    def test_pactl_sink_inputs_parsing(self):
        sample_only_self = """
Sink Input #42
\tCorked: no
\tMute: no
\tProperties:
\t\tapplication.name = "LiveWall"
\t\tapplication.process.id = "1234"
"""
        self.assertFalse(parse_pactl_sink_inputs(sample_only_self, own_pid=1234))

        sample_corked_external = """
Sink Input #55
\tCorked: yes
\tMute: no
\tProperties:
\t\tapplication.name = "Firefox"
\t\tapplication.process.id = "5555"
"""
        self.assertFalse(parse_pactl_sink_inputs(sample_corked_external, own_pid=1234))

        sample_playing_external = """
Sink Input #42
\tCorked: no
\tMute: no
\tProperties:
\t\tapplication.name = "mpv"
\t\tapplication.process.id = "1234"

Sink Input #88
\tCorked: no
\tMute: no
\tProperties:
\t\tapplication.name = "Google Chrome"
\t\tapplication.process.id = "9999"
"""
        self.assertTrue(parse_pactl_sink_inputs(sample_playing_external, own_pid=1234))


if __name__ == "__main__":
    unittest.main()
