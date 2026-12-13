#!/usr/bin/env python3
#
# Licensed to the Apache Software Foundation (ASF) under one or more
# contributor license agreements.  See the NOTICE file distributed with
# this work for additional information regarding copyright ownership.
# The ASF licenses this file to You under the Apache License, Version 2.0
# (the "License"); you may not use this file except in compliance with
# the License.  You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Gather deterministic context for a PR's squash-merge commit message.

Usage:
  pr_merge_context.py [PR_URL_OR_NUMBER] [--repo OWNER/NAME] [--base BRANCH]

With no PR argument, uses the PR for the current branch (via gh), else falls
back to local commits in BASE...HEAD (default base: main).

Prints sections: PR metadata, JIRA candidates, commits, changed files,
changelog additions, and FOOTERS (deduplicated trailers, ready to paste).
"""

import argparse
import json
import re
import subprocess
import sys

TRAILER_KEYS = {
    "co-authored-by": "Co-authored-by",
    "generated-by": "Generated-by",
    "assisted-by": "Assisted-by",
}
JIRA_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")
CHANGELOG_PATH_RE = re.compile(r"(^|/)(changelog/|CHANGES|CHANGELOG)", re.IGNORECASE)
NOT_JIRA_PREFIXES = {"UTF", "ISO", "SHA", "HTTP", "PR", "CVE", "GHSA", "RFC"}


def run(cmd, input_text=None, check=True):
    r = subprocess.run(cmd, input=input_text, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {r.stderr.strip()}")
    return r.stdout


def parse_trailers(message):
    out = run(["git", "interpret-trailers", "--parse"], input_text=message, check=False)
    result = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        canon = TRAILER_KEYS.get(key.strip().lower())
        if canon:
            result.append((canon, value.strip()))
    return result


def is_bot(name, email, login=""):
    s = f"{name} {email} {login}".lower()
    return "[bot]" in s or "github-actions" in s or "dependabot" in s


def parse_pr_arg(arg):
    """Return (repo or None, number)."""
    m = re.match(r"https?://github\.com/([^/]+/[^/]+)/pull/(\d+)", arg)
    if m:
        return m.group(1), m.group(2)
    m = re.match(r"#?(\d+)$", arg)
    if m:
        return None, m.group(1)
    raise SystemExit(f"Unrecognized PR reference: {arg}")


def gh_pr(pr_ref, repo):
    fields = "number,url,title,body,author,baseRefName,headRefName,headRefOid,commits,files,state"
    cmd = ["gh", "pr", "view"] + ([pr_ref] if pr_ref else []) + ["--json", fields]
    if repo:
        cmd += ["--repo", repo]
    return json.loads(run(cmd))


def changelog_additions_from_diff(diff_text):
    """Map changelog-ish file path -> added lines (from a unified diff)."""
    additions, current = {}, None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
            current = path if CHANGELOG_PATH_RE.search(path) else None
            if current:
                additions[current] = []
        elif current and line.startswith("+") and not line.startswith("+++"):
            additions[current].append(line[1:])
    return additions


def collect_from_pr(pr_ref, repo):
    pr = gh_pr(pr_ref, repo)
    repo = repo or re.match(r"https://github\.com/([^/]+/[^/]+)/", pr["url"]).group(1)
    pr_author = (pr.get("author") or {}).get("login", "")
    commits = []
    for c in pr["commits"]:
        message = c["messageHeadline"] + ("\n\n" + c["messageBody"] if c["messageBody"] else "")
        authors = [(a.get("name", ""), a.get("email", ""), a.get("login", "")) for a in c["authors"]]
        commits.append({"sha": c["oid"][:11], "headline": c["messageHeadline"],
                        "message": message, "authors": authors})
    diff = run(["gh", "pr", "diff", str(pr["number"]), "--repo", repo], check=False)
    return {
        "source": "pr",
        "number": pr["number"], "url": pr["url"], "title": pr["title"], "body": pr["body"] or "",
        "state": pr["state"], "base": pr["baseRefName"], "head": pr["headRefName"],
        "primary_author": pr_author, "commits": commits,
        "files": [(f["path"], f["additions"], f["deletions"]) for f in pr["files"]],
        "changelog": changelog_additions_from_diff(diff),
    }


def collect_from_local(base):
    shas = run(["git", "log", "--format=%H", "--no-merges", f"{base}...HEAD"]).split()
    commits = []
    for sha in reversed(shas):
        message = run(["git", "log", "-1", "--format=%B", sha]).strip()
        name, email = run(["git", "log", "-1", "--format=%an%x00%ae", sha]).strip().split("\x00")
        commits.append({"sha": sha[:11], "headline": message.splitlines()[0] if message else "",
                        "message": message, "authors": [(name, email, "")]})
    files = []
    for line in run(["git", "diff", "--numstat", f"{base}...HEAD"]).splitlines():
        a, d, path = line.split("\t", 2)
        files.append((path, a, d))
    diff = run(["git", "diff", f"{base}...HEAD", "--", "*changelog*", "*CHANGES*", "*CHANGELOG*"],
               check=False)
    return {
        "source": "local", "number": None, "url": None, "title": "", "body": "", "state": "",
        "base": base, "head": run(["git", "rev-parse", "--abbrev-ref", "HEAD"]).strip(),
        "primary_author": run(["git", "config", "user.email"], check=False).strip(),
        "commits": commits, "files": files, "changelog": changelog_additions_from_diff(diff),
    }


def compute_footers(ctx):
    footers, seen = [], set()

    def add(key, value):
        ident = (key.lower(), value.lower())
        if ident not in seen:
            seen.add(ident)
            footers.append(f"{key}: {value}")

    primary = ctx["primary_author"].lower()
    # Trailers present in commit messages, in commit order.
    for c in ctx["commits"]:
        for key, value in parse_trailers(c["message"]):
            add(key, value)
    # Commit authors other than the PR author become co-authors (squash would drop them).
    for c in ctx["commits"]:
        for name, email, login in c["authors"]:
            if is_bot(name, email, login) or not email:
                continue
            if primary and primary in (login.lower(), email.lower()):
                continue
            add("Co-authored-by", f"{name} <{email}>")
    # Generated-by before Co-authored-by reads naturally; keep stable order otherwise.
    order = {"Generated-by": 0, "Assisted-by": 1, "Co-authored-by": 2}
    return sorted(footers, key=lambda f: order.get(f.split(":", 1)[0], 9))


def jira_candidates(ctx):
    text = " ".join([ctx["title"], ctx["head"], ctx["body"][:2000]]
                    + [c["headline"] for c in ctx["commits"]]
                    + ["\n".join(v) for v in ctx["changelog"].values()])
    seen = []
    for m in JIRA_RE.findall(text):
        if m.split("-")[0] not in NOT_JIRA_PREFIXES and m not in seen:
            seen.append(m)
    return seen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pr", nargs="?")
    ap.add_argument("--repo")
    ap.add_argument("--base", default="main")
    args = ap.parse_args()

    repo, number = (None, None)
    if args.pr:
        repo, number = parse_pr_arg(args.pr)
    repo = args.repo or repo

    try:
        ctx = collect_from_pr(number, repo)
    except RuntimeError as e:
        if number:
            raise SystemExit(str(e))
        print(f"(no PR found for current branch; using local {args.base}...HEAD)\n", file=sys.stderr)
        ctx = collect_from_local(args.base)

    print("== PR ==")
    for k in ("source", "number", "url", "state", "title", "base", "head", "primary_author"):
        print(f"{k}: {ctx[k]}")
    print("\n== JIRA candidates ==")
    print(", ".join(jira_candidates(ctx)) or "(none)")
    print(f"\n== Commits ({len(ctx['commits'])}) ==")
    for c in ctx["commits"]:
        print(f"{c['sha']} {c['headline']}")
    print(f"\n== Files ({len(ctx['files'])}) path +add -del ==")
    for path, a, d in ctx["files"]:
        print(f"{path} +{a} -{d}")
    print("\n== Changelog additions ==")
    if not ctx["changelog"]:
        print("(none)")
    for path, lines in ctx["changelog"].items():
        print(f"--- {path}")
        print("\n".join(lines[:60]))
    print("\n== PR body ==")
    print(ctx["body"].strip() or "(empty)")
    print("\n== FOOTERS ==")
    print("\n".join(compute_footers(ctx)) or "(none)")


if __name__ == "__main__":
    main()
