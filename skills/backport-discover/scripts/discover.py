#!/usr/bin/env python3
"""
List what is pending for a stable branch, derived afresh from git, GitHub PR
milestones and CI. Nothing is stored.

A commit of main within the lookback window is pending if the target has
neither its subject nor a "cherry picked from" trailer naming it. The user's local
target branch counts too, so that picks not pushed yet aren't repeated. A milestone
N.x on its PR means branch_Nx and every later stable branch need the commit.

The newest stable branch is cherry-picked from main. An older one is picked from
the next newer one's copy, which may already carry adaptations, and is gated on
that branch's CI.

Output (stdout): the plan as Markdown, ready to show the user. But if there are
suspects, prints those instead: compare each with its matches, then get the plan
with --resolve FILE --pick <shas that are different changes>.

--json FILE is where the data goes: these lists, oldest first, each entry being
{sha, date, author, subject, pr_number, milestone, age_days}:
  cherry_pick        : milestone needs the target, and CI has passed
  suspects           : same, but target commits ("matches") name its issue or PR.
                       --resolve empties this into cherry_pick and already_on_target
  already_on_target  : suspects that were confirmed
  reverted           : reverted on the source branch by "by", or itself the revert
                       of a commit the target doesn't have ("reverts", its subject)
  pending_ci         : same, but newer than the CI high-water-mark
  needs_source       : not on the source branch yet, when that isn't main
  undecided          : the PR has no N.x milestone
  manual             : no PR, so its committer backports it by hand
  errored            : GitHub lookup failed
  blocked            : labeled bp:blocked and a blocker isn't on the target;
                       blocked_by lists them ([] if no comment names one).
                       Listed however old the commit is.
An entry with "unblocked": true was labeled and its blockers have since landed.
An entry with "reverts_target": true reverts a commit that is on the target.
Entries of manual, already_on_target and reverted have settled_days, the days since
the newest commit involved. The plan shows only those of the last SETTLED_SHOWN_DAYS.
Also unpushed: [{sha, subject, source_sha}], the commits only on the local target,
oldest first; source_sha is what it was picked from, or null.
Also unlabel: PR numbers whose bp:blocked label is obsolete; escalation_prs: with
--fork, the output of escalations.py (cherry_pick leaves out the commits it lists);
plus target, source (the branch cherry_pick shas are on), weeks and ci_status.
"""

import argparse
import json
import re
import subprocess
from datetime import datetime, timezone

import backport_common as bc
import escalations

BUCKETS = ("cherry_pick", "pending_ci", "needs_source", "undecided", "manual", "errored",
           "blocked")
REVERT_RE = re.compile(r'^Revert "(.*)"')
PR_SUFFIX_RE = re.compile(r"\(#(\d+)\)\s*$")
REVERTED_SHA_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
SETTLED_SHOWN_DAYS = 7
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
            bucket = "needs_source"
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


def split_reverted(entries, ported_subjects, ported_shas, log):
    """Split entries into (keep, reverted). log is [(sha, subject, body)], newest
    first, of the branch the entries are on."""
    keep, reverted = [], []
    bodies = {sha: body for sha, _, body in log}

    def reverter(entry):
        own = [entry[key] for key in ("sha", "main_sha") if key in entry]
        for sha, subject, body in log:
            if sha in own:
                break  # the rest is older
            if subject.startswith(f'Revert "{entry["subject"]}"') or any(
                    o.startswith(named) for named in REVERTED_SHA_RE.findall(body) for o in own):
                return {"sha": sha, "subject": subject}
        return None

    for entry in entries:
        by = reverter(entry)
        quoted = REVERT_RE.match(entry["subject"])
        if by:
            reverted.append({**entry, "by": by})
            continue
        if quoted:
            named = REVERTED_SHA_RE.findall(bodies.get(entry["sha"], ""))
            if quoted.group(1) in ported_subjects or any(
                    ported.startswith(sha) for sha in named for ported in ported_shas):
                entry["reverts_target"] = True
            else:
                reverted.append({**entry, "reverts": quoted.group(1)})
                continue
        keep.append(entry)
    return keep, reverted


def split_suspects(entries, target_hits, main_prs):
    """Split entries into (keep, suspects). target_hits(entry) gives [(sha, subject,
    body)] of target commits naming the entry's issue or PR; main_prs is the numbers
    of the PRs merged to main."""
    def is_other_change(entry, subject, body):
        """Whether the hit is known to belong to some other commit of main."""
        if bc.TRAILER_RE.search(body):
            return True
        if re.search(rf"#{entry['pr_number']}\b", f"{subject}\n{body}"):
            return False
        named = re.findall(r"#(\d+)", subject)
        return bool(named) and int(named[-1]) in main_prs

    keep, suspects = [], []
    for entry in entries:
        matches = [] if entry.get("reverts_target") else [
            {"sha": sha, "subject": subject} for sha, subject, body in target_hits(entry)
            if not is_other_change(entry, subject, body)]
        if matches:
            suspects.append({**entry, "matches": matches})
        else:
            keep.append(entry)
    return keep, suspects


def resolve(data, picks):
    """Empty suspects: those whose sha starts with one of picks are different changes
    from their matches, the others are already on the target."""
    unknown = [p for p in picks if not any(e["sha"].startswith(p) for e in data["suspects"])]
    if unknown:
        raise SystemExit(f"not a suspect: {', '.join(unknown)}")
    for entry in data["suspects"]:
        picked = entry["sha"].startswith(tuple(picks))
        data["cherry_pick" if picked else "already_on_target"].append(entry)
    data["suspects"] = []
    data["cherry_pick"].sort(key=lambda e: e["order"])


def log_records(*args):
    out = bc.git("log", "--format=%H%x1f%s%x1f%b%x1e", *args)
    return [tuple(r.strip("\n").split("\x1f")) for r in out.split("\x1e") if r.strip("\n")]


def unpushed_commits(target, upstream_subjects):
    """What the local target branch, if there is one, has beyond upstream's."""
    local = f"refs/heads/{target}"
    if subprocess.run(["git", "rev-parse", "-q", "--verify", local], capture_output=True).returncode:
        return []
    return [{"sha": sha, "subject": subject,
             "source_sha": next(iter(reversed(bc.TRAILER_RE.findall(body))), None)}
            for sha, subject, body in reversed(log_records(f"{bc.qualify(target)}..{local}"))
            if subject not in upstream_subjects]


def add_settled_days(entries, now):
    for entry in entries:
        shas = [entry["sha"], *(c["sha"] for c in [*entry.get("matches", []), entry.get("by")] if c)]
        dates = bc.git("show", "-s", "--format=%cI", *shas).split()
        entry["settled_days"] = (now - max(map(bc.parse_ts, dates))).days


def find_target_hits(target_ref):
    def hits(entry):
        greps = [f"#{entry['pr_number']}([^0-9]|$)"]
        issue = re.match(r"SOLR-\d+", entry["subject"])
        if issue:
            greps.append(f"{issue.group()}([^0-9]|$)")
        return log_records("-E", *(f"--grep={g}" for g in greps), target_ref)
    return hits


ESCALATION_TITLES = {
    "awaiting": "Escalation PRs awaiting a decision",
    "reopen": "Escalation PRs closed without a decision",
    "changes": "Escalation PRs with changes requested",
    "declined": "Declined escalation PRs, to close",
    "done": "Escalation PRs already landed, to close",
}
URL = f"https://github.com/{bc.REPO}"


def pr_link(number):
    return f"[#{number}]({URL}/pull/{number})"


def sha_link(sha):
    return f"[{sha[:8]}]({URL}/commit/{sha})"


def linkify(subject):
    """subject as Markdown, with its PR numbers and JIRA keys linked."""
    subject = re.sub(r"([\\|\[\]*`<])", r"\\\1", subject)
    subject = re.sub(r"\bSOLR-\d+", lambda m: f"[{m[0]}](https://issues.apache.org/jira/browse/{m[0]})",
                     subject)
    return re.sub(r"(?<!\w)#(\d+)", lambda m: pr_link(m[1]), subject)


def ref(commit):
    """A commit as "#N (sha)", or its sha if it has no PR."""
    number = commit.get("pr_number") or next(iter(PR_SUFFIX_RE.findall(commit["subject"])), None)
    return f"{pr_link(number)} ({sha_link(commit['sha'])})" if number else sha_link(commit["sha"])


def render_suspects(data):
    return "\n\n".join(
        ["Not the plan yet. Is each commit the same change as one of its matches?"]
        + [f"{e['sha']} {e['subject']}\n" + "\n".join(
            f"    {m['sha']} {m['subject']}" for m in e["matches"]) for e in data["suspects"]]
        + ["Then: --resolve <the --json file> --pick <each sha that is a different change>"])


def render(data, now_title="Backporting now"):
    """The plan as Markdown, what happens next being last. Empty groups are left out."""
    target, source = data["target"], data["source"]
    parts = [f"## Plan for {target}"]

    def group(title, entries, column=None, value=None, countdown=True, note=None):
        if not entries:
            return
        lines = ["| Hash | Commit | Milestone | Age |" + (f" {column} |" if column else ""),
                 "|---|---|---|---|" + ("---|" if column else "")]
        for e in entries:
            subject = linkify(e["subject"])
            if e["pr_number"] and f"#{e['pr_number']}" not in e["subject"]:
                subject += f" ({pr_link(e['pr_number'])})"
            if e.get("reverts_target"):
                subject = "**Reverts a commit on the target:** " + subject
            age, left = f"{e['age_days']}d", data["weeks"] * 7 - e["age_days"]
            if countdown and e["age_days"] >= 28 and left >= 0:
                age += f" (**leaves the window in {left}d**)"
            lines.append(f"| {sha_link(e['sha'])} | {subject} | {e['milestone'] or '-'} | {age} |"
                         + (f" {value(e)} |" if column else ""))
        parts.extend([f"### {title}", *([note] if note else []), "\n".join(lines)])

    def recent(entries):
        return [e for e in entries if e["settled_days"] <= SETTLED_SHOWN_DAYS]

    def bullets(title, lines):
        if lines:
            parts.extend([f"### {title}", "\n".join(f"- {line}" for line in lines)])

    def escalations(title, bucket):
        # a closed declined PR needs nothing more
        prs = [p for p in data["escalation_prs"].get(bucket, []) if bucket != "declined" or p["open"]]
        bullets(title, [
            f"[{'/'.join(p['url'].split('/')[3:5])} #{p['number']}]({p['url']}) "
            f"(`{p['branch']}`), {p['age_days']}d old" for p in sorted(prs, key=lambda p: -p["age_days"])])

    group("Needs a milestone", data["undecided"],
          note=f"[All such PRs]({URL}/pulls?q=is:pr+is:merged+base:main+no:milestone)")
    last_days = f" (last {SETTLED_SHOWN_DAYS} days)"
    group("No PR: not handled by this skill" + last_days, recent(data["manual"]), countdown=False)
    group("GitHub lookup failed", data["errored"])
    for bucket, title in ESCALATION_TITLES.items():
        escalations(title, bucket)
    group("Blocked by another PR", data["blocked"],
          "Blocked by", lambda e: ", ".join(map(pr_link, e["blocked_by"])) or "not named",
          countdown=False)
    group(f"Needs {source} first", data["needs_source"])
    passed = data["ci_status"]["high_water_mark"]
    missing = [f"`{j['name']}` ({j['error']})" for j in data["ci_status"]["jobs"]
               if j.get("error") and not j["ignored"]]
    group(f"Next run: CI hasn't passed on {source} yet", data["pending_ci"],
          note=f"CI has passed up to {sha_link(passed)}." if passed
          else f"**No CI result from {', '.join(missing) or 'any job'}**, so all of these wait.")
    bullets(f"Already on {target}{last_days}", [
        f"{ref(e)} landed as {', '.join(map(ref, e['matches']))}: {linkify(e['subject'])}"
        for e in recent(data["already_on_target"])])
    bullets("Reverted on " + ("main" if source == "main" else f"main or {source}") + last_days, [
        f"{ref(e)} reverted by {ref(e['by'])}: {linkify(e['subject'])}" if "by" in e
        else f"{ref(e)} reverts a commit that isn't on {target}: {linkify(e['reverts'])}"
        for e in recent(data["reverted"])])
    bullets(f"Picked earlier, not pushed yet ({len(data['unpushed'])})", [
        (sha_link(c["source_sha"]) if c["source_sha"] else f"`{c['sha'][:8]}` (local only)")
        + f" {linkify(c['subject'])}" for c in data["unpushed"]])
    escalations("Approved escalation PRs, landing now", "approved")
    group(f"{now_title} ({len(data['cherry_pick'])})", data["cherry_pick"], countdown=False)
    if not data["cherry_pick"]:
        parts.append(f"### {now_title}: no commits")
    checked = [e for e in data["cherry_pick"] if "matches" in e]
    if checked:
        parts.append(f"Checked, and not on {target} yet despite a shared issue or PR number: " + "; ".join(
            f"{ref(e)} differs from {', '.join(map(ref, e['matches']))}" for e in checked) + ".")
    if source != "main" and data["cherry_pick"]:
        parts.append(f"Docker Nightly results for {source} aren't checked.")
    return "\n\n".join(parts)


def save(data, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", help="stable branch, e.g. branch_12x; default: the newest")
    parser.add_argument("--weeks", type=int, default=6, help="lookback window")
    parser.add_argument("--skip-ci-filter", action="store_true", help="treat every commit as passed")
    parser.add_argument("--ignore-ci-jobs", default="", help="comma-separated, see ci-status.py")
    parser.add_argument("--fork", help="owner/name of the fork that has the escalation PRs")
    parser.add_argument("--json", metavar="FILE",
                        help="file to write the data to (required without --resolve)")
    parser.add_argument("--report", action="store_true", help='title the last group "Would backport"')
    parser.add_argument("--resolve", metavar="FILE",
                        help="settle the suspects in an earlier run's --json FILE and print the plan")
    parser.add_argument("--pick", nargs="*", default=[], metavar="SHA",
                        help="with --resolve: the suspects that aren't on the target")
    args = parser.parse_args()
    now_title = "Would backport" if args.report else "Backporting now"

    if args.resolve:
        with open(args.resolve, encoding="utf-8") as fh:
            data = json.load(fh)
        resolve(data, args.pick)
        save(data, args.resolve)
        print(render(data, now_title))
        return
    if not args.json:
        parser.error("--json is required")

    bc.git("fetch", bc.upstream_remote())
    branches = bc.stable_branches()
    target = bc.debase(args.target) if args.target else branches[0]
    if target not in branches:
        parser.error(f"--target must be one of: {', '.join(branches)}")
    source = bc.pick_source(target, branches)
    chain = source if source != "main" else None

    commits = bc.source_commits(bc.qualify("main"), f"{args.weeks} weeks ago")
    ported_subjects = bc.branch_subjects(bc.qualify(target))
    ported_shas = set(bc.TRAILER_RE.findall(bc.git(
        "log", bc.qualify(target), f"--since={args.weeks + 2} weeks ago", "--format=%B")))
    gh_info = bc.gh_graphql_fetch(
        [c["sha"] for c in commits
         if c["subject"] not in ported_subjects and c["sha"] not in ported_shas])
    blocked, unlabel = apply_labels(
        labeled_prs(), target, commits, gh_info, ported_subjects, ported_shas)
    # labels and blockers go by what is pushed; the rest counts local picks as done
    unpushed = unpushed_commits(target, ported_subjects)
    local_sources = {c["source_sha"] for c in unpushed if c["source_sha"]}
    ported_subjects |= {c["subject"] for c in unpushed}
    ported_shas |= local_sources
    high_water_mark, ci_jobs = bc.ci_high_water_mark(
        source, args.skip_ci_filter, [j for j in args.ignore_ci_jobs.split(",") if j])

    now = datetime.now(timezone.utc)
    result = classify(
        commits, gh_info, ported_subjects, ported_shas, bc.parse_branch_number(target),
        bc.branch_subject_shas(bc.qualify(chain)) if chain else None,
        lambda sha: args.skip_ci_filter or high_water_mark is not None and (
            sha == high_water_mark or bc.is_ancestor(sha, high_water_mark)),
        now, blocked)

    escalation_prs = escalations.load(args.fork, target) if args.fork else {}
    if "approved" in escalation_prs:
        escalation_prs["approved"] = [
            p for p in escalation_prs["approved"]
            if not any(sha.startswith(p["sha"]) for sha in local_sources)]
    escalation_shas = tuple(p["sha"] for prs in escalation_prs.values() for p in prs)
    since = f"--since={args.weeks + 2} weeks ago"
    source_log = log_records(since, bc.qualify(source))
    main_log = log_records(since, bc.qualify("main")) if chain else source_log
    result["cherry_pick"] = [
        {**e, "order": i} for i, e in enumerate(result["cherry_pick"])
        if not e["sha"].startswith(escalation_shas)]
    reverted = []
    for bucket, log in (("undecided", main_log), ("manual", main_log), ("cherry_pick", source_log)):
        result[bucket], gone = split_reverted(result[bucket], ported_subjects, ported_shas, log)
        reverted += gone
    # a revert shown as some commit's "by" needs no line of its own
    reverters = {e["by"]["sha"] for e in reverted if "by" in e}
    main_prs = {int(n) for subject in bc.branch_subjects(bc.qualify("main"))
                for n in PR_SUFFIX_RE.findall(subject)}
    keep, suspects = split_suspects(
        result["cherry_pick"], find_target_hits(bc.qualify(target)), main_prs)
    add_settled_days([*result["manual"], *suspects, *reverted], now)
    data = {
        **result,
        "cherry_pick": keep,
        "suspects": suspects,
        "already_on_target": [],
        "reverted": [e for e in reverted if "by" in e or e["sha"] not in reverters],
        "escalation_prs": escalation_prs,
        "unlabel": unlabel,
        "unpushed": unpushed,
        "target": target,
        "source": source,
        "weeks": args.weeks,
        "ci_status": {"high_water_mark": high_water_mark, "jobs": ci_jobs},
    }
    save(data, args.json)
    print(render_suspects(data) if suspects else render(data, now_title))


if __name__ == "__main__":
    main()
