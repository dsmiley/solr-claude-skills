import unittest
from datetime import datetime, timezone

import escalations

SHA = "a" * 40


def pr(number, sha, state="OPEN", *labels, target="branch_10x"):
    return {"number": number, "url": f"u{number}", "state": state,
            "headRefName": f"backport/{target}/{number}-{sha}",
            "createdAt": "2026-12-01T00:00:00Z",
            "labels": [{"name": name} for name in labels]}


class ClassifyTest(unittest.TestCase):
    def test_buckets(self):
        prs = [
            pr(1, "1111111", "OPEN", "bp:needs-input"),
            pr(2, "2222222", "OPEN", "bp:approved"),
            pr(3, "3333333", "CLOSED", "bp:declined"),
            pr(4, "4444444", "CLOSED"),
            pr(5, SHA[:12], "OPEN", "bp:approved"),
            pr(6, SHA[:12], "CLOSED", "bp:merged"),
            pr(7, "7777777", target="branch_9x"),
        ]
        result = escalations.classify(prs, "branch_10x", [SHA], [], datetime(2026, 12, 8, tzinfo=timezone.utc))
        self.assertEqual(7, result["awaiting"][0]["age_days"])
        self.assertEqual(
            {"awaiting": [1], "changes": [], "approved": [2], "declined": [3], "reopen": [4], "done": [5]},
            {bucket: [e["number"] for e in entries] for bucket, entries in result.items()})


def reviewed(*reviews, committed="2026-12-02T00:00:00Z"):
    """Each review is (login, state, day of December)."""
    return {"author": {"login": "op"},
            "commits": [{"committedDate": committed}],
            "reviews": [{"author": {"login": login}, "state": state,
                         "submittedAt": f"2026-12-{day:02}T00:00:00Z"}
                        for login, state, day in reviews]}


class ReviewDecisionTest(unittest.TestCase):
    def test_decisions(self):
        cases = [
            reviewed(("merger", "APPROVED", 3), ("merger", "COMMENTED", 4)),
            reviewed(("merger", "APPROVED", 3), ("other", "CHANGES_REQUESTED", 4)),
            reviewed(("merger", "COMMENTED", 3)),
            reviewed(("merger", "COMMENTED", 3), committed="2026-12-05T00:00:00Z"),
            reviewed(("stranger", "APPROVED", 3), ("op", "COMMENTED", 3)),
        ]
        self.assertEqual(["approved", "declined", "changes", None, None],
                         [escalations.review_decision(case, ["merger", "other", "op"]) for case in cases])


if __name__ == "__main__":
    unittest.main()
