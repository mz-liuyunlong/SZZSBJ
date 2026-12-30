import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import release
import release_ci as ci
from release_host import SWITCHES, Host, check_flags, check_patch
from scoped_release import SPLIT

SHA = "a" * 40
RUN = {
    "head_sha": SHA,
    "head_branch": "main",
    "event": "workflow_dispatch",
    "path": ".github/workflows/ci.yml",
    "repository": {"id": 1},
    "head_repository": {"id": 1},
    "id": 7,
    "conclusion": "success",
    "status": "completed",
}


class TestPlan(unittest.TestCase):
    def test_only_preparation_returns_before_unit_finishes(self):
        for action in ("prepare", "deploy", "resume"):
            with (
                patch.dict(os.environ, {}, clear=True),
                patch("sys.argv", ["release", action, "--target", SHA]),
                patch("subprocess.run") as launch,
                patch("os.chdir"),
                patch("os.umask"),
            ):
                release.main()
                self.assertEqual(
                    "--wait" in launch.call_args.args[0], action != "prepare"
                )

    def test_switch_requires_ready_manifest_and_never_builds(self):
        scope = {"tier": "frontend", "backup_review": False, "migration_review": False}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(release, "STATE_ROOT", Path(tmp)),
            patch.dict(os.environ, {"INVOCATION_ID": "test"}, clear=True),
            patch("sys.argv", ["release", "deploy", "--target", SHA]),
            patch("os.chdir"),
            patch("os.umask"),
            patch("release.inspect_plan", return_value=scope),
            patch("release.trusted") as trusted,
            patch("release.Host"),
            patch("release.prepare") as build,
            patch("release_switch.operate") as switch,
        ):
            trusted.return_value.read_bytes.return_value = b"{}"
            folder = Path(tmp) / SHA
            folder.mkdir()
            with self.assertRaisesRegex(ValueError, "not prepared"):
                release.main()
            manifest = {"scope": scope}
            release.save(folder / "manifest.json", manifest)
            release.save(folder / "preparation.json", {"phase": "failed"})
            with self.assertRaisesRegex(ValueError, "incomplete"):
                release.main()
            with patch("sys.argv", ["release", "prepare", "--target", SHA]):
                build.return_value = manifest
                release.main()
            build.reset_mock()
            with patch.object(Path, "is_file", return_value=True):
                release.main()
            build.assert_not_called()
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[1:], (manifest, "deploy"))

    def test_switches_are_service_specific(self):
        for flag in "01":
            flags = dict.fromkeys(SWITCHES, "0")
            flags.update(
                WALMART_FILE_STAGE_APPROVED="1", OPERATING_LINKAGE_RELEASED=flag
            )
            self.assertEqual(
                check_flags(flags, "api", split=False)["OPERATING_LINKAGE_RELEASED"],
                flag,
            )
        with self.assertRaises(ValueError):
            check_flags({}, "api", split=False)

    def test_file_staging_matrix(self):
        for svc in SPLIT:
            flags = dict.fromkeys(SWITCHES, "0")
            expected = "0" if svc in ("celery-beat", "sync-lingxing") else "1"
            flags["WALMART_FILE_STAGE_APPROVED"] = expected
            self.assertEqual(check_flags(flags, svc, split=True), flags)
            flags["WALMART_FILE_STAGE_APPROVED"] = str(1 - int(expected))
            with self.assertRaisesRegex(ValueError, "file staging permission"):
                check_flags(flags, svc, split=True)
        for name in ("sync-walmart", "sync-lingxing", "unknown"):
            with self.assertRaisesRegex(ValueError, "unknown service"):
                check_flags(flags, name, split=False)

    def test_wfs_conflict_even_on_restricted_roles(self):
        flags = dict.fromkeys(SWITCHES, "0")
        flags.update(ACTUAL_WFS_SALES_DATE_RELEASED="1", WFS_PERIOD_RELEASED="1")
        with self.assertRaisesRegex(ValueError, "WFS conflict"):
            check_flags(flags, "celery-beat", split=True)

    def test_invalid_application_config_is_sanitized(self):
        host = Mock(target=SHA)
        host.compose.side_effect = ValueError("private application details")
        with self.assertRaisesRegex(
            ValueError, "^candidate application probe failed: sync-walmart$"
        ):
            Host.flags(host, "sync-walmart", True, split=True)
        args, options = host.compose.call_args
        self.assertEqual(options["tag"], SHA)
        self.assertIn(b"get_settings()", options["data"])
        self.assertIn("--no-deps", args)
        self.assertIn("--rm", args)

    def test_recheck_before_switch_only_probes_affected_candidate(self):
        host = Mock(target=SHA, release=Path("/unused"))
        host.site_id.return_value = "site"
        host.baseline.return_value = baseline = {
            "flags": {"sync-walmart": {"test": "1"}}
        }
        scope = {
            "tier": "backend",
            "backup_review": False,
            "target": SHA,
            "affected": ["sync-walmart"],
        }
        manifest = {
            "scope": scope,
            "site": "site",
            "ci": {"run": 5},
            "static": {"digest": "ok"},
            "site_digest": "ok",
            "image": "image",
            "baseline": baseline,
        }
        host.flags.return_value = {"test": "0"}
        with (
            patch.object(ci, "evidence", return_value=manifest["ci"]),
            patch("frontend_release.digest", return_value="ok"),
            patch("release.command", return_value="image"),
            self.assertRaisesRegex(
                ValueError, "candidate switches differ: sync-walmart"
            ),
        ):
            release.validate(host, manifest)
        host.flags.assert_called_once_with("sync-walmart", True, split=True)
        host.policy.assert_not_called()

    def test_patch(self):
        path = "backend/app/api.py"
        files = {path: b"patch"}
        approved = {
            path: {
                "sha256": hashlib.sha256(b"patch").hexdigest(),
                "target": SHA,
                "expires": 100,
            }
        }
        check_patch(files, approved, set(), SHA, 50)
        for args in [
            (approved, {path}, SHA, 50),
            ({}, set(), SHA, 50),
            (approved, set(), SHA, 101),
            (approved, set(), "b" * 40, 50),
        ]:
            with self.assertRaises(ValueError):
                check_patch(files, *args)

    def test_review(self):
        for tier in ("review", "blocked"):
            with self.assertRaises(ValueError):
                release.supported({"tier": tier})
        with self.assertRaises(ValueError):
            release.supported({"tier": "database", "backup_review": ["unknown"]})

    def test_ci_source(self):
        self.assertTrue(ci.matches(RUN, SHA))
        for change in [
            {"event": "pull_request"},
            {"head_sha": "b" * 40},
            {"head_repository": {"id": 3}},
            {"head_branch": "feature"},
        ]:
            self.assertFalse(ci.matches(RUN | change, SHA))

    @patch("release_ci.gh")
    @patch("release_ci.api")
    def test_reuse(self, api, gh):
        for conclusion in (None, "success"):
            api.return_value = {"workflow_runs": [RUN | {"conclusion": conclusion}]}
            self.assertEqual(ci.run_id(SHA), 7)
        gh.assert_not_called()
        gh.return_value = "https://github.com/example/project/actions/runs/9"
        api.return_value = {"workflow_runs": []}
        self.assertEqual(ci.run_id(SHA), 9)

    def test_missing_shard(self):
        with (
            patch("release_ci.api", side_effect=[RUN, {"jobs": [], "total_count": 0}]),
            self.assertRaisesRegex(ValueError, "incomplete CI"),
        ):
            ci.evidence(7, SHA)

    def test_drift(self):
        with (
            patch("release.git", return_value="b" * 40),
            self.assertRaisesRegex(ValueError, "advanced"),
        ):
            release.current(SHA)

    def test_conflicting_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "lock"
            with (
                release.exclusive(lock),
                self.assertRaises(BlockingIOError),
                release.exclusive(lock),
            ):
                pass

    def test_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "dist"
            archive = root / "frontend.tgz"
            (root / "revision").write_text(SHA)
            for name in ("../escape", "assets/index.js"):
                with tarfile.open(archive, "w:gz") as f:
                    for path, body in [
                        ("index.html", b'<script src="/assets/index.js"></script>'),
                        (name, b"hello"),
                    ]:
                        info = tarfile.TarInfo(path)
                        info.size = len(body)
                        f.addfile(info, io.BytesIO(body))
                (root / "frontend.sha256").write_text(
                    hashlib.sha256(archive.read_bytes()).hexdigest() + "  frontend.tgz"
                )
                if name.startswith(".."):
                    with self.assertRaisesRegex(ValueError, "unsafe"):
                        ci.unpack(root, SHA, dest)
                else:
                    self.assertEqual(
                        ci.unpack(root, SHA, dest), ci.unpack(root, SHA, dest)
                    )
            (root / "frontend.sha256").write_text("bad")
            with self.assertRaisesRegex(ValueError, "digest"):
                ci.unpack(root, SHA, dest)
            with self.assertRaisesRegex(ValueError, "revision"):
                ci.unpack(root, "b" * 40, dest)
            release.save(root / "record.json", {"ok": True})
            self.assertTrue(json.loads((root / "record.json").read_bytes())["ok"])


if __name__ == "__main__":
    unittest.main()
