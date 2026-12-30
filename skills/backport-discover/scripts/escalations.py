"""
Report the escalation PRs for a target branch, by what to do with each.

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

COMMITTER_TEAM = "orgs/apache/teams/solr-committers"
BUCKETS = ("awaiting", "changes", "approved", "declined", "reopen", "done")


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
            bucket = "approved" if "bp:approved" in labels else review_decision(pr, committers) or "awaiting"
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


def fetch_reviews(repo, prs):
    """Add author, reviews and commits to each PR, in one query."""
    owner, name = repo.split("/")
    fields = "\n".join(
        f"p{pr['number']}: pullRequest(number: {pr['number']}) {{ author {{ login }} "
        "reviews(last: 100) { nodes { author { login } state submittedAt } } "
        "commits(last: 100) { nodes { commit { committedDate } } } }" for pr in prs)
    query = f'query {{ repository(owner: "{owner}", name: "{name}") {{\n{fields}\n}} }}'
    found = json.loads(subprocess.run(
        ["gh", "api", "graphql", "-f", f"query={query}"],
        check=True, capture_output=True, text=True).stdout)["data"]["repository"]
    for pr in prs:
        data = found[f"p{pr['number']}"]
        pr["author"] = data["author"]
        # a deleted account has no author
        pr["reviews"] = [r for r in data["reviews"]["nodes"] if r["author"]]
        pr["commits"] = [node["commit"] for node in data["commits"]["nodes"]]


def needs_reviews(pr, target):
    """Whether no label settles this PR for target."""
    labels = {label["name"] for label in pr["labels"]}
    return (pr["headRefName"].startswith(f"backport/{target}/")
            and not labels & {"bp:declined", "bp:merged"}
            and not (pr["state"] == "OPEN" and "bp:approved" in labels))


def load(repo, target):
    """The classified escalation PRs. The target must have been fetched."""
    ported = bc.TRAILER_RE.findall(bc.git(
        "log", bc.qualify(target), "--since=6 months ago",
        "--grep=cherry picked from commit", "--format=%B"))
    prs = json.loads(subprocess.run(
        ["gh", "pr", "list", "--repo", repo, "--state", "all", "--limit", "500",
         "--json", "number,state,headRefName,labels,url,createdAt"],
        check=True, capture_output=True, text=True).stdout)
    unsettled = [pr for pr in prs if needs_reviews(pr, target)]
    committers = []
    if unsettled:
        fetch_reviews(repo, unsettled)
        committers = subprocess.run(
            ["gh", "api", f"{COMMITTER_TEAM}/members?per_page=100", "--paginate", "-q", ".[].login"],
            check=True, capture_output=True, text=True).stdout.split()
    return classify(prs, target, ported, committers, datetime.now(timezone.utc))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="fork slug, owner/name")
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    target = bc.debase(args.target)
    bc.git("fetch", bc.upstream_remote(), target)
    print(json.dumps(load(args.repo, target), indent=2))


if __name__ == "__main__":
    main()
