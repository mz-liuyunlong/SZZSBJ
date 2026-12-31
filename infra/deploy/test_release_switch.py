"""Offline switch tests. All site, Docker and gateway calls are simulated."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import release_switch as rs
from release import encoded
from release_host import SERVICES, checksum

OLD = "a" * 40
NEW = "b" * 40
CODES = [f"CN{n:04d}" for n in range(8)]


class TestSwitch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.h = Mock(
            folder=Path(temp.name),
            target=NEW,
            config={"stores": CODES, "origin": "https://example.invalid"},
        )
        self.h.release = Path(temp.name)
        self.m = {
            "scope": {
                "backend": OLD,
                "frontend": OLD,
                "tier": "database",
                "migration_review": True,
                "gateway_review": False,
                "data_change": "none",
                "target": NEW,
            },
            "baseline": {
                "schema": "old",
                "images": {s: "old-image" for s in SERVICES},
                "flags": {},
            },
            "head": "new",
            "site_digest": "dist",
            "image": "new-image",
            "ci": {},
            "started": time.time(),
            "prepare_seconds": 3,
        }
        self.s = rs.Switch(self.h, self.m)
        self.h.containers.return_value = self.m["baseline"]["images"]
        self.h.policy.return_value = {"STATUS": "UNCHANGED"}
        self.events = []
        self.schema = "old"

        def site(name, *args, **kw):
            self.events.append(name)
            return {
                "compatible": "SAFE",
                "idle": "IDLE",
                "schema": self.schema,
                "cycles": "2",
                "probe": "PASS",
                "audit-pending": "0",
            }.get(name, "OK")

        def compose(*args, **kw):
            if "upgrade" in args:
                self.events.append("migration")
                self.schema = "new"
            if args[:2] == ("stop", "celery-beat"):
                self.events.append("stop-beat")
            if args[-1] == "celery-beat" and args[0] == "up":
                self.events.append("start-beat")

        self.h.site.side_effect = site
        self.h.compose.side_effect = compose
        for name in (
            "command",
            "current",
            "check_http",
            "verify_services",
            "verify_workers",
            "digest",
        ):
            mock = patch.object(rs, name, return_value="dist")
            mock.start()
            self.addCleanup(mock.stop)

    def test_dynamic_release_after_enrollment(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("release_host.trusted", side_effect=Path),
        ):
            path = Path(tmp) / "active.json"
            config = {"active_snapshot": str(path), "stores": CODES}
            for names in [CODES, CODES + ["CN2502"], CODES + ["CN2502", "HK2701"]]:
                path.write_text(
                    json.dumps(
                        {"active": names, "rules": {"stores": dict.fromkeys(names)}}
                    )
                )
                self.assertEqual(rs.stores(config), names)
            path.with_suffix(".pending").touch()
            with self.assertRaises(ValueError):
                rs.stores(config)

    def test_approval_bound_to_schema_and_manifest(self):
        a = {"manifest": checksum(encoded(self.m)), "deploy": True, "expires": 100}
        with self.assertRaisesRegex(ValueError, "migration"):
            rs.authorize(a, self.m, 1)
        a["migration"] = "new"
        rs.authorize(a, self.m, 1)
        with self.assertRaises(ValueError):
            rs.authorize(a, self.m, 101)
        with self.assertRaises(ValueError):
            rs.authorize(a, self.m | {"head": "other"}, 1)

    def test_success_and_idempotency(self):
        self.s.run()
        self.assertEqual(self.s.state["phase"], "complete")
        self.assertNotIn("probe", self.events)
        self.assertIn("audit-pending", self.events)
        self.assertEqual(self.events.count("migration"), 1)
        ordered = [
            "stop-beat",
            "idle",
            "pause",
            "idle",
            "owner-stop",
            "migration",
            "activate-tag",
            "owner-start",
            "before-open",
            "open",
            "start-beat",
            "cycles",
        ]
        self.assertEqual([v for v in self.events if v in ordered], ordered)
        previous = self.events.copy()
        rs.Switch(self.h, self.m).run()
        self.assertEqual(self.events, previous)

    def test_no_migration_for_plain_backend(self):
        self.m["scope"].update(migration_review=False, tier="backend")
        self.m["head"] = "old"
        rs.Switch(self.h, self.m).run()
        self.assertNotIn("migration", self.events)
        self.assertNotIn("probe", self.events)
        self.assertIn("audit-pending", self.events)
        self.h.policy.assert_any_call("verify", NEW)
        self.assertIn("start-beat", self.events)

    def test_audit_backlog_blocks_without_external_calls(self):
        original = self.h.site.side_effect

        def backlog(name, *args, **kwargs):
            return "1" if name == "audit-pending" else original(name, *args, **kwargs)

        self.h.site.side_effect = backlog
        with self.assertRaisesRegex(ValueError, "audit backlog"):
            self.s.run()
        self.assertNotIn("probe", self.events)
        self.assertNotIn("open", self.events)

    def test_unfinished_tasks_restore_old_before_writes(self):
        with (
            patch.object(rs, "drain", side_effect=TimeoutError),
            self.assertRaises(TimeoutError),
        ):
            self.s.run()
        self.assertEqual(self.s.state["phase"], "restored")
        self.assertNotIn("migration", self.events)
        self.h.policy.assert_not_called()
        self.assertNotIn("pause", self.events)

    def test_new_work_during_pause_aborts_before_stop(self):
        original = self.h.site.side_effect

        def busy(name, *args, **kwargs):
            if name == "idle" and "pause" in self.events:
                return "BUSY"
            return original(name, *args, **kwargs)

        self.h.site.side_effect = busy
        with self.assertRaisesRegex(ValueError, "queue changed"):
            self.s.run()
        self.assertIn("restore", self.events)
        self.assertNotIn("owner-stop", self.events)
        self.assertNotIn("migration", self.events)
        self.h.policy.assert_not_called()

    def test_ambiguous_migration_no_replay(self):
        self.s.stop = Mock()
        self.h.compose.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.s.run()
        self.assertEqual(self.s.state["phase"], "migrating")
        with self.assertRaisesRegex(ValueError, "manual recovery"):
            rs.Switch(self.h, self.m).run(True)
        self.assertNotIn("restore", self.events)

    def test_receipt_loss_does_not_duplicate_writes(self):
        self.h.policy.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.s.run()
        self.assertEqual(self.s.state["phase"], "policy-pending")
        with self.assertRaises(TimeoutError):
            rs.Switch(self.h, self.m).run(True)
        self.assertNotIn("open", self.events)
        self.h.policy.side_effect = None
        rs.Switch(self.h, self.m).run(True)
        self.assertEqual(self.events.count("migration"), 1)
        self.assertEqual(
            sum(c.args[0] == "apply" for c in self.h.policy.call_args_list), 1
        )

    def test_failed_store_keeps_gate_closed(self):
        self.m["scope"].update(tier="gateway", gateway_review=True)
        self.s = rs.Switch(self.h, self.m)
        with (
            patch.object(rs, "probe_stores", side_effect=ValueError("probe")),
            self.assertRaisesRegex(ValueError, "probe"),
        ):
            self.s.run()
        self.assertNotIn("open", self.events)
        self.assertEqual(self.s.state["phase"], "checking")
        rs.Switch(self.h, self.m).run(True)
        self.assertEqual(self.events.count("migration"), 1)
        self.assertEqual(self.events.count("probe"), 24)
        self.assertIn("start-beat", self.events)

    def test_probe_cap_and_backoff(self):
        self.h.config["two_stores_approved"] = True
        active = peak = 0
        calls = []
        lock = threading.Lock()
        sleep = time.sleep

        def probe(action, *args):
            nonlocal active, peak
            if action == "audit-pending":
                return "0"
            with lock:
                active += 1
                peak = max(active, peak)
                calls.append(args)
                first = len(calls) == 1
            sleep(0.003)
            with lock:
                active -= 1
            return "RATE_LIMIT" if first else "PASS"

        self.h.site.side_effect = probe
        with patch.object(rs.time, "sleep") as delay:
            self.assertEqual(len(rs.probe_stores(self.h)), 8)
            delay.assert_called_once_with(5)
        self.assertEqual(len(set(calls)), 24)
        self.assertLessEqual(peak, 2)
        self.h.config["stores"] = ["CN2502", *CODES[1:]]
        self.assertIn("CN2502", rs.stores(self.h.config))
        self.h.config["stores"] = [CODES[1], *CODES[1:]]
        with self.assertRaises(ValueError):
            rs.probe_stores(self.h)

    def test_static_never_runs_backend_steps(self):
        self.m["scope"].update(tier="frontend", migration_review=False)
        self.m["static"] = {"digest": "d" * 64}
        approval = {
            "manifest": checksum(encoded(self.m)),
            "deploy": True,
            "expires": time.time() + 60,
        }
        f = self.h.folder / "approval"
        f.write_bytes(encoded(approval))
        with (
            patch.object(rs, "trusted", return_value=f),
            patch.object(rs, "validate"),
            patch.object(rs, "command") as cmd,
        ):
            rs.operate(self.h, self.m, "deploy")
            self.assertIn("publish", cmd.call_args.args)
        self.h.compose.assert_not_called()
        self.h.policy.assert_not_called()
        self.h.site.assert_not_called()


if __name__ == "__main__":
    unittest.main()
