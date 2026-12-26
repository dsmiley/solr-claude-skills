#!/usr/bin/env python3
"""
List what is pending for a release branch, derived afresh from git, GitHub PR
milestones and CI. Nothing is stored.

A commit of main within the lookback window is pending if the target has
neither its subject nor a "cherry picked from" trailer naming it. A milestone
N.x on its PR means branch_Nx and every later line need the commit.

branch_9x is cherry-picked from branch_10x's copy, which may already carry
adaptations, and is gated on branch_10x's CI.

Output (stdout): JSON with these lists, oldest first, each entry being
{sha, date, author, subject, pr_number, milestone, age_days}:
  cherry_pick        : milestone needs the target, and CI has passed
  pending_ci         : same, but newer than the CI high-water-mark
  needs_10x_backport : branch_9x only: not on branch_10x yet
  undecided          : the PR has no N.x milestone
  manual             : no PR, so its committer backports it by hand
  errored            : GitHub lookup failed
  blocked            : labeled bp:blocked and a blocker isn't on the target;
                       blocked_by lists them ([] if no comment names one).
                       Listed however old the commit is.
An entry with "unblocked": true was labeled and its blockers have since landed.
Also unlabel: PR numbers whose bp:blocked label is obsolete.
plus target, source (the branch cherry_pick shas are on) and ci_status.
"""

import argparse
import json
import re
import subprocess
from datetime import datetime, timezone

import backport_common as bc

CHERRY_PICK_SOURCE_OVERRIDE = {"branch_9x": "branch_10x"}
BUCKETS = ("cherry_pick", "pending_ci", "needs_10x_backport", "undecided", "manual", "errored",
           "blocked")
BLOCKED_LABEL = "bp:blocked"
MARKER_RE = re.compile(r"<!-- bp-blocked (\S+)((?: #\d+)+) -->")
# a committer's hand-written "blocked by #1, #2", applying to every target
BLOCKED_BY_RE = re.compile(r"blocked\b[^\n#]*?\bby\s+((?:#\d+[,\s]*(?:and\s+)?)+)", re.IGNORECASE)
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")


def milestone_number(title):
    match = re.match(r"^(\d+)\.x$", (title or "").strip())
    return int(match.group(1)) if match else None


def blockers(comments, target):
    """PR numbers the latest trusted comment says block target; [] if none says,
    None if the comments only speak of other targets."""
    other_target = False
    for comment in reversed(comments):
        if comment["authorAssociation"] not in TRUSTED:
            continue
        markers = MARKER_RE.findall(comment["body"])
        for marked, numbers in markers:
            if marked == target:
                return [int(n) for n in re.findall(r"\d+", numbers)]
        other_target |= bool(markers)
        match = None if markers else BLOCKED_BY_RE.search(comment["body"])
        if match:
            return [int(n) for n in re.findall(r"\d+", match.group(1))]
    return None if other_target else []


def classify(commits, gh_info, ported_subjects, ported_shas, target_number,
             chain_shas, covered, now, blocked=None):
    """Sort main's commits into BUCKETS; those already ported or not meant for
    the target are dropped. chain_shas maps subject to sha on the intermediate
    branch, or is None. covered(sha) says whether CI has passed for it. blocked
    maps the sha of each labeled commit to its blockers not yet on the target."""
    result = {bucket: [] for bucket in BUCKETS}
    for commit in commits:
        sha, subject = commit["sha"], commit["subject"]
        if subject in ported_subjects or sha in ported_shas:
            continue
        info = gh_info.get(sha)
        entry = {
            "sha": sha, "date": commit["date"], "author": commit["author"], "subject": subject,
            "pr_number": info and info["pr_number"], "milestone": info and info["milestone"],
            "age_days": (now - bc.parse_ts(commit["date"])).days,
        }
        number = milestone_number(entry["milestone"])
        if info is None:
            bucket = "errored"
        elif info["pr_number"] is None:
            bucket = "manual"
        elif number is None:
            bucket = "undecided"
        elif number > target_number:
            continue
        elif blocked and sha in blocked and (blocked[sha] is None or blocked[sha]):
            entry["blocked_by"] = blocked[sha] or []
            bucket = "blocked"
        elif chain_shas is not None and subject not in chain_shas:
            bucket = "needs_10x_backport"
        else:
            if chain_shas is not None:
                entry["sha"] = chain_shas[subject]
            bucket = "cherry_pick" if covered(entry["sha"]) else "pending_ci"
        if blocked and sha in blocked and bucket != "blocked":
            entry["unblocked"] = True
        result[bucket].append(entry)
    return result


def labeled_prs():
    return json.loads(subprocess.run(
        ["gh", "pr", "list", "--repo", bc.REPO, "--state", "merged", "--base", "main",
         "--label", BLOCKED_LABEL, "--limit", "200",
         "--json", "number,milestone,mergeCommit,comments"],
        check=True, capture_output=True, text=True).stdout)


def apply_labels(prs, target, commits, gh_info, ported_subjects, ported_shas):
    """Add labeled commits older than the window to commits and gh_info.
    Returns (sha -> pending blockers for classify, PRs to unlabel)."""
    landed = {int(n) for subject in ported_subjects for n in re.findall(r"\(#(\d+)\)", subject)}
    in_window = {c["sha"] for c in commits}
    blocked, unlabel = {}, []
    for pr in prs:
        sha = pr["mergeCommit"]["oid"]
        numbers = blockers(pr["comments"], target)
        if pr["number"] in landed or sha in ported_shas:
            if not any(MARKER_RE.search(c["body"]) and numbers is None for c in pr["comments"]):
                unlabel.append(pr["number"])
            continue
        if numbers is None:
            continue
        # [] is "nothing left to wait for"; None is "labeled, but no blocker named"
        blocked[sha] = [n for n in numbers if n not in landed] if numbers else None
        if sha not in in_window:
            fields = bc.git("show", "-s", "--format=%H%x09%an%x09%aI%x09%s", sha).strip().split("\t", 3)
            commits.insert(0, dict(zip(("sha", "author", "date", "subject"), fields)))
            gh_info[sha] = {"pr_number": pr["number"],
                            "milestone": (pr["milestone"] or {}).get("title")}
    return blocked, unlabel


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", default="branch_10x")
    parser.add_argument("--weeks", type=int, default=6, help="lookback window")
    parser.add_argument("--skip-ci-filter", action="store_true")
    parser.add_argument("--ignore-ci-jobs", default="", help="comma-separated, see ci-status.py")
    args = parser.parse_args()

    target = bc.debase(args.target)
    chain = CHERRY_PICK_SOURCE_OVERRIDE.get(target)
    source = chain or "main"
    bc.fetch_remotes([bc.qualify(b) for b in ["main", target, source]])

    commits = bc.source_commits(bc.qualify("main"), f"{args.weeks} weeks ago")
    ported_subjects = bc.branch_subjects(bc.qualify(target))
    ported_shas = set(bc.TRAILER_RE.findall(bc.git(
        "log", bc.qualify(target), f"--since={args.weeks + 2} weeks ago", "--format=%B")))
    gh_info = bc.gh_graphql_fetch(
        [c["sha"] for c in commits
         if c["subject"] not in ported_subjects and c["sha"] not in ported_shas])
    blocked, unlabel = apply_labels(
        labeled_prs(), target, commits, gh_info, ported_subjects, ported_shas)
    high_water_mark, ci_jobs = bc.ci_high_water_mark(
        source, args.skip_ci_filter, [j for j in args.ignore_ci_jobs.split(",") if j])

    result = classify(
        commits, gh_info, ported_subjects, ported_shas, bc.parse_branch_number(target),
        bc.branch_subject_shas(bc.qualify(chain)) if chain else None,
        lambda sha: high_water_mark is None or sha == high_water_mark
        or bc.is_ancestor(sha, high_water_mark),
        datetime.now(timezone.utc), blocked)

    print(json.dumps({
        **result,
        "unlabel": unlabel,
        "target": target,
        "source": source,
        "ci_status": {"high_water_mark": high_water_mark, "jobs": ci_jobs},
    }, indent=2))


if __name__ == "__main__":
    main()
