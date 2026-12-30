import importlib
import unittest
from datetime import datetime, timezone

import backport_common
import discover


def commit(sha):
    return {"sha": sha, "subject": f"subject {sha}", "author": "a", "date": "2026-12-01T00:00:00Z"}


def info(milestone, pr_number=1):
    return {"pr_number": pr_number, "milestone": milestone}


class StableBranchesTest(unittest.TestCase):
    def test_pick_source(self):
        branches = ["branch_12x", "branch_11x", "branch_9x"]
        self.assertEqual(["main", "branch_12x", "branch_11x"],
                         [backport_common.pick_source(b, branches) for b in branches])


class CiStatusTest(unittest.TestCase):
    def test_missing_job_leaves_no_mark(self):
        def jobs(ignored):
            return [{"frontier_sha": "a", "ignored": False}, {"error": "404", "ignored": ignored}]
        oldest_frontier = importlib.import_module("ci-status").oldest_frontier
        self.assertEqual([None, "a", None], [
            oldest_frontier(jobs(False)), oldest_frontier(jobs(True)), oldest_frontier([])])


class ClassifyTest(unittest.TestCase):
    def test_buckets(self):
        gh_info = {
            "pick": info("10.x"), "older-branch": info("9.x"), "red": info("10.x"),
            "main-only": info("11.x"), "bare": info(None), "direct": info(None, None),
            "by-subject": info("10.x"), "by-trailer": info("10.x"),
        }
        commits = [commit(sha) for sha in [*gh_info, "lost"]]
        result = discover.classify(
            commits, gh_info, {"subject by-subject"}, {"by-trailer"}, 10, None,
            lambda sha: sha != "red", datetime(2026, 12, 8, tzinfo=timezone.utc))
        self.assertEqual(
            {"cherry_pick": ["pick", "older-branch"], "pending_ci": ["red"], "needs_source": [],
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


def entry(sha, subject, pr_number=1):
    return {"sha": sha, "subject": subject, "pr_number": pr_number}


class AuditTest(unittest.TestCase):
    def test_reverted(self):
        entries = [
            entry("3333333", "was reverted"), entry("4444444", 'Revert "was reverted"'),
            entry("5555555", 'Revert "on target"'), entry("6666666", "reverted by sha"),
            entry("8888888", "relanded"), entry("9999999", "fine"),
        ]
        log = [("8888888", "relanded", ""), ("2222222", 'Revert "relanded"', ""),
               ("7777777", "undo", "This reverts commit 6666666."),
               ("4444444", 'Revert "was reverted"', "")]
        keep, reverted = discover.split_reverted(entries, {"on target"}, set(), log)
        self.assertEqual(
            (["5555555", "8888888", "9999999"],
             {"3333333": "4444444", "4444444": "was reverted", "6666666": "7777777"}),
            ([e["sha"] for e in keep],
             {e["sha"]: e["by"]["sha"] if "by" in e else e["reverts"] for e in reverted}))

    def test_suspects(self):
        trailer = f"(cherry picked from commit {'a' * 40})"
        hits = {
            "landed": [("t1", "retitled (#50)", "")],
            "names-it": [("t2", "port of #1 (#7)", "")],
            "has-trailer": [("t3", "another part of the issue", trailer)],
            "other-pr": [("t4", "another part (#7)", ""), ("t5", "tidy (follow-up to #7)", "")],
        }
        keep, suspects = discover.split_suspects(
            [entry(sha, sha) for sha in hits], lambda e: hits[e["sha"]], {1, 7})
        self.assertEqual((["has-trailer", "other-pr"], ["landed", "names-it"]),
                         ([e["sha"] for e in keep], [e["sha"] for e in suspects]))


class RenderTest(unittest.TestCase):
    def test_resolved_plan(self):
        def full(sha, subject, pr_number, **more):
            return {**entry(sha * 8, subject, pr_number), "milestone": "10.x", "age_days": 40,
                    "settled_days": 7, **more}
        data = {
            "target": "branch_10x", "source": "main", "weeks": 6, "escalation_prs": {},
            "ci_status": {"high_water_mark": None, "jobs": [
                {"name": "Solr-Test-10.x", "error": "HTTP Error 404: Not Found", "ignored": False},
                {"name": "broken", "error": "ignored anyway", "ignored": True}]},
            **{bucket: [] for bucket in (*discover.BUCKETS, "already_on_target")},
            "unpushed": [{"sha": "7" * 8, "subject": "picked (#12)", "source_sha": "8" * 8},
                         {"sha": "9" * 8, "subject": "local fix", "source_sha": None}],
            "pending_ci": [full("5", "new (#11)", 11, age_days=0)],
            "blocked": [full("b", "waits (#2)", 2, blocked_by=[3])],
            "undecided": [full("a", "where to (#10)", 10, milestone=None)],
            "manual": [full("c", "direct", None), full("0", "old direct", None, settled_days=8)],
            "reverted": [full("d", "oops (#4)", 4, by={"sha": "e" * 8, "subject": 'Revert "oops (#4)" (#5)'})],
            "cherry_pick": [full("f", "later (#6)", 6, order=2)],
            "suspects": [
                full("1", "SOLR-1: new (#7)", 7, order=1, matches=[{"sha": "2" * 8, "subject": "old (#8)"}]),
                full("3", "same (#9)", 9, order=0, matches=[{"sha": "4" * 8, "subject": "direct port"}])],
        }
        discover.resolve(data, ["1111"])
        pr, sha = discover.pr_link, discover.sha_link
        self.assertEqual(f"""## Plan for branch_10x

### Needs a milestone

[All such PRs](https://github.com/apache/solr/pulls?q=is:pr+is:merged+base:main+no:milestone)

| Hash | Commit | Milestone | Age |
|---|---|---|---|
| {sha("a" * 8)} | where to ({pr(10)}) | - | 40d (**leaves the window in 2d**) |

### No PR: not handled by this skill (last 7 days)

| Hash | Commit | Milestone | Age |
|---|---|---|---|
| {sha("c" * 8)} | direct | 10.x | 40d |

### Blocked by another PR

| Hash | Commit | Milestone | Age | Blocked by |
|---|---|---|---|---|
| {sha("b" * 8)} | waits ({pr(2)}) | 10.x | 40d | {pr(3)} |

### Next run: CI hasn't passed on main yet

**No CI result from `Solr-Test-10.x` (HTTP Error 404: Not Found)**, so all of these wait.

| Hash | Commit | Milestone | Age |
|---|---|---|---|
| {sha("5" * 8)} | new ({pr(11)}) | 10.x | 0d |

### Already on branch_10x (last 7 days)

- {pr(9)} ({sha("3" * 8)}) landed as {sha("4" * 8)}: same ({pr(9)})

### Reverted on main (last 7 days)

- {pr(4)} ({sha("d" * 8)}) reverted by {pr(5)} ({sha("e" * 8)}): oops ({pr(4)})

### Picked earlier, not pushed yet (2)

- {sha("8" * 8)} picked ({pr(12)})
- `99999999` (local only) local fix

### Backporting now (2)

| Hash | Commit | Milestone | Age |
|---|---|---|---|
| {sha("1" * 8)} | [SOLR-1](https://issues.apache.org/jira/browse/SOLR-1): new ({pr(7)}) | 10.x | 40d |
| {sha("f" * 8)} | later ({pr(6)}) | 10.x | 40d |

Checked, and not on branch_10x yet despite a shared issue or PR number: {pr(7)} ({sha("1" * 8)}) differs from {pr(8)} ({sha("2" * 8)}).""",
                         discover.render(data))


if __name__ == "__main__":
    unittest.main()
