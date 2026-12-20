"""Score race logs against a file of known answers and print the results table.

    python scripts/score.py --answers answers.json [--db proof.db | --results results.json]
                            [--origin bench] [--out stats.json] [--all]

Races come from the app database (table proofs) or from a results file: either the older per-question
files (counts of runners per verdict and their times) or a plain list of
{"question", "verdict", "seconds", "ghost_seconds"}.

For every question in the answers file the newest race is used (unless --all is given). A race is
  right       its YES/NO/BLOCKED matches the known answer (yes, no or blocked)
  wrong       it said something else
  no verdict  the race ended without two runners agreeing
"blocked" is the known answer when the platform refuses the key or plan the checks run on ("Not on this key").
Questions whose known answer is "unclear" are never scored right or wrong, and questions with no race
are counted as not run. The JSON written with --out is what /api/stats serves.

Only APIs that are listed in vendors/ are scored, so an API being tested stays out of every table until it is
switched on (--include-unlisted scores them all). Every API in the answers file gets its own row; nothing here
names an API.

    --baseline bench/baseline.json     add the plain-call comparison: the same questions asked once to the model,
                                       with nothing run, scored against the same key
    --slow-check bench/slow_check.json add the slow-runner check: races held to 100 tokens a second, measured
                                       against the time the engine computes for a slow runner
    --site https://host                put this address in front of /p/<id> links in the markdown
"""
import argparse, json, math, re, sqlite3, statistics, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import vendorfiles  # noqa: E402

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
    cols = {r[1] for r in con.execute("pragma table_info(proofs)")}
    sql = ("select id, question, verdict, seconds, ghost_seconds, created, origin"
           + (", hidden" if "hidden" in cols else "") + " from proofs")
    args = ()
    if origin:
        sql += " where origin=?"
        args = (origin,)
    out = [{"id": r["id"], "question": r["question"], "verdict": r["verdict"], "seconds": r["seconds"],
            "ghost_seconds": r["ghost_seconds"], "created": r["created"] or 0,
            "hidden": bool("hidden" in r.keys() and r["hidden"])} for r in con.execute(sql, args)]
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


def score(answers, races, use_all=False, names=None):
    by_q = {}
    for r in sorted(races, key=lambda x: x["created"] or 0):
        by_q.setdefault(norm(r["question"]), []).append(r)
    vendors, wrong, times, slow = {}, [], {}, {}
    for a in answers:
        v = vendors.setdefault(a["vendor"], blank())
        v["questions"] += 1
        got = by_q.get(norm(a["question"]), [])
        got = [g for g in got if g["verdict"] in ("YES", "NO", "BLOCKED", "UNSURE")]
        if not got:
            v["not_run"] += 1
            continue
        v["run"] += 1
        if a["answer"] not in ("yes", "no", "blocked"):
            v["not_scored"] += 1
            continue
        for g in (got if use_all else got[-1:]):
            said = {"YES": "yes", "NO": "no", "BLOCKED": "blocked"}.get(g["verdict"])
            if said is None:
                v["no_verdict"] += 1
                continue
            if said == "blocked":   # counted only when it happens, so a table without any has no such column
                v["blocked"] = v.get("blocked", 0) + 1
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
                wrong.append({"id": a["id"], "question": a["question"], "known": a["answer"], "said": said,
                              "race_id": g.get("id")})
    total = blank()
    for name, v in vendors.items():
        v["median_seconds"] = round(statistics.median(times[name]), 2) if times.get(name) else None
        v["median_slow_seconds"] = round(statistics.median(slow[name]), 1) if slow.get(name) else None
        for k in blank():
            if k not in ("median_seconds", "median_slow_seconds"):
                total[k] += v[k]
        if v.get("blocked"):
            total["blocked"] = total.get("blocked", 0) + v["blocked"]
    alltimes = [t for ts in times.values() for t in ts]
    allslow = [t for ts in slow.values() for t in ts]
    total["median_seconds"] = round(statistics.median(alltimes), 2) if alltimes else None
    total["median_slow_seconds"] = round(statistics.median(allslow), 1) if allslow else None
    scored = total["right"] + total["wrong"] + total["no_verdict"]
    return {"measured": scored > 0, "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "message": None if scored else "Benchmark being re-run on the live engine",
            "vendors": vendors, "total": total, "wrong": wrong,
            "names": {v: (names or {}).get(v, v) for v in vendors}}


def percentile(values, q):
    """The q-th percentile (0-100) by linear interpolation between the sorted values; None for no values."""
    xs = sorted(values)
    if not xs:
        return None
    k = (len(xs) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _reason(reply):
    """What a plain-call reply said after its ANSWER line."""
    rest = [l.strip() for l in (reply or "").splitlines() if l.strip() and not l.strip().startswith("ANSWER:")]
    return " ".join(rest)[:300]


def baseline_block(doc, answers, races, names=None):
    """The plain-call comparison from a baseline file ({"rows": [{id, said, ...}]}): per API and in total, how
    many of the same questions one model call with nothing run got right, wrong, or gave no answer to, scored on
    the same key. Each wrong answer is listed with the newest visible race that answered the question."""
    names = names or {}
    by_id = {a["id"]: a for a in answers}
    by_q = {}
    for r in sorted(races, key=lambda x: x["created"] or 0):
        by_q.setdefault(norm(r["question"]), []).append(r)
    fresh = lambda: {"asked": 0, "right": 0, "wrong": 0, "no_answer": 0, "not_scored": 0}
    vendors, total, wrong = {}, fresh(), []
    for r in doc.get("rows", []):
        a = by_id.get(r.get("id"))
        if a is None:
            continue
        if a["answer"] not in ("yes", "no", "blocked"):
            kind = "not_scored"
        elif r.get("said") is None:
            kind = "no_answer"
        elif r["said"] == a["answer"]:
            kind = "right"
        else:
            kind = "wrong"
        for bucket in (vendors.setdefault(a["vendor"], fresh()), total):
            bucket["asked"] += 1
            bucket[kind] += 1
        if kind == "wrong":
            seen = [g for g in by_q.get(norm(a["question"]), [])
                    if g.get("id") and not g.get("hidden") and g["verdict"] in ("YES", "NO", "BLOCKED")]
            wrong.append({"id": a["id"], "vendor": a["vendor"], "question": a["question"], "known": a["answer"],
                          "said": r["said"], "reason": _reason(r.get("reply")),
                          "race_id": seen[-1]["id"] if seen else None})
    return {"total": total, "vendors": vendors, "wrong": wrong,
            "names": {v: names.get(v, v) for v in vendors}}


def slow_check_block(doc):
    """The slow-runner check from its file: the races held to a token speed, the time they really took, and the
    time the engine computed for a slow runner on the same race. Medians and 90th percentiles of both."""
    rows = doc.get("rows", [])
    done = [r for r in rows if r.get("verdict") in ("YES", "NO", "BLOCKED") and r.get("estimate_seconds")
            and r.get("engine_t")]
    out = {"tps": (doc.get("summary") or {}).get("tps"), "races": len(rows), "compared": len(done)}
    if not done:
        return out
    real = [r["engine_t"] for r in done]
    est = [r["estimate_seconds"] for r in done]
    gaps = [abs(e - m) / m * 100 for m, e in zip(real, est)]
    out.update({"median_race_s": round(statistics.median(real), 2), "p90_race_s": round(percentile(real, 90), 2),
                "median_estimate_s": round(statistics.median(est), 2), "p90_estimate_s": round(percentile(est, 90), 2),
                "median_gap_pct": round(statistics.median(gaps), 1), "max_gap_pct": round(max(gaps), 1),
                "estimate_higher": sum(e > m for m, e in zip(real, est))})
    return out


def _name(stats, key):
    return (stats.get("names") or {}).get(key, key)


def _rows(stats):
    """Header and one row per API plus the total. The 'not on this key' column exists only when it is not zero."""
    show = bool(stats["total"].get("blocked"))
    head = ["API", "questions", "run", "right", "wrong", "no verdict"] + (["not on this key"] if show else []) + [
        "not scored", "median s", "within 8 s", "slow within 8 s"]
    rows = [tuple(head)]
    for name, v in list(stats["vendors"].items()) + [("all", stats["total"])]:
        rows.append(tuple([_name(stats, name), v["questions"], v["run"], v["right"], v["wrong"], v["no_verdict"]]
                          + ([v.get("blocked", 0)] if show else [])
                          + [v["not_scored"], "-" if v["median_seconds"] is None else v["median_seconds"],
                             v["within_8s"], v["slow_within_8s"]]))
    return rows


def markdown(stats):
    """The results as a markdown table, for the README. Every number comes from the statistics."""
    rows = _rows(stats)
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "|".join(["---"] + ["---:"] * (len(rows[0]) - 1)) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows[1:]]
    t = stats["total"]
    scored = t["right"] + t["wrong"] + t["no_verdict"]
    out += ["", f"{scored} questions could be scored: {t['right']} right, {t['wrong']} wrong, {t['no_verdict']} no verdict. {t['questions']} real questions raced; "
            f"{t['not_scored']} have no public source to check against, so they are shown but not scored."]
    return "\n".join(out)


def same_questions(stats):
    """The race results added up over the APIs the plain call was asked about, so both sides count the same questions."""
    rows = [stats["vendors"].get(v) or {} for v in stats["baseline"]["vendors"]]
    return {k: sum(r.get(k, 0) for r in rows) for k in ("right", "wrong", "no_verdict")}


def baseline_markdown(stats, site=""):
    """The plain-call comparison as markdown. Every number comes from stats["baseline"] and the race results."""
    b = stats["baseline"]
    head = ["API", "plain call right", "wrong", "no answer", "PROOF right", "wrong", "no verdict"]
    out = ["| " + " | ".join(head) + " |", "|---|" + "---:|" * (len(head) - 1)]
    for name, v in list(b["vendors"].items()) + [("all", None)]:
        plain = v or b["total"]
        proof = stats["vendors"].get(name) if v else same_questions(stats)
        out.append("| " + " | ".join(str(c) for c in (
            "all" if v is None else _name(stats, name), plain["right"], plain["wrong"], plain["no_answer"],
            proof["right"], proof["wrong"], proof["no_verdict"])) + " |")
    t, p = b["total"], same_questions(stats)
    out += ["", f"One plain call: {t['right']} right, {t['wrong']} wrong, {t['no_answer']} no answer. "
            f"PROOF race: {p['right']} right, {p['wrong']} wrong, {p['no_verdict']} no verdict. "
            f"Same {t['right'] + t['wrong'] + t['no_answer']} scored questions, same answer key."]
    if b["wrong"]:
        out += ["", "| question | the plain call said | the answer key says | race |", "|---|---|---|---|"]
        for w in b["wrong"]:
            link = f"[open]({site}/p/{w['race_id']})" if w.get("race_id") else "-"
            out.append(f"| {w['question']} | {w['said']} | {w['known']} | {link} |")
    return "\n".join(out)


def slow_markdown(stats):
    """The slow-runner check as markdown, from stats["slow_check"]."""
    c = stats["slow_check"]
    if not c.get("compared"):
        return f"No slow-runner race could be compared ({c.get('races', 0)} raced)."
    out = ["| | median | 90th percentile |", "|---|---:|---:|",
           f"| {c['compared']} real races, every reply held to {c['tps']:g} tokens a second | {c['median_race_s']} s | {c['p90_race_s']} s |",
           f"| The slow runner the engine computes for the same races | {c['median_estimate_s']} s | {c['p90_estimate_s']} s |",
           "", f"The computed slow runner was within {c['max_gap_pct']}% of the measured time on every race "
           f"(median gap {c['median_gap_pct']}%) and was the higher of the two on {c['estimate_higher']} of {c['compared']}."]
    return "\n".join(out)


def table(stats):
    rows = _rows(stats)
    head = rows[0]
    w = [max(len(str(r[i])) for r in rows) for i in range(len(head))]
    lines = ["  ".join(str(c).ljust(w[i]) for i, c in enumerate(r)) for r in rows]
    return "\n".join(lines[:1] + ["-" * len(lines[0])] + lines[1:])


def vendor_names(include_unlisted=False, folder=None):
    """(id -> name, ids that are not listed) from the vendor files."""
    vendors = vendorfiles.load(folder)
    return ({k: v["name"] for k, v in vendors.items()},
            set() if include_unlisted else {k for k, v in vendors.items() if not v["listed"]})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--answers", required=True)
    p.add_argument("--db")
    p.add_argument("--results")
    p.add_argument("--origin", default="bench", help="only races stored with this origin (database only)")
    p.add_argument("--all", action="store_true", help="count every race of a question, not only the newest")
    p.add_argument("--out", help="write the statistics JSON here")
    p.add_argument("--markdown", action="store_true", help="print the results as a markdown table (for the README)")
    p.add_argument("--baseline", help="the plain-call answers file (bench/baseline.json): add the comparison")
    p.add_argument("--slow-check", dest="slow_check", help="the slow-runner check file (bench/slow_check.json): add its numbers")
    p.add_argument("--site", default="", help="address put in front of /p/<id> links in the markdown")
    p.add_argument("--include-unlisted", action="store_true", help="also score APIs that are not listed yet")
    p.add_argument("--vendors", help="folder of vendor files (default: vendors/)")
    a = p.parse_args(argv)
    if bool(a.db) == bool(a.results):
        p.error("give exactly one of --db and --results")
    names, hidden_vendors = vendor_names(a.include_unlisted, a.vendors)
    answers = [x for x in load_answers(a.answers) if x["vendor"] not in hidden_vendors]
    races = races_from_db(a.db, a.origin or None) if a.db else races_from_results(a.results)
    stats = score(answers, races, a.all, names)
    if a.baseline:
        stats["baseline"] = baseline_block(json.load(open(a.baseline)), answers, races, names)
    if a.slow_check:
        stats["slow_check"] = slow_check_block(json.load(open(a.slow_check)))
    if a.markdown:
        print(markdown(stats))
        if "baseline" in stats:
            print("\n" + baseline_markdown(stats, a.site))
        if "slow_check" in stats:
            print("\n" + slow_markdown(stats))
    else:
        print(table(stats))
        if stats["wrong"]:
            print("\nwrong answers:")
            for w in stats["wrong"]:
                print(f"  {w['id']}: known {w['known']}, said {w['said']}: {w['question']}")
        if not stats["measured"]:
            print("\nnot measured yet: no scored race found")
        if "baseline" in stats:
            t = stats["baseline"]["total"]
            print(f"\nplain call: {t['right']} right, {t['wrong']} wrong, {t['no_answer']} no answer")
        if "slow_check" in stats:
            print("slow check:", json.dumps(stats["slow_check"]))
    if a.out:
        json.dump(stats, open(a.out, "w"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
