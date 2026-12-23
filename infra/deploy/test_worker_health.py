"""Exercise the image probe without credentials, a broker or application imports."""

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

probe = Path(__file__).resolve().parents[2] / "backend/app/worker_health.py"
spec = importlib.util.spec_from_file_location("worker_health", probe)
health = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"celery": MagicMock(), "app": None}):
    spec.loader.exec_module(health)


@patch.dict(os.environ, {"CELERY_BROKER_URL": "memory://"}, clear=True)
@patch.object(health.socket, "gethostname", return_value="node")
class WorkerHealthTest(unittest.TestCase):
    def setUp(self):
        health.Celery = MagicMock()
        self.ping = health.Celery.return_value.__enter__.return_value.control.ping

    def test_exact_node(self, _hostname):
        self.ping.return_value = [{"integration-sync@node": {"ok": "pong"}}]
        self.assertEqual(health.main("integration-sync"), 0)
        health.Celery.assert_called_once_with("worker_health", broker="memory://")
        self.ping.assert_called_once_with(
            destination=["integration-sync@node"], timeout=5
        )

    def test_missing_or_wrong_reply(self, _hostname):
        ok = {"celery@node": {"ok": "pong"}}
        for result in (
            None,
            [],
            [ok, ok],
            [{"celery@other": {"ok": "pong"}}],
            [{"celery@node": {"error": "failed"}}],
        ):
            self.ping.return_value = result
            with self.subTest(result=result), self.assertRaises(SystemExit):
                health.main("celery")

    def test_missing_broker(self, _hostname):
        os.environ.pop("CELERY_BROKER_URL")
        with self.assertRaises(SystemExit):
            health.main("celery")
        health.Celery.assert_not_called()

    def test_redacts_exception(self, _hostname):
        self.ping.side_effect = ConnectionError("sensitive details")
        with self.assertRaises(SystemExit) as error:
            health.main("celery")
        self.assertEqual(str(error.exception), "Worker ping failed (ConnectionError)")


if __name__ == "__main__":
    unittest.main()
