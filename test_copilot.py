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

    def test_open_and_stale_session(self):
        (self.root.parent / "open-sessions-state.json").write_text('{"test": {}}')
        self.assertIsNone(self.summary())
        (self.session / f"inuse.{os.getpid()}.lock").touch()
        self.assertIn("OPEN", self.summary())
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
        self.assertIn("elapsed  5:00:", summary)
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
            self.assertEqual(watch.copilot_quota(), "63.0% monthly premium left")
            run.return_value.stdout = b""
            self.assertIsNone(watch.copilot_quota())
