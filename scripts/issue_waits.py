"""How long developers waited on the GitHub issues our test questions came from.

    python scripts/issue_waits.py            # print the figures from bench/issue_waits.json (no network)
    python scripts/issue_waits.py --fetch    # refresh the file from GitHub (needs GITHUB_TOKEN)

bench/issue_waits.json holds one record per GitHub issue linked from a question_origin in
bench/answers.json: its title, state, when it was created, and first_h, the hours until the first comment by
someone other than the author that is not a bot (null when there is none). A pull request is skipped and each
issue counts once, however many questions came from it. The default mode reads the saved file only; --fetch
asks the GitHub REST API with httpx and rewrites the file with today's collection date.
"""
import argparse, datetime as dt, json, os, re, sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
WAITS_FILE = ROOT / "bench" / "issue_waits.json"
ANSWERS_FILE = ROOT / "bench" / "answers.json"
GITHUB = "https://api.github.com"
WEEK_H, DAY_H = 7 * 24, 24
ISSUE_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)")


def ref_of(origin):
    """owner/repo#number from a question_origin URL, or None when it is not a GitHub issue."""
    m = ISSUE_URL.search(origin or "")
    return f"{m.group(1)}#{m.group(2)}" if m else None


def key_refs(answers_doc):
    """{ref: first answer id} for every question in the answer key that came from a GitHub issue."""
    rows = answers_doc["answers"] if isinstance(answers_doc, dict) else answers_doc
    out = {}
    for a in rows:
        ref = ref_of(a.get("question_origin"))
        if ref and ref not in out:
            out[ref] = a.get("id")
    return out


def figures(waits_doc, answers_doc):
    """The waiting-time figures from the saved records, joined to the answer key by question_origin."""
    records = waits_doc.get("issues", []) if isinstance(waits_doc, dict) else waits_doc
    wanted = key_refs(answers_doc)
    seen, first = set(), []
    for r in records:
        ref = r.get("ref")
        if r.get("pr") or ref not in wanted or ref in seen:
            continue
        seen.add(ref)
        first.append(r.get("first_h"))
    return {"questions": len(first),
            "over_week": sum(1 for h in first if h is None or h > WEEK_H),
            "over_day": sum(1 for h in first if h is None or h > DAY_H),
            "no_reply": sum(1 for h in first if h is None),
            "collected": waits_doc.get("collected") if isinstance(waits_doc, dict) else None}


def _when(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def fetch(refs, token, client=None, now=None):
    """Ask GitHub for each issue and its comments; returns the document to save in bench/issue_waits.json."""
    now = now or dt.datetime.now(dt.timezone.utc)
    http = client or httpx.Client(base_url=GITHUB, timeout=30, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    out = []
    for ref, qid in sorted(refs.items()):
        repo, number = ref.rsplit("#", 1)
        issue = http.get(f"/repos/{repo}/issues/{number}").raise_for_status().json()
        comments = []
        if "pull_request" not in issue:
            comments = http.get(f"/repos/{repo}/issues/{number}/comments",
                                params={"per_page": 100}).raise_for_status().json()
        author = (issue.get("user") or {}).get("login")
        replies = [c for c in comments if c.get("user") and c["user"].get("login") != author
                   and c["user"].get("type") != "Bot" and not str(c["user"].get("login", "")).endswith("bot")]
        created = _when(issue["created_at"])
        out.append({"id": qid, "ref": ref, "pr": "pull_request" in issue, "title": issue["title"][:80],
                    "created": issue["created_at"], "state": issue["state"],
                    "first_h": (_when(replies[0]["created_at"]) - created).total_seconds() / 3600 if replies else None,
                    "age_h": (now - created).total_seconds() / 3600})
    return {"collected": now.strftime("%Y-%m-%d"), "issues": out}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fetch", action="store_true", help="refresh bench/issue_waits.json from GitHub")
    ap.add_argument("--waits", default=str(WAITS_FILE), help="the saved issue waits file")
    ap.add_argument("--answers", default=str(ANSWERS_FILE), help="the answer key")
    a = ap.parse_args(argv)
    answers = json.loads(Path(a.answers).read_text())
    if a.fetch:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            print("GITHUB_TOKEN is not set; --fetch needs it to read GitHub issues", file=sys.stderr)
            return 2
        doc = fetch(key_refs(answers), token)
        Path(a.waits).write_text(json.dumps(doc, indent=1) + "\n")
    doc = json.loads(Path(a.waits).read_text())
    f = figures(doc, answers)
    print(f"{f['questions']} GitHub issues behind the test questions (collected {f['collected']})")
    print(f"{f['over_week']} waited over a week or have no reply from another person")
    print(f"{f['over_day']} waited over 24 hours or have no reply from another person")
    print(f"{f['no_reply']} have no reply from another person at all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
