"""Only a disposable Git repository and a recording hook are used."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from backup_scope import upgrade_risk
from release_tier import git, plan

GATE = Path(__file__).resolve().with_name("backup-if-needed.sh")


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@localhost")
        git("commit", "--allow-empty", "-qm", "base")
        self.base = git("rev-parse", "HEAD")
        self.hook = Path.cwd() / "hook"
        self.hook.write_text('#!/bin/sh\ncat >> calls\nexit "${HOOK_EXIT:-0}"\n')
        self.hook.chmod(0o700)

    def commit(self, path, contents):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(contents)
        git("add", path)
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    def migration(self, name, body):
        return self.commit(
            "backend/alembic/versions/" + name + ".py",
            "def upgrade():\n    "
            + body
            + "\n\ndef downgrade():\n    op.drop_table('demo')\n",
        )

    def gate(self, target, expected, *args, **env):
        result = subprocess.run(
            ["bash", str(GATE), self.base, self.base, target, *args],
            env={**os.environ, "DB_BACKUP_HOOK": str(self.hook), **env},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def test_no_backup_for_normal_releases_or_additions(self):
        for path in (
            "frontend/src/page.tsx",
            "backend/app/modules/demo/api.py",
            "backend/app/integrations/walmart/registry.py",
        ):
            self.gate(self.commit(path, "demo"), 0)
        self.migration(
            "table", "op.create_table('demo', sa.Column('id', sa.Integer()))"
        )
        self.migration(
            "column", "op.add_column('demo', sa.Column('name', sa.String(20)))"
        )
        target = self.migration(
            "index",
            "with op.get_context().autocommit_block():\n        op.create_index('ix','demo',['id'])",
        )
        self.assertIn("EXTRA_DB_BACKUP=SKIPPED", self.gate(target, 0))
        self.assertTrue(plan(self.base, self.base, target)["migration_review"])
        self.assertFalse(Path("calls").exists())

    def test_destructive_mixed_release_requires_successful_hook(self):
        self.migration("add", "op.add_column('demo', sa.Column('name', sa.String()))")
        self.migration("drop", "op.drop_column('demo', 'old')")
        target = self.commit("backend/app/integrations/walmart/registry.py", "demo")
        self.gate(target, 1, DB_BACKUP_HOOK="")
        self.gate(target, 7, HOOK_EXIT="7")
        self.assertIn("EXTRA_DB_BACKUP=VERIFIED", self.gate(target, 0))
        self.assertIn("drop.py", Path("calls").read_text())

    def test_manual_overwrite_and_unknown_sql(self):
        self.gate(self.base, 0, "--data-change", "additive")
        self.assertFalse(Path("calls").exists())
        self.gate(self.base, 0, "--data-change", "destructive")
        previous = Path("calls").read_text()
        self.assertIn("declared destructive", previous)
        target = self.migration("dynamic", "op.execute(statement)")
        self.gate(target, 2)
        changed = self.migration("dynamic", "op.create_table('demo')")
        self.assertEqual(plan(target, target, changed)["extra_db_backup"], "review")
        self.assertEqual(Path("calls").read_text(), previous)

    def test_local_helpers_and_trigger_declarations(self):
        source = """from sqlalchemy.dialects.postgresql import JSONB
def columns():
    return [sa.Column("payload", JSONB())]
def upgrade():
    op.create_table("demo", *columns())
def downgrade():
    op.drop_table("demo")
"""
        self.assertEqual(upgrade_risk(source), "additive")
        self.assertEqual(
            upgrade_risk(
                source.replace("return [", 'op.drop_table("old")\n    return [')
            ),
            "destructive",
        )
        self.assertEqual(
            upgrade_risk("""def upgrade():
    op.execute("CREATE TRIGGER protect BEFORE UPDATE OR DELETE OR TRUNCATE ON demo")
"""),
            "review",
        )
        target = self.migration(
            "mixed", "op.drop_table('demo')\n    op.execute(statement)"
        )
        self.gate(target, 2)
        self.assertFalse(Path("calls").exists())

    def test_destructive_operations(self):
        for body in (
            "op.drop_table('demo')",
            "op.alter_column('t', 'a', type_=sa.String())",
            "op.execute('TRUNCATE demo')",
            "op.execute(sa.text('DELETE FROM demo'))",
            "op.execute('UPDATE demo SET x = 0')",
        ):
            with self.subTest(body=body):
                self.assertEqual(
                    upgrade_risk("def upgrade():\n    " + body), "destructive"
                )


if __name__ == "__main__":
    unittest.main()
