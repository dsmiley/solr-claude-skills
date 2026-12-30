#!/usr/bin/env python3
"""Cherry-pick for the backport skill: anything needing edits happens off the target branch.

  pick.py pick <sha> <target>  -- on <target>: commit a clean pick there, or one whose only
      conflicts are separate .adoc/.md/.txt blocks added at the same spot, keeping both. On any other
      conflict, leave <target> untouched and re-create it on a side branch.
  pick.py reopen <target>      -- take the last pick off <target> onto a side branch,
      uncommitted, so it can be fixed and committed again with the same author.

Prints JSON: result (clean | docs-merged | already-applied | conflict | reopened), files for
docs-merged, and for the last two branch, files and (reopened) message_file.
"""

import json
import os
import pathlib
import re
import subprocess
import sys

# A conflict hunk in diff3 style: ours, base, theirs.
HUNK = re.compile(r"^<<<<<<< [^\n]*\n(.*?)^\|{7}[^\n]*\n(.*?)^=======\n(.*?)^>>>>>>> [^\n]*\n",
                  re.MULTILINE | re.DOTALL)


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


DOC_SUFFIXES = {".adoc", ".md", ".txt"}


def keep_both(text):
    """text with both sides of every hunk, ours first; None unless each hunk is two separate
    blocks, sharing no line, added where the base had nothing."""
    resolved, end = [], 0
    for hunk in HUNK.finditer(text):
        ours, base, theirs = hunk.groups()
        before, after = text[:hunk.start()], text[hunk.end():]
        starts_block = (not before or before.endswith("\n\n")
                        or ours.startswith("\n") and theirs.startswith("\n"))
        ends_block = (not after or after.startswith("\n")
                      or ours.endswith("\n\n") and theirs.endswith("\n\n"))
        shared = set(ours.splitlines()) & set(theirs.splitlines()) - {""}
        if base or shared or not (starts_block and ends_block):
            return None
        gap = "" if ours.endswith("\n\n") or theirs.startswith("\n") else "\n"
        resolved += [text[end:hunk.start()], ours, gap, theirs]
        end = hunk.end()
    return "".join(resolved) + text[end:] if resolved else None


def merge_docs(files):
    """Finish the cherry-pick in progress if keep_both settles every conflicted file."""
    merged = {}
    for name in files:
        path = pathlib.Path(name)
        if path.suffix not in DOC_SUFFIXES or not path.is_file():
            return False
        merged[path] = keep_both(path.read_text(encoding="utf-8"))
        if merged[path] is None:
            return False
    for path, text in merged.items():
        path.write_text(text, encoding="utf-8")
    git("add", "--", *files)
    os.environ["GIT_EDITOR"] = "true"
    git("cherry-pick", "--continue")
    return True


def pick(sha, target):
    require(target)
    result = git("-c", "merge.conflictStyle=diff3", "cherry-pick", "-x", sha, check=False)
    if result.returncode == 0:
        return {"result": "clean"}
    if not unmerged():
        if "is now empty" in result.stdout + result.stderr:
            git("cherry-pick", "--skip")
            return {"result": "already-applied"}
        git("cherry-pick", "--abort", check=False)
        sys.exit(result.stderr)
    files = unmerged()
    if merge_docs(files):
        return {"result": "docs-merged", "files": files}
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
