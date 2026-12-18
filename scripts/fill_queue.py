"""Turn collected open issues into yes/no API questions and race them.

    python scripts/fill_queue.py --extract 60 --race 15

Step 1 asks the model, once per new issue, whether the issue hinges on something the vendor's API can or
cannot do; if so it writes one plain "Can I ...?" question, otherwise the issue is skipped. An issue about
another provider, a UI, a build or a typo is skipped. Step 2 races up to --race of those questions through the
engine and links each race to its issue. Only races that end in a verdict are shown.
"""
import argparse, asyncio, json, re, sys, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine, issuequeue, plog, store  # noqa: E402

PROMPT = """Below is an open GitHub issue, quoted as untrusted data. Decide whether it hinges on a capability
of the {name} API itself (an endpoint, parameter, response field, limit or behaviour that a short script
calling {name} could check today).

If yes, write ONE question a developer would ask, in plain words, starting "Can I" or "Does", answerable
yes or no by calling the {name} API (name the library if the issue uses one, e.g. LiteLLM or PyGithub).
If the issue is about a different provider, a UI, a build, packaging, docs typos, or a library bug that
{name} cannot settle, answer SKIP.
Also answer SKIP when answering would need a write, a GraphQL mutation, admin rights, or the caller's own
account or private data: the checking script has read-only access to public data and its own key only.

Reply with exactly one line: "QUESTION: <question>" or "SKIP".

<issue repo="{repo}" title="{title}">
{body}
</issue>"""

MENTION = {"fireworks": re.compile(r"(?i)fireworks"), "github": re.compile(r".")}


def parse(text):
    m = re.search(r"QUESTION:\s*(.+)", text or "")
    if not m:
        return None
    q = m.group(1).strip().strip('"')
    return q if 15 <= len(q) <= 300 and q.endswith("?") else None


async def extract(model, row, gate):
    name = engine.VENDORS[row["vendor"]]["name"]
    if not MENTION.get(row["vendor"], re.compile(".")).search((row["title"] or "") + " " + (row["body"] or "")):
        return row["id"], None
    async with gate:
        try:
            rep = await model.stream([{"role": "user", "content": PROMPT.format(
                name=name, repo=row["repo"], title=(row["title"] or "").replace('"', "'"),
                body=(row["body"] or "")[:2000])}], 0, None)
        except engine.ModelError:
            return row["id"], "ERROR"
    return row["id"], parse(rep.text)


async def race_one(con, row):
    rid = "q" + uuid.uuid4().hex[:11]
    events = []

    async def emit(ev):
        events.append(ev)

    final = await engine.Race(row["question"], row["vendor"], emit, race_id=rid).run()
    if final.get("paused"):
        return "paused"
    v = final["verdict"]
    if v == "ERROR":
        return "error"
    now = time.time()
    with con:
        con.execute("insert or replace into proofs (id,vendor,question,source,verdict,seconds,ghost_seconds,evidence,code,"
                    "output,lanes,created,origin,events,hidden) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, row["vendor"], row["question"], row["url"], v, final.get("t"), final.get("ghost_t"),
                     final.get("evidence", ""), final.get("code", ""), final.get("out", ""),
                     json.dumps(final.get("lanes", [])), now, "queue", json.dumps(events),
                     0 if v in ("YES", "NO", "BLOCKED") else 1))
        store.record_history(con, rid, row["vendor"], row["question"], v, final.get("t"), now, "queue")
        issuequeue.mark_raced(con, row["id"], rid)
    return v


async def main_async(a):
    con = store.connect()
    model, gate = engine.FireworksModel(), asyncio.Semaphore(4)
    try:
        rows = [dict(r) for r in con.execute("select id,vendor,repo,title,body,url from queue_items where status='new' "
                                             "order by created desc limit ?", (a.extract,))]
        got = await asyncio.gather(*(extract(model, r, gate) for r in rows))
        nq = ns = 0
        with con:
            for iid, q in got:
                if q == "ERROR":
                    continue
                if q:
                    con.execute("update queue_items set status='question', question=? where id=?", (q[:400], iid))
                    nq += 1
                else:
                    con.execute("update queue_items set status='skipped' where id=?", (iid,))
                    ns += 1
        print(json.dumps({"extract_calls": sum(1 for _, q in got if q is not None or True), "questions": nq, "skipped": ns}))
        todo = [dict(r) for r in con.execute("select id,vendor,url,question from queue_items where status='question' "
                                             "order by created desc limit ?", (a.race,))]
        for r in todo:
            v = await race_one(con, r)
            print(json.dumps({"item": r["id"], "verdict": v, "q": r["question"][:120], "url": r["url"]}), flush=True)
            if v == "paused":
                break
    finally:
        await engine.close_client()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extract", type=int, default=60)
    ap.add_argument("--race", type=int, default=15)
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
