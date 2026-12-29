"""
Git and GitHub helpers shared by discover.py and held_prs.py. Run directly, it
fetches upstream, then prints the name of its remote and its release lines.
"""

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO = "apache/solr"
REPO_OWNER, REPO_NAME = REPO.split("/")
TRAILER_RE = re.compile(r"\(cherry picked from commit ([0-9a-f]{40})\)")
GH_GRAPHQL_BATCH_SIZE = 100

# Branch identifiers are bare (e.g. "branch_Nx") everywhere outside this
# module -- CLI args, JSON output -- since this tooling only
# ever targets upstream. qualify()/debase() are the only place the upstream
# remote's name is applied, at the boundary to actual git plumbing (fetch, log,
# merge-base) which needs a real ref.
UPSTREAM_URL_RE = re.compile(
    r"(github\.com[:/]apache/solr|gitbox\.apache\.org/repos/asf/solr)(\.git)?/?$"
)
_upstream_remote = None


def upstream_remote():
    """Name of the git remote pointing at the upstream Solr repo, whatever the
    user called it (apache, origin, upstream, ...)."""
    global _upstream_remote
    if _upstream_remote is None:
        names = []
        for line in git("remote", "-v").split("\n"):
            parts = line.split()
            if len(parts) == 3 and parts[2] == "(fetch)" and UPSTREAM_URL_RE.search(parts[1]):
                names.append(parts[0])
        if not names:
            print(f"No git remote points at {REPO}; add one, e.g.\n"
                  f"  git remote add apache https://github.com/{REPO}.git", file=sys.stderr)
            sys.exit(1)
        _upstream_remote = names[0]
    return _upstream_remote


def qualify(branch):
    """Bare branch name -> fully-qualified upstream ref, for git plumbing
    (fetch/log/merge-base) that needs a real ref to resolve. Already-qualified
    input passes through unchanged (defensive)."""
    return branch if "/" in branch else f"{upstream_remote()}/{branch}"


def debase(branch):
    """Strip a leading '<upstream remote>/' so a possibly-qualified branch
    name normalizes to the bare form used as CLI values.
    Anything else (a bare name already, or a different remote) passes through
    unchanged."""
    if "/" not in branch:
        return branch
    prefix = f"{upstream_remote()}/"
    return branch[len(prefix):] if branch.startswith(prefix) else branch


def git(*args):
    result = subprocess.run(["git"] + list(args), capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stderr.strip(), file=sys.stderr)
        sys.exit(1)
    return result.stdout


def is_ancestor(older, newer):
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", older, newer], capture_output=True
    )
    return result.returncode == 0


def branch_subjects(branch):
    # Split on a literal "\n" (matching git's own line termination), not
    # str.splitlines() -- splitlines() also breaks on Unicode line/paragraph
    # separators (U+2028/U+2029/etc.) that can appear embedded *within* a
    # single commit's %s-extracted subject, which would otherwise fragment
    # one subject into several and break exact-match lookups against it.
    return set(line for line in git("log", "--format=%s", branch).split("\n") if line)


def branch_subject_shas(branch):
    """subject -> sha for every commit on branch. Like branch_subjects(), but
    keeps the sha so a caller can cherry-pick the branch's own copy of a
    commit (which may already be adapted) instead of assuming
    the original source-branch sha applies unchanged."""
    result = {}
    # Split on a literal "\t"/"\n" per branch_subjects()'s reasoning above.
    for line in git("log", "--format=%H\t%s", branch).split("\n"):
        if not line:
            continue
        sha, _, subject = line.partition("\t")
        result[subject] = sha
    return result


def source_commits(source, since):
    args = ["log", "--reverse", f"--since={since}", "--format=%H\t%an\t%aI\t%cn\t%ce\t%s", source]
    out = git(*args)
    commits = []
    # Split on a literal "\n", not str.splitlines() -- see branch_subjects()
    # for why: a subject containing an embedded Unicode line separator would
    # otherwise get truncated mid-record instead of parsed as one commit.
    for line in out.split("\n"):
        if not line:
            continue
        parts = line.split("\t", 5)
        if len(parts) < 6:
            continue
        sha, commit_author, date, committer_name, committer_email, subject = parts
        commits.append({
            "sha": sha,
            "author": commit_author,
            "date": date,
            "committer_name": committer_name,
            "committer_email": committer_email,
            "subject": subject,
        })
    return commits


def parse_branch_number(branch):
    """Numeric line for a single release branch, e.g. branch_12x -> 12."""
    m = re.match(r"^(?:.*/)?branch_(\d+)x$", branch)
    if not m:
        print(f"Cannot parse branch number from '{branch}' (expected branch_Nx, optionally remote-prefixed)", file=sys.stderr)
        sys.exit(1)
    return int(m.group(1))


def release_lines():
    """The branch_<N>x branches of upstream as last fetched, newest first."""
    refs = git("for-each-ref", "--format=%(refname:lstrip=3)",
               f"refs/remotes/{upstream_remote()}/branch_*x").split()
    return sorted((ref for ref in refs if re.fullmatch(r"branch_\d+x", ref)),
                  key=parse_branch_number, reverse=True)


def pick_source(target, lines):
    """The branch that target's backports are picked from: the next newer release
    line, or main for the newest."""
    newer = [line for line in lines if parse_branch_number(line) > parse_branch_number(target)]
    return min(newer, key=parse_branch_number, default="main")


def milestone_number(milestone_title):
    """Parse a milestone title like '12.x' -> 12. Returns None if absent/malformed."""
    if not milestone_title:
        return None
    m = re.match(r"^(\d+)\.x$", milestone_title.strip())
    return int(m.group(1)) if m else None


def gh_graphql_fetch(shas):
    """{sha: {"pr_number", "milestone"}} for many commits, batched through GraphQL
    aliases. A commit whose batch failed is absent from the result."""
    results = {}
    for i in range(0, len(shas), GH_GRAPHQL_BATCH_SIZE):
        chunk = shas[i : i + GH_GRAPHQL_BATCH_SIZE]
        aliases = "\n".join(
            f'c{idx}: object(oid: "{sha}") {{ ... on Commit {{ associatedPullRequests(first: 1) '
            f'{{ nodes {{ number milestone {{ title }} }} }} }} }}'
            for idx, sha in enumerate(chunk)
        )
        query = f'query {{ repository(owner: "{REPO_OWNER}", name: "{REPO_NAME}") {{\n{aliases}\n}} }}'
        result = subprocess.run(
            ["gh", "api", "graphql", "-f", f"query={query}"], capture_output=True, text=True
        )
        if result.returncode != 0:
            print(f"Warning: GraphQL batch fetch failed:\n{result.stderr.strip()}", file=sys.stderr)
            continue
        repo_data = json.loads(result.stdout).get("data", {}).get("repository") or {}
        for idx, sha in enumerate(chunk):
            obj = repo_data.get(f"c{idx}")
            if obj is None:
                continue
            nodes = obj["associatedPullRequests"]["nodes"]
            pr = nodes[0] if nodes else None
            milestone = pr.get("milestone") if pr else None
            results[sha] = {
                "pr_number": pr["number"] if pr else None,
                "milestone": milestone["title"] if milestone else None,
            }
    return results


def parse_ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def ci_high_water_mark(source, skip, ignore_jobs=()):
    """(sha, jobs) from ci-status.py for source, which must have been fetched. No sha
    means that nothing is known to have passed."""
    if skip:
        return None, []
    script = Path(__file__).resolve().parent / "ci-status.py"
    cmd = ["python3", str(script), "--branch", qualify(source), "--no-fetch"]
    if ignore_jobs:
        cmd += ["--ignore-jobs", ",".join(ignore_jobs)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Warning: ci-status.py failed, holding everything back:\n{result.stderr.strip()}", file=sys.stderr)
        return None, []
    data = json.loads(result.stdout)
    return data.get("high_water_mark"), data.get("jobs", [])


if __name__ == "__main__":
    git("fetch", upstream_remote())
    print(upstream_remote())
    print(*release_lines())
