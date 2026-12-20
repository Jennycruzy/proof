"""The stored races: one sqlite table, the two public lists, and the filters on what visitors may show."""
import os, re, sqlite3, time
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
    fresh = not con.execute("select 1 from sqlite_master where name='question_history'").fetchone()
    con.execute("""create table if not exists question_history (
        race_id text primary key, qkey text not null, vendor text, question text, verdict text, seconds real,
        checked real not null, flag text, kind text)""")
    con.execute("create index if not exists history_by_question on question_history (qkey, checked)")
    if fresh:  # the first time: every race already stored becomes the first line of its question's history
        for r in con.execute("select id,vendor,question,verdict,seconds,created,origin from proofs "
                             "where hidden=0 order by created").fetchall():
            record_history(con, r["id"], r["vendor"], r["question"], r["verdict"], r["seconds"], r["created"], r["origin"])
        con.commit()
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


# ---------------------------------------------------------------- one question, checked again and again

FLIP = "yes_to_no"   # a question that was proven and is now answered "not supported"


def qkey(vendor, question):
    return (vendor or "") + "|" + re.sub(r"\s+", " ", question or "").strip().casefold()


def record_history(con, race_id, vendor, question, verdict, seconds, checked, kind=None):
    """Add one check to a question's history. A race that ended with no answer at all (an error) is not a check.
    A YES that is followed by a NO is flagged. Returns the flag or None."""
    if verdict not in ("YES", "NO", "BLOCKED", "UNSURE") or not question:
        return None
    key = qkey(vendor, question)
    before = con.execute("select verdict from question_history where qkey=? and checked<? and verdict in ('YES','NO') "
                         "order by checked desc limit 1", (key, checked)).fetchone()
    flag = FLIP if before and before["verdict"] == "YES" and verdict == "NO" else None
    con.execute("insert or ignore into question_history (race_id,qkey,vendor,question,verdict,seconds,checked,flag,kind) "
                "values (?,?,?,?,?,?,?,?,?)", (race_id, key, vendor, question, verdict, seconds, checked, flag, kind))
    return flag


def not_always(evidence):
    """True when a NO rests on a counter-example: it works for some cases, not for every one the question claims."""
    return (evidence or "").lower().startswith("not always")


def history_for(con, vendor, question, limit=60):
    """Every check of a question, oldest first."""
    rows = con.execute("select h.race_id,h.verdict,h.seconds,h.checked,h.flag,h.kind,p.evidence from question_history h "
                       "left join proofs p on p.id=h.race_id where h.qkey=? order by h.checked desc limit ?",
                       (qkey(vendor, question), limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def recent_flips(con, days=7, now=None):
    """Chosen questions whose latest check turned a proven answer into 'not supported' in the last few days."""
    since = (now or time.time()) - days * 86400
    out = []
    chosen = {qkey(r["vendor"], r["question"]) for r in con.execute(
        "select vendor,question from proofs where hidden=0 and origin in (%s)" % ",".join("?" * len(CURATED_ORIGINS)),
        CURATED_ORIGINS)}
    for r in con.execute("select * from question_history where flag=? and checked>=? order by checked desc",
                         (FLIP, since)).fetchall():
        if r["qkey"] not in chosen:   # only the owner's chosen questions are watched
            continue
        last = con.execute("select race_id from question_history where qkey=? order by checked desc limit 1",
                           (r["qkey"],)).fetchone()
        if last and last["race_id"] == r["race_id"]:   # a later check that went back to yes clears the flag
            out.append(dict(r))
    return out
