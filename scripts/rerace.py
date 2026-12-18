"""Race the chosen questions again and keep each answer in the question's history.

    python scripts/rerace.py

Switched off unless PROOF_NIGHTLY_CAP is a number above zero: that is the most races one run may start.
The questions checked longest ago go first. Each re-race is stored out of sight (hidden, origin "nightly")
and added to the question's history; a proven answer that now comes back "not supported" is flagged.
The run stops at once when the model service refuses our key or allowance.
"""
import asyncio, json, os, sys, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine, plog, store  # noqa: E402

SKIP_IF_CHECKED_WITHIN = 20 * 3600   # a question already re-raced this recently is left alone
PARALLEL = 2


def cap_from_env():
    try:
        return max(0, int(os.environ.get("PROOF_NIGHTLY_CAP", "0")))
    except ValueError:
        return 0


def due(con, now=None):
    """The chosen questions, least recently checked first: [(vendor, question, source, last_checked)]."""
    now = now or time.time()
    marks = ",".join("?" * len(store.CURATED_ORIGINS))
    seen, rows = set(), []
    for r in con.execute(f"select vendor,question,source,created from proofs where hidden=0 and origin in ({marks}) "
                         f"order by created desc", store.CURATED_ORIGINS):
        key = store.qkey(r["vendor"], r["question"])
        if key in seen:
            continue
        seen.add(key)
        last = con.execute("select max(checked) from question_history where qkey=?", (key,)).fetchone()[0] or r["created"]
        nightly = con.execute("select max(checked) from question_history where qkey=? and kind='nightly'", (key,)).fetchone()[0]
        if nightly and now - nightly < SKIP_IF_CHECKED_WITHIN:
            continue
        rows.append((r["vendor"], r["question"], r["source"], last))
    return sorted(rows, key=lambda x: x[3])


async def one(con, vendor, question, source, make_race, now):
    rid = "n" + uuid.uuid4().hex[:11]
    events = []

    async def emit(ev):
        events.append(ev)

    final = await make_race(question, vendor, emit, rid).run()
    if final.get("paused"):
        return "paused", None
    if final["verdict"] == "ERROR":
        return "error", None
    with con:
        con.execute("insert or replace into proofs (id,vendor,question,source,verdict,seconds,ghost_seconds,evidence,code,"
                    "output,lanes,created,origin,events,hidden) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                    (rid, vendor, question, source, final["verdict"], final.get("t"), final.get("ghost_t"),
                     final.get("evidence", ""), final.get("code", ""), final.get("out", ""),
                     json.dumps(final.get("lanes", [])), now, "nightly", json.dumps(events)))
        flag = store.record_history(con, rid, vendor, question, final["verdict"], final.get("t"), now, "nightly")
    if flag:
        plog.log("regression", race=rid, vendor=vendor, question=question[:200])
    return final["verdict"], flag


async def run(con, cap, make_race=None, now=None):
    """Re-race up to `cap` questions. Returns {"cap", "raced", "flips": [...], "paused": bool, "errors": n}."""
    make_race = make_race or (lambda q, v, emit, rid: engine.Race(q, v, emit, race_id=rid))
    out = {"cap": cap, "raced": 0, "flips": [], "paused": False, "errors": 0}
    if cap <= 0:
        return out
    todo = due(con, now)[:cap]
    gate = asyncio.Semaphore(PARALLEL)

    async def job(item):
        async with gate:
            if out["paused"]:
                return
            vendor, question, source, _ = item
            try:
                verdict, flag = await one(con, vendor, question, source, make_race, now or time.time())
            except Exception as e:   # one broken race never stops the others
                plog.log("rerace_error", kind=type(e).__name__)
                out["errors"] += 1
                return
            if verdict == "paused":
                out["paused"] = True
            elif verdict == "error":
                out["errors"] += 1
            else:
                out["raced"] += 1
                if flag:
                    out["flips"].append(question)

    await asyncio.gather(*(job(i) for i in todo))
    return out


def main():
    cap = cap_from_env()
    if cap <= 0:
        print("Nightly re-race is switched off (PROOF_NIGHTLY_CAP is 0). Nothing was raced.")
        return 0
    con = store.connect()
    try:
        out = asyncio.run(run(con, cap))
    finally:
        asyncio.run(engine.close_client())
    plog.log("rerace_done", **{k: out[k] for k in ("cap", "raced", "paused", "errors")}, flips=len(out["flips"]))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
