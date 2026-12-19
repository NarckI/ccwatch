import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ccwatch as watch


class CopilotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "session-state"
        self.session = self.root / "test"
        self.session.mkdir(parents=True)
        self.args = SimpleNamespace(plan="custom")
        self.addCleanup(watch.SOURCE.update, watch.SOURCE.copy())

    def summary(self):
        return watch.once_line("copilot", self.args, str(self.root))

    def test_monthly_reset(self):
        usage = watch.CopilotUsage(self.root)
        for stamp, expected in [
            ("2027-01-01T07:59:59+08:00", "00:00:01"),
            ("2027-01-01T08:00:00+08:00", "31d 00:00:00"),
            ("2028-02-01T12:00:00+00:00", "28d 12:00:00"),
        ]:
            now = watch.datetime.fromisoformat(stamp)
            self.assertEqual(usage.lines(now)[1], expected)
        self.assertEqual(usage.lines(now, focus=True)[1], "28d 12:00")

    def test_open_and_stale_session(self):
        (self.root.parent / "open-sessions-state.json").write_text('{"test": {}}')
        self.assertIsNone(self.summary())
        (self.session / f"inuse.{os.getpid()}.lock").touch()
        self.assertIn("until monthly reset", self.summary())
        with patch.object(os, "kill", side_effect=ProcessLookupError):
            self.assertIsNone(self.summary())

    def test_open_session_only(self):
        now = watch.datetime.now(watch.timezone.utc)
        event = {"type": "session.usage_record", "id": "call",
                 "data": {"usage": {"inputTokens": 52, "cacheReadTokens": 30, "outputTokens": 9}}}
        log = self.session / "events.jsonl"
        event["timestamp"] = (now - watch.SESSION).isoformat()
        log.write_text(json.dumps(event) + "\n")
        self.assertIsNone(self.summary())
        (self.session / f"inuse.{os.getpid()}.lock").touch()
        state = self.root.parent / "open-sessions-state.json"
        state.write_text(json.dumps({"test": {"openedAt": (now - watch.SESSION).isoformat()}}))
        checkpoint = {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 224167500}}
        log.write_text("\n".join(map(json.dumps, [event, event, checkpoint, checkpoint])) + "\n")
        summary = self.summary()
        self.assertIn("until monthly reset", summary)
        self.assertIn("31 tokens  1 call", summary)
        self.assertIn("0.2242 AI credits", summary)
        usage = watch.CopilotUsage(self.root)
        usage.reload()
        usage.reload()
        self.assertEqual(usage.sessions[self.session].tokens, 31)
        state.write_text("{}")
        usage.reload()
        self.assertFalse(usage.sessions)
        self.assertIsNone(self.summary())

    def test_quota(self):
        payload = {"result": {"quotaSnapshots": {"premium_interactions": {"remainingPercentage": 63}}}}
        with patch.object(watch.subprocess, "run") as run:
            run.return_value.stdout = b"Content-Length: 99\r\n\r\n" + json.dumps(payload).encode()
            self.assertEqual(watch.copilot_quota(), (63, "premium"))
            run.return_value.stdout = b""
            self.assertIsNone(watch.copilot_quota())

    @patch.object(watch, "load_config", return_value={"copilot_plan": "Student", "antigravity_plan": "Plus"})
    def test_plan_labels(self, config):
        now = watch.datetime.now(watch.timezone.utc)
        view = watch.View.__new__(watch.View)
        view.panel_mode = True
        view.ACCENT = view.CLOCK = view.BOLD = view.DIM = 1
        for cls, name in [(watch.CopilotUsage, "Copilot Student"),
                          (watch.AntigravityUsage, "Antigravity Plus")]:
            usage = cls(self.root)
            usage.started = now
            view.cur = {"usage": usage}
            for view.focus in (False, True):
                with patch.object(view, "put") as put, patch.object(view, "big"):
                    view.draw_copilot(12, 60, now)
                    self.assertTrue(any(call.args[2].startswith(name) for call in put.call_args_list))
        (self.root.parent / "open-sessions-state.json").write_text('{"test": {}}')
        (self.session / f"inuse.{os.getpid()}.lock").touch()
        self.assertIn("Plan: Student", self.summary())

    def test_quota_theme(self):
        view = watch.View.__new__(watch.View)
        usage = watch.CopilotUsage(self.root)
        usage.sessions = {"test": watch.CopilotSession()}
        usage.started = None
        view.cur = {"usage": usage}
        view.panel_mode = True
        view.OK, view.WARN, view.BAD = 1, 2, 4
        view.BOLD, view.DIM, view.ACCENT, view.CLOCK = 8, 16, 32, 64
        now = watch.datetime.now(watch.timezone.utc)
        for remaining, colour in [(99.8, view.OK), (50, view.WARN), (20, view.BAD), (0, view.BAD)]:
            usage.quota = (remaining, "premium")
            for h, w, view.focus in [(1, 32, False), (3, 32, False), (20, 80, True), (12, 50, False)]:
                with patch.object(view, "put") as put, patch.object(view, "circle") as circle:
                    view.draw_copilot(h, w, now)
                    if h > 1:
                        self.assertEqual(circle.call_args.args[2:], (remaining / 100, colour))
                    self.assertIn((f"{remaining:.1f}%", colour | view.BOLD),
                                  [call.args[2:] for call in put.call_args_list])

    def test_compact_circle_survives_resize(self):
        view = watch.View.__new__(watch.View)
        view.BOLD, view.DIM, view.ACCENT, view.CLOCK = 1, 2, 4, 8
        for h in range(1, 13):
            for w in range(1, 41):
                cells = {}
                def put(y, x, text, attr):
                    self.assertTrue(0 <= y < h and 0 <= x <= w - len(text))
                    cells.update({(y, x + i): c for i, c in enumerate(text)})
                view.put = put
                view.compact_gauge(h, w, 50, 16, "Copilot left", "1:23")
                dots = {y for (y, x), c in cells.items() if "⠁" <= c <= "⣿"}
                size = min(h, w // 2, 11)
                if size >= 2:
                    self.assertEqual(len(dots), size)
                else:
                    self.assertIn("◑", cells.values())
