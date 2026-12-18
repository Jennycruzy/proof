"""The morning queue: open issues that mention an API, kept in the queue_items table.

Status of an item: new (just collected), question (a yes/no question was made from it), skipped (it is not
a capability question), raced (a race answered it; race_id says which).
"""
import json, time

EXCERPT = 2000   # characters of an issue's text that are kept


def excerpt(text):
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:EXCERPT]


def upsert(con, vendor, issue, now=None):
    """Store one issue as the search returns it. Returns "new" or "seen"; a known issue keeps its status."""
    repo = issue["repository_url"].rsplit("/repos/", 1)[-1]
    row = (vendor, repo, int(issue["number"]), (issue.get("title") or "")[:300], issue.get("html_url"),
           issue.get("created_at"), json.dumps([l["name"] if isinstance(l, dict) else str(l)
                                                for l in issue.get("labels", [])][:20]),
           excerpt(issue.get("body")), now or time.time())
    cur = con.execute("select id from queue_items where repo=? and number=?", (repo, row[2]))
    found = cur.fetchone()
    if found:
        con.execute("update queue_items set title=?, labels=?, body=?, fetched=? where id=?",
                    (row[3], row[6], row[7], row[8], found[0]))
        return "seen"
    con.execute("insert into queue_items (vendor,repo,number,title,url,created,labels,body,status,fetched) "
                "values (?,?,?,?,?,?,?,?,'new',?)", (*row[:8], row[8]))
    return "new"


def extract_question(issue):
    """Turn one issue (a dict with title, body, url) into one yes/no capability question, or None when it is not
    one. The real version needs a model and is added later; until then nothing calls it by default."""
    raise NotImplementedError("question extraction is not set up yet")


def extract_new(con, extract=extract_question, limit=100):
    """Run an extractor over the items that are still new. A question makes the item `question`, None makes
    it `skipped`. Returns (questions, skipped)."""
    got = skipped = 0
    for r in con.execute("select id,title,body,url,repo,number from queue_items where status='new' "
                         "order by id limit ?", (limit,)).fetchall():
        q = extract(dict(r))
        if q:
            con.execute("update queue_items set status='question', question=? where id=?", (q.strip()[:400], r["id"]))
            got += 1
        else:
            con.execute("update queue_items set status='skipped' where id=?", (r["id"],))
            skipped += 1
    return got, skipped


def mark_raced(con, item_id, race_id):
    return con.execute("update queue_items set status='raced', race_id=? where id=?", (race_id, item_id)).rowcount


def answered(con, limit=200):
    """Items that have a real, visible race, newest first, each with its race's verdict and time."""
    rows = con.execute(
        "select q.id, q.vendor, q.repo, q.number, q.title, q.url, q.created, q.question, q.race_id, "
        "p.verdict, p.seconds, p.created as raced_at from queue_items q join proofs p on p.id=q.race_id "
        "where q.status='raced' and p.hidden=0 order by p.created desc limit ?", (max(1, min(limit, 200)),)).fetchall()
    return [dict(r) for r in rows]


def counts(con):
    return {r[0]: r[1] for r in con.execute("select status, count(*) from queue_items group by status")}
