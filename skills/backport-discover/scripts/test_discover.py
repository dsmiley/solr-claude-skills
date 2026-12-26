import unittest
from datetime import datetime, timezone

import discover


def commit(sha):
    return {"sha": sha, "subject": f"subject {sha}", "author": "a", "date": "2026-12-01T00:00:00Z"}


def info(milestone, pr_number=1):
    return {"pr_number": pr_number, "milestone": milestone}


class ClassifyTest(unittest.TestCase):
    def test_buckets(self):
        gh_info = {
            "pick": info("10.x"), "older-line": info("9.x"), "red": info("10.x"),
            "main-only": info("11.x"), "bare": info(None), "direct": info(None, None),
            "by-subject": info("10.x"), "by-trailer": info("10.x"),
        }
        commits = [commit(sha) for sha in [*gh_info, "lost"]]
        result = discover.classify(
            commits, gh_info, {"subject by-subject"}, {"by-trailer"}, 10, None,
            lambda sha: sha != "red", datetime(2026, 12, 8, tzinfo=timezone.utc))
        self.assertEqual(
            {"cherry_pick": ["pick", "older-line"], "pending_ci": ["red"], "needs_10x_backport": [],
             "undecided": ["bare"], "manual": ["direct"], "errored": ["lost"], "blocked": []},
            {bucket: [e["sha"] for e in entries] for bucket, entries in result.items()})


def comment(body, association="MEMBER"):
    return {"body": body, "authorAssociation": association}


class BlockedTest(unittest.TestCase):
    def test_blockers(self):
        cases = [
            [comment("<!-- bp-blocked branch_10x #1 #2 -->")],
            [comment("This is blocked by #3 and #4."), comment("blocked by #9", "NONE")],
            [comment("<!-- bp-blocked branch_9x #1 -->")],
            [comment("no reason given")],
        ]
        self.assertEqual([[1, 2], [3, 4], None, []],
                         [discover.blockers(case, "branch_10x") for case in cases])

    def test_classify(self):
        gh_info = {sha: info("10.x") for sha in ("waiting", "unnamed", "freed")}
        result = discover.classify(
            [commit(sha) for sha in gh_info], gh_info, set(), set(), 10, None, lambda sha: True,
            datetime(2026, 12, 8, tzinfo=timezone.utc),
            {"waiting": [5], "unnamed": None, "freed": []})
        self.assertEqual(
            ([("waiting", [5]), ("unnamed", [])], [("freed", True)]),
            ([(e["sha"], e["blocked_by"]) for e in result["blocked"]],
             [(e["sha"], e["unblocked"]) for e in result["cherry_pick"]]))


if __name__ == "__main__":
    unittest.main()
