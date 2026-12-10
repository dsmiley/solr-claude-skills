---
name: pr-merge-msg
description: Suggest a PR merge message for a GitHub PR (given its URL/number, or the current branch's PR) and copy it to the clipboard.  Use whenever the user is about to merge a PR, or asks for a "merge message", "squash message", or "commit message for this PR".
user_invocable: true
argument-hint: "[pr-url-or-number]"
---

# pr-merge-msg

Produces the message a committer pastes into GitHub's "Squash and merge" box. That box's default (a dump of every commit headline) is noise; the goal is one well-formed commit that reads well in `git log` years later.

The style rules live in the Solr repo (`.github/pr-triage/merge-message.md`), shared with the `pr-merge-ready` GitHub workflow, which has an ASF-hosted LLM write the same message. Here Claude writes it instead, and the repo's `dev-tools/scripts/pr-merge-msg.py` supplies the context and does the deterministic parts (JIRA key, ` (#N)` suffix, footers).

## Steps

1. `$SCRATCH` below is the session's scratchpad directory. Find the PR number (from the argument, a PR URL, or `gh pr view --json number -q .number` for the current branch). Pick the script directory: `dev-tools/scripts` in the working tree if `pr-merge-msg.py` is there; otherwise export it from main into a scratch directory and use that:
   ```bash
   git fetch apache main && mkdir -p "$SCRATCH/solr" && git archive apache/main dev-tools/scripts .github/pr-triage | tar -x -C "$SCRATCH/solr"
   ```
   (`apache` is the usual name of the upstream remote; adjust if different.)

2. Get the prompt and the PR context, saved to a scratch file since it can be large:
   ```bash
   python3 dev-tools/scripts/pr-merge-msg.py --number <N> --repo apache/solr --dry-run > "$SCRATCH/prompt.txt"
   ```
   It prints the `system` section (the style rules from `merge-message.md`) and the `user` section (JIRA key candidates, PR title and description, commit headlines, changelog entry, changed files, and a size-limited diff). Read it.

3. Write the commit message yourself, following the `system` section exactly: title, body and optional bullets only, with no code fence, no ` (#N)` suffix and no footers. You can do better than the size-limited diff: when the substance is unclear, read more with `gh pr diff <N> --repo apache/solr`, prioritizing public API surfaces, config, CLI flags and build files. Save the message to a scratch file.

4. Assemble it. The script adds the ` (#N)` to the title and appends the footers (trailers from every commit plus non-PR-author commit authors, deduplicated, since GitHub would drop them on a squash):
   ```bash
   python3 dev-tools/scripts/pr-merge-msg.py --number <N> --repo apache/solr --reply "$SCRATCH/reply.txt"
   ```

5. Copy the output to the clipboard (`pbcopy` on macOS; `wl-copy` or `xclip -selection clipboard` on Linux; otherwise just show it) and print it in a fenced block. Mention judgment calls briefly (e.g. "no JIRA found", "PR is still open", "dropped a bot co-author"). Don't add a Claude attribution for writing the message.

## Non-Solr repos

The script and prompt are Solr's. Elsewhere, write the message by hand: a title ending in the PR number, a short body that says what the title can't, and trailers from the commits kept as footers.
