"""Isolated Linux tests. No Docker, real site or account required."""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from contextlib import ExitStack
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

import frontend_release
from frontend_release import activate, check_http, digest, release_locks
from release_tier import git, plan


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.live = Path("live")
        self.history = Path("archive")
        self.build(self.live, "A")
        self.build(Path("next"), "B")

    def build(self, root, name):
        (root / "assets").mkdir(parents=True)
        (root / "assets" / (name + ".js")).write_text(name)
        (root / "index.html").write_text(f'<script src="/assets/{name}.js"></script>')

    def publish(self, verify, guard=lambda: None):
        activate(
            self.live,
            self.history,
            "A",
            "B",
            Path("next"),
            digest(Path("next")),
            verify,
            guard,
        )

    def test_http_switch_and_rollback(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(Quiet, directory=str(self.live.absolute()))
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = "http://127.0.0.1:" + str(server.server_port)
        seen, failures = set(), []
        stop = threading.Event()
        started, switched = threading.Event(), threading.Event()

        def reader():
            while not stop.is_set():
                try:
                    with urlopen(origin, timeout=3) as response:
                        path = response.read().decode().split('"')[1]
                    with urlopen(origin + path, timeout=3) as response:
                        body = response.read().decode()
                    self.assertEqual(path, f"/assets/{body}.js")
                    seen.add(body)
                    started.set()
                    if body == "B":
                        switched.set()
                except (OSError, AssertionError, IndexError, UnicodeError) as exc:
                    failures.append(exc)
                    return

        thread = threading.Thread(target=reader)
        thread.start()
        try:
            self.assertTrue(started.wait(4))
            verify = partial(check_http, origin)
            self.publish(verify)
            self.assertTrue(switched.wait(4))
            self.assertEqual((self.live / "assets/A.js").read_text(), "A")
            state = json.loads((self.history / "current.json").read_text())
            activate(
                self.live,
                self.history,
                "B",
                "A",
                self.history / state["backup"] / "dist",
                state["previous_digest"],
                verify,
                lambda: None,
            )
            self.assertEqual((self.live / "assets/B.js").read_text(), "B")
            self.assertIn("A.js", (self.live / "index.html").read_text())
        finally:
            stop.set()
            thread.join(8)
        self.assertFalse(thread.is_alive())
        self.assertFalse(failures)
        self.assertEqual(seen, {"A", "B"})

    def test_failed_probe_restores_old_html_and_keeps_both_assets(self):
        def verify(tree):
            if "B.js" in (tree / "index.html").read_text():
                raise RuntimeError("probe failed")

        with self.assertRaisesRegex(RuntimeError, "probe failed"):
            self.publish(verify)
        self.assertIn("A.js", (self.live / "index.html").read_text())
        self.assertEqual((self.live / "assets/B.js").read_text(), "B")
        self.publish(lambda _: None)
        (self.live / "index.html").write_text("drift")
        with self.assertRaisesRegex(ValueError, "drift"):
            self.publish(lambda _: None)

    def test_refusals_leave_live_intact(self):
        before = digest(self.live)
        with self.assertRaisesRegex(ValueError, "receipt"):
            activate(
                self.live, self.history, "A", "B", Path("next"), before, None, None
            )
        with self.assertRaisesRegex(RuntimeError, "main changed"):
            self.publish(lambda _: None, lambda: self.fail_guard())
        Path("next/assets/A.js").write_text("collision")
        with self.assertRaisesRegex(ValueError, "different bytes"):
            self.publish(lambda _: None)
        Path("next/link").symlink_to("index.html")
        with self.assertRaisesRegex(ValueError, "non-regular"):
            self.publish(lambda _: None)
        self.assertEqual(digest(self.live), before)

    def fail_guard(self):
        raise RuntimeError("main changed")

    def test_global_lock_contention(self):
        with ExitStack() as locks, ExitStack() as second:
            release_locks(locks, Path.cwd())
            with self.assertRaises(BlockingIOError):
                release_locks(second, Path.cwd())
        with ExitStack() as next_run:
            release_locks(next_run, Path.cwd())

    def test_missing_asset_fails_before_exchange(self):
        Path("next/assets/B.js").unlink()
        with self.assertRaisesRegex(ValueError, "missing asset"):
            self.publish(lambda _: None)
        self.assertIn("A.js", (self.live / "index.html").read_text())

    def test_real_build_receipt_format(self):
        output = subprocess.check_output(
            [
                "bash",
                "-o",
                "pipefail",
                "-c",
                "find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum --zero -- | sha256sum",
            ],
            cwd=self.live,
            text=True,
        )
        self.assertEqual(digest(self.live), output.split()[0])

    def test_cli_guard_and_rollback(self):
        git("init", "-q", "-b", "main")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@localhost")
        git("remote", "add", "origin", str(Path.cwd()))
        git("commit", "--allow-empty", "-qm", "base")
        base = git("rev-parse", "HEAD")
        dist = Path(base) / "source/frontend/dist"
        dist.parent.mkdir(parents=True)
        self.live.rename(dist)
        Path("frontend/src").mkdir(parents=True)
        Path("frontend/src/page.tsx").write_text("test")
        git("add", "frontend")
        git("commit", "-qm", "ui")
        target = git("rev-parse", "HEAD")
        receipt = target + ":" + digest(Path("next"))
        previous_mask = os.umask(0o022)
        self.addCleanup(os.umask, previous_mask)
        with (
            patch.object(frontend_release, "RELEASE_ROOT", Path.cwd()),
            patch.object(frontend_release, "LOCK_ROOT", Path.cwd()),
            patch.object(frontend_release, "backend_version", return_value=base),
            patch.object(frontend_release, "check_http"),
        ):
            args = [
                "release",
                "publish",
                "--origin",
                "http://127.0.0.1",
                "--current",
                base,
                "--target",
                target,
                "--dist",
                "next",
                "--receipt",
            ]
            with (
                patch("sys.argv", args + [base + ":" + digest(Path("next"))]),
                self.assertRaisesRegex(ValueError, "matching SHA"),
            ):
                frontend_release.main()
            git("commit", "--allow-empty", "-qm", "new head")
            with patch("sys.argv", args + [receipt]):
                with self.assertRaisesRegex(ValueError, "main advanced"):
                    frontend_release.main()
                self.assertIn("A.js", (dist / "index.html").read_text())
                git("branch", "-m", "later")
                git("branch", "main", target)
                frontend_release.main()
            self.assertIn("B.js", (dist / "index.html").read_text())
            with patch(
                "sys.argv",
                [
                    "release",
                    "rollback",
                    "--origin",
                    "http://127.0.0.1",
                    "--current",
                    target,
                    "--target",
                    base,
                ],
            ):
                frontend_release.main()
            self.assertIn("A.js", (dist / "index.html").read_text())

    def test_tiers_and_independent_bases(self):
        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@localhost")

        def commit(*paths):
            for path in paths:
                p = Path(path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(path)
            git("add", "--", *paths)
            git("commit", "-qm", "fixture")
            return git("rev-parse", "HEAD")

        base = commit("docs/first.md")
        docs = commit("docs/more.md")
        ui = commit("frontend/src/page.tsx")
        api = commit("backend/app/modules/demo/api.py")
        db = commit("backend/alembic/versions/change.py")
        gateway = commit("backend/app/integrations/walmart/registry.py")
        mixed = commit("frontend/public/help/page.html")
        unknown = commit("infra/deploy/new.sh")
        self.assertEqual(plan(base, base, docs)["tier"], "none")
        self.assertEqual(plan(base, docs, ui)["tier"], "frontend")
        self.assertEqual(plan(base, ui, api)["tier"], "backend")
        self.assertEqual(plan(api, ui, db)["tier"], "database")
        result = plan(api, gateway, mixed)
        self.assertEqual(result["tier"], "gateway")
        self.assertTrue(result["migration_review"])
        self.assertEqual(plan(base, mixed, unknown)["tier"], "review")
        with self.assertRaises(subprocess.CalledProcessError):
            plan(mixed, mixed, base)


if __name__ == "__main__":
    unittest.main()
