"""Race the questions of an answers file through the product engine and store every race.

    python scripts/bench_run.py --answers answers.json --start 0 --count 10 [--parallel 2]

Each race is stored with origin "bench", hidden until reviewed (python manage.py curate <id> shows it).
One line per race goes to stdout with its verdict, time, the slow-runner estimate, calls and tokens.
The run stops at once when the model service refuses our key or allowance.
"""
import argparse, asyncio, json, sys, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine, plog, store  # noqa: E402


def load(path):
    doc = json.load(open(path))
    return doc["answers"] if isinstance(doc, dict) else doc


async def one(con, item):
    rid = "b" + uuid.uuid4().hex[:11]
    events = []

    async def emit(ev):
        events.append(ev)

    t0 = time.time()
    final = await engine.Race(item["question"], item["vendor"], emit, race_id=rid).run()
    if final.get("paused"):
        return {"id": item.get("id"), "paused": True}
    gens = [e for e in events if e.get("type") == "gen_done"]
    revs = [e for e in events if e.get("type") == "review_done"]
    row = {"id": item.get("id"), "race": rid, "vendor": item["vendor"], "verdict": final["verdict"],
           "seconds": final.get("t"), "ghost_seconds": final.get("ghost_t"), "gen_calls": len(gens),
           "review_calls": len(revs), "gen_tokens": sum(e.get("tokens") or 0 for e in gens),
           "wall": round(time.time() - t0, 2)}
    if final["verdict"] == "ERROR":
        row["error"] = final.get("evidence", "")
        return row
    now = time.time()
    with con:
        con.execute("insert or replace into proofs (id,vendor,question,source,verdict,seconds,ghost_seconds,evidence,code,"
                    "output,lanes,created,origin,events,hidden) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                    (rid, item["vendor"], item["question"], item.get("source"), final["verdict"], final.get("t"),
                     final.get("ghost_t"), final.get("evidence", ""), final.get("code", ""), final.get("out", ""),
                     json.dumps(final.get("lanes", [])), now, "bench", json.dumps(events)))
        store.record_history(con, rid, item["vendor"], item["question"], final["verdict"], final.get("t"), now, "bench")
    return row


async def run(items, parallel):
    con = store.connect()
    gate = asyncio.Semaphore(parallel)
    stop = {"paused": False}
    rows = []

    async def job(item):
        async with gate:
            if stop["paused"]:
                return
            try:
                row = await one(con, item)
            except Exception as e:   # one broken race never stops the others
                row = {"id": item.get("id"), "error": f"{type(e).__name__}: {e}"[:300]}
            if row.get("paused"):
                stop["paused"] = True
            rows.append(row)
            print(json.dumps(row), flush=True)
            plog.log("bench_race", **{k: v for k, v in row.items() if k != "error"})

    await asyncio.gather(*(job(i) for i in items))
    await engine.close_client()
    return rows, stop["paused"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--answers", required=True)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--parallel", type=int, default=2)
    a = ap.parse_args()
    items = load(a.answers)[a.start:a.start + a.count]
    rows, paused = asyncio.run(run(items, a.parallel))
    done = [r for r in rows if r.get("verdict")]
    print(json.dumps({"raced": len(done), "paused": paused,
                      "gen_calls": sum(r["gen_calls"] for r in done),
                      "review_calls": sum(r["review_calls"] for r in done),
                      "gen_tokens": sum(r["gen_tokens"] for r in done)}))
    return 1 if paused else 0


if __name__ == "__main__":
    sys.exit(main())
