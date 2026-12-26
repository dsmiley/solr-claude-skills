"""
Report the escalation PRs that hold back commits from a target branch.

Escalation PRs live on the user's fork with head branch
backport/<target>/<origin-PR#>-<short source sha>. The PR, its reviews and its
bp:* labels are the only state. A label overrides reviews. Reviews count only
from Solr committers (the COMMITTER_TEAM on GitHub).
"""

import argparse
import json
import re
import subprocess
from datetime import datetime, timezone

import backport_common as bc

TRAILER_RE = re.compile(r"\(cherry picked from commit ([0-9a-f]{40})\)")
COMMITTER_TEAM = "orgs/apache/teams/solr-committers"
BUCKETS = ("held", "changes", "approved", "declined", "reopen", "done")


def review_decision(pr, committers):
    """"approved", "declined", "changes" or None. Approve and Request changes
    stick despite later comments (a thread reply is itself a comment review);
    comment reviews ask for changes until the branch gets a newer commit."""
    reviewers = set(committers)
    reviewers.discard((pr.get("author") or {}).get("login"))
    reviews = sorted((r for r in pr.get("reviews", []) if r["author"]["login"] in reviewers),
                     key=lambda r: r["submittedAt"])
    for review in reversed(reviews):
        if review["state"] == "APPROVED":
            return "approved"
        if review["state"] == "CHANGES_REQUESTED":
            return "declined"
    last_commit = max((c["committedDate"] for c in pr.get("commits", [])), default="")
    if any(r["state"] == "COMMENTED" and r["submittedAt"] > last_commit for r in reviews):
        return "changes"
    return None


def classify(prs, target, ported_shas, committers, now):
    """Sort the escalation PRs for target into BUCKETS. Finished ones (closed,
    and either merged or already on the target) are dropped, except declined
    ones, which must keep excluding their commit."""
    head_re = re.compile(rf"^backport/{re.escape(target)}/\d+-([0-9a-f]{{7,40}})$")
    result = {bucket: [] for bucket in BUCKETS}
    for pr in prs:
        match = head_re.match(pr["headRefName"])
        if not match:
            continue
        sha = match.group(1)
        labels = {label["name"] for label in pr["labels"]}
        is_open = pr["state"] == "OPEN"
        if any(ported.startswith(sha) for ported in ported_shas):
            bucket = "done" if is_open else None
        elif "bp:declined" in labels:
            bucket = "declined"
        elif is_open:
            bucket = "approved" if "bp:approved" in labels else review_decision(pr, committers) or "held"
        elif "bp:merged" in labels:
            bucket = None
        else:
            bucket = "declined" if review_decision(pr, committers) == "declined" else "reopen"
        if bucket:
            result[bucket].append(
                {"sha": sha, "number": pr["number"], "url": pr["url"],
                 "branch": pr["headRefName"], "open": is_open,
                 "age_days": (now - bc.parse_ts(pr["createdAt"])).days})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="fork slug, owner/name")
    parser.add_argument("--target", required=True)
    args = parser.parse_args()

    target = bc.debase(args.target)
    bc.git("fetch", bc.upstream_remote(), target)
    ported = TRAILER_RE.findall(bc.git(
        "log", bc.qualify(target), "--since=6 months ago",
        "--grep=cherry picked from commit", "--format=%B"))
    prs = json.loads(subprocess.run(
        ["gh", "pr", "list", "--repo", args.repo, "--state", "all", "--limit", "500",
         "--json", "number,state,headRefName,labels,url,createdAt"],
        check=True, capture_output=True, text=True).stdout)
    committers = subprocess.run(
        ["gh", "api", f"{COMMITTER_TEAM}/members", "--paginate", "-q", ".[].login"],
        check=True, capture_output=True, text=True).stdout.split()
    # reviews and commits are fetched per PR: too large to request for the whole list
    for pr in prs:
        labels = {label["name"] for label in pr["labels"]}
        if (pr["headRefName"].startswith(f"backport/{target}/")
                and not labels & {"bp:declined", "bp:merged"}):
            pr.update(json.loads(subprocess.run(
                ["gh", "pr", "view", str(pr["number"]), "--repo", args.repo,
                 "--json", "author,reviews,commits"],
                check=True, capture_output=True, text=True).stdout))
    print(json.dumps(classify(prs, target, ported, committers, datetime.now(timezone.utc)), indent=2))


if __name__ == "__main__":
    main()
