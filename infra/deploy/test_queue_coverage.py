import unittest

from verify_queues import missing_queues


class QueueCoverageTest(unittest.TestCase):
    def test_checks_union_of_responding_consumers(self):
        required = ["integration", "notifications", "ai-keyword"]
        replies = {"business": [{"name": "integration"}]}
        self.assertEqual(missing_queues(required, replies), ["ai-keyword", "notifications"])
        replies["specialist"] = [{"name": "ai-keyword"}, {"name": "notifications"}]
        self.assertEqual(missing_queues(required, replies), [])
        self.assertEqual(missing_queues(required, {}), sorted(required))


if __name__ == "__main__":
    unittest.main()
