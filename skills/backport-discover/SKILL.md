---
name: backport-discover
description: Report-only backport status for Apache Solr -- what /backport would do now to a stable branch, plus what is waiting on a decision, CI or a milestone, or needs a manual backport. Changes nothing. Use when the user wants to see what's ready to backport or check backport status.
user_invocable: true
argument-hint: "[--target <branch>] [--ignore-ci-jobs <names>]"
---

# backport-discover

Follow steps T1-T4 of the `backport` skill
(`${CLAUDE_PLUGIN_ROOT}/skills/backport/SKILL.md`), with these differences:

- Change nothing: no PR, label, comment or branch changes, including those for
  "Existing escalation PRs". List every one awaiting a decision, with link and age.
- Pass `--report` to `discover.py` each time, and stop after printing the plan.
