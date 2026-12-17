import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import ccwatch as watch


class FocusTests(unittest.TestCase):
    def render(self, h, w, official, focus=True):
        view = watch.View.__new__(watch.View)
        view.scr = Mock()
        view.scr.getmaxyx.return_value = (h, w)
        view.focus = focus
        view.panel_mode = False
        view.notice = ("", 0)
        view.OK, view.WARN, view.BAD = 1, 2, 4
        view.BOLD, view.DIM, view.ACCENT, view.CLOCK = 8, 16, 32, 64
        active = dict(end=datetime.now(timezone.utc) + watch.SESSION, tokens=50, msgs=1, models={}, cost=0)
        view.cur = dict(source="codex", plan="Plus",
                        snap=dict(active=active, limits=(100, 100, 100)))
        grid = [[" "] * w for _ in range(h)]

        def put(y, x, text, attr):
            self.assertTrue(0 <= y < h and 0 <= x <= w - len(text), (h, w, y, x, text))
            grid[y][x:x + len(text)] = text

        view.put = put
        with patch.object(watch, "read_official", return_value=official), \
                patch.object(watch, "official_note", return_value=""):
            view.draw()
        return "\n".join("".join(row) for row in grid)

    def test_limits_in_order_after_resize(self):
        for h, w in [(1, 20), (2, 14), (5, 18), (9, 32), (12, 44), (24, 80), (40, 32)]:
            screen = self.render(h, w, {"7d": (95, None), "5h": (25, None)})
            self.assertLess(screen.index("5h"), screen.index("7d"))
            if h >= 2:
                self.assertLess(screen.index("25.0%"), screen.index("95.0%"))
            if h >= 4:
                self.assertLess(screen.index("CODEX · Plus"), screen.index("25.0%"))
            if h >= 7:
                self.assertLess(screen.index("UNTIL RESET"), screen.index("25.0%"))

    def test_no_weekly_reading(self):
        for official, expected in [({"5h": (25, None)}, "25.0%"), ({}, "50.0%")]:
            screen = self.render(24, 80, official)
            self.assertIn("CODEX · Plus", screen)
            self.assertIn(expected, screen)
            self.assertNotIn("7d", screen)

    def test_weekly_countdown(self):
        now = datetime.now(timezone.utc)
        for seconds, expected in [(0, ""), (1, "1m"), (3601, "1h01m"), (180000, "2d02h")]:
            data = {"7d": (80, now.timestamp() + seconds)}
            self.assertEqual(watch.weekly_left(data, now), expected)
        data["5h"] = (25, None)
        for h, w in [(9, 33), (16, 37), (30, 49), (5, 14)]:
            self.assertIn("7d ↓2d" if w == 14 else "2d02h", self.render(h, w, data))
