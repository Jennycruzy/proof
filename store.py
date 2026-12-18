"""The stored races: one sqlite table, the two public lists, and the filters on what visitors may show."""
import os, re, sqlite3
from pathlib import Path

DB_PATH = os.environ.get("PROOF_DB", str(Path(__file__).parent / "proof.db"))
CURATED_ORIGINS = ("bench", "queue", "featured")   # races the owner chose to show
PUBLIC_QUESTION_MAX = 200                           # longer visitor questions stay off the public list

LINK = re.compile(r"(?i)https?://|www\.|\bt\.me/|\b[a-z0-9-]+\.(com|net|org|io|ru|xyz|top|biz|info|ly|gg)\b")
BAD_WORDS = re.compile(r"(?i)\b(fuck\w*|shit\w*|cunt|bitch\w*|nigg\w*|fagg?ot\w*|retard\w*|porn\w*|xxx|"
                       r"viagra|casino|escort|nude\w*|airdrop|giveaway)\b")


def connect(path=None):
    con = sqlite3.connect(path or DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""create table if not exists proofs (
        id text primary key, vendor text, question text, source text, verdict text,
        seconds real, ghost_seconds real, evidence text, code text, output text,
        lanes text, created real, origin text)""")
    cols = {r[1] for r in con.execute("pragma table_info(proofs)")}
    if "events" not in cols:  # full race timeline, so any proof can be replayed later
        con.execute("alter table proofs add column events text")
    if "hidden" not in cols:  # taken off every public list and page by the owner
        con.execute("alter table proofs add column hidden integer not null default 0")
    con.execute("""create table if not exists queue_items (
        id integer primary key autoincrement, vendor text not null, repo text not null, number integer not null,
        title text, url text, created text, labels text, body text, status text not null default 'new',
        question text, race_id text, fetched real, unique (repo, number))""")
    con.execute("create table if not exists http_cache (key text primary key, etag text, body text, fetched real)")
    return con


def visitor_ok(question):
    """May a visitor's question appear on the public visitor list? Short, no links, no rude or spam words."""
    q = question or ""
    return (len(q) <= PUBLIC_QUESTION_MAX and not LINK.search(q) and not BAD_WORDS.search(q)
            and not re.search(r"[\x00-\x08\x0b-\x1f\x7f]", q))


def public_list(con, which="curated", vendor=None, limit=50):
    """Rows for a public list, newest first. which: curated (owner-chosen) or visitor (filtered)."""
    limit = max(1, min(int(limit), 200))
    where = ["hidden=0"]
    args = []
    if which == "curated":
        where.append("origin in (%s)" % ",".join("?" * len(CURATED_ORIGINS)))
        args += list(CURATED_ORIGINS)
    else:
        where.append("(origin is null or origin not in (%s))" % ",".join("?" * len(CURATED_ORIGINS)))
        args += list(CURATED_ORIGINS)
    if vendor:
        where.append("vendor=?")
        args.append(vendor)
    rows = con.execute("select id,vendor,question,source,verdict,seconds,ghost_seconds,evidence,created,origin "
                       "from proofs where " + " and ".join(where) + " order by created desc limit ?",
                       args + [limit * (1 if which == "curated" else 6)]).fetchall()
    out = [dict(r) for r in rows]
    if which != "curated":
        out = [r for r in out if visitor_ok(r["question"])]
    return out[:limit]


def set_origin(con, pid, origin):
    return con.execute("update proofs set origin=? where id=?", (origin, pid)).rowcount


def set_hidden(con, pid, hidden=1):
    return con.execute("update proofs set hidden=? where id=?", (hidden, pid)).rowcount
