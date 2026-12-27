#!/usr/bin/env python3
"""
List what is pending for a release branch, derived afresh from git, GitHub PR
milestones and CI. Nothing is stored.

A commit of main within the lookback window is pending if the target has
neither its subject nor a "cherry picked from" trailer naming it. A milestone
N.x on its PR means branch_Nx and every later line need the commit.

branch_9x is cherry-picked from branch_10x's copy, which may already carry
adaptations, and is gated on branch_10x's CI.

Output (stdout): the plan as Markdown, ready to show the user. --json FILE also
writes the data: these lists, oldest first, each entry being
{sha, date, author, subject, pr_number, milestone, age_days}:
  cherry_pick        : milestone needs the target, and CI has passed
  dropped            : would be in cherry_pick, but see its "reason"
  pending_ci         : same, but newer than the CI high-water-mark
  needs_10x_backport : branch_9x only: not on branch_10x yet
  undecided          : the PR has no N.x milestone
  manual             : no PR, so its committer backports it by hand
  errored            : GitHub lookup failed
  blocked            : labeled bp:blocked and a blocker isn't on the target;
                       blocked_by lists them ([] if no comment names one).
                       Listed however old the commit is.
An entry with "unblocked": true was labeled and its blockers have since landed.
An entry with "reverts_target": true reverts a commit that is on the target.
Also unlabel: PR numbers whose bp:blocked label is obsolete; escalation_prs: with
--fork, the output of held_prs.py (cherry_pick leaves out the commits it lists);
plus target, source (the branch cherry_pick shas are on) and ci_status.
"""

import argparse
import json
import re
import subprocess
from datetime import datetime, timezone

import backport_common as bc
import held_prs

CHERRY_PICK_SOURCE_OVERRIDE = {"branch_9x": "branch_10x"}
BUCKETS = ("cherry_pick", "pending_ci", "needs_10x_backport", "undecided", "manual", "errored",
           "blocked")
REVERT_RE = re.compile(r'^Revert "(.*)"')
REVERTED_SHA_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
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
                entry["main_sha"], entry["sha"] = sha, chain_shas[subject]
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


def audit(candidates, ported_subjects, ported_shas, source_log, target_hits):
    """Split candidates into (keep, dropped). source_log is [(sha, subject, body)]
    of the source branch; target_hits(entry) gives [(sha, subject, body)] of target
    commits naming the entry's issue or PR."""
    keep, dropped = [], []
    bodies = {sha: body for sha, _, body in source_log}

    def reverted_by(entry):
        own = [entry[key] for key in ("sha", "main_sha") if key in entry]
        for sha, subject, body in source_log:
            if subject.startswith(f'Revert "{entry["subject"]}"') or any(
                    o.startswith(named) for named in REVERTED_SHA_RE.findall(body) for o in own):
                return sha
        return None

    for entry in candidates:
        reason = None
        quoted = REVERT_RE.match(entry["subject"])
        if quoted:
            named = REVERTED_SHA_RE.findall(bodies.get(entry["sha"], ""))
            if quoted.group(1) in ported_subjects or any(
                    ported.startswith(sha) for sha in named for ported in ported_shas):
                entry["reverts_target"] = True
            else:
                reason = "reverts a commit that isn't on the target"
        elif reverted_by(entry):
            reason = f"reverted on the source branch by {reverted_by(entry)[:11]}"
        else:
            # a hit with a trailer is the backport of some other commit
            hits = [f"{sha[:11]} {subject}" for sha, subject, body in target_hits(entry)
                    if not bc.TRAILER_RE.search(body)]
            if hits:
                reason = "maybe on the target already: " + "; ".join(hits)
        if reason:
            entry["reason"] = reason
        (dropped if reason else keep).append(entry)
    return keep, dropped


def log_records(*args):
    out = bc.git("log", "--format=%H%x1f%s%x1f%b%x1e", *args)
    return [tuple(r.strip("\n").split("\x1f")) for r in out.split("\x1e") if r.strip("\n")]


def find_target_hits(target_ref):
    def hits(entry):
        greps = [f"#{entry['pr_number']}([^0-9]|$)"]
        issue = re.match(r"SOLR-\d+", entry["subject"])
        if issue:
            greps.append(f"{issue.group()}([^0-9]|$)")
        return log_records("-E", *(f"--grep={g}" for g in greps), target_ref)
    return hits


ESCALATION_TITLES = {
    "approved": "Approved escalation PRs, to land now",
    "changes": "Escalation PRs with changes requested",
    "held": "Escalation PRs awaiting a decision",
    "reopen": "Escalation PRs closed without a decision",
    "declined": "Declined escalation PRs, to close",
    "done": "Escalation PRs already landed, to close",
}


def render(data, weeks):
    """The plan as Markdown. Empty groups are left out."""
    url = f"https://github.com/{bc.REPO}"

    def pr(number):
        return f"[#{number}]({url}/pull/{number})"

    def table(entries, extra=None, value=None):
        lines = ["| Hash | Commit | Milestone | Age |" + (f" {extra} |" if extra else ""),
                 "|---|---|---|---|" + ("---|" if extra else "")]
        for e in entries:
            subject = e["subject"].replace("|", "\\|")
            if e["pr_number"]:
                subject = subject.removesuffix(f"(#{e['pr_number']})").rstrip()
                subject += f" ({pr(e['pr_number'])})"
            if e.get("reverts_target"):
                subject = "**Reverts a commit on the target:** " + subject
            age, left = f"{e['age_days']}d", weeks * 7 - e["age_days"]
            if e["age_days"] >= 28 and left >= 0 and entries is not data["cherry_pick"]:
                age += f" (**leaves the window in {left}d**)"
            lines.append(f"| [{e['sha'][:8]}]({url}/commit/{e['sha']}) | {subject} "
                         f"| {e['milestone'] or '-'} | {age} |" + (f" {value(e)} |" if extra else ""))
        return "\n".join(lines)

    parts = [f"## Pending for {data['target']}",
             table(data["cherry_pick"]) if data["cherry_pick"] else "Nothing to cherry-pick."]

    def group(title, entries, *extra):
        if entries:
            parts.extend([f"### {title}", table(entries, *extra)])

    for bucket, title in ESCALATION_TITLES.items():
        # a closed declined PR needs nothing more
        prs = [p for p in data["escalation_prs"].get(bucket, []) if bucket != "declined" or p["open"]]
        if prs:
            prs.sort(key=lambda p: -p["age_days"])
            parts.extend([f"### {title}", "\n".join(
                f"- [{'/'.join(p['url'].split('/')[3:5])} #{p['number']}]({p['url']}) "
                f"(`{p['branch']}`), {p['age_days']}d old" for p in prs)])
    group("Dropped by the audit", data["dropped"],
          "Reason", lambda e: e["reason"].replace("|", "\\|"))
    group(f"Waiting for CI (passed up to {(data['ci_status']['high_water_mark'] or 'none')[:11]})",
          data["pending_ci"])
    if data["source"] != "main" and data["cherry_pick"]:
        parts.append(f"Docker Nightly results for {data['source']} aren't checked.")
    group("Needs branch_10x first", data["needs_10x_backport"])
    group("Blocked", data["blocked"],
          "Blocked by", lambda e: ", ".join(map(pr, e["blocked_by"])) or "not named")
    group(f"No milestone ([search]({url}/pulls?q=is:pr+is:merged+base:main+no:milestone))",
          data["undecided"])
    group("No PR, backport by hand", data["manual"])
    group("GitHub lookup failed", data["errored"])
    return "\n\n".join(parts)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", default="branch_10x")
    parser.add_argument("--weeks", type=int, default=6, help="lookback window")
    parser.add_argument("--skip-ci-filter", action="store_true")
    parser.add_argument("--ignore-ci-jobs", default="", help="comma-separated, see ci-status.py")
    parser.add_argument("--fork", help="owner/name of the fork holding escalation PRs")
    parser.add_argument("--json", help="file to write the data to")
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

    escalation_prs = held_prs.load(args.fork, target) if args.fork else {}
    escalation_shas = tuple(p["sha"] for prs in escalation_prs.values() for p in prs)
    keep, dropped = audit(
        [e for e in result["cherry_pick"] if not e["sha"].startswith(escalation_shas)],
        ported_subjects, ported_shas,
        log_records(f"--since={args.weeks + 2} weeks ago", bc.qualify(source)),
        find_target_hits(bc.qualify(target)))
    data = {
        **result,
        "cherry_pick": keep,
        "dropped": dropped,
        "escalation_prs": escalation_prs,
        "unlabel": unlabel,
        "target": target,
        "source": source,
        "ci_status": {"high_water_mark": high_water_mark, "jobs": ci_jobs},
    }
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    print(render(data, args.weeks))


if __name__ == "__main__":
    main()
