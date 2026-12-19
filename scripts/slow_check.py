"""Run a few races for real with every model reply held to 100 tokens a second, and compare the measured
time with the slow-runner estimate the engine computes for the same race.

    python scripts/slow_check.py --answers bench/answers.json --ids fw-02,fw-11,fw-21,gh-01,gh-05 --out bench/slow_check.json

The throttle waits until each reply could have streamed at the given speed. Nothing else changes: same
router, same sandbox, same reviewers. These races are not stored as proofs.
"""
import argparse, asyncio, json, statistics, sys, time, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


class Throttled(engine.FireworksModel):
    def __init__(self, tps):
        super().__init__()
        self.tps = tps

    async def stream(self, msgs, temperature, on_progress=None, effort=None, limit=None):
        t0 = time.time()
        rep = await super().stream(msgs, temperature, on_progress, effort, limit)
        wait = rep.tokens / self.tps - (time.time() - t0)
        if wait > 0:
            await asyncio.sleep(wait)
        rep.secs = round(time.time() - t0, 3)
        return rep


async def one(item, tps):
    async def emit(ev):
        pass
    race = engine.Race(item["question"], item["vendor"], emit, model=Throttled(tps),
                       race_id="s" + uuid.uuid4().hex[:11], deadline=300)
    t0 = time.time()
    final = await race.run()
    return {"id": item["id"], "verdict": final["verdict"], "measured_seconds": round(time.time() - t0, 2),
            "engine_t": final.get("t"), "estimate_seconds": final.get("ghost_t")}


async def main_async(items, tps):
    try:
        return [await one(i, tps) for i in items]   # one at a time, like a single visitor
    finally:
        await engine.close_client()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--answers", required=True)
    ap.add_argument("--ids", required=True)
    ap.add_argument("--tps", type=float, default=100)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    doc = json.load(open(a.answers))
    by = {x["id"]: x for x in (doc["answers"] if isinstance(doc, dict) else doc)}
    rows = asyncio.run(main_async([by[i] for i in a.ids.split(",")], a.tps))
    for r in rows:
        print(json.dumps(r))
    done = [r for r in rows if r["estimate_seconds"] and r["verdict"] in ("YES", "NO", "BLOCKED")]
    if done:
        errs = [abs(r["engine_t"] - r["estimate_seconds"]) / r["engine_t"] for r in done]
        summary = {"tps": a.tps, "races": len(rows), "compared": len(done),
                   "median_measured": statistics.median(r["engine_t"] for r in done),
                   "median_estimate": statistics.median(r["estimate_seconds"] for r in done),
                   "median_gap_pct": round(100 * statistics.median(errs), 1)}
    else:
        summary = {"tps": a.tps, "races": len(rows), "compared": 0}
    json.dump({"summary": summary, "rows": rows}, open(a.out, "w"), indent=1)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
