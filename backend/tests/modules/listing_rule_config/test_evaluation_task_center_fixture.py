"""Test V3 task-center routing and fixture scope without a database."""

from types import SimpleNamespace
from unittest import TestCase, main
from uuid import UUID

from app.modules.listing_rule_config.evaluation_cycle import (
    fixture_scope,
    plan_has_blocker,
    use_fixture_task,
)
from app.modules.listing_rule_config.evaluation_publication import (
    PublicationPlan,
    is_local_test_bind,
)


def bind(
    database="listing_evaluation_test_123", host="localhost", backend="postgresql", query=None
):
    return SimpleNamespace(
        url=SimpleNamespace(
            database=database, host=host, get_backend_name=lambda: backend, query=query or {}
        )
    )


class FixtureTaskTests(TestCase):
    def test_fixture_bind(self):
        self.assertTrue(is_local_test_bind(bind()))
        self.assertFalse(is_local_test_bind(bind("szzsbj_app")))
        self.assertFalse(is_local_test_bind(bind(host="remote")))
        self.assertFalse(is_local_test_bind(bind(backend="sqlite")))
        self.assertFalse(is_local_test_bind(bind(query={"host": "remote"})))
        self.assertFalse(is_local_test_bind(object()))

    def test_route_only_local_fixture(self):
        self.assertTrue(use_fixture_task(bind(), local_environment=True))
        self.assertFalse(use_fixture_task(bind(), local_environment=False))
        self.assertFalse(use_fixture_task(bind("szzsbj_app"), local_environment=True))

    def test_scope(self):
        ids, refs = fixture_scope([(UUID(int=2), "b"), (UUID(int=1), "a"), (UUID(int=3), "a")])
        self.assertEqual(ids, (UUID(int=1), UUID(int=2), UUID(int=3)))
        self.assertEqual(refs, frozenset({"a", "b"}))

    def test_full_fixture_not_preview_limit(self):
        ids, refs = fixture_scope([(UUID(int=i), "a") for i in range(1, 62)])
        self.assertEqual(len(ids), 61)
        self.assertEqual(refs, {"a"})

    def test_empty_fixture_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "LISTING_V3_FIXTURE_EMPTY"):
            fixture_scope([])

    def test_duplicate_fixture_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "LISTING_V3_FIXTURE_SCOPE_INVALID"):
            fixture_scope([(UUID(int=1), "a"), (UUID(int=1), "b")])

    def test_invalid_account_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "LISTING_V3_FIXTURE_SCOPE_INVALID"):
            fixture_scope([(UUID(int=1), "")])

    def test_excluded_noop_not_blocked(self):
        self.assertFalse(
            plan_has_blocker(PublicationPlan("已归档", False, None, "keep", "NON_RATED_STAGE"))
        )
        self.assertFalse(
            plan_has_blocker(PublicationPlan("断货期", True, None, "clear", "NON_RATED_STAGE"))
        )

    def test_published_not_blocked(self):
        self.assertFalse(
            plan_has_blocker(
                PublicationPlan("滞销期", True, "E", "publish", "LOW_TURNOVER_NONLOSS")
            )
        )

    def test_grade_pending_even_if_stage_writes(self):
        self.assertTrue(
            plan_has_blocker(
                PublicationPlan("稳定期", True, None, "clear", "INCOMPATIBLE_PREVIOUS_GRADE")
            )
        )
        self.assertTrue(
            plan_has_blocker(
                PublicationPlan("稳定期", True, "B", "keep", "GRADE_PENDING_OR_STAGE_MISMATCH")
            )
        )

    def test_unknown_stage_blocked(self):
        self.assertTrue(
            plan_has_blocker(PublicationPlan(None, False, None, "keep", "STAGE_UNVERIFIED"))
        )

    def test_unrecognized_reason_fail_closed(self):
        self.assertTrue(
            plan_has_blocker(PublicationPlan("稳定期", False, "A", "keep", "UNKNOWN_REASON"))
        )


if __name__ == "__main__":
    main()
