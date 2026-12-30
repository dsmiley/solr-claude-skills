# Backporting one troubled commit

Instructions for the "Backport subagent" of the `backport` skill. You were given one commit that
conflicted, failed to compile or failed a test, with its PR number, the target, the side branch and
the failure. `<upstream>` is the git remote for `apache/solr`. Never switch to `<target>`, push or
post anything.

1. Read the target branch's backport notes, if any (`git ls-files '*backport.md'`), then the three
   checks and "Lockfile conflicts" under "D4. Cherry-pick loop" in `SKILL.md`, next to this file.
2. "Resolve on a side branch" (or fix the failure).
3. Run the tests the commit touches.
4. "Decide".

Return the verdict (`apply`, `escalate`, `already-applied`, or the missing prerequisite), what
differs and why, and the test results. To escalate, also write the two files under "What the
escalation PR says" and return their paths.

## Resolve on a side branch

`<branch>` is `backport/<target>/<origin-PR#>-<sha, 12 chars>` (`local-<sha>` if there is no PR).
`pick.py` has already created it from the local target and left the conflict in the tree.

Make a **best-effort resolution** of every conflict:
- Read each unmerged file and resolve by understanding the intent of both sides.
- Unless trivial (imports only), check that the incoming change would compile and behave here
  without an earlier commit's work. A missing prerequisite is check 3; don't paper over it by
  quietly re-creating the missing feature. When the conflict comes from a main-only structural
  change, adapt the change to the target's structure.
- Handle lockfiles as "Lockfile conflicts" says.

Then, **before committing**, `git add -u`, run `./gradlew --console=plain compileTestJava` and fix
what it finds (porting a test included), so the pick ends up as one complete commit. If a
resolution isn't credible, leave that file's conflict markers in.

Commit with `GIT_EDITOR=: git cherry-pick --continue`. If anything beyond trivial changed (see
"Decide"), instead write the message to a file (the original's, its `(cherry picked from commit <sha>)`
line, what differs and why, a `Generated-by: Claude Code` trailer) and `git commit -F <file>`.
Don't use `--amend`; commit guards reject it.

## Decide

Compare the original with the result: `git range-diff <sha>^! HEAD^!`. The tests the commit
touches must pass.

**Trivial** differences only (nearby-line context, imports, renames, whitespace, Java language
level or similar mechanical API substitutions) -> **apply**.

Anything more: **escalate** if any of these is true, otherwise **apply**, saying what differs in
the commit message.
- shipped behavior differs from the original;
- public API, configuration or defaults differ;
- the adaptation involves a wire or persisted format (javabin, ZooKeeper state, index);
- test coverage is lost: a test or assertion dropped, disabled or weakened;
- new non-test logic had to be written, or part of another commit borrowed;
- it is a security fix.

Also **escalate**, trivial or not, if:
- the touched tests can't be run or can't be made to pass;
- conflict markers remain;
- the commit edits a `major-changes-in-solr-*.adoc` that isn't on the target: the author put the
  note in the wrong version's file. Don't drop the note or move it to another file to get past
  this.

## What the escalation PR says

Write both files to the scratchpad. No `@`-mentions anywhere.

**The PR body** holds facts and instructions. `<mergedBy login>` comes from
`gh pr view <N> --repo apache/solr --json mergedBy`. If conflict markers remain, say so in the
**Question**.

```
🤖 backport-bot: this backport to `<target>` needs your decision.

- **Original PR:** https://github.com/apache/solr/pull/<N>
- **Source commit:** https://github.com/apache/solr/commit/<sha>
- **Commit:** <first line of the commit message>

## For the reviewer

Any Solr committer may decide. The original PR was merged by `<mergedBy login>`.

**Question:** <one specific question>

Answer by submitting a review ("Files changed" tab, "Review changes"):
- **Approve** -- backport it. Any comments you include are applied first.
- **Comment** -- make the changes you describe; you'll be asked again.
- **Request changes** -- do **not** backport it (or you'll do it yourself).

You may also commit to this branch, if you have write access to this fork.

This PR stays a draft. Please don't merge it: once approved, the commit lands with the next batch of
backports, and this PR is then closed.

**AI recommendation:** <approve / change / decline>, <confidence>. Analysis is in the review below.

<!-- bp-meta {"hash": "<sha>", "class": "escalated", "reason": "<short>"} -->

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

**The analysis** goes in `review.json`, posted as a review of the PR: `{"event": "COMMENT", "body": ..., "comments": [...]}`.
- `body`: starts with `🤖 backport-bot:`; which "Decide" rule made it escalate; behavior differences from the original; risks and what
  to check closely; missing prerequisite if any; compile and test results; "Unresolved
  (markers left in)" files; one line for all trivial adjustments (e.g. "imports in A.java,
  B.java"); the range-diff in a `<details>` block.
- `comments`: one `{"path", "line", "side": "RIGHT", "body"}` per non-trivial resolution, saying
  what conflicted and how it was resolved. `line` must be inside the PR diff. None for trivial
  ones.
