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
        self.assertEqual(self.summary(), "open session")
        with patch.object(os, "kill", side_effect=ProcessLookupError):
            self.assertIsNone(self.summary())

    def test_local_window(self):
        now = watch.datetime.now(watch.timezone.utc)
        event = {"type": "session.usage_record", "id": "call",
                 "data": {"usage": {"inputTokens": 52, "cacheReadTokens": 30, "outputTokens": 9}}}
        log = self.session / "events.jsonl"
        event["timestamp"] = (now - watch.SESSION).isoformat()
        log.write_text(json.dumps(event) + "\n")
        self.assertIsNone(self.summary())
        event["timestamp"] = now.isoformat()
        log.write_text((json.dumps(event) + "\n") * 2)
        self.assertIn("31 tokens  1 calls", self.summary())
