import json, os, sqlite3, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import score

ANS = [
    {"id": "fw-1", "vendor": "fireworks", "question": "Can I stream?", "answer": "yes", "source": "x"},
    {"id": "fw-2", "vendor": "fireworks", "question": "Can I read keys?", "answer": "no", "source": "x"},
    {"id": "fw-3", "vendor": "fireworks", "question": "Can I embed?", "answer": "yes", "source": "x"},
    {"id": "fw-4", "vendor": "fireworks", "question": "Depends on version?", "answer": "unclear", "source": "hand test needed"},
    {"id": "fw-5", "vendor": "fireworks", "question": "Never run?", "answer": "yes", "source": "x"},
    {"id": "gh-1", "vendor": "github", "question": "Can I get diff?", "answer": "yes", "source": "x"},
    {"id": "gh-2", "vendor": "github", "question": "More than 1000?", "answer": "no", "source": "x"},
]


def race(q, verdict, secs=None, ghost=None, created=1):
    return {"question": q, "verdict": verdict, "seconds": secs, "ghost_seconds": ghost, "created": created}


def test_right_wrong_no_verdict_and_times():
    races = [race("Can I stream?", "YES", 4.0, 15.0), race("Can I read keys?", "YES", 3.0, 9.0),
             race("Can I embed?", "UNSURE", 40.0), race("Depends on version?", "YES", 5.0, 20.0),
             race("Can I get diff?", "YES", 9.5, 7.5), race("More than 1000?", "NO", 6.0, 30.0)]
    s = score.score(ANS, races)
    fw, gh, tot = s["vendors"]["fireworks"], s["vendors"]["github"], s["total"]
    assert (fw["questions"], fw["run"], fw["right"], fw["wrong"], fw["no_verdict"], fw["not_scored"], fw["not_run"]) == (5, 4, 1, 1, 1, 1, 1)
    assert (gh["right"], gh["wrong"], gh["no_verdict"]) == (2, 0, 0)
    assert fw["median_seconds"] == 4.0 and gh["median_seconds"] == 7.75
    assert fw["within_8s"] == 1 and gh["within_8s"] == 1 and gh["slow_within_8s"] == 1 and fw["slow_within_8s"] == 0
    assert tot["right"] == 3 and tot["wrong"] == 1 and tot["median_seconds"] == 6.0
    assert s["measured"] is True and [w["id"] for w in s["wrong"]] == ["fw-2"]
    out = score.table(s)
    assert "fireworks" in out and "within 8 s" in out and out.splitlines()[-1].startswith("all")


def test_unclear_answers_are_never_right_or_wrong():
    s = score.score(ANS, [race("Depends on version?", "NO", 2.0), race("Depends on version?", "UNSURE", 2.0, created=2)])
    t = s["total"]
    assert t["right"] == t["wrong"] == t["no_verdict"] == 0 and t["not_scored"] == 1
    assert s["measured"] is False and s["message"] == "Benchmark being re-run on the live engine"


def test_nothing_run_is_not_measured_and_numbers_are_none():
    s = score.score(ANS, [])
    assert s["measured"] is False and s["total"]["not_run"] == 7 and s["total"]["median_seconds"] is None


def test_newest_race_per_question_unless_all():
    races = [race("Can I stream?", "NO", 3.0, created=1), race("Can I stream?", "YES", 4.0, created=2)]
    assert score.score(ANS, races)["total"]["right"] == 1 and score.score(ANS, races)["total"]["wrong"] == 0
    both = score.score(ANS, races, use_all=True)["total"]
    assert both["right"] == 1 and both["wrong"] == 1


def test_questions_match_ignoring_case_and_spacing_and_errors_do_not_count():
    s = score.score(ANS, [race("  can i   STREAM? ", "YES", 2.0), race("Can I embed?", "ERROR", 0.1)])
    assert s["total"]["right"] == 1 and s["vendors"]["fireworks"]["not_run"] == 4


def test_database_input_filters_by_origin(tmp_path):
    db = tmp_path / "p.db"
    con = sqlite3.connect(db)
    con.execute("create table proofs (id text, question text, verdict text, seconds real, ghost_seconds real, created real, origin text)")
    con.executemany("insert into proofs values (?,?,?,?,?,?,?)", [
        ("a", "Can I stream?", "YES", 4.0, 15.0, 1, "bench"), ("b", "Can I read keys?", "YES", 4.0, 15.0, 2, "visitor")])
    con.commit(); con.close()
    ans = tmp_path / "a.json"
    ans.write_text(json.dumps({"answers": ANS}))
    out = tmp_path / "stats.json"
    assert score.main(["--answers", str(ans), "--db", str(db), "--out", str(out)]) == 0
    s = json.loads(out.read_text())
    assert s["total"]["right"] == 1 and s["total"]["wrong"] == 0 and s["measured"] is True
    assert score.main(["--answers", str(ans), "--db", str(db), "--origin", "", "--out", str(out)]) == 0
    assert json.loads(out.read_text())["total"]["wrong"] == 1


def test_older_results_file_gives_the_second_agreeing_runner_time(tmp_path):
    rows = [{"q": "Can I stream?", "yes": 3, "no": 0, "none": 3,
             "lanes": [{"verdict": "YES", "t": 9.0}, {"verdict": None, "t": 1.0}, {"verdict": "YES", "t": 5.0}, {"verdict": "YES", "t": 7.5}]},
            {"q": "Can I read keys?", "yes": 1, "no": 0, "none": 5, "lanes": [{"verdict": "YES", "t": 2.0}]}]
    path = tmp_path / "r.json"
    path.write_text(json.dumps(rows))
    races = score.races_from_results(path)
    assert races[0]["verdict"] == "YES" and races[0]["seconds"] == 7.5 and races[1]["verdict"] == "UNSURE"
    s = score.score(ANS, races)
    assert s["total"]["right"] == 1 and s["total"]["no_verdict"] == 1


def test_real_answers_file_shape_loads(tmp_path):
    p = tmp_path / "a.json"
    p.write_text(json.dumps({"answers": [{"id": "x", "vendor": "github", "question": "Q?", "answer": "yes", "source": "s"}]}))
    assert score.load_answers(p)[0]["answer"] == "yes"


def test_blocked_is_right_only_on_a_question_whose_known_answer_is_blocked():
    ans = ANS + [{"id": "fw-6", "vendor": "fireworks", "question": "Embeddings on this key?", "answer": "blocked", "source": "direct API call (logged)"}]
    s = score.score(ans, [race("Embeddings on this key?", "BLOCKED", 3.0), race("Can I stream?", "BLOCKED", 3.0)])
    fw = s["vendors"]["fireworks"]
    assert fw["right"] == 1 and fw["wrong"] == 1 and fw["blocked"] == 2
    assert s["total"]["blocked"] == 2
    assert [w["id"] for w in s["wrong"]] == ["fw-1"] and s["wrong"][0]["said"] == "blocked"
    assert "not on this key" in score.table(s)
    s2 = score.score(ans, [race("Embeddings on this key?", "NO", 3.0)])
    assert s2["total"]["wrong"] == 1 and "blocked" not in s2["total"]


def test_the_not_on_this_key_column_exists_only_when_something_is_blocked():
    s = score.score(ANS, [race("Can I stream?", "YES", 4.0, 15.0)])
    assert "not on this key" not in score.table(s) and "not on this key" not in score.markdown(s)


def test_markdown_comes_from_the_statistics():
    s = score.score(ANS, [race("Can I stream?", "YES", 4.0, 15.0), race("Can I read keys?", "NO", 3.0), race("Depends on version?", "YES", 1.0)])
    md = score.markdown(s)
    lines = md.splitlines()
    assert lines[0].startswith("| API | questions") and lines[1].startswith("|---")
    assert any(l.startswith("| fireworks | 5 | 3 | 2 | 0 |") for l in lines)
    assert lines[-1].startswith("2 questions could be scored: 2 right, 0 wrong, 0 no verdict. 7 real questions raced; 1 have no public source")


def test_markdown_flag_prints_the_table(tmp_path, capsys):
    ans = tmp_path / "a.json"
    ans.write_text(json.dumps({"answers": ANS}))
    res = tmp_path / "r.json"
    res.write_text(json.dumps([race("Can I stream?", "YES", 4.0, 15.0)]))
    assert score.main(["--answers", str(ans), "--results", str(res), "--markdown"]) == 0
    assert capsys.readouterr().out.startswith("| API |")
