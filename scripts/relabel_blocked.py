"""Relabel stored NO races whose evidence shows the platform refused the key or plan, not the feature.

    python scripts/relabel_blocked.py [--db proof.db] [--apply] [--only id,id]

Without --apply nothing is changed: the script lists what it would relabel and why. With --apply a consistent
copy of the database is made first (next to it, in a backups folder), then each matching race becomes BLOCKED
in the proofs table, in the question history, and in its stored timeline (votes, verdict and tally), so the
replay shows the same stamp as the page.
"""
import argparse, json, os, re, sqlite3, sys, time
from pathlib import Path

# what a refusal about the key, plan, scope or permission sounds like (not a missing feature)
PATTERNS = [
    r"plan (includes|does not include|doesn't include)",
    r"(is|are) not included",
    r"not (available|included|enabled) (on|for|in|with) (your|this) (plan|key|account|token)",
    r"upgrade your (plan|account)",
    r"Resource not accessible by (personal access token|integration|user)",
    r"requires authentication",
    r"Bad credentials",
    r"(insufficient|missing|required) (token )?(scope|permission)s?",
    r"needs? (the )?[\w:.-]+ scope",
    r"must have (admin|push|write|read) (access|permission)",
]
RULE = re.compile("|".join(f"(?:{p})" for p in PATTERNS), re.I)


def matches(row):
    """The text that made this race count, or None. Looks at the evidence line and the end of the output."""
    for text in (row["evidence"] or "", (row["output"] or "")[-1500:]):
        m = RULE.search(text)
        if m:
            return m.group(0)
    return None


def relabel_events(raw):
    """The stored timeline with NO turned into BLOCKED wherever a verdict names it, and the tally moved over."""
    try:
        events = json.loads(raw or "[]")
    except ValueError:
        return raw
    for e in events:
        if e.get("verdict") == "NO":
            e["verdict"] = "BLOCKED"
        t = e.get("tally")
        if isinstance(t, dict):
            t["blocked"] = t.get("blocked", 0) + t.get("no", 0)
            t["no"] = 0
    return json.dumps(events)


def candidates(con, only=None):
    out = []
    for r in con.execute("select id,question,verdict,evidence,output,origin from proofs where verdict='NO' order by created"):
        if only and r["id"] not in only:
            continue
        hit = matches(r)
        if hit:
            out.append((r, hit))
    return out


def backup(db):
    folder = Path(db).parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ("before-relabel-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + ".db")
    src, dst = sqlite3.connect(db), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close(); src.close()
    return target


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--db", default=os.environ.get("PROOF_DB", "proof.db"))
    p.add_argument("--apply", action="store_true", help="make the change (the default only prints it)")
    p.add_argument("--only", help="comma separated race ids: relabel only these")
    a = p.parse_args(argv)
    only = {x.strip() for x in a.only.split(",") if x.strip()} if a.only else None
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    found = candidates(con, only)
    if not found:
        print("nothing to relabel")
        return 0
    for r, hit in found:
        print(f"{'RELABEL' if a.apply else 'would relabel'} {r['id']} NO -> BLOCKED  [{r['origin']}]  matched: {hit!r}")
        print(f"    {r['question']}")
        print(f"    {(r['evidence'] or '')[:200]}")
    if not a.apply:
        print(f"\ndry run: {len(found)} race(s) would change; add --apply to make the change")
        return 0
    print("backup:", backup(a.db))
    for r, _ in found:
        with con:
            ev = con.execute("select events from proofs where id=?", (r["id"],)).fetchone()["events"]
            con.execute("update proofs set verdict='BLOCKED', events=? where id=?", (relabel_events(ev), r["id"]))
            con.execute("update question_history set verdict='BLOCKED', flag=null where race_id=?", (r["id"],))
    print(f"relabelled {len(found)} race(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
