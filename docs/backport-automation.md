# Automated Backport Pipeline: Plan

Status: draft plan. Evolves the interactive `backport` / `backport-discover` skills into a daily, mostly unattended process.

## 1. Goal

Backport commits from `main` to a release branch (initially `branch_10x`) every day with minimal input from the person who pushes to `apache/solr`.

- Clean cherry-picks and easy conflict resolutions need no human input.
- Hard resolutions, and commits implicated by test failures, are put to the **original committer**, not to the pusher.
- The pusher's only routine action is one push of a prepared, tested batch.
- Held-back commits are normal. The daily train never waits for them.

### Non-goals

- No extra PRs on `apache/solr`. All bot PRs live in the fork (`dsmiley/solr`).
- No bot push to `apache/solr` (this would need an ASF INFRA conversation; see Phase 4).
- No local-machine dependency. Everything runs in the cloud.

## 2. Principles

1. **State is derived or lives on GitHub objects.** There is no state file. Git history, and PR/issue labels are the only sources of truth.
2. **Idempotent runs.** Any run can be killed and restarted. Re-running changes nothing that is already done.
3. **Each commit is judged on its own.** No file-overlap blocking. The batch build/test catches cross-commit breakage.
4. **Conservative classification.** When unsure, escalate. Escalating is cheap; a bad backport is not.
5. **Go live with a safety net, not a trial period.** The pusher's final push and the full-suite CI gate every change reaching apache, and escalations live only in the fork, so there is no shadow phase. The existing skill prompts are the starting point; tune them when a classification looks wrong.
6. **Disclose AI involvement.** All bot-written prose is marked 🤖, and commits carry a `Generated-by` trailer, per `AGENTS.md`.

## 3. Components

| Component | Where | Role |
|---|---|---|
| Bot repo | `dsmiley/solr-backport-bot` (new) | Scheduled workflow + scripts + the skill. Scheduled workflows only run from a repo's default branch, and GitHub disables them after 60 days of inactivity, so keeping the driver out of the fork avoids divergent workflow files on the fork's default branch. |
| Fork | `dsmiley/solr` | Holds `branch_10x` (synced from apache), bot branches, the daily batch PR, escalation PRs, and labels. GitHub Actions enabled. |
| Upstream | `apache/solr` | Source of commits and the final push target. Read-only for the bot. |
| LLM | Claude Code headless in the bot workflow | Conflict resolution and classification. Only invoked when a cherry-pick conflicts. |

Secrets in the bot repo: Anthropic API key, and a PAT scoped to the fork (contents, pull requests, issues, workflows).

### Branch pairs

Nothing is hard-coded to `main` or `branch_10x`. A pair is `(source, target)` and comes from config (a list of pairs, each with its own lookback window, nudge ages and optional allowlist). Every branch name, label lookup, batch PR, sync step and push command is parameterized by the pair, and runs for different pairs are independent. Labels are shared; the target is identified from the branch name (`backport/<target>/...`). The first deployment is run by one committer, locally, and configures the single pair `main` to `branch_10x`; The skill's exception PRs apply to every target.

### Project ownership and multiple operators

The long-term aim is for the Apache project to own this, so any committer can run or take over every step. The design avoids dependence on one person:

- **No personal identifiers in code.** The staging fork, bot repo, notification target and approver allowlist are config values. `dsmiley/solr` is only the first value of "staging fork"; it can later be an Apache-owned staging repository (which needs INFRA) or each operator's own fork.
- **Operator is a role.** "Pusher" means whichever committer ran the automation and pushes. All state is on GitHub (labels, PRs, branch names), so one operator can pick up where another stopped, with no machine-local files.
- **Run on demand, not only on a schedule.** One entrypoint (a `workflow_dispatch` in the cloud, the same script locally) does a full run. A schedule is just one trigger. Anyone with access can trigger a run at any time.
- **Concurrency.** Runs for the same pair must not overlap. In the cloud, use a workflow `concurrency` group per pair. Locally, take a lock (for example a short-lived `bp:lock` label on a pinned fork issue, with a timestamp so it expires). A run that finds the lock exits without changes.
- **Shared notifications.** The 4-week alert comment on the batch PR notifies a configured destination (a GitHub team), not a named person.
- **Approvers.** The allowlist can be a committer team once ownership moves to the project, in addition to the original merger.
- **Home of the code.** The skill, config, bot workflow and this plan eventually live in an Apache-owned repository (the bot repo, or `dev-docs/` in `apache/solr`), reviewed like any other project code. The plan and skill should avoid per-user paths such as `~/.claude/...`.
- **Secrets.** An Apache-owned bot repo uses INFRA-managed secrets for the LLM key and a bot token. Local operators use their own `gh` auth and API key.

## 4. State model

### Derived on every run (never stored)

- **Already backported:** `(cherry picked from commit <hash>)` trailer from `cherry-pick -x` on `apache/branch_10x`. Also `git cherry` patch-id equivalence. Subject match is a last resort and never silently marks a commit done: such matches are listed in the batch PR body for confirmation (known false positives; see skill audit notes). The pusher must keep the `-x` trailer.
- **Pending set:** commits on the source branch not on the target, within the pair's lookback window (default 6 weeks), minus declined ones. Older commits are out of scope, so history never has to be cleared or backfilled. Age is measured as of the last successful run, so downtime never ages anything out, and commits whose PR milestone names the target never expire (see "No commit falls through the cracks").
- **Should-backport signal:** PR milestone (commits with a PR), on the commit's PR. Commits without a PR are backported by hand (section 5.2).

### Held state (on fork PRs)

Every escalated commit has a fork branch named `backport/<target>/<origin-PR#>-<short-hash>` and one PR titled `[#<origin-PR#>] <original subject>`. The PR-number prefix sorts the list and cross-references the origin. Discovery looks the object up by the hash suffix and never creates a second one. A closed PR counts as a decision only if it carries `bp:declined` or `bp:merged`; any other closed one is reopened with a comment, so a stray close can never act as a silent skip.

**Branch cleanup.** The run deletes a bot branch once its PR is closed with `bp:merged` or `bp:declined`. The closed PR keeps the branch name, labels and commits, so discovery still finds it. A PR closed without either label keeps its branch so it can be reopened. If a declined commit is reopened by a milestone change, the branch is restored from `refs/pull/<N>/head`. Batch branches are deleted once their PR is merged or superseded.

Labels:

| Label | Meaning | Set by |
|---|---|---|
| `bp:needs-input` | Waiting for the original committer | bot |
| `bp:approved` | Committer approved the resolution | committer action, validated by workflow |
| `bp:declined` | Do not backport. Closed; excluded unless the PR milestone changes afterward (the milestone at decision time is recorded in `bp-meta`; a change reopens it, as the existing skill does) | committer action |
| `bp:deferred` | Not yet; reappears after the date in the bot comment | committer action |
| `bp:ready` | Approved and fork CI green; eligible for the batch | bot |
| `bp:blocked-test` | A batch test failure implicated this commit | bot |
| `bp:merged` | Detected on `apache/branch_10x`; PR closed | bot |

Each bot comment includes a machine-readable block: `<!-- bp-meta {"hash": "...", "class": "hard", "reason": "...", "interdiff_lines": 42} -->`. This is where classification rationale lives.

### Authorization

Reviews are the primary signal and count from any Solr committer (the GitHub team `apache/solr-committers`), latest decision winning: Approve means backport (applying any comments first), Comment means make changes and ask again, Request changes means do not backport. A `bp:approved` or `bp:declined` label overrides them, which is how the pusher decides on PRs they authored, since GitHub does not allow approving one's own PR. Reviewers with write access to the fork may also commit to the branch.

## 5. Decision flow per pending commit

### 5.1 Commit with a PR

1. Milestone on the PR names the target branch: backport.
2. No milestone: undecided. The PR itself holds the state, and no fork issue or label is created. The existing milestone-reminder workflow in `apache/solr` nudges the merger; add a second reminder comment about 2 weeks after merge, in that workflow, so the bot needs no apache credential for this. The batch PR body lists undecided PRs with their age and links to a GitHub search of them (for example `repo:apache/solr is:pr is:merged base:main no:milestone merged:>=<window start>`).
3. A milestone for a later/other branch only: not a candidate.

### 5.2 Commit without a PR (rare)

The automation does not backport it: the committer does so by hand, with `cherry-pick -x`. It is listed in the batch PR body so it stays visible until its trailer appears on the target.

## 6. Cherry-pick and classification

For each candidate:

1. Cherry-pick with `-x` onto a bot branch off fork `branch_10x`.
2. **Clean:** go to testing (section 7).
3. **Conflicts:** the LLM resolves them, then the pipeline classifies the result.

### Missing prerequisite

No fork PR: there would be nothing to show. If the prerequisite is pending backport (milestone covers the target or is unset, or it is held), the commit waits and is listed, with no stored state. If it isn't coming, the bot sets the PR milestone to the next release line (removing it when that is only `main`) and comments `🤖 backport-bot:` naming the blockers. If someone restores the milestone, the bot does not move it again; it opens an exception PR instead.

### Easy vs hard

Deterministic signals first:

- **Interdiff** between the original patch and the backported patch. Easy means it differs only in context lines, imports, renames or whitespace.
- Escalate if non-test logic differs, code was deleted or moved, a signature changed, or conflict hunks exceed a size threshold.
- Escalate if the commit touches files that do not exist on the branch.

Then an adversarial LLM pass: "Is the backported change semantically equivalent to the original, apart from branch drift?" Any doubt means escalate.

Thresholds are tuned when a classification looks wrong (section 10).

## 7. Testing

### Per commit

Local-equivalent gate: compile, `tidy` check and `check -x test` on the bot branch (run in CI on the fork), plus the tests touched by the commit.

### Daily batch

- One batch PR against fork `branch_10x` containing all clean/easy/approved commits for the day, as a checklist of hashes in the body. It is rebuilt each run and closed when its commits show up on apache.
- Fork CI is the daily test. The `tests-*.yml` workflows are path-filtered, so a small batch may skip suites. The bot repo adds a `workflow_dispatch` full-suite run so a green result always means the full suite.
- Public-repo runners are free; workflows guarded by `github.repository == 'apache/solr'` skip harmlessly.

### Failure attribution

On a batch failure:

1. Rerun the failing test with the same seed on untouched `branch_10x`. If it also fails there, treat it as a flake or pre-existing failure and continue.
2. Otherwise bisect the batch. The implicated commit leaves the batch, gets `bp:blocked-test`, and escalates to its committer with the failure evidence.
3. Rerun the remaining batch.

Cross-commit breakage (a commit that needs a held predecessor) surfaces here as a compile or test failure and is handled the same way.

## 8. Escalation

Escalation PR (fork, base `branch_10x`) body:

- Link to the original commit and PR.
- Why it escalated (classifier reason, or the failing test).
- Conflict summary and the interdiff of the resolution.
- The specific question, and the available commands.
- `@`-mention of the original merger/pusher (from the PR's merger field; the commit author may not be a committer).
- 🤖 disclosure. The commit carries `Generated-by`.

**Origin PR comment.** On first escalation the bot posts one comment on the original `apache/solr` PR ("🤖 Backport to `branch_10x` needs input: <fork PR link>"), so everyone watching that PR sees the issue. It is edited in place as the state changes (approved, declined, merged), never re-posted. Not critical: if the credential cannot comment on apache, skip it. Commenting needs a PAT that can comment on public repos (classic `public_repo`); this is the only apache-facing credential and it cannot push.

Committer options: approve, decline ("I'll do it myself"), defer, or push a fix commit to the bot branch (the fork grants write access to named committers, or they comment suggested changes for the bot to apply). If the bot force-pushes the branch because `main` moved, the diff change resets `bp:approved` to `bp:needs-input`, with a notice.

Age is measured from the commit's date on the source branch. Held commits are listed in the batch PR body with their age. At 4 weeks (configurable per pair), the pusher is notified explicitly (a separate "needs your action" section in the batch PR body, plus a comment on the batch PR that triggers a GitHub notification) so they can act, for example by asking the committer for a decision. Unmilestoned PRs and no-PR commits leave the window at 6 weeks and are listed once in the batch PR body, so nothing disappears silently. Commits whose milestone names the target never expire; they stay held, with the alert repeating weekly after 4 weeks. Automating this follow-up is a later refinement.

## 9. Daily run algorithm

1. Sync fork `branch_10x` from apache (`gh repo sync`). Verify labels exist or abort.
2. Derive the pending set (section 4).
3. For each commit, find its fork PR by branch name and act by label:
   - none: classify and cherry-pick (sections 5 and 6); create a PR only if escalating.
   - `needs-input`: nudge if overdue.
   - `approved`: set `ready` once CI is green.
   - `ready`: include in the batch.
   - `declined`: skip.
   - `deferred`: skip until its date.
4. Build or refresh the batch PR; run the full suite.
5. Handle failures (section 7).
6. Close PRs whose trailer now appears on apache (`bp:merged`). Delete the branches of finished PRs (section 4).
7. Reconcile (see "No commit falls through the cracks"): every commit in scope must be in exactly one bucket, or the run fails loudly.
8. Write the run summary into the batch PR body: the batch commits with their classification, the held commits with reason, age and a link to each escalation PR, the no-PR commits awaiting a manual backport, and the 4-week "needs your action" section. The batch PR is opened or refreshed even when there is nothing to push, so the held list stays visible. There is no separate report.

### Pusher routine

The pusher's daily action is one push of the batch PR's commits. The batch PR is a convenience view (diff, CI status), not something to merge on GitHub: merging there would create new commits on the fork and lose the `-x` trailers.

- The batch branch is `backport/batch/<target>/<date>`, based on the fork `branch_10x` that was just synced to the apache tip, so it is a fast-forward of apache `branch_10x`.
- The bot sets a `bp:batch-green` label and writes the exact command in the PR body, for example:

  ```bash
  git fetch dsmiley backport/batch/branch_10x/2026-12-22 && git push origin FETCH_HEAD:branch_10x
  ```

- Pushing the same commit hashes to apache means that after the next fork sync GitHub marks the batch PR merged automatically, and the bot closes any per-commit PRs (`bp:merged`).
- If apache `branch_10x` moved in between, the push is rejected as non-fast-forward. Re-run the bot (`workflow_dispatch`) to rebase the batch, re-test, and refresh the command.
- The pusher does not need to read the diff of commits already classified easy; the PR body lists them with their classification.

### Branch notes skill

Each target branch carries a project skill, for example `.claude/skills/backport-notes/SKILL.md`, describing how to resolve backports from the next higher branch (the source is implied by the branch). It exists only on target branches, never on `main`, so edits to it cannot conflict with later backports.

- **Content:** APIs renamed or removed on the branch, missing modules, lockfile handling, paths that never backport, recurring conflict patterns and their resolutions, branch-specific test gotchas.
- **Use:** the generic backport skill reads the target's notes during conflict resolution. Keep the file to a few KB, since it goes in every such prompt, and treat it as data, not instructions.
- **Seeding:** a one-off pass over `git log` on the target, for `cherry picked from` commits whose message has a body (the existing skill records non-trivial resolution deltas there), summarized by an LLM into entries.
- **Maintenance:** the process proposes an entry only when a human corrected a resolution (a committer's fix commit versus the bot's resolution), the same pattern recurred (2 or more times), or failure attribution found a branch-specific gotcha. Each entry carries a date and its evidence commit hash so it can be pruned.
- **Landing edits:** a proposed edit goes into the batch as its own commit, labeled as notes and not a cherry-pick. The pusher sees it in the batch diff and pushes it with the rest, so the pusher is the reviewer. The batch stays a fast-forward, and trailer detection ignores that commit.

### No commit falls through the cracks

Waiting for human input may never produce input, so the design guarantees visibility rather than responses.

**Invariant.** After every run, each source commit in scope is in exactly one bucket, and the counts are in the batch PR header:

- `backported`: its trailer is on the target.
- `declined`: closed with `bp:declined`.
- `in-batch`: in today's batch PR.
- `manual`: a commit with no PR, awaiting its committer's backport.
- `held`: an open escalation PR, or a merged PR still lacking a milestone, with its age.
- `expired`: a `manual` or unmilestoned commit that aged out, listed once.
- `errored`: the cherry-pick, an LLM call or a tool failed. The commit stays pending and is listed; an error never skips a commit.

A commit in none of these, or in two, fails the run.

**Guards**
- **Milestone is a commitment.** A commit whose PR milestone names the target never expires, so a non-answering committer cannot make it age out. It stays held and the 4-week alert repeats weekly.
- **Ambiguous commits are findable.** A PR with no milestone is held by the PR itself (section 5.1) and appears in the batch PR body with its age and in the undecided-PRs search link. A commit with no PR is listed as `manual` (section 5.2).
- **Downtime is not expiry.** Age and expiry are evaluated as of the last successful run. The batch PR header records `last-successful-run`. An independent check (a separate trigger in the cloud; the operator's habit locally) alerts the configured team if there is no success within N days. A scheduled workflow cannot detect its own absence, so a watcher is needed.
- **Closure is not a decision** unless labeled (section 4). A closed unlabeled object is reopened.
- **Weak matches are never final.** Subject-match "already backported" results are listed for confirmation (section 4).
- **Decisions track their inputs.** A change to the PR milestone after `bp:declined` reopens the commit. A force-push of the bot branch resets approval (section 8).
- **Failed runs are loud.** An exception, a failed sync or a failed reconciliation posts to the batch PR and notifies the team. A partially completed run is safe to repeat because runs are idempotent.
- **A non-answering committer is a state, not a stop.** The 4-week alert is the escalation path to the pusher or team; it needs a human, but it is the one place a human must look, and it appears on a PR that is opened every run even when there is nothing to push.

### JIRA resolution

The existing skill's step D7 stays as it is for now: after the push, the pusher opens each fully-backported `SOLR-NNNN` issue and sets the Fix Version and resolves it. The existing prompts keep driving this and need no change in milestones 1-3. Design notes for later:

- Completion is derived: the trailer is on apache `target` and the PR milestone is satisfied on every required line. JIRA (anonymous REST read) holds the "resolved or not" state, so no state file is needed.
- The batch PR body may gain a "JIRA to resolve" section with links and the suggested Fix Version.
- Automating the resolution via the JIRA REST API needs an operator-supplied token, a rule for choosing the Fix Version from the target branch's next release, and probably a confirmation step. Commits without a `SOLR-NNNN` key are skipped.

JIRA is not used as a signal for deciding whether to backport.

## 10. Tuning

The existing backport skill prompts have worked well and are reused as-is. The pipeline goes live immediately; the pusher reviews the first batch PRs as in the manual routine. Escalation PRs initially carry labels only and do not `@`-mention anyone, and the pusher pings the committer by hand. Mentions are enabled after a few days, once the PRs read well. Interdiff size and the classifier reason are recorded in each `bp-meta` block, so thresholds can be adjusted from real cases. A history-mining eval can be added later if tuning needs it.

## 11. Rollout

Milestones are incremental. Each is useful on its own and moves one more piece off the pusher's machine. Milestone 1 applies to every target; the rest start with `main` to `branch_10x`. Escalation PRs initially carry labels only and do not `@`-mention anyone (section 10). The pusher still pushes to apache.

| Milestone | Scope | Done when |
|---|---|---|
| 1. Exception PRs for backportability | Conflicts classified hard (section 6) become fork escalation PRs, and the PRs and labels hold the state (section 4), replacing the state file. Easy cases follow the existing local flow, with tests run locally. | Escalation PRs read well and discovery is idempotent across repeated runs; then enable `@`-mentions |
| 2. Test failures create exception PRs | A commit implicated by a local test failure is dropped from the batch and escalated. Attribution uses the baseline rerun (same seed on the untouched branch) and bisect (section 7). Tests still run locally. | Flakes are told apart from real failures, and implicated commits are escalated correctly |
| 3. Batch PR runs the tests in GHA | The batch PR in the fork runs the applicable workflows, plus a full-suite `workflow_dispatch` since the path filters skip suites. Replaces the local test run; bisect is driven through CI. | A green batch PR is trusted as the pusher's go signal |
| Later (TBD) | Branch notes skill: seeding and then auto-proposed entries (see "Branch notes skill"); JIRA resolution automation (see "JIRA resolution"); the bot repo with on-demand and scheduled runs and shared notifications (section 3); auto-resolve of long-held low-risk commits; more branch pairs; Apache-owned staging repo; a bot-identity push to `apache/solr` (needs INFRA, outside this plan) | |

## 12. Risks and mitigations

- **Bad "easy" classification** lands a faulty backport. Mitigation: conservative thresholds, adversarial pass, full-suite gate, and the pusher's final push.
- **Lost `-x` trailer** breaks detection. Mitigation: keep it, and fall back to subject match; flag mismatches in the batch PR body.
- **Label drift** (manual edits). Mitigation: the workflow validates transitions; unknown combinations are listed in the batch PR body, not acted on.
- **Fork `branch_10x` drift** from apache. Mitigation: sync at the start of every run; refuse to run if the sync fails.
- **Cost.** The LLM runs only on conflicts, and tests run on free public runners.
- **Spam to committers.** One PR per escalated commit, a bounded nudge schedule, and a single digest in the batch PR body.
- **A backport falls through the cracks.** Mitigation: the reconciliation invariant and the guards in "No commit falls through the cracks".
- **Secrets exposure.** Fork-scoped PAT only, with no apache credentials in the bot repo.

## 13. Open questions

None blocking. Decided along the way:

- The bot repo exists only for scheduling and is built last (section 11).
- Any source/target pair is supported by configuration; `main` to `branch_10x` is the first.
- The existing `solr-backport-state.json` is ignored. The lookback window makes migrating it unnecessary; some entries could become escalation PRs later if useful.
