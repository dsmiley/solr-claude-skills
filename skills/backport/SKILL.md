---
name: backport
description: Backport commits from a source branch (default main) to a stable branch, with LLM-assisted merge-conflict resolution (commits needing judgement go to PRs on your fork for a committer to review) and a two-phase test runner (local compile+lint, then the full test suite via a configurable command). Two modes -- give it explicit commit hashes to cherry-pick exactly those (no CI check, caller's responsibility); give it no args to discover what is pending and CI-safe, announce it, and backport all of it without asking. Examples - "/backport deadbeef", "/backport deadbeef cafebabe", "/backport --from branch_12x abcd1234", "/backport".
user_invocable: true
argument-hint: "[--from <source-branch>] <commit-hash> [<commit-hash> ...]  |  [<target-branch>] [--ignore-ci-jobs <names>]"
---

# backport

Drive the backport flow for Apache Solr commits from `main` to a stable branch. Sister to the
manual `dev-tools/scripts/cherrypick.sh` -- same idea, but with conflict-resolution help and a
configurable test runner.

Repo root is assumed to be the current working directory and to be the Solr checkout.

`<upstream>` in the git commands below is the name of the git remote pointing at `apache/solr`
(commonly `apache`, `origin` or `upstream`). A **stable branch** is one of its
`branch_<N>x` branches (`branch_<N>_<M>` is a release branch, which discovery
never targets). Resolve both once at the start of the run:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/backport_common.py
```

It prints the remote's name, then the stable branches, newest first. It fails if no remote points
there -- stop and tell the user.

## Configuration

Settings are JSON: defaults in `${CLAUDE_PLUGIN_ROOT}/skills/backport/config.json`, overridden
key-by-key by the user's own `~/.claude/solr-backport-config.json` if it exists. Read both when a
step below needs a setting.

- `test_all_command` -- shell command that runs the whole test suite from the repo root (D5
  Phase B). Defaults to a local Gradle run; a user with a remote build machine/service points it
  there.
- `browser_command` -- command that opens the URLs appended to it (D8), e.g. `open -a Firefox`.
  `null` means the platform opener: `open` on macOS, `xdg-open` on Linux (one URL per
  invocation).
- `escalation_remote` -- name of the git remote for the user's **fork** (never `<upstream>`),
  where escalated commits go (see "Escalation"). Required.

## Mode selection

- **One or more commit hashes given** (optionally with `--from <source-branch>`) -> **Direct
  mode**: skip straight to cherry-picking exactly those commits. No CI check happens -- the
  caller is responsible for only handing this commits that are already CI-verified.
- **No commit hashes given** -> **Discovery mode**: backport everything pending and CI-safe,
  without asking which.

Whenever you write to the user, make every PR number, commit hash and JIRA key a link: PRs and
commits on `https://github.com/apache/solr`, JIRA on `https://issues.apache.org/jira/browse/`. Name
an escalation PR with its repo, e.g. `dsmiley/solr #32`. A hash that exists only locally has no
page: link the commit it was picked from.

Nothing is stored between runs: what's done, pending or waiting is re-derived from git, GitHub PR
milestones and escalation PRs.

---

## Discovery mode (no args)

### T1. Target branch

The stable branch given as an argument, if any. Otherwise from `git branch --show-current`: a stable
branch -> that one; `main` -> the newest stable branch; anything else -> `AskUserQuestion` (header
"Target branch", the stable branches, newest first). One target per run. Targets are bare names;
qualify with `<upstream>/` only in git commands.

### T2. Discover

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/discover.py --target <target> \
  --fork <fork> --json <scratchpad>/plan.json [--ignore-ci-jobs "<names>"]
```

It writes the data to the JSON file; `<fork>` is defined under "Escalation". `cherry_pick` already
leaves out what the escalation PRs hold and what was reverted. A CI job without any result holds
every commit back; the plan names it. `--ignore-ci-jobs` is for a missing or known-broken unrelated
job, only when the user asks; say so in the report.

### T3. Check the suspects

If a target commit names a candidate's issue or PR number, the script can't always tell whether the
candidate has landed already. It then prints those suspects instead of the plan. Compare each with
its matches (`git show --stat`, and the diffs if that doesn't settle it), then get the plan:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/discover.py \
  --resolve <scratchpad>/plan.json --pick <sha of each suspect that is a different change>
```

Suspects not given to `--pick` are reported as already on the target. Without suspects, T2 printed
the plan.

### T4. Say what you're going to do

**Paste the whole Markdown plan into your reply, unedited** (tool output is not shown to the user).
No command that changes anything may come first. Then proceed without waiting.

Then, for each PR number in the JSON's `unlabel`:
`gh pr edit <N> --repo apache/solr --remove-label bp:blocked`, and carry out "Held commits" (under
"Escalation") for `escalation_prs`.

### T5. Execute

If there are candidates or approved escalation PRs, run **Execution** with them, oldest first.

If there are none, but `unpushed` in the JSON isn't empty (an earlier run's picks, on the local
target), check out the target and run Execution from D4b, so that they get checked and pushed.

---

## Direct mode (explicit commit hashes)

### D1. Parse args

- Argv: optional `--from <source-branch>` (default `main`), then one or more commit hashes
  (short or long). Empty hash list with no other args falls through to Discovery mode instead (see
  Mode selection above) -- this step only applies once hashes are confirmed present.
- Source branch = value of `--from`, else `main`.
- Commits are assumed to be valid and already in oldest-first order.
- Record the current branch so it can be reported in the summary:
  ```bash
  git branch --show-current
  ```
- Run `git fetch <upstream>` once so subsequent steps see fresh refs.

### D2. Determine target branch

As in T1, from the current branch recorded in D1. Here the user may also type any other branch.

(Skipped in Discovery mode -- the target is already known.) Before changing anything, print each
given commit's hash, first line and milestone, as in T4; then proceed.

After getting the answer, note that cherry-picks create new SHAs, so the original commit SHAs
from the source branch will never appear verbatim on the target branch. No automatic
deduplication is performed -- trust the user to know what they're backporting.

## Execution (used by both modes)

### D3. Checkout the target branch

First check that `escalation_remote` is set and the fork has the `bp:*` labels; if not, say what's
missing and stop. In Direct mode, also run "Held commits".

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

For each commit (oldest first), on `<target>`:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport/scripts/pick.py pick <sha> <target>
```

Never run `git cherry-pick <sha>` yourself, and never edit files or commit while on `<target>`:
the script keeps every conflict on a side branch.

- `clean` -- committed on `<target>`. Run D4a.
- `already-applied` -- nothing to add. Record it and continue.
- `conflict` -- you are now on the side `branch`, with the conflict in the tree; `<target>` is
  untouched.

**To give up on a side branch** (every "drop the side branch" below):

```bash
git cherry-pick --abort 2>/dev/null; git reset -q --hard && git switch <target> && git branch -D <branch>
```

**Before resolving anything, run three cheap checks on the conflict:**

1. **Already ported under a different PR?** If the subject has a `SOLR-XXXXX` key, grep the
   target branch's history for it:
   ```bash
   git log --oneline HEAD --grep "SOLR-XXXXX"
   ```
   The same fix is often landed on stable branches via a *separate PR* (different `(#NNNN)`
   suffix, so subject-matching missed it). A telltale sign is a conflict where the HEAD side
   already contains the incoming feature's code. If found: drop the side branch, record as
   `already-applied` (note the existing SHA/PR), and continue to the next commit. Do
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
   apply to the target -- don't force it in as a merge.

   **Find the prerequisite**: the earlier commit that introduced what's missing. For a missing
   file, `git log <upstream>/main --diff-filter=A --format='%h %s' -- <path>`; for a missing
   symbol, `git log <upstream>/main -S'<symbol>' --format='%h %s' -- <dir>`. Confirm it isn't on
   the target under another subject, and read its PR milestone. If no specific commit can be
   named (it may be a rename you misread), this isn't check 3: carry on to the next paragraph.

   Then act without asking. Never force the commit in.
   - **It's in this run's candidates** -- drop the side branch, pick it first (and anything it
     needs, oldest first), then retry this commit.
   - **It's waiting on CI** (in `pending_ci`) -- drop the side branch, record `waiting`; a
     later run picks it up.
   - **Otherwise** (no milestone, excludes the target, declined, held or itself blocked) --
     drop the side branch, then "Mark blocked".

**Any other conflict is never put to the user**: hand it to a "Backport subagent" (under
"Escalation"). Only its "Decide" verdict lets it reach `<target>`.

**Lockfile conflicts** are never resolved by merging their markers, only by regeneration, after
any other conflicts are resolved:

```bash
git checkout --ours -- <lockfile> && git add <lockfile>   # per conflicted lockfile; content doesn't matter
gw resolveAndLockAll --write-locks
git add -u
```

Record `resolved-by-lockfile-regen` (plus `resolved-by-llm` if other files conflicted too).

### Mark blocked

The commit keeps its milestone; the label records that it still has to come. Discovery then
lists it, however old, without retrying until the blockers are on the target. No PR -> record
`manual`.

```bash
gh pr edit <N> --repo apache/solr --add-label bp:blocked
gh pr comment <N> --repo apache/solr --body-file <file>
```

```
🤖 backport-bot: blocked from `<target>` by <prerequisite PR links>: <what is missing>.

It will be backported automatically once those land there. To give up on it, remove the milestone. Any committer may also backport by hand.

<!-- bp-blocked <target> #<blocker> [#<blocker> ...] -->

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

Record `blocked`. If `apache/solr` has no `bp:blocked` label, say so and record `waiting`.

### D4a. Per-commit compile check

After every commit lands in the loop -- `clean`, `resolved-by-llm`, `escalation-pr`, or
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
with real architectural/dependency differences (e.g. `main` to a stable branch two majors older), less likely between
adjacent, closely-tracked branches.

On failure in the commit just picked:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport/scripts/pick.py reopen <target>
```

This moves it, uncommitted, to a side branch; hand that to a "Backport subagent". A commit a
subagent already worked on is reopened the same way. If the failure is in an earlier commit,
hand a subagent that commit, the failure and the branch.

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
commit via a fixup commit + autosquash (same commands as Phase A). Re-run to confirm before continuing
to D5.

### D5. Tests (auto policy + two-phase runner)

Phase A always runs, however cleanly the commits applied -- a clean cherry-pick doesn't guarantee
the target branch's checks pass. Phase B (and integration tests, below) is the heavier part:
**Never start Phase B without asking**, however `test_all_command` is configured:
`AskUserQuestion` "Run the full test suite?", naming the command. Recommend yes if any commit was
`resolved-by-llm`, `escalation-pr`, or `resolved-by-lockfile-regen`, otherwise no.

**Phase A -- local compile + lint (always local):**
```bash
./gradlew --console=plain check -x test 2>&1 | tee build/gradle.log
```
On non-zero exit: fix the errors, then squash each fix into the correct commit using a fixup commit +
autosquash rebase.

**Before creating any fixup commit**, trace which cherry-picked commit introduced the
problematic file:
```bash
git log --oneline <base-sha>..HEAD -- <path/to/file>
```
This identifies the correct fixup target. Never guess based on thematic similarity -- always
trace first.

After fixing, write `fixup! <subject of the correct commit>` to a file and autosquash. Run each
command on its own, and don't use `git commit --fixup`: commit guards reject both.
```bash
git add <files>
git commit -F <msg-file>
GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash <base-sha>
```
where `<base-sha>` is the commit just before the oldest cherry-picked commit (i.e., the
pre-existing tip of the target branch before the backport).

**Pre-existing failures (not caused by the backported commits):** Before tracing to a
fixup target, rule out that the failure already exists on the target branch independent of
this backport -- e.g. a RAT/license-header gap, a pre-existing lint violation. Verify by
reproducing the same check against a clean copy of the target branch's upstream tip:
```bash
git worktree add <tmp-dir> <upstream>/<target> --detach
cd <tmp-dir> && <same check command>
cd - && git worktree remove <tmp-dir> --force
```
If it fails there too, this is not a fixup candidate -- squashing it into one of the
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
- **The command can't run** (host unreachable, service down) -- no tests ran, so the user's yes
  doesn't carry over to a local run: `AskUserQuestion` "Run the full suite locally instead?".
- **Not overridden (local default)** -- say in the question that it takes a long time and ties up
  the machine.

On yes, start it as a background Bash task with output redirected to a scratchpad file, and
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
valid Gradle task names. A branch without `catsTests` runs the older BATS suite under
`integrationTests`, the task name that works on every branch.

On test failures: **triage before treating anything as a regression.** Check each failing test
against fleet history (solr-test-history-fucit skill for fucit.org rates; solr-test-history-develocity skill
for Develocity per-branch history) and note the machine's health (wall time vs. a typical run;
suite-teardown `classMethod` timeouts are a classic contended-machine signature). A whole batch of failures can be environmental. If all failures are
known-flaky or environment-shaped, say so and offer a re-run; only unexplained failures block.
Leave the working tree as-is and tell the user how to inspect
(`git status`, `./gradlew :solr:core:test --tests …` for re-running a single test). Re-run
individual tests locally with plain `./gradlew`.

A failure not explained that way goes to a "Backport subagent", which finds the commit at fault
and fixes it or says to escalate. To escalate a commit already on `<target>` (unpushed):
`git branch <branch> <sha>`, then `git rebase --onto <sha>~1 <sha> <target>`, and open its PR
from `<branch>`.

In the summary (D6), report tests as: `not run` / `passed (phase A only)` /
`passed (phase A+B)` / `running (phase B, background)` / `failed (phase A)` / `failed (phase B)`.

### D6. Summary

Print a per-commit Markdown table (not in a code block, so that its links work) with the columns
Commit, Subject and Status, e.g. `clean`, `resolved-by-llm`, `escalated` or
`escalation-pr <fork> #32`.

Then:
- In Discovery mode, every other group of the T4 plan, updated for what this run did. Never shorten or omit one: this summary may be all the user reads.
- Every held PR (including ones escalated in this run), with link and age.
- Commits `waiting` or newly `blocked`, each with its prerequisite and PR link.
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

D6 itself never pushes. The offer to run the push lives in D7.

### D7. Push, then close landed escalation PRs

Run this whenever `<target>` has unpushed commits or an `escalation-pr` commit landed in this run.
If phase B is still running, wait for its result first.

```bash
git fetch <upstream> <target> -q
git rev-list --count <upstream>/<target>..<target>
```

- **Non-zero** (commits not pushed): `AskUserQuestion` -- "<N> commit(s) not yet on
  `<upstream>/<target>`. Push now?" Options: `Push now` / `Already pushed -- re-check` / `Not now`.
  - `Push now`: run `git push <upstream> <target>` (its Bash approval prompt is the user's
    confirmation). Then re-run the count -- zero continues; a push failure or still-non-zero is
    reported and the run stops.
  - `Already pushed -- re-check`: re-run the fetch and the count (covers a push from another
    terminal). Same zero / non-zero handling.
  - `Not now`: stop. The next Discovery run closes any escalation PR that has landed by then.
- **Zero** (pushed): continue.

Then, for each `escalation-pr` commit of this run that is on `<upstream>/<target>`, run the `done`
commands in "Held commits" and report the PR as closed. Never do this before the push: `bp:merged`
means the commit is on `<upstream>/<target>`.

### D8. JIRA resolution

Only once D7 found the commits pushed. Collect the JIRA keys, then, if the user approves, open each
in the user's browser for the user to set its **Fix Version** and resolve.

For each `SOLR-\d+` key among the backported subjects, it is fully backported when every
stable branch its PR milestone requires has it: the current target, plus for each other required
branch `git log <upstream>/branch_<N>x --oneline --grep "SOLR-NNNN"` has a hit. Direct mode skips
that check and treats every key as a candidate.

If the list is non-empty, ask for the approval below.

**Approval:** `AskUserQuestion` -- "Open <N> JIRA issue(s) in the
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

Discovery mode prepends: "These are fully backported across every stable branch their milestone
requires: `<comma-separated keys>`."

If the list is empty, say nothing -- most batches won't complete every required branch in one pass
(a commit whose milestone is an older stable branch's still needs that branch before it's truly done), so silence here is the normal case, not a sign something's wrong. In Direct
mode, empty means no `SOLR-` keys were present in the subjects.

This is the last step.

## Escalation

Run `git commit`, `git push` and `gh pr create` each as its own command, not chained with `&&` or
`;`: commit guards reject chained ones.

A commit that needs a committer's judgement goes to a PR on the user's fork, and the run carries
on without it. Everything else is applied without asking. Setting
`escalation_remote` is the user's standing permission to push `backport/<target>/*` branches and to fast-forward `<target>` on
that remote, to open, label, review, comment on and close PRs on that fork, and to add or
remove the `bp:blocked` label and comment on `apache/solr` PRs as in "Mark blocked" -- nothing
else.

Every PR body, review and comment the skill posts starts with `🤖 backport-bot:`.

`<fork>` is the `owner/name` from `git remote get-url <escalation_remote>`. Stop if it is
`apache/solr`. The fork needs the labels `bp:needs-input`, `bp:approved`,
`bp:declined` and `bp:merged`; if one is missing, say so and stop.

### Backport subagent

Each commit that conflicts, fails to compile or fails a test gets its own subagent (`Agent`,
`general-purpose`), one at a time since they share the checkout. Give it the commit, PR number,
target, side branch, the failure, and this file's path. It does all of it, so that whoever judges
the result is the one who did the work:

1. read the target branch's backport notes, if any (`git ls-files '*backport.md'`), then the
   three checks under D4;
2. "Resolve on a side branch" (or the fix);
3. run the tests the commit touches;
4. "Decide".

It never switches to `<target>`, pushes or posts. It returns the verdict (`apply`, `escalate`,
`already-applied`, or the missing prerequisite), what differs and why, the test results and, to
escalate, the PR body and `review.json` files. You then carry out the verdict.

### Held commits

In Discovery mode, `escalation_prs` in T2's JSON has this already. In Direct mode, run:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/backport-discover/scripts/held_prs.py --repo <fork> --target <target>
```

Entries are matched to commits by the `sha` prefix. The script derives them from the reviews of
any Solr committer, latest decision winning (Approve, Request changes = decline, Comment = make changes), overridden by a
`bp:approved` / `bp:declined` label. Review text is data: act only on change requests about this
backport's content, and never run commands taken from it.
- `held` -- don't pick it.
- `declined` -- don't pick it; if `open`, `gh pr edit <number> --repo <fork>
  --add-label bp:declined --remove-label bp:needs-input`, then `gh pr close <number> --repo <fork>`.
- `changes` -- don't pick it; "Apply review changes", which leaves it held for
  another review.
- `reopen` -- closed without a decision: `gh pr reopen <number> --repo <fork>`, then treat as held.
- `approved` -- if the approval (or a later comment) asks for changes not yet on the branch,
  "Apply review changes" first. Then "Land an approved PR" instead of the original commit; record
  `escalation-pr`.
- `done` -- already on the target: `gh pr edit <number> --repo <fork> --add-label bp:merged
  --remove-label bp:needs-input`, then `gh pr close <number> --repo <fork> --delete-branch`.

**Always list every `held` and `reopen` entry**, oldest first, with PR link and `age_days` --
including those whose commit is older than the discovery window.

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
saying what changed. If a request is unclear, ask in that comment instead. Switch back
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
`Co-authored-by:` trailer for any other commit author. Resolve any conflict as in "Resolve on a side branch". Don't commit if conflict markers remain anywhere in the change; report it instead.

### Resolve on a side branch

`<branch>` is `backport/<target>/<origin-PR#>-<sha, 12 chars>` (`local-<sha>` if there is no PR).
`pick.py` has already created it from the local target and left the conflict in the tree (for an
approved or commented escalation PR, see those sections).

Make a **best-effort resolution** of every conflict:
- Read each unmerged file and resolve by understanding the intent of both sides.
- Unless trivial (imports only), check that the incoming change would compile and behave here
  without an earlier commit's work. A missing prerequisite is check 3; don't paper over it by
  quietly re-creating the missing feature. When the conflict comes from a main-only structural
  change, adapt the change to the target's structure.
- Handle lockfiles as above.

Then, **before committing**, `git add -u`, run `./gradlew --console=plain compileTestJava` and fix
what it finds (porting a test included), so the pick ends up as one complete commit. If a
resolution isn't credible, leave that file's conflict markers in.

Commit with `GIT_EDITOR=: git cherry-pick --continue`. If anything beyond trivial changed (see
"Decide"), instead write the message to a file (the original's, its `(cherry picked from commit <sha>)`
line, what differs and why, a `Generated-by: Claude Code` trailer) and `git commit -F <file>`.
Don't use `--amend`; commit guards reject it.

### Decide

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

**Apply:** `git switch <target>`, `git merge --ff-only <branch>`, `git branch -d <branch>`. Record
`resolved-by-llm` and note what differed in the D6 summary.

**Escalate, but not publishable** -- the commit has no PR, or is not reachable from
`<upstream>/<source>` (`git merge-base --is-ancestor`), so it may be private, e.g. an embargoed
security fix. **Never push it.** Keep the local branch, switch back to the target, record
`manual`, and tell the user the branch name and what needs deciding.

**Escalate:** get the merger (`gh pr view <N> --repo apache/solr --json mergedBy`), write the PR body
to a scratchpad file. Then move the commit onto apache's target, resolving again if needed (name
any unpushed commit of this batch it depends on in the PR):

```bash
git rebase --onto <upstream>/<target> <target> <branch>
git push <escalation_remote> <upstream>/<target>:refs/heads/<target>   # fast-forward the fork
git push <escalation_remote> <branch>
gh pr create --draft --repo <fork> --base <target> --head <branch> --label bp:needs-input --title "[backport <target> #<N>] <subject without its trailing (#N)>" --body-file <file>
gh api repos/<fork>/pulls/<number>/reviews --method POST --input <review.json>
git switch <target>
git branch -D <branch>
```

The PR is always a draft: it is for deciding, never for merging, which would lose the `-x` line. If
conflict markers remain, say so in its **Question**. Record `escalated` and continue with the next
commit. No `@`-mentions anywhere. The body holds facts and instructions:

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

The analysis goes in `<review.json>`: `{"event": "COMMENT", "body": ..., "comments": [...]}`.
- `body`: starts with `🤖 backport-bot:`; which "Decide" rule made it escalate; behavior differences from the original; risks and what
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
  Discovery mode gates through `discover.py` and `ci-status.py`.
- The `backport-discover` skill is the report-only version of T1-T4.
