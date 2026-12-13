#!/usr/bin/env python3
"""Find existing reports or recent fixes for a Solr test class.

Searches, by simple class name:
  - SOLR JIRA: unresolved issues of any age, plus issues resolved within --days
  - apache/solr GitHub PRs: open, plus closed/merged within --days (needs `gh`)
  - git log of the test's source file(s) within --days on --ref

Prints JSON with "hit": true when the class name is in a JIRA summary or PR title, or a
commit touched the test file. Body/text-only matches and commits touching more than --bulk
files are listed but aren't hits.
Run from the Solr checkout (git log and the test-file lookup use cwd).
"""

import argparse
import datetime
import json
import re
import subprocess
import urllib.parse
import urllib.request


def class_name(arg):
    """'a.b.TestFoo.testBar' | 'TestFoo#testBar' | 'a.b.TestFoo$Inner' -> 'TestFoo'."""
    arg = re.split(r"[#$]", arg)[0]
    return next((s for s in reversed(arg.split(".")) if s[:1].isupper()), arg)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


def jira(cls, days):
    jql = (
        f'project = SOLR AND text ~ "{cls}" '
        f"AND (resolution = Unresolved OR resolved >= -{days}d) ORDER BY updated DESC"
    )
    params = urllib.parse.urlencode(
        {"jql": jql, "fields": "summary,status,resolution,resolved,updated", "maxResults": 25}
    )
    with urllib.request.urlopen(
        f"https://issues.apache.org/jira/rest/api/2/search?{params}", timeout=60
    ) as resp:
        data = json.load(resp)
    return [
        {
            "key": i["key"],
            "url": f"https://issues.apache.org/jira/browse/{i['key']}",
            "status": i["fields"]["status"]["name"],
            "resolution": (i["fields"].get("resolution") or {}).get("name"),
            "resolved": (i["fields"].get("resolved") or "")[:10] or None,
            "summary": i["fields"]["summary"],
            "matchedIn": "title" if cls.lower() in i["fields"]["summary"].lower() else "text",
        }
        for i in data.get("issues", [])
    ]


def prs(cls, cutoff):
    out = run(
        [
            "gh", "pr", "list", "-R", "apache/solr", "--state", "all", "--limit", "50",
            "--search", f"{cls} in:title,body updated:>={cutoff}",
            "--json", "number,title,state,closedAt,url,author",
        ]
    )
    result = []
    for p in json.loads(out):
        closed = (p.get("closedAt") or "")[:10]
        if p["state"] != "OPEN" and closed < cutoff:
            continue
        result.append(
            {
                "number": p["number"],
                "url": p["url"],
                "state": p["state"],
                "closed": closed or None,
                "author": (p.get("author") or {}).get("login"),
                "title": p["title"],
                "matchedIn": "title" if cls.lower() in p["title"].lower() else "body",
            }
        )
    return result


def commits(cls, days, ref, bulk):
    paths = run(["git", "ls-files", f"*/{cls}.java"]).split()
    if not paths:
        return paths, []
    log = run(
        ["git", "log", ref, f"--since={days}.days", "--format=@@%h%x09%cs%x09%an%x09%s",
         "--shortstat", "--", *paths]
    )
    result = []
    for line in log.splitlines():
        if line.startswith("@@"):
            sha, date, author, subject = line[2:].split("\t", 3)
            result.append({"sha": sha, "date": date, "author": author, "subject": subject})
        elif "changed" in line and result:
            n = int(line.split()[0])
            result[-1]["filesChanged"] = n
            result[-1]["bulk"] = n > bulk
    return paths, result


def default_ref():
    """<remote>/main for the remote pointing at apache/solr (any name), else HEAD."""
    for line in run(["git", "remote", "-v"]).splitlines():
        name, url = line.split()[:2]
        if re.search(r"[/:]apache/solr(\.git)?$", url):
            ref = f"{name}/main"
            try:
                run(["git", "rev-parse", "--verify", "--quiet", ref])
                return ref
            except subprocess.CalledProcessError:
                pass
    return "HEAD"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("test", help="Test class; FQCN or .method/#method suffix is stripped")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--ref", help="git ref for the commit search (default origin/main, else HEAD)")
    ap.add_argument("--bulk", type=int, default=20, help="commits touching more files aren't hits")
    args = ap.parse_args()

    cls = class_name(args.test)
    cutoff = (datetime.date.today() - datetime.timedelta(days=args.days)).isoformat()
    out = {"class": cls, "since": cutoff, "errors": {}}

    try:
        out["jira"] = jira(cls, args.days)
    except Exception as e:  # report and continue; one source down shouldn't hide the others
        out["errors"]["jira"] = str(e)
    try:
        out["prs"] = prs(cls, cutoff)
    except Exception as e:
        out["errors"]["prs"] = str(e)
    try:
        ref = args.ref or default_ref()
        out["ref"] = ref
        out["testFiles"], out["commits"] = commits(cls, args.days, ref, args.bulk)
    except Exception as e:
        out["errors"]["commits"] = str(e)

    # Body/text matches are mostly noise (PRs and issues that list many touched tests), so
    # only title matches and non-bulk commits count as hits; the rest are listed as mentions.
    out["hit"] = bool(
        any(i["matchedIn"] == "title" for i in out.get("jira", []))
        or any(p["matchedIn"] == "title" for p in out.get("prs", []))
        or any(not c.get("bulk") for c in out.get("commits", []))
    )
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
