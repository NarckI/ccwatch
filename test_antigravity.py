import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ccwatch as watch

PAYLOAD = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
    {"name": "Gemini Models", "buckets": [
        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.4,
         "reset_time": "2099-01-01T00:00:00Z"},
        {"id": "gemini-5h", "window": "five_hour", "remaining_fraction": 0.75,
         "reset_time": "2099-01-01T00:00:00Z"},
        {"id": "bad", "window": "weekly", "remaining_fraction": "x"},
    ]}]}}}


class AntigravityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.proc = Path(temp.name)
        (self.proc / "stat").write_text("cpu 1 2 3\nbtime 1700000000\n")
        self.addCleanup(watch.SOURCE.update, watch.SOURCE.copy())

    def process(self, pid, *argv):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        fields = ["S"] + ["0"] * 18 + ["100"] + ["0"] * 10
        (d / "stat").write_text(f"{pid} (agy) " + " ".join(fields))

    def test_quota_parse(self):
        buckets = watch.agy_quota(PAYLOAD)
        self.assertEqual([(b["group"], b["window"], b["left"]) for b in buckets],
                         [("Gemini", "weekly", 40.0), ("Gemini", "5h", 75.0)])
        self.assertEqual(watch.agy_quota({}), [])
        self.assertEqual(watch.agy_quota([]), [])

    def test_sessions_from_proc(self):
        self.process(10, "/home/u/.local/bin/agy")
        self.process(11, "agy", "usage", "--json")
        self.process(12, "agy", "server", "run")
        self.process(15, "agy", "--model", "usage")
        self.process(13, "/usr/bin/python3", "agy")
        self.process(14, "agy", "-p", "hi")
        usage = watch.AntigravityUsage("x", proc=self.proc)
        found = usage.running()
        self.assertEqual(sorted(found), [10, 14, 15])
        self.assertEqual(found[10].timestamp(), 1700000000 + 100 / watch.os.sysconf("SC_CLK_TCK"))
        usage.polling.add(14)
        self.assertEqual(sorted(usage.running()), [10, 15])

    def test_clock_and_gauge(self):
        usage = watch.AntigravityUsage("x", proc=self.proc)
        now = watch.datetime.now(watch.timezone.utc)
        usage.sessions = {1: now - watch.timedelta(minutes=5)}
        usage.started = now - watch.timedelta(minutes=5)
        # Unused weekly bucket a full week away: elapsed time, not a countdown.
        usage.buckets = [{"group": "Gemini", "window": "weekly", "left": 100.0,
                          "reset": now.timestamp() + 7 * 86400}]
        label, clock, details = usage.lines(now)
        self.assertEqual(label, "ANTIGRAVITY  ELAPSED")
        self.assertEqual(clock, "0:05:00")
        self.assertIn("Gemini weekly 100% left", details)
        usage.buckets = [{"group": "Gemini", "window": "weekly", "left": 40.0,
                          "reset": now.timestamp() + 3 * 86400},
                         {"group": "Gemini", "window": "5h", "left": 75.0,
                          "reset": now.timestamp() + 3600}]
        label, clock, _ = usage.lines(now, focus=True)
        self.assertEqual((label, clock), ("ANTIGRAVITY  UNTIL WEEKLY RESET", "3d 00:00"))
        self.assertEqual(usage.lines(now)[1], "3d 00:00:00")
        self.assertEqual(usage.quota[0], 40.0)
        self.assertEqual(usage.quota[1][0], "weekly Gemini left")

    def test_poll_and_once(self):
        self.process(10, "agy")
        usage = watch.AntigravityUsage("x", "once", proc=self.proc)
        with patch.object(watch.subprocess, "Popen") as popen:
            popen.return_value.communicate.return_value = (json.dumps(PAYLOAD).encode(), b"")
            popen.return_value.pid = 99
            usage.reload()
        self.assertEqual(len(usage.buckets), 2)
        self.assertFalse(usage.polling)
        usage.buckets[0]["reset"] = 1          # past resets drop out
        with patch.object(watch.subprocess, "Popen", side_effect=OSError):
            usage.next_poll = 0
            usage.reload()
        self.assertEqual([b["window"] for b in usage.buckets], ["5h"])

    def test_draw(self):
        view = watch.View.__new__(watch.View)
        usage = watch.AntigravityUsage("x", proc=self.proc)
        now = watch.datetime.now(watch.timezone.utc)
        usage.sessions, usage.started = {1: None}, None
        usage.buckets = [{"group": "Gemini", "window": "weekly", "left": 20.0,
                          "reset": now.timestamp() + 86400}]
        view.cur = {"usage": usage}
        view.panel_mode = True
        view.OK, view.WARN, view.BAD = 1, 2, 4
        view.BOLD, view.DIM, view.ACCENT, view.CLOCK = 8, 16, 32, 64
        for h, w, view.focus in [(1, 32, False), (3, 32, False), (20, 80, True), (12, 50, False)]:
            with patch.object(view, "put") as put, patch.object(view, "circle"):
                view.draw_copilot(h, w, now)
                self.assertIn(("20.0%", view.BAD | view.BOLD),
                              [call.args[2:] for call in put.call_args_list])


if __name__ == "__main__":
    unittest.main()
