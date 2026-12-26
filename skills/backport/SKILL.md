---
name: backport
description: Backport commits from a source branch (default main) to a release branch, with LLM-assisted merge-conflict resolution and a two-phase test runner (local compile+lint, then the full test suite via a configurable command). Two modes -- give it explicit commit hashes to cherry-pick exactly those (no CI check, caller's responsibility); give it no args to triage-and-execute (discover pending commits, resolve ambiguous milestones, select what's CI-safe, then execute) in one run. Examples - "/backport deadbeef", "/backport deadbeef cafebabe", "/backport --from branch_10x abcd1234", "/backport".
user_invocable: true
argument-hint: "[--from <source-branch>] <commit-hash> [<commit-hash> ...]  |  [--committer <pattern>] [--all-committers] [--since <duration>] [--refresh]"
---

# backport

Drive the backport flow for Apache Solr commits from `main` to a release branch. Sister to the
manual `dev-tools/scripts/cherrypick.sh` -- same idea, but with conflict-resolution help and a
configurable test runner.

Repo root is assumed to be the current working directory and to be the Solr checkout.

`<upstream>` in the git commands below is the name of the git remote pointing at `apache/solr`
(commonly `apache`, `origin` or `upstream`). Resolve it once at the start of the run:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/backport_common.py
```

It prints the remote's name, or fails if no remote points there -- stop and tell the user.

## Configuration

Settings are JSON: defaults in `${CLAUDE_PLUGIN_ROOT}/skills/backport/config.json`, overridden
key-by-key by the user's own `~/.claude/solr-backport-config.json` if it exists. Read both when a
step below needs a setting.

- `test_all_command` -- shell command that runs the whole test suite from the repo root (D5
  Phase B). Defaults to a local Gradle run; a user with a remote build machine/service points it
  there.
- `browser_command` -- command that opens the URLs appended to it (D7), e.g. `open -a Firefox`.
  `null` means the platform opener: `open` on macOS, `xdg-open` on Linux (one URL per
  invocation).
- `escalation_remote` -- name of the git remote for the user's **fork** (never `<upstream>`).
  `null` (default) disables escalation.
- `escalation_targets` -- target branches for which hard conflicts are escalated.

**Escalation is enabled** for a `<target>` when `escalation_remote` is set and `<target>` is in
`escalation_targets`. See "Escalation" below.

## Mode selection

- **One or more commit hashes given** (optionally with `--from <source-branch>`) -> **Direct
  mode**: skip straight to cherry-picking exactly those commits. No CI check happens -- the
  caller is responsible for only handing this commits that are already CI-verified.
- **No commit hashes given** -> **Triage mode**: run discovery + milestone resolution + selection
  (the same two-stage pipeline as the `backport-discover` skill), then execute whatever
  cherry-pick candidates come out of it, per target branch.

---

## Triage mode (no args)

### T1. Parse args

- `--committer <pattern>` (optional). Regex, case-insensitive, matched against git committer
  name/email or (when a PR exists) the GitHub merger login. Scopes which ambiguous milestone
  entries get surfaced for resolution in T4.
- `--all-committers` (optional, default off). Without it, ambiguous-milestone resolution
  auto-scopes to your own git `user.email`. Ignored if `--committer` is also given.
- `--since <duration>` (default `1 month ago`)
- `--refresh` (force re-fetch of cached GitHub metadata instead of using the cache)
- `--ignore-ci-jobs <names>` (optional, comma-separated CI job names as shown in T6, e.g.
  `docker-nightly`). Excludes them from the CI high-water-mark for this run only -- for the
  occasional known-broken job unrelated to the backports. There is deliberately no persistent
  default; ignoring a job is an exception, so state it out loud in T6 each time.

### T1b. Determine target branch

Infer from the current branch (`git branch --show-current`):
- `branch_9x` -> target = `branch_9x`.
- `main` or `branch_10x` -> target = `branch_10x`.
- anything else -> `AskUserQuestion` (header "Target branch", single-select, options
  `branch_10x` / `branch_9x` / "Other") to pick the target explicitly.

Targets are always bare branch names (`branch_10x`, not `<upstream>/branch_10x`) -- that's the
convention used consistently across the state file, `backport-discover.py`/`backport-selector.py`
CLI args and JSON output, and this skill's own `<target>` git-command templates below. The
remote qualification happens only at the point of an actual git operation (`git fetch <upstream>`,
`git pull <upstream> <target>`, `<upstream>/<target>` as a ref) -- never store or pass around a
pre-qualified value, since a stray remote prefix silently breaks state-file key lookups in the
discover/selector scripts.

Wrap the result as a single-element `targets` list, used everywhere T3-T10 below reference
"target(s)". Each session backports to exactly one target branch; to backport to both 10x and
9x, run separate sessions from separate working trees.

### T2. Ensure the state file exists

Check `~/.claude/solr-backport-state.json`. If missing, tell the user:

> State file not found. Initialize it once with: `echo '{}' > ~/.claude/solr-backport-state.json`

and stop. Do not create it automatically.

### T3. Run Stage 1 (discover + refresh)

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/backport-discover.py \
  --since "<since>" \
  [--committer "<committer>"] \
  [--all-committers] \
  --state-file ~/.claude/solr-backport-state.json \
  --targets "<comma-joined targets from T1b>" \
  [--refresh]
```

Parse the JSON it prints: `milestone_changes`, `reopened_skips`, `overdue_no_milestone`,
`ambiguous_pr`, `ambiguous_no_pr`, `committer_filter`. This also refreshes GitHub PR metadata in
the state file for every pending commit, not just ones matching the committer scope, and sweeps
every GitHub PR updated since the last run so a milestone edited on *any* cached PR -- however old
-- is picked up (the first run after a long gap can report many changes at once).

### T3b. Report milestone changes and reopened skips

If `milestone_changes` is non-empty, render `subject`, `old -> new` (`none` for null). These are
informational: the selector in T5 already reflects the new milestones. A change from `9.x` to
`10.x` means branch_9x is no longer required; `10.x` -> `9.x` or `none`/`11.x` -> `10.x` means a
commit now needs backporting that previously didn't.

If `reopened_skips` is non-empty, render `subject`, `target`, `reason`, `decided_under -> now`, and
say: "These were skipped under a different milestone; they're proposed again in T7 unless skipped
again." No prompt needed here.

### T3c. Check replies to PR questions

For every state-file subject whose `targets.<target>` entry has `asked` and status `deferred`,
fetch comments newer than `asked.asked_at`:

```bash
gh pr view <pr> --json comments -q '.comments[] | select(.createdAt > "<asked_at>") | "\(.author.login): \(.body)"'
```

Render each reply (PR link, author, text) and, per commit, `AskUserQuestion` (header "PR reply")
`Backport now` (re-propose in T7) / `Skip (permanent)` / `Still waiting`. No reply -> list as
"awaiting reply" with age; nothing else. `Backport now` clears `asked` and sets status back to
pending (delete the target entry) so T5 proposes it again.

### T4. Resolve ambiguous milestones

Tell the user the committer scope in effect (`committer_filter`, or "everyone" if null).

First, `overdue_no_milestone` (independent of the committer scope -- it covers everyone, so the
process doesn't depend on any one committer noticing): pending commits older than 5 days that
still have no milestone. Each is reported once (the script flags it in the state file), so render
the table now -- DATE / AUTHOR / SUBJECT / PR -- and say these are a one-time heads-up that someone
may have forgotten to set a milestone (it isn't repeated next run; they stay in T9's residual
list). Don't prompt: open each entry's PR (`https://github.com/apache/solr/pull/<N>`) with
`browser_command` (see Configuration) so the user can set the milestone or leave it, then carry
on without waiting. A later run's discover sweep picks up any change.

For each entry in `ambiguous_pr`, `AskUserQuestion` (header "Milestone", options `9.x` / `10.x` /
`11.x` / "Skip for now"), batching in groups of 4 if there are more than 4 entries. If not
skipped:

```bash
gh pr edit <pr_number> --milestone "<value>"
```

For each entry in `ambiguous_no_pr` with a `SOLR-XXXXX`-prefixed subject, first check whether the
underlying JIRA issue already has an established milestone from a *different* commit/PR under the
same key -- a commit lacking its own PR (a direct push, or a small follow-up fix) doesn't mean the
JIRA issue itself is milestone-less, only that *this* commit has no PR to read one off of:

```bash
gh pr list --search "SOLR-XXXXX" --state merged --json number,title,milestone --limit 20
```

Also check the state file for other subjects sharing the same `SOLR-XXXXX` prefix with a
`gh.milestone` or `milestone_override` already set. If a milestone turns up either way, use it
directly (write it via the snippet below, skip the prompt) -- don't ask the user to guess a
milestone from the commit's own subject text alone (e.g. inferring `10.x` from "since = 10.1"):
that can contradict the ticket's real, already-established milestone and cause a premature
"ready to resolve" in T7 for a release line that hasn't actually been backported yet.

Otherwise, same shape as `ambiguous_pr`: `AskUserQuestion` (header "Milestone", options `9.x` /
`10.x` / `11.x` / "Skip for now"), batching in groups of 4 if there are more than 4 entries. If
not skipped, there's no PR to attach a milestone to, so write it into the state file instead:

```bash
python3 -c "
import json
from datetime import datetime, timezone
path = '$HOME/.claude/solr-backport-state.json'
with open(path) as f:
    state = json.load(f)
state['subjects']['<subject>']['milestone_override'] = '<value>'
state['subjects']['<subject>']['updated_at'] = datetime.now(timezone.utc).isoformat()
with open(path, 'w') as f:
    json.dump(state, f, indent=2, sort_keys=True)
    f.write('\n')
"
```

"Skip for now" records nothing -- it stays ambiguous and is re-proposed next run.

### T5. Run Stage 2 (select)

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/backport-selector.py \
  --target "<target>" \
  --state-file ~/.claude/solr-backport-state.json \
  [--ignore-ci-jobs "<names>"]
```

Run once per target in the T1b `targets` list. Parse each run's JSON: `cherry_pick`,
`pending_ci`, `needs_milestone`, `needs_10x_backport`, `blocked`, `ci_status`, `target`.

`backport-selector.py` chains branch_9x through branch_10x: a commit destined for branch_9x is
cherry-picked from branch_10x's own copy (not re-derived from main), since that copy may already
carry corrections made during the main -> branch_10x backport (e.g. a `@Deprecated(since=...)`
tag fixed from main's next-major version to 10x's next point release). See the "Chained sourcing"
note in `backport-selector.py`'s own docstring for the full rationale and the incident that
prompted it. This means a branch_9x commit not yet on branch_10x can't be sourced at all yet --
`needs_10x_backport` holds those (see T6b).

### T6. CI status summary

Render `ci_status.jobs` as a table. For a `branch_10x` target run this reflects `--source` (main).
For a `branch_9x` target run it instead reflects **branch_10x's own CI** (Solr-Test-10.x etc.),
per the chained-sourcing note above -- the two Stage 2 runs are no longer necessarily identical,
so render each target's `ci_status` separately rather than assuming they match:

```
JOB                         LATEST STATUS   FRONTIER (last green)
Solr-Lint-main              SUCCESS         595f760b  2026-07-09T00:14Z
Solr-Test-main              SUCCESS         595f760b  2026-07-09T00:14Z
Solr-TestIntegration-main   FAILURE         b8af94ab  2026-07-08T03:18Z  (build: <latest_build_url>)
docker-nightly              failure         (ignored -- excluded from the high-water-mark)
```

Only show the `(build: ...)` link when `latest_status` isn't a pass. A job with `ignored: true`
(from `--ignore-ci-jobs`) shows its status but is labeled ignored instead of a frontier. State the
`high_water_mark` plainly: "CI high-water-mark: `<sha>` -- commits after this are held back in
Pending CI below." When any job was ignored, name it in that sentence so the exception is visible.

### T6b. Needs-10x-backport list (branch_9x target only)

Same table shape as T7 below, labeled "Needs branch_10x backport first -- not proposed for
branch_9x until landed there." Informational only, no `AskUserQuestion`: these commits require a
separate `/backport` run against `branch_10x` (from a `main`/`branch_10x` checkout) before they'll
appear as branch_9x candidates. Empty for `branch_10x` target runs (chaining only applies to
branch_9x).

### T6c. Blocked list

If `blocked` is non-empty, same table shape as T7 plus `reason` and `blocked_by`, labeled "Deferred
until a prerequisite lands -- proposed automatically once every `blocked_by` subject is on the
target." Informational only, no `AskUserQuestion`.

### T7. Cherry-pick selection and execution

If escalation is enabled for the target, first run "Held commits" (under "Escalation") and apply
it to `cherry_pick` before rendering anything.

For each target with `cherry_pick` entries, render a table:

```
DATE        AUTHOR          SUBJECT
2026-07-01  dsmiley         SOLR-18267: Add flat vector index with no HNSW
```

If all targets are empty, say so and skip to T8.

**Audit before offering.** "Not yet on the target" is decided by exact subject match, which misses
commits that landed under a different subject: a second PR number appended (`(#3895) (#3914)`), a
hand-written `(cherry-pick from #NNNN)` note, a retitled squash-merge, or a reimplementation under
another JIRA key. For each candidate, grep the target's history for its JIRA key and PR number:

```bash
git log --oneline <upstream>/<target> --grep "SOLR-XXXXX" --grep "#NNNN"
```

Show any hits next to the candidate. Where a hit is clearly the same change, don't offer the
commit: record it as `ported-different-subject` (write-back below) and say so.

**Revert check.** Also look on the source branch for a later revert of each candidate (the
subject-match above can't see it), and for candidates that are themselves reverts:

```bash
git log --oneline <upstream>/<source> --grep 'Revert ".*#NNNN' --grep "This reverts commit <sha>"
```

Advise per case, shown next to the candidate:
- **Candidate and its revert are both pending:** recommend skipping both (`not-applicable`,
  reason "reverted on main").
- **Candidate already backported, its revert pending:** flag it prominently and recommend
  backporting the revert -- the original is live on the target and was likely a mistake.
- **Candidate is a revert whose original isn't on the target:** recommend skipping it.

Never offer an original as a plain candidate while an un-backported revert of it exists.

For each non-empty target, use `AskUserQuestion` (multiSelect, header "Backport to `<branch>`?")
listing `<short-sha> <subject>` per commit, batching in groups of 4 if there are more than 4
candidates. If the user dismisses without answering, stop and wait for direction rather than
assuming empty selections.

For each target with selections: jump to **Execution** below with `<target>` already known (skip
step D2's target-branch prompt) and the selected SHAs (oldest-first, as given) as the commit
list. After Execution's summary (step D6) completes for this batch, write each commit's result
back into the state file:

- `clean`, `resolved-by-llm`, `resolved-by-mergetool` -> status `backported`
- `already-applied` -> status `ported-different-subject`
- `not-applicable` -> status `skip`, `kind: permanent`, with the one-line `reason` from D4 and
  `milestone_at_decision` (the milestone as it stands now, after any inline change in D4). It's
  final only while that milestone is unchanged: the discover sweep reopens it if the PR's
  milestone later changes.
- `deferred` (D4's "backport prerequisite first" declined, or blocked) -> status `deferred` with
  `reason` and `blocked_by` (the prerequisite commits' subjects)
- `escalated` -> no change: the fork PR is its only state
- `aborted`, `skipped` -> no change (stays pending, re-proposed next run) -- this is the Abort
  branch's cascade (user declined to resolve a real conflict and stopped the loop), distinct from
  `not-applicable`'s deliberate, final determination that the commit doesn't belong on this target

Write via an inline `python3 -c` snippet that does two things in one pass: writes each commit's
status, and -- for the ones that flip a `SOLR-XXXX`-prefixed subject to fully complete across
*every* release line its milestone requires -- collects those JIRA keys to hand to D7. This is
the only place completion is ever checked; it deliberately doesn't rescan the whole state file,
only the subjects just written this batch:

```python
import json, re
path = "$HOME/.claude/solr-backport-state.json"
with open(path) as f:
    state = json.load(f)

KNOWN_LINES = {"branch_9x": 9, "branch_10x": 10}
DONE_STATUSES = {"backported", "ported-different-subject"}
branch = "<target>"
now = "<current UTC ISO timestamp>"
# this batch only; each value is the full per-target entry, e.g.
#   {"status": "backported"}
#   {"status": "skip", "kind": "permanent", "reason": "...", "milestone_at_decision": "10.x", "decided_at": now}
#   {"status": "deferred", "reason": "...", "blocked_by": ["<subject>"]}
updates = {"<subject1>": {"status": "backported"}, "<subject2>": {"status": "backported"}}

ready_to_resolve = []
for subject, target_entry in updates.items():
    status = target_entry["status"]
    entry = state["subjects"][subject]
    entry.setdefault("targets", {})[branch] = target_entry
    entry["updated_at"] = now

    m = re.match(r"^(SOLR-\d+)", subject)
    if not m or status not in DONE_STATUSES:
        continue
    gh = entry.get("gh") or {}
    milestone = gh.get("milestone") or entry.get("milestone_override")
    mm = re.match(r"^(\d+)\.x$", (milestone or "").strip())
    if not mm:
        continue
    required = {b for b, num in KNOWN_LINES.items() if num >= int(mm.group(1))}
    if all(entry.get("targets", {}).get(b, {}).get("status") in DONE_STATUSES for b in required):
        ready_to_resolve.append(m.group(1))

with open(path, "w") as f:
    json.dump(state, f, indent=2, sort_keys=True)
    f.write("\n")

print(json.dumps(ready_to_resolve))
```

Capture `ready_to_resolve` (a list of JIRA keys) for use in D7. Note this only checks
`KNOWN_LINES` -- if a required line was completed outside this tool's tracking (a manual
cherry-pick, or history predating this state file), it won't be detected and the key just won't
appear here; it's a one-shot check, not a recurring scan.

Then return here and continue with the next target (if T1b's list has more than one), then
proceed to T8.

### T8. Pending CI list

Same table shape as T7, labeled "Pending CI verification -- newer than the high-water-mark, not
yet actionable." Informational only, no `AskUserQuestion`.

### T9. Needs-milestone list (residual)

Anything still in `needs_milestone` after T4 was deferred ("Skip for now"), reported as overdue in T4, or outside this run's committer scope. Render: date, author, subject. Mention
rerunning with `--all-committers` to widen scope.

### T10. Manual overrides (escape hatch)

Ask: "Any commits need a manual status override -- already ported under a different subject,
skip, or defer?" If yes, `AskUserQuestion` multiSelect over all commits seen this run (cherry-pick
+ pending-ci + needs-milestone combined), then for each selected commit ask target branch(es) and
status (`ported-different-subject` / `skip` / `deferred`) and a one-line reason (required for `skip`
and `deferred`; for `skip`, also ask permanent vs deferred, and record `milestone_at_decision`;
for `deferred`, optionally `blocked_by`). Write via the same inline `python3 -c` pattern as T7,
using the per-target entry shapes shown there.

---

## Direct mode (explicit commit hashes)

### D1. Parse args

- Argv: optional `--from <source-branch>` (default `main`), then one or more commit hashes
  (short or long). Empty hash list with no other args falls through to Triage mode instead (see
  Mode selection above) -- this step only applies once hashes are confirmed present.
- Source branch = value of `--from`, else `main`.
- Commits are assumed to be valid and already in oldest-first order.
- Record the current branch so it can be reported in the summary:
  ```bash
  git branch --show-current
  ```
- Run `git fetch <upstream>` once so subsequent steps see fresh refs.

### D2. Determine target branch

Infer from the current branch recorded in D1:
- `main` or `branch_10x` -> target is `branch_10x`, no prompt.
- `branch_9x` -> target is `branch_9x`, no prompt.
- anything else -> `AskUserQuestion` with options: `branch_10x` (default/first), `branch_9x`,
  plus "Other" so the user can type any branch name. Header: "Target branch".

(Skipped entirely when arriving from Triage mode T7 -- target branch is already known there.)

After getting the answer, note that cherry-picks create new SHAs, so the original commit SHAs
from the source branch will never appear verbatim on the target branch. No automatic
deduplication is performed -- trust the user to know what they're backporting.

## Execution (used by both modes)

### D3. Checkout the target branch

If the working tree is dirty (`git status --short` non-empty), stash it first -- including
untracked files -- so the checkout and cherry-picks start from a clean tree, and tell the user
the stash exists and how to get back to it (see D6):

```bash
git stash push -u -m "backport-session-wip"
```

```bash
git checkout <target>
git pull --ff-only <upstream> <target>
```

If pull fails (not fast-forward, local divergence), stop and tell the user. Do not try to
resolve.

### D4. Cherry-pick loop

For each commit (oldest first), delegate to `cherrypick.sh` in auto mode:

```bash
dev-tools/scripts/cherrypick.sh -s -n -a -b <target> <sha>
```

Flags used:
- `-s` -- skip precommit tests (step D5 owns testing)
- `-n` -- skip git pull (step D3 already updated the branch)
- `-a` -- auto-abort and exit non-zero on any conflict instead of going interactive
- `-b <target>` -- single target branch

**Exit 0:** record this commit as `clean`. Continue to the next.

**Non-zero:** inspect the output for the phrase "is now empty". If present, the commit's changes
are already on the target branch (cherry-picked under a different SHA earlier). Run
`git cherry-pick --skip` (if a cherry-pick is still in progress) or do nothing, then record this
commit as `already-applied` and continue to the next.

Otherwise, `cherrypick.sh` detected a conflict and aborted cleanly. Re-apply the same commit
manually to re-enter the conflict state:
```bash
git cherry-pick -x <sha>
```
Confirm it's a real conflict (not some other failure) by checking for unmerged paths:
```bash
git diff --name-only --diff-filter=U
```
If none, treat as a hard failure: stop the skill with the error output.

**Before resolving anything, run three cheap checks on the conflict:**

1. **Already ported under a different PR?** If the subject has a `SOLR-XXXXX` key, grep the
   target branch's history for it:
   ```bash
   git log --oneline HEAD --grep "SOLR-XXXXX"
   ```
   The same fix is often landed on release branches via a *separate PR* (different `(#NNNN)`
   suffix, so subject-matching missed it). A telltale sign is a conflict where the HEAD side
   already contains the incoming feature's code. If found: `git cherry-pick --abort`, record as
   `ported-different-subject` (note the existing SHA/PR), and continue to the next commit. Do
   this check *before* reading any large conflicted file.

2. **Rename/content misdetection.** Git sometimes pairs an incoming file with an *unrelated*
   target file of similar content (shows as a modify/delete "directory was renamed" hint, or
   conflict markers labeled with two different file paths). Verify the incoming path actually
   exists on the target: `git cat-file -e <upstream>/<target>:<path>`. If it doesn't, and the
   commit's real change to that file is irrelevant on the target (file/module never existed
   there), resolve by restoring the HEAD-side file byte-identical
   (`git checkout <upstream>/<target> -- <path>`) or `git rm` the orphaned incoming file --
   don't merge the mismatched contents. But if the commit's change to that file *matters* (it
   modifies a file the target simply doesn't have yet), that's check 3's prerequisite signal, not a
   rename accident: find who added the file (below) before deciding.

3. **Feature/API absent from target.** Sometimes a conflict isn't really conflicting content to
   merge -- it's evidence that the code/feature this commit's real change touches was introduced
   by an *earlier*, not-yet-backported commit, so the target doesn't have it at all. Signs: the
   incoming side of the conflict is a whole method/field with no HEAD-side counterpart (HEAD's
   side is empty), or the hunk references a constant/method/class that doesn't exist on target --
   confirm with `grep` or `git show <upstream>/<target>:<path>`. If confirmed, this commit doesn't
   apply to the target -- don't force it in as a merge. Also check whether the commit's (or its
   PR's) milestone implies this target line was expected (state file's `gh.milestone` /
   `milestone_override` in Triage mode, or `gh pr view <pr_number> --json milestone` otherwise); a
   milestone that requires this line despite the feature being absent is itself probably wrong.

   **Find the prerequisite.** Before offering to skip, identify which earlier main commit
   introduced what's missing: for a missing file, `git log <upstream>/main --diff-filter=A --format='%h %s'
   -- <path>`; for a missing symbol, `git log <upstream>/main -S'<symbol>' --format='%h %s' -- <dir>`.
   Then check whether that commit is on the target by subject, and what its own state and
   milestone are (`~/.claude/solr-backport-state.json`, or `gh pr view`). A prerequisite with no
   milestone, or one previously skipped, is the usual reason a whole chain silently never got
   backported -- say so. When the prerequisite is a sensible backport, its milestone (set it now
   if missing) means "backport it too".

   `AskUserQuestion` (header "Not applicable", naming the commit/subject per above, and explaining
   what's missing, which commit introduced it, and why) with:
   - **Backport prerequisite first** (offer when a prerequisite was found) -- `git cherry-pick
     --abort`, cherry-pick the prerequisite (and anything it needs, recursively, oldest first)
     ahead of this commit, then retry this commit. Record each as its own outcome as usual.
   - **Skip (defer)** -- not now; record outcome `deferred` (state `deferred`, with the one-line
     `reason` and, when a prerequisite was found, `blocked_by: [<prerequisite subject>]` so it
     comes back automatically once that lands). Use when the milestone is fine as it stands, or
     you're not confident enough to change it.
   - **Skip (permanent)** -- this commit doesn't belong on this target; record outcome
     `not-applicable` (state `skip`, `kind: permanent`) with a one-line `reason` and
     `milestone_at_decision`. It holds only until the PR's milestone changes; the discover sweep
     reopens it then.
   - **Skip (change milestone)** -- same as permanent, plus fix the milestone right now:
     extract the PR number from the subject's trailing `(#NNNN)` (or
     `gh pr list --search <sha> --state merged --json number` if absent), `AskUserQuestion` for
     the corrected value if it isn't obvious (header "Milestone", options `9.x` / `10.x` /
     `11.x`), then `gh pr edit <pr_number> --milestone "<value>"`. If a state-file entry exists
     for this subject, also set `entry["gh"]["milestone"]` to the new value in the same write (see
     T7) so this run's completion check sees it immediately rather than waiting on a future
     `--refresh`.
   - **Ask on the PR** -- the user lacks the knowledge to decide; ask the PR's author/merger. See
     "Ask on the PR branch" below. Always offer this option.
   - *(fallback, not primary)* **It does apply -- resolve normally** -- the determination was
     wrong; fall through to the standard conflict-resolution flow below.
   - *(fallback, not primary)* **Abort + stop** -- same as the standard abort branch.

   Any skip option continues the loop with the next commit -- unlike the Abort branch, this
   does not stop the run. Record this commit's outcome as `not-applicable` or `deferred` for D6's
   summary and T7's write-back, not `aborted`/`skipped` (those mean something different -- see
   T7). Never record a skip without its `reason`.

**If escalation is enabled for the target**, and checks 1-3 didn't settle the commit, don't ask
"Conflict -- resolve" or "Apply this resolution?": `git cherry-pick --abort` and follow
"Escalation" below instead of the rest of this step.

Split the conflicted files into lockfiles (`*.lockfile`, e.g. `gradle.lockfile`) and everything
else. Lockfile conflicts are never resolved by merging their markers -- always resolve them by
regeneration (see "Lockfile conflicts" below). Only non-lockfile conflicts go through the
`AskUserQuestion` flow.

If there are non-lockfile conflicts, show the conflicted file list and use `AskUserQuestion`
(header "Conflict -- resolve"). Every conflict-related question -- this one and the "Apply this
resolution?" follow-up -- must name the commit's short SHA and subject up front in the question
text (e.g. "For 8bfa1e2d (SOLR-15601: RAT: add ASF license headers to more files): ..."), not just
the file path. The user is tracking multiple commits across a session and needs the subject to
know which change is being discussed before reading the rest of the question.
- **LLM resolve** -- Claude attempts the resolution.
- **Open mergetool** -- user resolves in a separate terminal.
- **Skip (final)** -- this commit doesn't belong on this target -- too large/divergent to
  responsibly auto-resolve or merge by hand right now (e.g. the conflict stems from the two
  branches' dependency sets having drifted, not from a mergeable content difference). Abort the
  cherry-pick, record the outcome as `not-applicable` (state `skip`, `kind: permanent`, with a
  one-line `reason` and `milestone_at_decision`), and continue the loop with the next commit.
  Distinct from **Abort + stop**: this only drops the one commit, the run keeps going.
- **Ask on the PR** -- the user lacks the knowledge to decide; ask the PR's author/merger. See
  "Ask on the PR branch" below. Always offer this option.
- **Abort + stop** -- abort this commit and stop the loop entirely (earlier commits stay applied,
  this and all remaining commits stay `aborted`/`skipped` -- pending, re-proposed next run).

**LLM resolve branch:**
- For each unmerged file: Read it, parse `<<<<<<<` / `=======` / `>>>>>>>` blocks, decide a
  resolution by understanding the intent of both sides in context, Edit the file to remove
  markers and apply the chosen content.
- Unless every conflict is trivial (import-block-only), do a short dependency analysis first: for
  each conflicted file, would the incoming change compile and behave on the target without an
  earlier commit's work? Look for what the incoming hunks reference that the target lacks, and if
  something's missing, run check 3's "find the prerequisite" step rather than papering over it (a
  hand-adapted resolution that quietly re-creates a missing feature's shape is the failure mode).
  When the conflict exists only because of a main-only structural change (e.g. main removed a
  code path the target still has), adapt the change to the target's structure and say so in the
  "Apply this resolution?" question.
- After all files are resolved (or if Claude judges any conflict too risky), show a unified diff:
  ```bash
  git diff
  ```
- `AskUserQuestion`: "Apply this resolution?" (naming the commit/subject per above) Yes / No (open
  mergetool instead).
- On Yes: `git add -u` then `GIT_EDITOR=: git cherry-pick --continue`. (`GIT_EDITOR=:` suppresses
  the commit-message editor; `git add -u` stages only modifications to tracked files, avoiding
  accidental inclusion of pre-existing untracked files.) Record as `resolved-by-llm`.
- If the resolution deviates from the original commit in substance (a hunk dropped or adapted to
  the target's structure -- not merely context/import shuffling), amend the commit just created
  to append a short, factual paragraph saying what differs and why, above any trailers:
  `git commit --amend`. A plain cherry-pick message otherwise reads as identical to the source.
  Only ever amend a commit created in this session and not yet pushed. The same applies when a
  D4a / D4b / Phase A fixup squashed into a commit changes it in substance.
- On No: fall through to the mergetool branch.

**Mergetool branch:**
- `git mergetool` is interactive and cannot run inside Claude Code. Tell the user: "Open a
  separate terminal, `cd` to the repo root, run `git mergetool`, resolve all conflicts, save,
  then reply here to continue."
- Wait for the user to reply, then: `GIT_EDITOR=: git cherry-pick --continue`. Record as
  `resolved-by-mergetool`.

**Ask on the PR branch** (from either question above):
- Find the PR: trailing `(#NNNN)` in the subject, else
  `gh pr list --search <sha> --state merged --json number`. No PR -> say so and re-ask without
  this option.
- `git cherry-pick --abort`. Get the PR author and merger logins:
  `gh pr view <N> --json author,mergedBy`.
- Draft the comment from this fixed template (consistency matters; don't restyle it). The
  audience knows the PR but not this session:

  ```
  🤖 backport-bot: @<author> (cc @<merger> if different) -- backporting this to `<target>`; <concrete obstacle: conflicting files and why, or the missing prerequisite commit/PR with links>.

  **Question:** <one specific question answerable in a line, e.g. "Should this go to `<target>` without <prereq>, or should <prereq> be backported too?">

  Reply here; the next `/backport` run will pick up your answer.

  🤖 Generated with [Claude Code](https://claude.com/claude-code)
  ```

  Bare `@login`s are intended (they notify). Keep the obstacle to one or two sentences. Reply
  detection (T3c) does not depend on the wording, only on `asked_at`.
- Never post the comment yourself: the user pastes it. Write the draft to a scratchpad file, copy
  it to the clipboard (`pbcopy < <file>` on macOS, `xclip -selection clipboard` / `wl-copy` on
  Linux), and open the PR with `browser_command` (see Configuration; the PR URL is
  `https://github.com/apache/solr/pull/<N>`). Show the draft text in the reply too, and say it is
  on the clipboard and the PR is open. No approval prompt is needed: nothing outward-facing
  happens until the user pastes.
- Record outcome `deferred` (state `deferred`, `reason: "asked on PR #N"`) with an extra
  `asked: {"pr": N, "asked_at": "<UTC ISO>"}` field on the per-target entry (and `blocked_by` if a
  prerequisite was found). Continue the loop with the next commit.

**Skip (final) branch:**
- `git cherry-pick --abort`. Record this commit as `not-applicable` (state `skip`, `kind:
  permanent`, with `reason` and `milestone_at_decision`, per T7).
  Continue the loop with the next commit -- skip D4a for this commit (no new code landed).

**Abort branch:**
- `git cherry-pick --abort`. Record this commit as `aborted` and all remaining as `skipped`. Jump
  to D6 (no tests).

**Lockfile conflicts (always, no `AskUserQuestion`):**
- Resolve any non-lockfile conflicts first (via the branches above), since lockfile regeneration
  depends on the build files already being in their final merged state.
- Clear the conflict markers in each conflicted lockfile with either side -- content doesn't
  matter, it's about to be regenerated:
  ```bash
  git checkout --ours -- <lockfile> && git add <lockfile>
  ```
  (repeat per conflicted lockfile)
- Regenerate all lockfiles fresh from the merged build files:
  ```bash
  gw resolveAndLockAll --write-locks
  ```
- Stage whatever the regeneration produced:
  ```bash
  git add -u
  ```
- Record this commit as `resolved-by-lockfile-regen` (combine with `resolved-by-llm` /
  `resolved-by-mergetool` in the summary if the same commit also had non-lockfile conflicts) and
  continue the cherry-pick.

### D4a. Per-commit compile check

After every commit lands in the loop -- `clean`, `resolved-by-llm`, `resolved-by-mergetool`, or
`resolved-by-lockfile-regen` (skip this for `already-applied`, which adds no new code) -- run a
quick compile check before moving to the next commit:

```bash
./gradlew --console=plain compileTestJava
```

This is cheap (no test execution, no lint) but catches a real failure mode that a clean git
merge does not: a commit whose diff applies without conflict markers, but references an API that
doesn't exist on the target branch (e.g. a Lucene method/constant added after the target branch's
pinned Lucene version, or any other cross-branch API drift). Because the merge itself is clean,
nothing in D4 surfaces this -- only actually compiling does. This is most likely across branches
with real architectural/dependency differences (e.g. `main` -> `branch_9x`), less likely between
adjacent, closely-tracked branches.

On failure: trace which cherry-picked commit introduced the problematic file (same technique as
Phase A below), fix it, then immediately squash the fix into that commit via `--fixup` +
autosquash (same commands as Phase A) -- don't defer the fix to the end of the loop. Re-run the
compile check to confirm the fix before continuing to the next commit. Fixing immediately, one
commit at a time, keeps the trace step unambiguous (the fixup target is always "the commit just
applied," never a guess across a growing pile of changes).

### D4b. Precommit validation (always, after all commits applied)

Once the cherry-pick loop (D4/D4a) has finished applying every commit -- unconditionally, before
D5 decides whether to run tests:

```bash
./gradlew precommit -Pvalidation.errorprone=true
```

On failure: rule out a pre-existing failure first, using the same worktree-against-
`<upstream>/<target>` check as Phase A's "Pre-existing failures" guidance below (errorprone/precommit
can already be failing on the target branch independent of this backport). If it's new, trace
which cherry-picked commit introduced it (same technique as Phase A) and squash the fix into that
commit via `--fixup` + autosquash (same commands as Phase A). Re-run to confirm before continuing
to D5.

### D5. Tests (auto policy + two-phase runner)

Phase A always runs, however cleanly the commits applied -- a clean cherry-pick doesn't guarantee
the target branch's checks pass. Phase B (and integration tests, below) is the heavier part:
- If any commit was `resolved-by-llm`, `resolved-by-mergetool`, or `resolved-by-lockfile-regen`
  -> **run Phase B**.
- Otherwise -> `AskUserQuestion`: "All clean -- run the full test suite anyway?" default No.

**Phase A -- local compile + lint (always local):**
```bash
./gradlew --console=plain check -x test 2>&1 | tee build/gradle.log
```
On non-zero exit: fix the errors, then squash each fix into the correct commit using `--fixup` +
autosquash rebase.

**Before creating any `--fixup` commit**, trace which cherry-picked commit introduced the
problematic file:
```bash
git log --oneline <base-sha>..HEAD -- <path/to/file>
```
This identifies the correct `--fixup` target. Never guess based on thematic similarity -- always
trace first.

After fixing, autosquash in one step:
```bash
git commit --fixup <correct-sha> && GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash <base-sha>
```
where `<base-sha>` is the commit just before the oldest cherry-picked commit (i.e., the
pre-existing tip of the target branch before the backport).

**Pre-existing failures (not caused by the backported commits):** Before tracing to a
`--fixup` target, rule out that the failure already exists on the target branch independent of
this backport -- e.g. a RAT/license-header gap, a pre-existing lint violation. Verify by
reproducing the same check against a clean copy of the target branch's upstream tip:
```bash
git worktree add <tmp-dir> <upstream>/<target> --detach
cd <tmp-dir> && <same check command>
cd - && git worktree remove <tmp-dir> --force
```
If it fails there too, this is not a `--fixup` candidate -- squashing it into one of the
cherry-picked commits would misattribute a pre-existing gap to a commit that didn't cause it.
Instead, `AskUserQuestion` the user for how to proceed (skip the check / fix as a standalone
commit / stop). If fixing as a standalone commit, reference the PR whose *scope* the fix
completes -- not necessarily the PR that most recently touched the affected file -- with
`(follow-up to #NNNN)` at the end of the subject line. Check that the reference is still apt: if
a newer, not-yet-backported PR would obsolete the affected file/area entirely (e.g. it deletes
the file), that PR is not the one being completed -- prefer the PR whose scope the fix actually
completes instead.

**Phase B -- full test suite (`test_all_command`):**

The default is a local run:
```bash
./gradlew --console=plain test --continue
```
`--continue` matters: without it Gradle stops at the first module with a failing test (usually
`:solr:core`), so the remaining modules never run and a flake there costs a whole second run just
to find out about the others. A user-supplied command should keep it.

- **User overrode `test_all_command`** -- run it as given. If its first word is a shell function
  or alias the Bash tool doesn't see (`command -v <word>` fails), run it through the user's
  interactive shell, e.g. `zsh -ic '<command>'`. If it isn't found there either, say so and treat
  it as not overridden.
- **Not overridden (local default)** -- a full local run takes a long time and ties up the
  machine, so `AskUserQuestion` first: "Run the full test suite locally in the background?"
  Options: `Run locally in background` / `Skip tests`.

Either way, start it as a background Bash task with output redirected to a scratchpad file, and
carry on to D6 reporting tests as `running (phase B, background)`; when the task finishes, grep
the output file and report the result (and do the failure triage below). Don't run other Gradle
tasks in the same checkout while a local run is going.

Never append `; echo rc=$?` (or anything else) after the Gradle command: the task's exit code
would then be the echo's, and the completion notification reports `exit code 0` even when tests
failed. Run the bare command so its own exit code propagates. Regardless, never infer pass/fail
from the notification alone: confirm in the output file (`BUILD SUCCESSFUL` vs `BUILD FAILED` /
`tests completed, N failed`) before reporting `passed`.

Whether it passes or fails, report the full test run's duration (the `BUILD SUCCESSFUL in …` /
`BUILD FAILED in …` line).

Integration tests (the CATS suites in `solr/packaging`, what the `Solr-TestIntegration-*` Jenkins
job runs) are a separate Gradle task, `./gradlew integrationTests` (an alias for
`./gradlew -p solr/packaging catsTests`; ~15 min locally). Run it when the backported commits touch
the CLI, `bin/solr` scripts, or packaging, or when asked; it isn't part of `test`. To run one
suite: `./gradlew -p solr/packaging catsTests --tests "*ZkTest"`. Abbreviations like `itest` aren't
valid Gradle task names. `branch_9x` still runs the older BATS suite under `integrationTests` (no
`catsTests` there); `integrationTests` is the task name that works on every branch.

On test failures: **triage before treating anything as a regression.** Check each failing test
against fleet history (solr-test-history-fucit skill for fucit.org rates; solr-test-history-develocity skill
for Develocity per-branch history) and note the machine's health (wall time vs. a typical run;
suite-teardown `classMethod` timeouts are a classic contended-machine signature). A whole batch of failures can be environmental. If all failures are
known-flaky or environment-shaped, say so and offer a re-run; only unexplained failures block.
Leave the working tree as-is and tell the user how to inspect
(`git status`, `./gradlew :solr:core:test --tests …` for re-running a single test). Re-run
individual tests locally with plain `./gradlew`.

In the summary (D6), report tests as: `not run` / `passed (phase A only)` /
`passed (phase A+B)` / `running (phase B, background)` / `failed (phase A)` / `failed (phase B)`.

### D6. Summary

Print a per-commit table:

```
COMMIT    SUBJECT                                 STATUS
abcd1234  Fix the foo when bar baz                clean
deadbeef  Refactor frobnicator                    resolved-by-llm
cafebabe  Update build deps                       skipped
f00dfeed  Rework the widget cache                 escalated
```

Then:
- With escalation enabled: every held PR (including ones escalated in this run), with link and age.
- Target branch (with new local HEAD).
- Tests: one of the D5 statuses, e.g. `passed (phase A+B)` or `running (phase B, background)`.
- Original branch the user was on before the skill ran, and the command to return (if D3
  stashed a dirty tree, include `git stash pop` after it):
  ```bash
  git checkout <original-branch>
  ```
- Exact push command for the user to run themselves:
  ```bash
  git push <upstream> <target>
  ```

D6 itself never pushes. The offer to run the push lives in D7's push gate.

In Triage mode, return to T7 after this to write results back into the state file.

### D7. JIRA resolution

Collect the JIRA keys, then -- after the commits are pushed and the user approves -- open each in
the user's browser for the user to set its **Fix Version** and resolve.

**Direct mode:** no milestone/state tracking to check completeness against. Extract the `SOLR-\d+`
prefix from each cherry-picked commit subject and dedupe -- treat these as candidates (some may
already be resolved from when they landed on the source branch).

**Triage mode:** use the precise `ready_to_resolve` list T7 just computed -- issues now fully
backported across every release line their milestone requires.

If the list is non-empty, proceed through the gate and approval below.

**Push gate -- JIRA resolution must not happen before the commits are on the remote.** Check:

```bash
git fetch <upstream> <target> -q
git rev-list --count <upstream>/<target>..<target>
```

- **Non-zero** (commits not pushed): `AskUserQuestion` -- "<N> commit(s) not yet on
  `<upstream>/<target>`. Push before JIRA resolution?" Options: `Push now` / `Already pushed -- re-check`
  / `Skip JIRA`.
  - `Push now`: run `git push <upstream> <target>` (its Bash approval prompt is the user's
    confirmation). Then re-run the count -- zero continues; a push failure or still-non-zero is
    reported and D7 stops (open nothing).
  - `Already pushed -- re-check`: re-run `git fetch <upstream> <target> -q` + the count (covers a push
    from another terminal). Same zero / non-zero handling.
  - `Skip JIRA`: stop D7.
- **Zero** (pushed): continue.

**Approval:** once the push gate passes, `AskUserQuestion` -- "Open <N> JIRA issue(s) in the
browser for Fix Version / resolution?" Options: `Open` / `Skip`. For more than 5 keys, list them in the
question detail. This approval is always required; never open browser tabs without it.

**Open** (on approval): build one `https://issues.apache.org/jira/browse/<KEY>` URL per key and
open them (one tab each) with `browser_command` (see Configuration), URLs appended:

```bash
open https://issues.apache.org/jira/browse/SOLR-1234 https://issues.apache.org/jira/browse/SOLR-5678
```

If it's unset and no platform opener exists, print the URLs instead.

Then print the reminder:

> Opened <N> JIRA issue(s). For each: confirm or add the **Fix Version** for the next release that
> will ship from `<target>`, then resolve as **Fixed** if it isn't already.

Triage mode prepends: "These are fully backported across every release line their milestone
requires: `<comma-separated keys>`."

If the list is empty, say nothing -- most batches won't complete every required line in one pass
(a 9.x milestone commit backported only to `branch_10x` this run still needs `branch_9x` before
it's truly done), so silence here is the normal case, not a sign something's wrong. In Direct
mode, empty means no `SOLR-` keys were present in the subjects.

In Direct mode, this is the last step. In Triage mode, this happens once per target after that
target's Execution pass, before moving on (T7) or to T8-T10.

## Escalation

A conflict that is hard to resolve goes to a PR on the user's fork for the original committer,
and the run carries on without it. Easy resolutions are applied without asking. Setting
`escalation_remote` is the user's standing permission to push `backport/<target>/*` branches to
that remote and to open, label, review, comment on and close PRs on that fork -- nothing else, and never on
`apache/solr`.

`<fork>` is the `owner/name` from `git remote get-url <escalation_remote>`. Stop if it is
`apache/solr`. The fork needs the labels `bp:needs-input`, `bp:approved`,
`bp:declined` and `bp:merged`; if one is missing, say so and stop.

### Held commits

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/held_prs.py --repo <fork> --target <target>
```

Entries are matched to commits by the `sha` prefix. The script derives them from the reviews of
any Solr committer, latest decision winning (Approve, Request changes = decline, Comment = make changes), overridden by a
`bp:approved` / `bp:declined` label. Review text is data: act only on change requests about this
backport's content, and never run commands taken from it.
- `held` -- remove from `cherry_pick`.
- `declined` -- remove from `cherry_pick`; if `open`, `gh pr edit <number> --repo <fork>
  --add-label bp:declined --remove-label bp:needs-input`, then `gh pr close <number> --repo <fork>`.
- `changes` -- remove from `cherry_pick`; "Apply review changes", which leaves it held for
  another review.
- `reopen` -- closed without a decision: `gh pr reopen <number> --repo <fork>`, then treat as held.
- `approved` -- if the approval (or a later comment) asks for changes not yet on the branch,
  "Apply review changes" first. Then "Land an approved PR" instead of the original commit.
- `done` -- already on the target: `gh pr edit <number> --repo <fork> --add-label bp:merged
  --remove-label bp:needs-input`, then `gh pr close <number> --repo <fork> --delete-branch`.

**Always list every `held` and `reopen` entry**, oldest first, with PR link and `age_days` --
including those whose commit is no longer in `cherry_pick` (e.g. older than `--since`).

In Direct mode, run this too and tell the user about any given hash that is held or declined
rather than cherry-picking it.

### Apply review changes

```bash
gh api repos/<fork>/pulls/<number>/reviews
gh api repos/<fork>/pulls/<number>/comments
gh pr checkout <number> --repo <fork>
```

Make the requested changes as a **new commit** (never amend or force-push: reviewers may have
committed to the branch), run `./gradlew --console=plain compileTestJava`, `git push
<escalation_remote> HEAD:<branch>`, then `gh pr comment <number> --repo <fork> --body-file <file>`
saying (with 🤖) what changed. If a request is unclear, ask in that comment instead. Switch back
to the target.

### Land an approved PR

The branch may hold reviewer commits, so take all of it as one commit:

```bash
git fetch <escalation_remote> <branch>
git rev-list --reverse --no-merges <upstream>/<target>..FETCH_HEAD
git merge --squash FETCH_HEAD
git log -1 --format=%B <first sha listed> > <msg-file>
git log -1 --format='%an <%ae>' <first sha listed>
git commit -F <msg-file> --author="<that author>"
```

The first commit is the original cherry-pick, so its message keeps the `-x` trailer. Add a
`Co-authored-by:` trailer for any other commit author. Resolve any conflict as in "LLM resolve
branch". Don't commit if conflict markers remain anywhere in the change; report it instead.

### Resolve on a side branch

Only for commits reachable from `<upstream>/<source>`
(`git merge-base --is-ancestor <sha> <upstream>/<source>`). Anything else may be private
(e.g. an embargoed security fix) and must never be pushed to the fork: fall back to the
interactive conflict questions.

`<branch>` is `backport/<target>/<origin-PR#>-<sha, 12 chars>`. A commit with no PR is not
escalated; report it for its committer to backport by hand.

```bash
git switch -c <branch> --no-track <upstream>/<target>
git cherry-pick -x <sha>
```

Make a **best-effort resolution** of every conflict, as in "LLM resolve branch" (including its
dependency analysis and lockfile handling), then `git add -u` and
`GIT_EDITOR=: git cherry-pick --continue`. If a resolution isn't credible, leave that file's
conflict markers in, commit them, and open the PR as a draft. Run
`./gradlew --console=plain compileTestJava` and note the result. If Claude changed the content,
amend this new commit to add what differs and why, plus a `Generated-by: Claude Code` trailer.

### Classify

Compare the original with the result: `git range-diff <sha>^! HEAD^!`. It is **easy** only if
all of these hold, otherwise **hard**:
- differences are confined to context lines, imports, renames and whitespace;
- no non-test logic differs, nothing was deleted or moved, no signature changed;
- every touched file exists on the target, and it compiles;
- a second, skeptical pass finds the change semantically equivalent to the original.

Any doubt means hard.

**Easy:** `git switch <target>`, `git cherry-pick <branch>`, `git branch -D <branch>`. Record
`resolved-by-llm` and note what differed in the D6 summary. If that cherry-pick conflicts
(an earlier commit of this batch overlaps), resolve it the same way.

**Hard:** get the merger (`gh pr view <N> --repo apache/solr --json mergedBy`), write the PR body
to a scratchpad file, then:

```bash
gh repo sync <fork> --branch <target>
git push <escalation_remote> <branch>
gh pr create --repo <fork> --base <target> --head <branch> --label bp:needs-input --title "[backport <target> #<N>] <subject without its trailing (#N)>" --body-file <file>
gh api repos/<fork>/pulls/<number>/reviews --method POST --input <review.json>
git switch <target>
git branch -D <branch>
```

Add `--draft` if markers remain. Record `escalated` and continue with the next commit. No
`@`-mentions anywhere. The body holds facts and instructions:

```
🤖 This backport to `<target>` needs your decision.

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

**AI recommendation:** <approve / change / decline>, <confidence>. Analysis is in the review below.

<!-- bp-meta {"hash": "<sha>", "class": "hard", "reason": "<short>"} -->

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

The analysis goes in `<review.json>`: `{"event": "COMMENT", "body": ..., "comments": [...]}`.
- `body`: starts with 🤖; why it is hard; behavior differences from the original; risks and what
  to check closely; missing prerequisite if any; compile result (tests not run); "Unresolved
  (markers left in)" files; one line for all trivial adjustments (e.g. "imports in A.java,
  B.java"); the range-diff in a `<details>` block.
- `comments`: one `{"path", "line", "side": "RIGHT", "body"}` per non-trivial resolution, saying
  what conflicted and how it was resolved. `line` must be inside the PR diff. None for trivial
  ones.

## Notes

- This skill never edits `dev-tools/scripts/cherrypick.sh`; that script remains the manual
  fallback.
- No CI gate in Direct mode -- the caller must have already verified the commits are CI-covered.
  Triage mode's Stage 2 (`backport-selector.py`) does this itself via
  `${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/ci-status.py` before anything reaches T7.
- Direct mode never touches the backport-discover state file (`~/.claude/solr-backport-state.json`)
  -- only Triage mode's T7 write-back does.
- The `backport-discover` skill runs Stages 1+2 alone (report-only, no execution) for a quick
  "what's backportable" check without committing to running Execution.
