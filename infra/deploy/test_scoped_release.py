import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import scoped_release as sr
from verify_queues import verify_production

BASE = "a" * 40
NEW = "b" * 40
OLD_ID = "sha256:" + "1" * 64
NEW_ID = "sha256:" + "2" * 64


class Scoped(unittest.TestCase):
    def setUp(self):
        self.state = {
            "services": {s: {"image": sr.PREFIX + BASE} for s in sr.SPLIT},
            "x-release": BASE,
            "x-static": BASE,
            "x-policy": BASE,
            "x-images": dict.fromkeys(sr.SPLIT, OLD_ID),
        }
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "services.json"
        self.path.write_text(json.dumps(self.state))
        self.rows = {s: (sr.PREFIX + BASE, OLD_ID, "start", s) for s in sr.SPLIT}
        self.dc = Mock(side_effect=self.up)
        self.mark = Mock()
        self.drain = Mock()
        self.resume = Mock()

    def up(self, *args, **kw):
        self.assertEqual(args[0], "up")
        self.assertIn("--no-deps", args)
        for name in args[args.index("150") + 1 :]:
            tag = json.loads(self.path.read_bytes())["services"][name]["image"]
            self.rows[name] = (
                tag,
                NEW_ID if tag.endswith(NEW) else OLD_ID,
                "new",
                name,
            )

    def deploy(self, scope, check=lambda: None):
        with (
            patch.object(sr, "snapshot", side_effect=lambda dc: dict(self.rows)),
            patch.object(
                sr,
                "command",
                side_effect=lambda *a: NEW_ID if a[-1].endswith(NEW) else OLD_ID,
            ),
        ):
            sr.switch_services(
                self.dc,
                self.path,
                self.state,
                NEW,
                NEW_ID,
                scope,
                check,
                self.mark,
                quiesce=self.drain,
                resume=self.resume,
            )

    def test_api_only(self):
        self.deploy(["api"])
        self.drain.assert_not_called()
        self.assertEqual([k for k, v in self.rows.items() if v[1] == NEW_ID], ["api"])
        self.mark.assert_called_with("complete")

    def test_worker_only(self):
        self.deploy(["sync-walmart"])
        self.drain.assert_called_once_with(["sync-walmart"])
        self.assertEqual(self.rows["sync-lingxing"][2], "start")
        self.assertEqual(self.rows["celery-beat"][2], "start")

    def test_rollback_failed_health(self):
        with self.assertRaises(ValueError):
            self.deploy(["api"], Mock(side_effect=[ValueError(), None]))
        self.assertEqual(json.loads(self.path.read_bytes()), self.state)
        self.assertEqual(self.dc.call_count, 2)
        self.mark.assert_called_with("restored")

    def test_timeout_restores_consumption(self):
        self.drain.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.deploy(["integration-sync"])
        self.resume.assert_called_once_with(["integration-sync"])
        self.dc.assert_not_called()

    def test_drift_and_unknown(self):
        self.rows["celery-beat"] = ("stale", OLD_ID, "start", "beat")
        for group in ([], ["api"], ["test"]):
            with self.assertRaises(ValueError):
                self.deploy(group)
        self.dc.assert_not_called()

    def test_impact(self):
        name = "backend/app/modules/shopify/router.py"
        scope = {
            "tier": "backend",
            "gateway_review": False,
            "migration_review": False,
            "data_change": "none",
            "backend": BASE,
            "target": NEW,
            "changes": {"backend": [name]},
        }
        review = {
            "base": BASE,
            "target": NEW,
            "compatible": True,
            "files": {name: ["api"]},
        }
        self.assertEqual(sr.impact(scope, self.state, review), ["api"])
        for patch_ in [
            {"compatible": False},
            {"files": {}},
            {"target": BASE},
            {"files": {name: ["oops"]}},
        ]:
            with self.assertRaises(ValueError):
                sr.impact(scope, self.state, review | patch_)
        for change in [
            {"gateway_review": True},
            {"migration_review": True},
            {"tier": "review"},
        ]:
            with self.assertRaises(ValueError):
                sr.impact(scope | change, self.state, review)

    def test_queues(self):
        nodes = sr.SPLIT[1:-1]
        queues = [
            "integration",
            "integration-sync",
            "integration-control",
            "sync-lingxing",
            "sync-walmart",
        ]
        replies = {n: [{"name": q}] for n, q in zip(nodes, queues, strict=True)}
        stats = {n: {"pool": {"max-concurrency": 1, "processes": [8]}} for n in nodes}
        verify_production(nodes, queues, replies, stats)
        with self.assertRaises(SystemExit):
            verify_production(
                nodes,
                queues,
                replies | {"sync-lingxing": replies["sync-walmart"]},
                stats,
            )

    def test_bulk_snapshot(self):
        ids = [str(i) for i in range(7)]
        dc = Mock(return_value="\n".join(ids))
        lines = [
            f"{svc} {i} tag img start true healthy" for i, svc in enumerate(sr.SPLIT)
        ]
        with patch.object(sr, "command", return_value="\n".join(lines)):
            self.assertEqual(set(sr.snapshot(dc)), set(sr.SPLIT))
        dc.assert_called_once_with("ps", "-q", *sr.SPLIT)
        with patch.object(
            sr, "command", return_value="\n".join(lines[:-1] + lines[:1])
        ), self.assertRaises(ValueError):
            sr.snapshot(dc)
