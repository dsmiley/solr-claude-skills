---
name: pr-merge-msg
description: Suggest a PR merge message for a GitHub PR (given its URL/number, or the current branch's PR) and copy it to the clipboard.  Use whenever the user is about to merge a PR, or asks for a "merge message", "squash message", or "commit message for this PR".
user_invocable: true
argument-hint: "[pr-url-or-number]"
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

   <Body: usually one paragraph; two only for distinct topics, e.g. user-facing change vs. internal rationale>

   - <optional bullets>

   <FOOTERS verbatim from the script>
   ```
   - **Title line**: imperative or descriptive, concise (aim ≤ 72 chars before the ` (#N)`), matching the project's log style, e.g. `SOLR-3191: Added field exclusions in fl, e.g. fl=-title (#5321)`. Start with the JIRA key when one applies (from the PR title, branch, or changelog links); omit it if none. Always end with ` (#<PR number>)`. In local fallback with no PR, omit the reference and tell the user.  First word is a ~module/category like "SolrJ:", "S3:", "Docker:", "Tests:", "Build:", "CLI:", etc. with a colon, but can be omitted if it's very broad (e.g. in solr-core).  After the module/category, the description must start with a past-tense verb naming the nature of the change, aligned with the changelog `type:` when there is one: fixed → "Fixed", added → "Added", removed → "Removed", deprecated → "Deprecated". For `changed`/`other`, pick the verb by impact: "Optimized" or "Improved" (also "Refactored", "Upgraded", "Enabled", "Documented") when there is no backward-compatibility concern, and "Changed" only when users or devs may be affected by a compatibility break. Never start with a bare noun phrase. Then summarize the key user-facing change in a few words. When the change is centrally about one specific config value, system property, request parameter, HTTP path, CLI flag or similar (e.g. `tests.neverUpToDate`, `/admin/ping`, `fl`), name it exactly in the title so it is greppable in `git log`, e.g. `Build: Changed tests.neverUpToDate to default false, so test tasks can be up-to-date (#5459)`.
   - **Body**: the title is the headline; the body adds what the title couldn't fit: before/after behavior, scope, user impact, why. Write it as cohesive prose, in whatever order reads best.
   - **Changelog as source**: when the PR adds a `changelog/unreleased/*.yml`, its `title:` is the best user-facing wording available, so use it freely: quote it, merge it into your own sentences, trim it, or drop parts the commit title already says. It needn't come first or stand alone. (YAML `>` folding means its line breaks are not real.)
   - **No redundancy**: before finishing, check that each body sentence says something the title and earlier sentences don't. If the changelog title is basically the commit title, drop it. If the title says it all, a body-less message (title, bullets, footers) is fine.
   - **Bullets** only for things a future developer would grep for or be surprised by: new or changed public APIs/classes/methods, request params, config elements, system properties, CLI flags, removed/deprecated things, build changes (new/changed tasks, plugins, build changes, dependency changes, and notable refactors (renames, moved packages, extracted classes, changed signatures). Name the identifiers exactly, without backticks. Zero bullets is fine for a small PR; don't pad. Don't list tests, docs, or the changelog file, or minutia.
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
SOLR-18608: Optimized stored field loading for fl globs in RTG and prefetch (#5298)

Real-time get with a partial glob (e.g. fl=title,other_*) loaded all stored fields, and standard search skipped lazy prefetch entirely for glob fl. Both now load only matching stored fields; prefetch keeps its DocValues substitution and adds highlight fields and the unique key.
```
The changelog's "Optimize stored document fetch in RTG and in standard search's pre-fetch when globs are present" was dropped: the title already says it.

## Non-Solr repos

Everything applies except the changelog convention: if the repo has a `CHANGES`/`CHANGELOG` addition, use its new entry the same way; otherwise open the body with a 1–2 sentence user-facing summary.
