import unittest

from verify_queues import missing_queues, verify_production


class QueueCoverageTest(unittest.TestCase):
    def test_checks_union_of_responding_consumers(self):
        required = ["integration", "notifications", "ai-keyword"]
        replies = {"business": [{"name": "integration"}]}
        self.assertEqual(
            missing_queues(required, replies), ["ai-keyword", "notifications"]
        )
        replies["specialist"] = [{"name": "ai-keyword"}, {"name": "notifications"}]
        self.assertEqual(missing_queues(required, replies), [])
        self.assertEqual(missing_queues(required, {}), sorted(required))

    def test_production_rejects_stale_nodes_misrouting_and_wrong_capacity(self):
        nodes = ["general", "sync", "control"]
        queues = ["notifications", "integration-sync", "integration-control"]
        replies = {n: [{"name": q}] for n, q in zip(nodes, queues, strict=True)}
        stats = {
            n: {"pool": {"max-concurrency": c, "processes": list(range(c))}}
            for n, c in zip(nodes, [1, 3, 1], strict=True)
        }
        verify_production(nodes, queues, replies, stats)
        for invalid in (
            replies | {"old": []},
            replies | {"general": replies["sync"]},
            replies | {"sync": replies["control"], "control": replies["sync"]},
        ):
            with self.assertRaises(SystemExit):
                verify_production(nodes, queues, invalid, stats)
        stats["sync"]["pool"]["processes"].pop()
        with self.assertRaises(SystemExit):
            verify_production(nodes, queues, replies, stats)


if __name__ == "__main__":
    unittest.main()
