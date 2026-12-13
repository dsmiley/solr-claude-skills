---
name: solr-flaky-test
description: End-to-end investigation of a flaky or failing Solr test - first check whether it's already reported or recently fixed (JIRA, GitHub PRs, recent commits), and stop there on a hit; otherwise analyze its CI history and point to reproduction docs. Use when the user names a failing/flaky test, pastes a test repro line ("Reproduce with: gradlew ... --tests ... -Ptests.seed=..."), or a CI log excerpt with a test failure, and asks whether it's flaky, known, or worth looking into.
---

# Solr flaky-test investigation

Three phases. Phase 2 is a gate: a hit stops the investigation.

## 1. Identify the test

Input may be a class name, an FQCN, `Class.method`, a repro line, or a CI log excerpt.
Pull out:
- the **simple class name**, which is what every search below matches on
- the method, if one is given
- the seed (`-Ptests.seed=...`), if one is given; carry it into phase 4
- the job/branch, when it comes from a CI log

A Jenkins build reference means finding the failed tests first:
`solr-test-history-develocity` → `failures`. More than one failed test means taking each
through phases 2–3, and saying whether the failures look environmental (many unrelated suites
failing in one build) before doing so.

## 2. Already reported or recently fixed?

From the Solr checkout:
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/solr-flaky-test/scripts/known-reports.py <Class> [--days 30]
```
It searches by simple class name:
- **JIRA:** unresolved issues of any age, plus issues resolved in the last 30 days
- **GitHub PRs** in apache/solr: open ones, plus ones closed or merged in the last 30 days
- **Commits** on `<apache remote>/main` that touched the test file in the last 30 days. The
  commit search is only as fresh as the last `git fetch`.

It sets `"hit": true` when the class name is in a JIRA summary or PR title, or when a
non-bulk commit touched the test. Matches that are only in a body or comment are listed as
mentions and don't count as hits. Neither do bulk commits (more than 20 files changed).

**On a hit: stop.** Report the hits with links, status, and the resolved/closed/commit date.
A recent fix counts as a hit even though it's resolved. It may already fix the flake (and the
CI data predates it), or it may have caused the problem. Then wait for the user's
instructions. List mentions briefly; skim any whose title suggests the same failure.

Report a source that errored (e.g. `gh` not authenticated) and continue with the others.

## 3. CI history

Use both data-source skills:
- `solr-test-history-develocity`: per-method pass/failed/flaky counts over 28 days, split by
  branch with the `tag:Test-<branch>` filter, plus problem build-scan links
- `solr-test-history-fucit`: the 7-day rate, whether the test is in the "suspicious" (newly
  flaky) report, the long-term trend from the weekly archives, and the failing builds' logs
  for stack traces

Give a verdict with its evidence:
- **regression**: it started recently. Name the onset date and the candidate commits around it.
- **chronic flake**: steady low rate over months
- **rare/one-off**: about one failure, or environmental. Identical failure counts across
  unrelated suites, or `classMethod` timeouts, point to a sick build machine.

Note which branches fail, and whether failures cluster on one Jenkins server or node.

## 4. Reproduction pointers

Don't reproduce unless asked. Point to the docs in the Solr checkout, and give the commands
filled in with the seed and test from phase 1:
- `dev-docs/gradle-help/tests.txt`: reusing a seed (`-Ptests.seed`), repeating a test
  (`-Ptests.iters`), running many independent copies (`beast -Ptests.dups=N`)
- `dev-docs/writing-tests.adoc`: randomization, and waiting for a condition rather than sleeping.
  These are the usual causes of a flaky test, and the conventions for a fix.
- Test output: `solr/<module>/build/test-results/test/outputs/OUTPUT-<FQCN>.txt`
