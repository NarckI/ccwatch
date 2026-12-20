import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import ccwatch as watch


class FocusTests(unittest.TestCase):
    def test_idle_start_session_and_return_to_idle(self):
        view = watch.View.__new__(watch.View)
        view.scr = Mock()
        view.scr.getmaxyx.return_value = (15, 33)
        view.scr.getch.side_effect = [-1, -1, ord("q")]
        view.mode = "all"
        view.ACCENT, view.BOLD, view.DIM = 1, 2, 4
        view.panels = [dict(source="copilot", usage=Mock(sessions=[]))]
        view.setup_screen = Mock()
        view.auto_fit = Mock()
        view.draw = Mock()
        view.use = Mock()
        sessions = iter([[], [], ["session"], []])

        def refresh(force=False):
            view.panels[0]["usage"].sessions = next(sessions)

        view.refresh_all = refresh
        with patch.object(watch.curses, "wrapper", lambda display: display(view.scr)):
            view.run()
        view.draw.assert_called_once()
        self.assertEqual(view.scr.refresh.call_count, 2)

    def render(self, h, w, official, focus=True, layout="auto", gauge="circle"):
        view = watch.View.__new__(watch.View)
        view.scr = Mock()
        view.scr.getmaxyx.return_value = (h, w)
        view.focus = focus
        view.layout, view.gauge_style = layout, gauge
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

    def test_portrait_presets(self):
        view = watch.View.__new__(watch.View)
        view.layout = "portrait"
        view.main = Mock()
        for count in (1, 2, 3):
            view.visible = Mock(return_value=[{}] * count)
            sizes = view.window_sizes()
            self.assertEqual(sizes[:2], [(33, 15), (33, 28)])
            self.assertEqual(sizes, sorted(sizes, key=lambda size: size[1]))
        with patch.object(watch.os, "write") as write, patch.object(watch.sys, "stdout") as out:
            view.main.getmaxyx.return_value = (28, 33)
            view.resize_window(-1)
            write.assert_called_once_with(out.fileno(), b"\x1b[8;15;33t")
            view.main.getmaxyx.return_value = (15, 33)
            view.resize_window(1)
            write.assert_called_with(out.fileno(), b"\x1b[8;28;33t")
        view.layout = "landscape"
        self.assertEqual(view.window_sizes()[0], (101, 9))

    def test_auto_size_follows_tools(self):
        view = watch.View.__new__(watch.View)
        view.layout, view.auto_size = "auto", True
        view.size_level = view.size_sig = view.expected = None
        view.main = Mock()
        view.visible = Mock(return_value=[{}])
        view.main.getmaxyx.return_value = (16, 37)
        with patch.object(watch.os, "write") as write, patch.object(watch.sys, "stdout") as out:
            view.adopt_size()
            self.assertEqual(view.size_level, "medium")
            view.auto_fit()
            write.assert_not_called()
            view.visible.return_value = [{}, {}]          # a second tool starts
            view.auto_fit()
            write.assert_called_once_with(out.fileno(), b"\x1b[8;16;75t")
            view.main.getmaxyx.return_value = (16, 75)
            view.resized()                                 # our own resize: keep following
            self.assertEqual(view.size_level, "medium")
            view.layout = "portrait"                       # portrait stacks the panels
            view.auto_fit()
            write.assert_called_with(out.fileno(), b"\x1b[8;33;37t")
            view.main.getmaxyx.return_value = (40, 90)     # dragged by hand
            view.resized()
            self.assertIsNone(view.size_level)
            view.visible.return_value = [{}]
            view.auto_fit()
            self.assertEqual(write.call_count, 2)

    def test_portrait_limits(self):
        for h, w in [(12, 18), (24, 40), (40, 32)]:
            screen = self.render(h, w, {"5h": (25, None), "7d": (50, None)},
                                 layout="portrait", gauge="bar")
            self.assertLess(screen.index("5h"), screen.index("50.0%"))
            self.assertEqual(sum("░" in row for row in screen.splitlines()), 2)

    def test_display_keys_and_panels(self):
        view = watch.View.__new__(watch.View)
        view.main = view.scr = Mock()
        view.main.getmaxyx.return_value = (24, 100)
        view.DIM = view.BOLD = view.ACCENT = 0
        view.use, view.draw, view.put = Mock(), Mock(), Mock()
        with patch.object(watch, "load_config", return_value={"theme": "amber"}), \
                patch.object(watch, "save_config") as save:
            view.switch_display(ord("b"))
            view.switch_display(ord("p"))
            save.assert_called_with({"theme": "amber", "layout": "portrait", "gauge": "bar"})
            view.draw_panels([{}, {}])
            self.assertEqual(view.main.derwin.call_args.args, (11, 100, 12, 0))
            view.switch_display(ord("p"))
            view.draw_panels([{}, {}])
            self.assertEqual(view.main.derwin.call_args.args, (23, 50, 0, 50))
            view.switch_display(ord("p"))
            view.switch_display(ord("b"))
            self.assertEqual((view.layout, view.gauge_style), ("auto", "circle"))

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
