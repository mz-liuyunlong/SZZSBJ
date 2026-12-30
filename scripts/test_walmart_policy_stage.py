"""Offline release exercises. No store, Redis or systemd access."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import walmart_policy_stage as stage

STOPPED = (
    "LoadState=loaded\nActiveState=inactive\nSubState=dead\nMainPID=0\nControlPID=0"
)


class StageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        source = root / "source"
        backend = source / "backend"
        (backend / stage.MODULE).mkdir(parents=True)
        (backend / stage.CLI).parent.mkdir()
        for name in (
            stage.CLI,
            stage.MODULE / "auto_approval.py",
            stage.MODULE / "policy_sync.py",
        ):
            (backend / name).write_text("# fixture\n")
        self.owner = root / "owner"
        shutil.copytree(backend, self.owner)

        def git(*args):
            return subprocess.check_output(
                ["git", *args], text=True, cwd=source
            ).strip()

        git("init", "-q")
        git("add", ".")
        git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        self.target = git("rev-parse", "HEAD")
        self.release = root / self.target / "source"
        self.release.parent.mkdir()
        source.rename(self.release)
        self.rules = root / "rules.json"
        self.stores = {f"HK{i:04d}": {} for i in range(8)}
        self.rules.write_text(json.dumps({"schema": 2, "stores": self.stores}))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "RELEASE_ROOT": str(root),
                    "OWNER_BACKEND": str(self.owner),
                    "OWNER_RULES": str(self.rules),
                    "PINNED_DIGEST": "a" * 64,
                    stage.PUBLISHER: "fixture-only",
                    stage.PUBLIC_KEYS: "{}",
                },
                clear=True,
            )
        )
        self.invocations = []
        self.states = {}
        self.responses = []
        original = stage.output

        def fake(args, **options):
            if args[0] == "git":
                return original(args, **options)
            if args[0] == "systemctl":
                return self.states.get(args[2], STOPPED)
            self.assertEqual(options["cwd"], self.release / "backend")
            env = options["env"]
            self.assertEqual(env["SZZSBJ_WALMART_FILE_STAGE_APPROVED"], "1")
            self.assertNotIn("SZZSBJ_WALMART_FILE_STAGE_REDIS_URL", env)
            if "-c" in args:
                self.assertEqual(set(env), {*stage.TOOLS, stage.FILE_STAGE})
                self.assertIn("reviewed_registry", args[-1])
                return "b" * 16
            self.assertIn("--release", args)
            self.assertEqual(args[-1], self.target)
            self.assertNotIn("--bootstrap-manifests", args)
            self.assertNotIn("fixture-only", args)
            self.invocations.append(args[-3])
            reply = self.responses.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return json.dumps(reply)

        self.enterContext(patch.object(stage, "output", fake))

    def receipt(self, status, **changes):
        return {
            "release": self.target,
            "previous_release": self.target,
            "status": status,
            "changed": {},
            "registry": "b" * 16,
            "operations": 228,
            "stores": 8,
            **changes,
        }

    def execute(self, action, success=False):
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["stage", action, self.target]),
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            self.assertEqual(stage.main(), 0 if success else 1)
        result = output.getvalue()
        self.assertNotIn("fixture-only", result)
        self.assertEqual(
            "RELEASE_POLICY_STAGE=SUCCESS" in result, success and action != "preview"
        )
        return result

    def test_wrong_registry_stops_before_sync(self):
        self.responses = [self.receipt("PREVIEW", registry="a" * 16)]
        self.assertIn("FILE_STAGE_REGISTRY_MISMATCH", self.execute("apply"))
        self.assertEqual(self.invocations, ["--preview-deployment"])

    def test_no_data_plane_credentials_or_environment_override(self):
        for key in ("SZZSBJ_WALMART_FILE_STAGE_REDIS_URL", stage.FILE_STAGE):
            with patch.dict(os.environ, {key: "0"}):
                self.assertIn("PUBLISHER_ENV_NOT_ISOLATED", self.execute("preview"))
        self.assertEqual(self.invocations, [])

    def test_preview_only(self):
        self.responses = [self.receipt("PREVIEW", changed=self.stores)]
        self.assertIn("RELEASE_POLICY_PREFLIGHT=PASS", self.execute("preview", True))
        self.assertEqual(self.invocations, ["--preview-deployment"])

    def test_apply_and_read_back_all_outcomes(self):
        for status in ("PUBLISHED", "CHECKPOINTED", "UNCHANGED"):
            with self.subTest(status=status):
                changes = self.stores if status == "PUBLISHED" else {}
                self.responses = [
                    self.receipt(
                        "UNCHANGED" if status == "UNCHANGED" else "PREVIEW",
                        changed=changes,
                    ),
                    self.receipt(status, changed=changes),
                    self.receipt("UNCHANGED"),
                ]
                self.execute("apply", True)
                self.assertEqual(
                    self.invocations[-3:],
                    [
                        "--preview-deployment",
                        "--sync-deployment",
                        "--preview-deployment",
                    ],
                )

    def test_cannot_verify_pending_changes(self):
        self.responses = [self.receipt("PREVIEW"), self.receipt("UNCHANGED")]
        self.execute("verify")
        self.execute("verify", True)
        self.assertEqual(self.invocations, ["--preview-deployment"] * 2)

    def test_post_write_failure_and_lost_reply(self):
        for reply in [
            self.receipt("PREVIEW"),
            self.receipt("UNCHANGED", registry="a" * 16),
            subprocess.CalledProcessError(2, "fixture-only"),
        ]:
            self.responses = [
                self.receipt("PREVIEW"),
                self.receipt("CHECKPOINTED"),
                reply,
            ]
            self.execute("apply")

    def test_empty_stores(self):
        self.stores.clear()
        self.rules.write_text(json.dumps({"schema": 2, "stores": self.stores}))
        self.execute("apply")
        self.assertEqual(self.invocations, [])

    def test_owner_outdated(self):
        (self.owner / stage.CLI).write_text("old")
        self.assertIn("OWNER_UPDATE_REQUIRED", self.execute("apply"))
        self.assertEqual(self.invocations, [])

    def test_dirty_release(self):
        (self.release / "unexpected").touch()
        self.assertIn("DIRTY_RELEASE", self.execute("apply"))
        self.assertEqual(self.invocations, [])

    def test_live_and_unknown_units(self):
        for unit in stage.UNITS:
            for state in (
                "",
                STOPPED.replace("inactive", "active"),
                STOPPED.replace("loaded", "not-found"),
            ):
                self.states = {unit + ".service": state}
                self.responses = [self.receipt("PREVIEW")]
                self.execute("apply")
        self.assertNotIn("--sync-deployment", self.invocations)

    def test_invalid_receipts_and_wrong_identity(self):
        for change in (
            {"stores": 7},
            {"release": "0" * 40},
            {"changed": {"UNKNOWN": {}}},
            {"operations": 0},
        ):
            self.responses = [self.receipt("PREVIEW", **change)]
            self.execute("apply")
        os.environ["SZZSBJ_WALMART_AUTO_OWNER_REDIS_URL"] = "fixture-only"
        self.assertIn("PUBLISHER_ENV_NOT_ISOLATED", self.execute("apply"))
        self.assertNotIn("--sync-deployment", self.invocations)


if __name__ == "__main__":
    unittest.main()
