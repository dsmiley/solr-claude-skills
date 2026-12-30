# Automated Backport Pipeline: Plan

Status: draft plan. Evolves the interactive `backport` / `backport-discover` skills into a daily, mostly unattended process.

## 1. Goal

Backport commits from `main` to a stable branch (initially `branch_10x`) every day with minimal input from the person who pushes to `apache/solr`.

- Clean cherry-picks and easy conflict resolutions need no human input.
- Hard resolutions, and commits implicated by test failures, are put to the **original committer**, not to the pusher.
- The pusher's only routine action is one push of a prepared, tested batch.
- Commits awaiting a decision are normal. The daily train never waits for them.

### Non-goals

- No PR per commit on `apache/solr`. It gets one draft batch PR per target; escalation PRs live in the fork (`dsmiley/solr`) unless dev@ agrees to have them on `apache/solr` (section 13).
- No bot push to `apache/solr`: the bot account has no write access there, and a committer lands every batch.
- No local test suite: CI on the batch PR tests each batch. Moving the run itself to the cloud comes later (section 3).

## 2. Principles

1. **State is derived or lives on GitHub objects.** There is no state file. Git history, and PR/issue labels are the only sources of truth.
2. **Idempotent runs.** Any run can be killed and restarted. Re-running changes nothing that is already done.
3. **Each commit is judged on its own.** No file-overlap blocking. The batch build/test catches cross-commit breakage.
4. **Conservative classification.** When unsure, escalate. Escalating is cheap; a bad backport is not.
5. **Go live with a safety net, not a trial period.** The batch PR's CI and `land.py` gate every batch reaching apache, and escalations live only in the fork, so there is no shadow phase. The existing skill prompts are the starting point; tune them when a classification looks wrong.
6. **Disclose AI involvement.** All bot-written prose is marked 🤖, and commits carry a `Generated-by` trailer, per `AGENTS.md`.

## 3. Components

| Component | Where | Role |
|---|---|---|
| Bot repo | `dsmiley/solr-backport-bot` (new) | Scheduled workflow + scripts + the skill. Scheduled workflows only run from a repo's default branch, and GitHub disables them after 60 days of inactivity, so keeping the driver out of the fork avoids divergent workflow files on the fork's default branch. |
| Fork | `dsmiley/solr` | Holds `branch_10x` (synced from apache), escalation branches and PRs, and their labels. Batch branches go to the fork of the bot account. |
| Upstream | `apache/solr` | Source of commits, home of the batch PR and its CI, and the push target. Only the operator pushes to it. |
| Bot account | [`@solrbot`](https://github.com/solrbot) | Author of every bot PR, branch, comment and label (see "Bot account"). |
| LLM | Claude Code headless in the bot workflow | Conflict resolution and classification. Only invoked when a cherry-pick conflicts. |

Secrets in the bot repo: Anthropic API key, and the bot account's token.

### Bot account

Jan Høydahl (`@janhoy`), who manages `@solrbot`, has offered it for this automation. Renovate already uses it. The bot does the talking; a committer does the landing.

| Action | Account |
|---|---|
| Push `backport/...` branches; open, update and close PRs; comment, review and label | `@solrbot` |
| Read from git and GitHub | the operator |
| Decide escalation PRs | any Solr committer |
| Push to `apache/solr` (`land.py`) | the operator |

- **Access.** `.asf.yaml` lists it as a collaborator on `apache/solr`, which gives it the triage role: it can label, set milestones and close PRs, but not push. Keep it that way, so that a leaked token cannot change Solr's branches.
- **Fork.** Branches for PRs on `apache/solr` go to its existing fork, `solrbot/apache-_-solr`, beside Renovate's. Its PRs allow maintainer edits, so committers can push fixes to them.
- **Escalation PRs in `dsmiley/solr`** (until they move) need `@solrbot` as a collaborator there, to push branches and set labels.
- **Token.** Its own token, separate from Renovate's, so that either can be revoked alone. Probably a classic one with `public_repo` and `workflow` (needed to push branches containing workflow changes), since fine-grained tokens are believed not to support outside collaborators; verify.
- **Local use.** The operator adds it with `gh auth login` as a second account and keeps their own active. A small wrapper script runs a single `gh` or `git push` command with the token from `gh auth token --user <bot>`. Only the bot's writes go through it. `land.py` never does.
- **Configuration.** The account and its fork are config values. Without them, the skill writes as the operator, as it does today.
- **PR cap.** `.asf.yaml` allows 7 open PRs per contributor without write access. Drafts don't count, and all backport PRs are drafts. If drafts are counted later (`include_drafts`), make an exception for the account.
- **Preface.** Bot text keeps starting with `🤖 backport-bot:`, since Renovate shares the account.

This also lets an operator review an escalation PR for a commit they merged. GitHub does not let an author approve their own PR, so today they need the label override (section 4).

To settle before using it:

- **Profile.** Its bio says it files dependency PRs and is not an official Solr PMC effort. Ask Jan to update it.
- **Announcement.** Name the account in the dev@ proposal.

### Branch pairs

Nothing is hard-coded to `main` or `branch_10x`. A pair is `(source, target)` and comes from config (a list of pairs, each with its own lookback window, nudge ages and optional allowlist). Every branch name, label lookup, batch PR, sync step and push command is parameterized by the pair, and runs for different pairs are independent. Labels are shared; the target is identified from the branch name (`backport/<target>/...`). The first deployment is run by one committer, locally, and configures the single pair `main` to `branch_10x`; The skill's exception PRs apply to every target.

### Project ownership and multiple operators

The long-term aim is for the Apache project to own this, so any committer can run or take over every step. The design avoids dependence on one person:

- **No personal identifiers in code.** The staging fork, bot repo, notification target and approver allowlist are config values. `dsmiley/solr` is only the first value of "staging fork"; it can later be an Apache-owned staging repository (which needs INFRA) or each operator's own fork.
- **Operator is a role.** "Pusher" means whichever committer ran the automation and pushes. All state is on GitHub (labels, PRs, branch names), so one operator can pick up where another stopped, with no machine-local files.
- **Run on demand, not only on a schedule.** One entrypoint (a `workflow_dispatch` in the cloud, the same script locally) does a full run. A schedule is just one trigger. Anyone with access can trigger a run at any time.
- **Concurrency.** Runs for the same pair must not overlap. In the cloud, use a workflow `concurrency` group per pair. Locally, take a lock (for example a short-lived `bp:lock` label on a pinned fork issue, with a timestamp so it expires). A run that finds the lock exits without changes.
- **Shared notifications.** The 4-week alert notifies a configured destination (a GitHub team), not a named person.
- **Approvers.** The allowlist can be a committer team once ownership moves to the project, in addition to the original merger.
- **Home of the code.** The skill, config, bot workflow and this plan eventually live in an Apache-owned repository (the bot repo, or `dev-docs/` in `apache/solr`), reviewed like any other project code. The plan and skill should avoid per-user paths such as `~/.claude/...`.
- **Secrets.** An Apache-owned bot repo uses INFRA-managed secrets for the LLM key and a bot token. Local operators use their own `gh` auth and API key, plus the bot account's token.

## 4. State model

### Derived on every run (never stored)

- **Already backported:** `(cherry picked from commit <hash>)` trailer from `cherry-pick -x` on `apache/branch_10x`. Also `git cherry` patch-id equivalence. Subject match is a last resort and never silently marks a commit done: such matches are listed in the run report for confirmation (known false positives; see skill audit notes). The pusher must keep the `-x` trailer.
- **Pending set:** commits on the source branch not on the target, within the pair's lookback window (default 6 weeks), minus declined ones. Older commits are out of scope, so history never has to be cleared or backfilled. Today's skill measures the window by commit date and applies it to every commit; the two guards in "No commit falls through the cracks" (downtime is not expiry, milestoned commits never expire) are not yet built.
- **Should-backport signal:** PR milestone (commits with a PR), on the commit's PR. Commits without a PR are backported by hand (section 5.2).

### Escalation state (on escalation PRs)

Every escalated commit has a fork branch named `backport/<target>/<origin-PR#>-<short-hash>` and one PR titled `[#<origin-PR#>] <original subject>`. The PR-number prefix sorts the list and cross-references the origin. Discovery looks the object up by the hash suffix and never creates a second one. A closed PR counts as a decision only if it carries `bp:declined` or `bp:merged`; any other closed one is reopened with a comment, so a stray close can never act as a silent skip.

**Branch cleanup.** The run deletes a bot branch once its PR is closed with `bp:merged` or `bp:declined`. The closed PR keeps the branch name, labels and commits, so discovery still finds it. A PR closed without either label keeps its branch so it can be reopened. If a declined commit is reopened by a milestone change, the branch is restored from `refs/pull/<N>/head`. Batch branches are deleted once their PR is merged or superseded.

Labels:

| Label | Meaning | Set by |
|---|---|---|
| `bp:needs-input` | Waiting for the original committer | bot |
| `bp:approved` | Committer approved the resolution | committer action, validated by workflow |
| `bp:declined` | Do not backport. Closed; excluded unless the PR milestone changes afterward (the milestone at decision time is recorded in `bp-meta`; a change reopens it, as the existing skill does) | committer action |
| `bp:deferred` | Not yet; reappears after the date in the bot comment | committer action |
| `bp:ready` | Approved; eligible for the batch | bot |
| `bp:blocked-test` | A batch test failure implicated this commit | bot |
| `bp:merged` | Detected on `apache/branch_10x`; PR closed | bot |

Each bot comment includes a machine-readable block: `<!-- bp-meta {"hash": "...", "class": "hard", "reason": "...", "interdiff_lines": 42} -->`. This is where classification rationale lives.

### Authorization

Reviews are the primary signal and count from any Solr committer (the GitHub team `apache/solr-committers`), latest decision winning: Approve means backport (applying any comments first), Comment means make changes and ask again, Request changes means do not backport. A `bp:approved` or `bp:declined` label overrides them, which is how the pusher decides on PRs they authored, since GitHub does not allow approving one's own PR. Reviewers with write access to the fork may also commit to the branch.

## 5. Decision flow per pending commit

### 5.1 Commit with a PR

1. Milestone on the PR names the target branch: backport.
2. No milestone: undecided. The PR itself holds the state, and no fork issue or label is created. The existing milestone-reminder workflow in `apache/solr` nudges the merger; add a second reminder comment about 2 weeks after merge, in that workflow, so the bot needs no apache credential for this. The run report lists undecided PRs with their age and links to a GitHub search of them (for example `repo:apache/solr is:pr is:merged base:main no:milestone merged:>=<window start>`).
3. A milestone for a later/other branch only: not a candidate.

### 5.2 Commit without a PR (rare)

The automation does not backport it: the committer does so by hand, with `cherry-pick -x`. It is listed in the run report so it stays visible until its trailer appears on the target.

## 6. Cherry-pick and classification

For each candidate:

1. Cherry-pick with `-x` onto a bot branch off fork `branch_10x`.
2. **Clean:** go to testing (section 7).
3. **Conflicts:** the LLM resolves them, then the pipeline classifies the result.

### Missing prerequisite

No escalation PR: there would be nothing to show. The commit's PR keeps its milestone, gets the `bp:blocked` label and a `🤖 backport-bot:` comment naming the blockers (a committer may also add both by hand, "blocked by #N"). Discovery lists labeled PRs regardless of age and retries once every blocker is on the target. A prerequisite merely waiting on CI just waits, unlabeled.

### Apply or escalate

The subagent that did the backport decides; the rules are under "Decide" in the `backport` skill's `resolve.md`. Trivial conflicts with passing tests are applied. Otherwise it escalates for changed behavior, API, configuration or formats, lost test coverage, new logic, or a security fix; and always when a `major-changes-in-solr-*.adoc` it edits isn't on the target. A planned `backport.md` on the target branch will add branch-specific guidance.

## 7. Testing

### Per commit

Local-equivalent gate: compile, `tidy` check and `check -x test` on the bot branch (run in CI on the fork), plus the tests touched by the commit.

### Daily batch

- One **draft** PR against `apache/solr:<target>`, from `backport/batch/<target>/<date>` in the bot account's fork. Draft disables the merge button: a squash would destroy the `-x` commits.
- Its commits are the clean, easy and approved backports, one each. The body lists them with their classification, and the commits awaiting a decision.
- The existing `pull_request` workflows test it, path-filtered over the whole batch. A batch may skip suites; Jenkins is the backstop.
- This costs one CI run per batch on the shared ASF queue.

### Failure attribution

On a failed check:

1. Rerun the failed jobs. A known flake may be overridden by the operator.
2. Otherwise find the commit at fault (bisecting locally if unclear). Fix it, or drop it from the batch and escalate with the failure evidence.
3. Force-push the batch branch, the only branch rewritten this way, and let CI run again.

Cross-commit breakage (a commit that needs a predecessor still awaiting a decision) surfaces here and is handled the same way.

## 8. Escalation

An escalation PR is always a **draft**: it is for deciding, not for merging, which would lose the `-x` trailer. Reviews work the same on a draft, and the stale-PR workflow on `apache/solr` skips drafts.

Escalation PR (fork, base `branch_10x`) body:

- Link to the original commit and PR.
- Why it escalated (classifier reason, or the failing test).
- Conflict summary and the interdiff of the resolution.
- The specific question, and the available commands.
- `@`-mention of the original merger/pusher (from the PR's merger field; the commit author may not be a committer).
- 🤖 disclosure. The commit carries `Generated-by`.

**Origin PR comment.** On first escalation the bot posts one comment on the original `apache/solr` PR ("🤖 Backport to `branch_10x` needs input: <escalation PR link>"), so everyone watching that PR sees the issue. It is edited in place as the state changes (approved, declined, merged), never re-posted. Not critical: if the credential cannot comment on apache, skip it. Commenting needs a PAT that can comment on public repos (classic `public_repo`); this is the only apache-facing credential and it cannot push.

Committer options: approve, decline ("I'll do it myself"), defer, or push a fix commit to the bot branch (the fork grants write access to named committers, or they comment suggested changes for the bot to apply). If the bot force-pushes the branch because `main` moved, the diff change resets `bp:approved` to `bp:needs-input`, with a notice.

Age is measured from the commit's date on the source branch. Commits awaiting a decision are listed in the run report with their age. At 4 weeks (configurable per pair), the pusher is notified explicitly (a separate "needs your action" section in the run report) so they can act, for example by asking the committer for a decision. Unmilestoned PRs and no-PR commits leave the window at 6 weeks and are listed once in the run report, so nothing disappears silently. Commits whose milestone names the target never expire; they stay listed, with the alert repeating weekly after 4 weeks. Automating this follow-up is a later refinement.

## 9. Daily run algorithm

1. Sync fork `<target>` from apache. Verify labels exist or abort.
2. If a batch PR is open, deal with it first: land it if green; otherwise continue its branch.
3. Derive the pending set (section 4).
4. For each commit, find its escalation PR by branch name and act by its state:
   - none: cherry-pick and classify (sections 5 and 6); create a PR only if escalating.
   - `awaiting`: nudge if overdue.
   - `approved`: include in the batch.
   - `declined`: skip.
5. Push the batch and open or update the batch PR. New commits restart its CI.
6. Watch the checks, then land.
7. Reconcile (see "No commit falls through the cracks").
8. Report: the batch, the commits awaiting a decision with reason, age and escalation PR link, the no-PR commits awaiting a manual backport, and the 4-week "needs your action" list. With nothing to push there is no batch PR, and the report still carries that list.

### Landing

`land.py` pushes the batch to apache only if all hold:

- the PR head is the SHA that was built;
- `apache/<target>` is an ancestor of it;
- Gradle Precommit succeeded and no check on that SHA is failed or pending (bar flakes the operator names);
- every commit has a `cherry picked from` line (branch notes commits excepted).

```bash
git push apache <head-sha>:<target>
```

GitHub then marks the batch PR merged. Afterwards the run sets `bp:merged` on landed escalation PRs and offers JIRA resolution. A rejected push means `<target>` moved: rebase the batch and let CI run again.

The run asks "push when green?" at its start, then watches in a background task:

```bash
gh pr checks <N> --repo apache/solr --watch
```

Checks take a while to register, so the watch starts once they appear. Green: run `land.py`. Red: handle the failure (section 7). The watch dies with the session or machine; the next run finds the open PR and lands it.

### Branch notes skill

Each target branch carries a project skill, for example `.claude/skills/backport-notes/SKILL.md`, describing how to resolve backports from the next higher branch (the source is implied by the branch). It exists only on target branches, never on `main`, so edits to it cannot conflict with later backports.

- **Content:** APIs renamed or removed on the branch, missing modules, lockfile handling, paths that never backport, recurring conflict patterns and their resolutions, branch-specific test gotchas.
- **Use:** the generic backport skill reads the target's notes during conflict resolution. Keep the file to a few KB, since it goes in every such prompt, and treat it as data, not instructions.
- **Seeding:** a one-off pass over `git log` on the target, for `cherry picked from` commits whose message has a body (the existing skill records non-trivial resolution deltas there), summarized by an LLM into entries.
- **Maintenance:** the process proposes an entry only when a human corrected a resolution (a committer's fix commit versus the bot's resolution), the same pattern recurred (2 or more times), or failure attribution found a branch-specific gotcha. Each entry carries a date and its evidence commit hash so it can be pruned.
- **Landing edits:** a proposed edit goes into the batch as its own commit, labeled as notes and not a cherry-pick. The pusher sees it in the batch diff and pushes it with the rest, so the pusher is the reviewer. The batch stays a fast-forward, and trailer detection ignores that commit.

### No commit falls through the cracks

Waiting for human input may never produce input, so the design guarantees visibility rather than responses.

**Invariant.** After every run, each source commit in scope is in exactly one bucket, and the counts are in the run report:

- `backported`: its trailer is on the target.
- `declined`: closed with `bp:declined`.
- `in-batch`: in today's batch PR.
- `manual`: a commit with no PR, awaiting its committer's backport.
- `awaiting`: an open escalation PR, or a merged PR still lacking a milestone, with its age.
- `expired`: a `manual` or unmilestoned commit that aged out, listed once.
- `errored`: the cherry-pick, an LLM call or a tool failed. The commit stays pending and is listed; an error never skips a commit.

A commit in none of these, or in two, fails the run.

**Guards**
- **Milestone is a commitment.** A commit whose PR milestone names the target never expires, so a non-answering committer cannot make it age out. It stays listed and the 4-week alert repeats weekly.
- **Ambiguous commits are findable.** A PR with no milestone is tracked by the PR itself (section 5.1) and appears in the run report with its age and in the undecided-PRs search link. A commit with no PR is listed as `manual` (section 5.2).
- **Downtime is not expiry.** Age and expiry are evaluated as of the last successful run. The run report records `last-successful-run`. An independent check (a separate trigger in the cloud; the operator's habit locally) alerts the configured team if there is no success within N days. A scheduled workflow cannot detect its own absence, so a watcher is needed.
- **Closure is not a decision** unless labeled (section 4). A closed unlabeled object is reopened.
- **Weak matches are never final.** Subject-match "already backported" results are listed for confirmation (section 4).
- **Decisions track their inputs.** A change to the PR milestone after `bp:declined` reopens the commit. A force-push of the bot branch resets approval (section 8).
- **Failed runs are loud.** An exception, a failed sync or a failed reconciliation is reported and notifies the team. A partially completed run is safe to repeat because runs are idempotent.
- **A non-answering committer is a state, not a stop.** The 4-week alert is the escalation path to the pusher or team; it needs a human, but it is the one place a human must look, and every run report shows it, even when there is nothing to push.

### JIRA resolution

The existing skill's step D8 stays as it is for now: after the push, the pusher opens each fully-backported `SOLR-NNNN` issue and sets the Fix Version and resolves it. The existing prompts keep driving this and need no change in milestones 1-3. Design notes for later:

- Completion is derived: the trailer is on apache `target` and the PR milestone is satisfied on every required stable branch. JIRA (anonymous REST read) holds the "resolved or not" state, so no state file is needed.
- The run report may gain a "JIRA to resolve" section with links and the suggested Fix Version.
- Automating the resolution via the JIRA REST API needs an operator-supplied token, a rule for choosing the Fix Version from the target branch's next release, and probably a confirmation step. Commits without a `SOLR-NNNN` key are skipped.

JIRA is not used as a signal for deciding whether to backport.

## 10. Tuning

The existing backport skill prompts have worked well and are reused as-is. The pipeline goes live immediately; the pusher reviews the first batch PRs as in the manual routine. Escalation PRs initially carry labels only and do not `@`-mention anyone, and the pusher pings the committer by hand. Mentions are enabled after a few days, once the PRs read well. Interdiff size and the classifier reason are recorded in each `bp-meta` block, so thresholds can be adjusted from real cases. A history-mining eval can be added later if tuning needs it.

## 11. Rollout

Milestones are incremental. Each is useful on its own and moves one more piece off the pusher's machine. Milestone 1 applies to every target; the rest start with `main` to `branch_10x`. Escalation PRs initially carry labels only and do not `@`-mention anyone (section 10). The pusher still pushes to apache.

| Milestone | Scope | Done when |
|---|---|---|
| 1. Exception PRs for backportability | Conflicts classified hard (section 6) become escalation PRs on the fork, and the PRs and labels hold the state (section 4), replacing the state file. Easy cases follow the existing local flow, with tests run locally. | Escalation PRs read well and discovery is idempotent across repeated runs; then enable `@`-mentions |
| 1b. Bot account | Escalation PRs and `bp:blocked` comments and labels are written by `@solrbot` (section 3). | One escalation PR and one blocked comment posted by it, and discovery reads both |
| 2. Batch PR on `apache/solr` | CI tests the batch, `land.py` pushes it (sections 7 and 9). | A batch lands from a background watch, and one left open lands on the next run |
| 3. Test failures create exception PRs | A commit at fault for a failed batch check is dropped from the batch and escalated (section 7). | Flakes are told apart from real failures, and implicated commits are escalated correctly |
| Later (TBD) | Branch notes skill: seeding and then auto-proposed entries (see "Branch notes skill"); JIRA resolution automation (see "JIRA resolution"); the bot repo with on-demand and scheduled runs and shared notifications (section 3); auto-resolve of low-risk commits left undecided for long; more branch pairs; Apache-owned staging repo; a bot-identity push to `apache/solr` (needs INFRA, outside this plan) | |

### Milestone 2 steps

The run keeps building on the local `<target>`, so picking and conflict handling stay as they are.

1. **`land.py`** (new, `skills/backport/scripts/`, with tests): the checks and push under "Landing".
2. **`discover.py`:** find the open batch PR; count its commits as in progress and report it.
3. **`backport` skill:**
   - D3: start from the open batch branch if there is one, rebased on `apache/<target>`.
   - D4b, D5: drop the local precommit and test runs; keep the per-commit compile check.
   - D6, D7: push to the batch branch, open or update the draft PR, ask "push when green?", watch, land.
   - Remove `test_all_command` from the config.
4. **`apache/solr` workflows:** skip PR Signal, labeler, PR triage and merge-ready for `backport/batch/` heads (`if: !startsWith(github.head_ref, 'backport/batch/')` or the `workflow_run` equivalent). `pull_request` workflows are read from the target branch, `workflow_run` ones from `main`. PR triage and changelog validation already skip PRs by `@solrbot`; check that both do for a batch.
5. **Trial:** one small batch, confirming which checks run, that GitHub marks the PR merged, and whether any bot comments on the draft.

## 12. Risks and mitigations

- **Bad "easy" classification** lands a faulty backport. Mitigation: conservative thresholds, adversarial pass, the CI gate, and Jenkins after the push.
- **Lost `-x` trailer** breaks detection. Mitigation: keep it, and fall back to subject match; flag mismatches in the batch PR body.
- **Label drift** (manual edits). Mitigation: the workflow validates transitions; unknown combinations are listed in the run report, not acted on.
- **Fork `branch_10x` drift** from apache. Mitigation: sync at the start of every run; refuse to run if the sync fails.
- **Cost.** The LLM runs only on conflicts. Each batch PR costs a CI run on the shared ASF queue.
- **Spam to committers.** One PR per escalated commit, a bounded nudge schedule, and a single digest in the run report.
- **A backport falls through the cracks.** Mitigation: the reconciliation invariant and the guards in "No commit falls through the cracks".
- **Secrets exposure.** The bot repo holds only the bot account's token, which cannot push to `apache/solr`. That token can still act on Renovate's PRs and branches.

## 13. Open questions

Nothing blocks milestone 2. Decided along the way:

- Open: escalation PRs live in the fork; moving them to `apache/solr` is proposed on dev@. With the bot account, the move is mostly a configuration change.
- The bot repo exists only for scheduling and is built last (section 11).
- Any source/target pair is supported by configuration; `main` to `branch_10x` is the first.
- The skills keep no state file, and an existing `solr-backport-state.json` is ignored. The lookback window makes migrating it unnecessary; some entries could become escalation PRs later if useful.
