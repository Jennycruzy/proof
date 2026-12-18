"""Score race logs against a file of known answers and print the results table.

    python scripts/score.py --answers answers.json [--db proof.db | --results results.json]
                            [--origin bench] [--out stats.json] [--all]

Races come from the app database (table proofs) or from a results file: either the older per-question
files (counts of runners per verdict and their times) or a plain list of
{"question", "verdict", "seconds", "ghost_seconds"}.

For every question in the answers file the newest race is used (unless --all is given). A race is
  right       its YES/NO matches the known answer
  wrong       its YES/NO is the opposite of the known answer
  no verdict  the race ended without two runners agreeing
Questions whose known answer is "unclear" are never scored right or wrong, and questions with no race
are counted as not run. The JSON written with --out is what /api/stats serves.
"""
import argparse, json, re, sqlite3, statistics, sys, time

WITHIN = 8.0  # seconds a single answer should arrive within


def norm(q):
    return re.sub(r"\s+", " ", (q or "")).strip().casefold()


def load_answers(path):
    doc = json.load(open(path))
    rows = doc["answers"] if isinstance(doc, dict) else doc
    return [{"id": r.get("id"), "vendor": r["vendor"], "question": r["question"], "answer": r["answer"],
             "source": r.get("source")} for r in rows]


def races_from_db(path, origin=None):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    sql = "select question, verdict, seconds, ghost_seconds, created, origin from proofs"
    args = ()
    if origin:
        sql += " where origin=?"
        args = (origin,)
    out = [{"question": r["question"], "verdict": r["verdict"], "seconds": r["seconds"],
            "ghost_seconds": r["ghost_seconds"], "created": r["created"] or 0} for r in con.execute(sql, args)]
    con.close()
    return out


def _second_agreeing(lanes, verdict, key):
    ts = sorted(l[key] for l in lanes if l.get("verdict") == verdict and l.get(key) is not None)
    return ts[1] if len(ts) >= 2 else None


def races_from_results(path):
    """The results file of the older benchmark runs, or a plain list of races."""
    out = []
    for i, r in enumerate(json.load(open(path))):
        if "verdict" in r and "question" in r:
            out.append({"question": r["question"], "verdict": r["verdict"], "seconds": r.get("seconds"),
                        "ghost_seconds": r.get("ghost_seconds"), "created": r.get("created", i)})
            continue
        lanes = r.get("lanes", [])
        yes, no = r.get("yes", 0), r.get("no", 0)
        verdict = "YES" if yes >= 2 and yes > no else "NO" if no >= 2 and no > yes else "UNSURE"
        secs = _second_agreeing(lanes, verdict, "t") if verdict != "UNSURE" else None
        out.append({"question": r["q"], "verdict": verdict, "seconds": secs, "ghost_seconds": None, "created": i})
    return out


def blank():
    return {"questions": 0, "run": 0, "right": 0, "wrong": 0, "no_verdict": 0, "not_scored": 0, "not_run": 0,
            "median_seconds": None, "within_8s": 0, "slow_within_8s": 0, "median_slow_seconds": None}


def score(answers, races, use_all=False):
    by_q = {}
    for r in sorted(races, key=lambda x: x["created"] or 0):
        by_q.setdefault(norm(r["question"]), []).append(r)
    vendors, wrong, times, slow = {}, [], {}, {}
    for a in answers:
        v = vendors.setdefault(a["vendor"], blank())
        v["questions"] += 1
        got = by_q.get(norm(a["question"]), [])
        got = [g for g in got if g["verdict"] in ("YES", "NO", "UNSURE")]
        if not got:
            v["not_run"] += 1
            continue
        v["run"] += 1
        if a["answer"] not in ("yes", "no"):
            v["not_scored"] += 1
            continue
        for g in (got if use_all else got[-1:]):
            said = {"YES": "yes", "NO": "no"}.get(g["verdict"])
            if said is None:
                v["no_verdict"] += 1
                continue
            if said == a["answer"]:
                v["right"] += 1
                if g["seconds"] is not None:
                    times.setdefault(a["vendor"], []).append(g["seconds"])
                    v["within_8s"] += g["seconds"] <= WITHIN
                if g.get("ghost_seconds") is not None:
                    slow.setdefault(a["vendor"], []).append(g["ghost_seconds"])
                    v["slow_within_8s"] += g["ghost_seconds"] <= WITHIN
            else:
                v["wrong"] += 1
                wrong.append({"id": a["id"], "question": a["question"], "known": a["answer"], "said": said})
    total = blank()
    for name, v in vendors.items():
        v["median_seconds"] = round(statistics.median(times[name]), 2) if times.get(name) else None
        v["median_slow_seconds"] = round(statistics.median(slow[name]), 1) if slow.get(name) else None
        for k in total:
            if k not in ("median_seconds", "median_slow_seconds"):
                total[k] += v[k]
    alltimes = [t for ts in times.values() for t in ts]
    allslow = [t for ts in slow.values() for t in ts]
    total["median_seconds"] = round(statistics.median(alltimes), 2) if alltimes else None
    total["median_slow_seconds"] = round(statistics.median(allslow), 1) if allslow else None
    scored = total["right"] + total["wrong"] + total["no_verdict"]
    return {"measured": scored > 0, "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "message": None if scored else "Benchmark being re-run on the live engine",
            "vendors": vendors, "total": total, "wrong": wrong}


def table(stats):
    head = ("API", "questions", "run", "right", "wrong", "no verdict", "not scored", "median s", "within 8 s", "slow within 8 s")
    rows = [head]
    for name, v in list(stats["vendors"].items()) + [("all", stats["total"])]:
        rows.append((name, v["questions"], v["run"], v["right"], v["wrong"], v["no_verdict"], v["not_scored"],
                     "-" if v["median_seconds"] is None else v["median_seconds"], v["within_8s"], v["slow_within_8s"]))
    w = [max(len(str(r[i])) for r in rows) for i in range(len(head))]
    lines = ["  ".join(str(c).ljust(w[i]) for i, c in enumerate(r)) for r in rows]
    return "\n".join(lines[:1] + ["-" * len(lines[0])] + lines[1:])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--answers", required=True)
    p.add_argument("--db")
    p.add_argument("--results")
    p.add_argument("--origin", default="bench", help="only races stored with this origin (database only)")
    p.add_argument("--all", action="store_true", help="count every race of a question, not only the newest")
    p.add_argument("--out", help="write the statistics JSON here")
    a = p.parse_args(argv)
    if bool(a.db) == bool(a.results):
        p.error("give exactly one of --db and --results")
    races = races_from_db(a.db, a.origin or None) if a.db else races_from_results(a.results)
    stats = score(load_answers(a.answers), races, a.all)
    print(table(stats))
    if stats["wrong"]:
        print("\nwrong answers:")
        for w in stats["wrong"]:
            print(f"  {w['id']}: known {w['known']}, said {w['said']}: {w['question']}")
    if not stats["measured"]:
        print("\nnot measured yet: no scored race found")
    if a.out:
        json.dump(stats, open(a.out, "w"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
