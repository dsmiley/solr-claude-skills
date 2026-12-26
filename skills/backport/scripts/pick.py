#!/usr/bin/env python3
"""Cherry-pick for the backport skill: anything needing edits happens off the target branch.

  pick.py pick <sha> <target>  -- on <target>: commit a clean pick there. On a conflict,
      leave <target> untouched and re-create the conflict on a side branch.
  pick.py reopen <target>      -- take the last pick off <target> onto a side branch,
      uncommitted, so it can be fixed and committed again with the same author.

Prints JSON: result (clean | already-applied | conflict | reopened), and for the last two
branch, files and (reopened) message_file.
"""

import json
import re
import subprocess
import sys


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True, text=True)


def out(*args):
    return git(*args).stdout.strip()


def side_branch(target, sha):
    numbers = re.findall(r"\(#(\d+)\)", out("show", "-s", "--format=%s", sha))
    name = numbers[-1] if numbers else "local"
    return f"backport/{target}/{name}-{out('rev-parse', sha)[:12]}"


def require(target):
    if out("branch", "--show-current") != target:
        sys.exit(f"not on {target}")
    if out("status", "--porcelain", "--untracked-files=no"):
        sys.exit("working tree is not clean")


def unmerged():
    return out("diff", "--name-only", "--diff-filter=U").splitlines()


def pick(sha, target):
    require(target)
    result = git("cherry-pick", "-x", sha, check=False)
    if result.returncode == 0:
        return {"result": "clean"}
    if not unmerged():
        if "is now empty" in result.stdout + result.stderr:
            git("cherry-pick", "--skip")
            return {"result": "already-applied"}
        git("cherry-pick", "--abort", check=False)
        sys.exit(result.stderr)
    git("cherry-pick", "--abort")
    branch = side_branch(target, sha)
    git("switch", "-c", branch)
    git("cherry-pick", "-x", sha, check=False)
    return {"result": "conflict", "branch": branch, "files": unmerged()}


def reopen(target):
    require(target)
    message = out("log", "-1", "--format=%B")
    picked = re.findall(r"cherry picked from commit ([0-9a-f]{40})", message)
    if not picked:
        sys.exit("HEAD is not a cherry-pick")
    sha = picked[-1]
    branch = side_branch(target, sha)
    git("switch", "-c", branch)
    git("branch", "-f", target, "HEAD~1")
    git("reset", "--soft", "HEAD~1")
    git("update-ref", "CHERRY_PICK_HEAD", sha)  # the next commit takes its author
    message_file = out("rev-parse", "--absolute-git-dir") + "/BACKPORT_MSG"
    with open(message_file, "w") as f:
        f.write(message + "\n")
    return {"result": "reopened", "branch": branch, "message_file": message_file,
            "files": out("diff", "--cached", "--name-only").splitlines()}


def main():
    command, *args = sys.argv[1:]
    print(json.dumps({"pick": pick, "reopen": reopen}[command](*args)))


if __name__ == "__main__":
    main()
