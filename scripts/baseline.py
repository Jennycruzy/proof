"""Ask each question of an answers file ONCE, as a plain model call with no code run, and score it.

    python scripts/baseline.py --answers bench/answers.json --out bench/baseline.json

This is the comparison for the race: the same model router, the same vendor facts, one answer per
question, nothing executed. Scored like the races: right, wrong, or no answer; "unclear" questions are
not scored. Every raw reply is kept in the output file.
"""
import argparse, asyncio, json, re, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402

PROMPT = """A developer asks whether {name} can do something. Answer from what you know; you cannot run code.
Question: {q}
Reply with one line "ANSWER: YES", "ANSWER: NO" or "ANSWER: BLOCKED" (BLOCKED = the API exists but this
kind of key or plan is refused), then one sentence of reason."""


def parse(text):
    m = re.search(r"ANSWER:\s*(YES|NO|BLOCKED)\b", text or "")
    return m.group(1).lower() if m else None


async def ask(model, item, gate):
    v = engine.VENDORS[item["vendor"]]
    async with gate:
        t0 = time.time()
        try:
            rep = await model.stream([{"role": "user", "content": PROMPT.format(name=v["name"], q=item["question"])}],
                                     0, None)
            text, toks, mdl = rep.text, rep.tokens, rep.model
        except engine.ModelError as e:
            text, toks, mdl = f"ERROR {e.reason}", 0, None
        return {"id": item["id"], "vendor": item["vendor"], "known": item["answer"], "said": parse(text),
                "seconds": round(time.time() - t0, 2), "tokens": toks, "model": mdl, "reply": text[-600:]}


async def main_async(items, parallel):
    model, gate = engine.FireworksModel(), asyncio.Semaphore(parallel)
    try:
        return await asyncio.gather(*(ask(model, i, gate) for i in items))
    finally:
        await engine.close_client()


def score(rows):
    out = {"right": 0, "wrong": 0, "no_answer": 0, "not_scored": 0, "asked": len(rows)}
    for r in rows:
        if r["known"] not in ("yes", "no", "blocked"):
            out["not_scored"] += 1
        elif r["said"] is None:
            out["no_answer"] += 1
        elif r["said"] == r["known"]:
            out["right"] += 1
        else:
            out["wrong"] += 1
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--answers", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--parallel", type=int, default=4)
    a = ap.parse_args()
    doc = json.load(open(a.answers))
    items = doc["answers"] if isinstance(doc, dict) else doc
    rows = asyncio.run(main_async(items, a.parallel))
    s = score(rows)
    json.dump({"summary": s, "rows": rows}, open(a.out, "w"), indent=1)
    print(json.dumps(s))
    for r in rows:
        if r["known"] in ("yes", "no", "blocked") and r["said"] != r["known"]:
            print("miss", r["id"], "known", r["known"], "said", r["said"])


if __name__ == "__main__":
    main()
