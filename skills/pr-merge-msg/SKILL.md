---
name: pr-merge-msg
description: Suggest a squash-merge commit message for a GitHub PR (given its URL/number, or the current branch's PR) and copy it to the clipboard. Title line carries the JIRA key and trailing PR reference; body leads with the Solr changelog entry, adds bullets for notable API/config/refactor changes, and ends with Co-authored-by / Generated-by footers gathered from every commit. Use whenever the user is about to merge a PR, or asks for a "merge message", "squash message", or "commit message for this PR".
user_invocable: true
argument-hint: [pr-url-or-number]
---

# pr-merge-msg

Produces the message a committer pastes into GitHub's "Squash and merge" box. That box's default (a dump of every commit headline) is noise; the goal is one well-formed commit that reads well in `git log` years later.

## Steps

1. Gather context deterministically (run from the repo root):
   ```bash
   python3 ${CLAUDE_PLUGIN_ROOT}/skills/pr-merge-msg/scripts/pr_merge_context.py [PR_URL_OR_NUMBER]
   ```
   With no argument it finds the PR for the current branch, else falls back to local `main...HEAD`. Output sections: PR metadata, JIRA candidates, commits, files (+/-), changelog additions, PR body, and **FOOTERS**. Save to a scratch file if large, then read it.

2. Understand the substance. The commit headlines are often junk ("tweaks", "review feedback"), so lean on the PR title/body, changelog, and the diff itself. Read diffs selectively: `gh pr diff <N> --repo <owner/name>` (or `git diff main...HEAD -- <path>`). Prioritize public API surfaces (SolrJ, `api` module, v2 endpoints, request params), config (`solr.xml`, `solrconfig.xml`, schema, system properties / env vars, `EnvUtils` keys), CLI flags, build files (`*.gradle`, `gradle/`, `libs.versions.toml`, lockfiles, CI workflows), and files that moved or were heavily rewritten. Skip tests and ref-guide prose except to confirm what's user-facing.

3. Compose the message in this shape:
   ```
   <JIRA-KEY>: <Title> (#<PR>)

   <Changelog title text, if a changelog entry exists>

   <Optional: 1–3 sentences of why/what, only if the changelog doesn't already say it>

   - <bullet: new/changed API, param, config flag, sysprop, CLI option>
   - <bullet: notable refactor>

   <FOOTERS verbatim from the script>
   ```
   - **Title line**: imperative or descriptive, concise (aim ≤ 72 chars before the ` (#N)`), matching the project's log style, e.g. `SOLR-3191: field exclusions in fl, e.g. fl=-title (#5321)`. Start with the JIRA key when one applies (from the PR title, branch, or changelog links); omit it if none. Always end with ` (#<PR number>)`. In local fallback with no PR, omit the reference and tell the user.
   - **Changelog first**: when the PR adds a `changelog/unreleased/*.yml`, its `title:` text opens the body, unfolded into a single paragraph (YAML `>` folding means its line breaks are not real). It's written for end users, which is exactly what a reader of the commit wants first. Light trimming is fine; don't rewrite its meaning.
   - **Bullets** only for things a future developer would grep for or be surprised by: new or changed public APIs/classes/methods, request params, config elements, system properties, CLI flags, removed/deprecated things, build changes (new/changed tasks, plugins, build flags; almost always worth a bullet, since build changes affect every developer), dependency changes (always list each added, removed, or version-changed dependency by name with old → new version, taken from `libs.versions.toml` or equivalent; ignore transitive-only lockfile churn unless notable), and notable refactors (renames, moved packages, extracted classes, changed signatures). Name the identifiers exactly, in backticks. Zero bullets is fine for a small PR; don't pad. Don't list tests, docs, or the changelog file.
   - **Footers**: copy the script's FOOTERS block exactly, preceded by one blank line. These come from trailers in every commit plus non-PR-author commit authors, deduplicated; GitHub would drop them otherwise. Don't invent footers or add a Claude attribution for writing this message.
   - **No soft newlines**: each paragraph and each bullet is one physical line, however long. Line breaks only separate the title, paragraphs, bullets, and footers. Git UIs wrap for display; hard wraps in the middle of a sentence look broken in GitHub's merge box.
   - No markdown headers, no emoji, no 🤖 prefix/footer (this is a commit message).

4. Copy to the clipboard and show it. `pbcopy` is macOS; on Linux use `wl-copy` or `xclip -selection clipboard`; if none exists, just show it.
   ```bash
   cat << 'EOF' | pbcopy
   <message>
   EOF
   ```
   Then print the message in a fenced block so the user can read it, and say it's on the clipboard. Mention any judgment calls briefly (e.g. "no JIRA found", "PR is still open", "dropped a bot co-author").

## Example

```
SOLR-18685: SolrCloud: support FileSystemConfigSetService (#5384)

SolrCloud now supports FileSystemConfigSetService (configSetService in solr.xml), loading the ConfigSet named by the collection's configName from the local file system. The Admin UI's "Files" view works with it too. Setting solr.configset.default.confdir to blank disables bootstrapping the _default ConfigSet.

- `ConfigSetService` now resolves a SolrCloud core's ConfigSet name from its collection (moved from `ZkConfigSetService`)
- `ShowFileRequestHandler` chooses ZooKeeper vs local files by the core's resource loader, not `isZooKeeperAware()`

Co-authored-by: Claude Opus 5.5 <noreply@anthropic.com>
Co-authored-by: Claude Sonnet 5.5 <noreply@anthropic.com>
```

## Non-Solr repos

Everything applies except the changelog convention: if the repo has a `CHANGES`/`CHANGELOG` addition, use its new entry the same way; otherwise open the body with a 1–2 sentence user-facing summary.
