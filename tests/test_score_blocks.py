import json, os, sqlite3, sys, textwrap

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import score

ANS = [
    {"id": "a-1", "vendor": "alpha", "question": "Can I stream?", "answer": "yes", "source": "s"},
    {"id": "a-2", "vendor": "alpha", "question": "Can I read keys?", "answer": "no", "source": "s"},
    {"id": "a-3", "vendor": "alpha", "question": "Is it on this key?", "answer": "blocked", "source": "s"},
    {"id": "a-4", "vendor": "alpha", "question": "Depends?", "answer": "unclear", "source": "s"},
    {"id": "b-1", "vendor": "beta", "question": "Can I diff?", "answer": "yes", "source": "s"},
    {"id": "b-2", "vendor": "beta", "question": "More than 1000?", "answer": "no", "source": "s"},
]


def vendor_file(vid, name, listed):
    return textwrap.dedent(f"""
        id = '{vid}'
        name = '{name}'
        listed = {str(listed).lower()}
        facts = 'Call {{relay}}/{vid}/x'
        styles = ['plain requests']

        [[relay]]
        base = 'https://api.{vid}.example'

        [[relay.allow]]
        methods = ['GET']
        path = '^x$'
    """)


@pytest.fixture
def vendors_dir(tmp_path):
    d = tmp_path / "vendors"
    d.mkdir()
    (d / "alpha.toml").write_text(vendor_file("alpha", "Alpha Cloud", True))
    (d / "beta.toml").write_text(vendor_file("beta", "Beta Hub", True))
    return d


def race(q, verdict, secs=None, ghost=None, created=1, id=None, hidden=False):
    return {"id": id, "question": q, "verdict": verdict, "seconds": secs, "ghost_seconds": ghost, "created": created,
            "hidden": hidden}


def plain(id, said, known):
    return {"id": id, "said": said, "known": known, "reply": f"ANSWER: {str(said).upper()}\nbecause reasons"}


# ---- percentile and reason

def test_percentile_of_no_values_is_none():
    assert score.percentile([], 90) is None


def test_percentile_of_one_value_is_that_value():
    assert score.percentile([7.5], 90) == 7.5


def test_percentile_interpolates_between_ranks():
    assert score.percentile([1, 2, 3, 4, 5], 90) == pytest.approx(4.6)
    assert score.percentile([10, 20], 50) == pytest.approx(15)


def test_percentile_does_not_depend_on_the_order_given():
    assert score.percentile([5, 1, 4, 2, 3], 90) == score.percentile([1, 2, 3, 4, 5], 90)


def test_percentile_0_and_100_are_the_smallest_and_largest():
    assert (score.percentile([3, 9, 6], 0), score.percentile([3, 9, 6], 100)) == (3, 9)


def test_reason_drops_the_answer_line_and_joins_the_rest():
    assert score._reason("ANSWER: NO\nIt rejects the field.\nAnd more.") == "It rejects the field. And more."


def test_reason_of_nothing_is_empty():
    assert score._reason(None) == "" and score._reason("ANSWER: YES") == ""


def test_reason_is_cut_at_300_characters():
    assert len(score._reason("ANSWER: NO\n" + "w" * 500)) == 300


# ---- the plain-call comparison

def test_baseline_counts_right_wrong_no_answer_and_not_scored():
    doc = {"rows": [plain("a-1", "yes", "yes"), plain("a-2", "yes", "no"), plain("a-3", None, "blocked"),
                    plain("a-4", "yes", "unclear")]}
    t = score.baseline_block(doc, ANS, [])["total"]
    assert (t["asked"], t["right"], t["wrong"], t["no_answer"], t["not_scored"]) == (4, 1, 1, 1, 1)


def test_baseline_unclear_questions_are_not_scored_even_without_an_answer():
    t = score.baseline_block({"rows": [plain("a-4", None, "unclear")]}, ANS, [])["total"]
    assert t["not_scored"] == 1 and t["no_answer"] == 0


def test_baseline_a_yes_on_a_blocked_question_is_wrong():
    b = score.baseline_block({"rows": [plain("a-3", "yes", "blocked")]}, ANS, [])
    assert b["total"]["wrong"] == 1 and b["wrong"][0]["known"] == "blocked"


def test_baseline_splits_the_counts_per_api():
    doc = {"rows": [plain("a-1", "yes", "yes"), plain("b-1", "no", "yes"), plain("b-2", "no", "no")]}
    v = score.baseline_block(doc, ANS, [])["vendors"]
    assert (v["alpha"]["right"], v["beta"]["right"], v["beta"]["wrong"]) == (1, 1, 1)


def test_baseline_rows_for_questions_not_in_the_key_are_ignored():
    b = score.baseline_block({"rows": [plain("zz-9", "yes", "yes")]}, ANS, [])
    assert b["total"]["asked"] == 0 and b["vendors"] == {}


def test_baseline_lists_each_wrong_answer_with_what_it_said():
    b = score.baseline_block({"rows": [plain("a-2", "yes", "no")]}, ANS, [])
    w = b["wrong"][0]
    assert (w["id"], w["vendor"], w["said"], w["known"], w["question"]) == ("a-2", "alpha", "yes", "no", "Can I read keys?")
    assert w["reason"] == "because reasons"


def test_baseline_links_the_newest_visible_race_of_a_wrong_question():
    races = [race("Can I read keys?", "NO", 3, created=1, id="old"), race("can i read  KEYS?", "NO", 3, created=2, id="new")]
    assert score.baseline_block({"rows": [plain("a-2", "yes", "no")]}, ANS, races)["wrong"][0]["race_id"] == "new"


def test_baseline_never_links_a_hidden_race():
    races = [race("Can I read keys?", "NO", 3, created=1, id="shown"), race("Can I read keys?", "NO", 3, created=2, id="secret", hidden=True)]
    assert score.baseline_block({"rows": [plain("a-2", "yes", "no")]}, ANS, races)["wrong"][0]["race_id"] == "shown"


def test_baseline_does_not_link_a_race_that_gave_no_verdict():
    races = [race("Can I read keys?", "UNSURE", 3, id="u"), race("Can I read keys?", "ERROR", 3, id="e", created=2)]
    assert score.baseline_block({"rows": [plain("a-2", "yes", "no")]}, ANS, races)["wrong"][0]["race_id"] is None


def test_baseline_has_no_race_link_when_the_question_was_never_raced():
    assert score.baseline_block({"rows": [plain("a-2", "yes", "no")]}, ANS, [])["wrong"][0]["race_id"] is None


def test_baseline_names_come_from_the_given_names_or_the_id():
    b = score.baseline_block({"rows": [plain("a-1", "yes", "yes"), plain("b-1", "yes", "yes")]}, ANS, [], {"alpha": "Alpha Cloud"})
    assert b["names"] == {"alpha": "Alpha Cloud", "beta": "beta"}


def test_baseline_of_an_empty_file_is_all_zeros():
    t = score.baseline_block({"rows": []}, ANS, [])["total"]
    assert t == {"asked": 0, "right": 0, "wrong": 0, "no_answer": 0, "not_scored": 0}


# ---- the slow-runner check

def slow_row(engine_t, est, verdict="YES", id="x"):
    return {"id": id, "verdict": verdict, "engine_t": engine_t, "estimate_seconds": est, "measured_seconds": engine_t}


def test_slow_check_with_no_comparable_race_reports_only_the_counts():
    c = score.slow_check_block({"summary": {"tps": 100}, "rows": [slow_row(10, 11, "UNSURE")]})
    assert c == {"tps": 100, "races": 1, "compared": 0}


def test_slow_check_medians_and_percentiles_of_both_columns():
    rows = [slow_row(t, t + 1) for t in (10, 20, 30, 40, 50)]
    c = score.slow_check_block({"summary": {"tps": 100}, "rows": rows})
    assert (c["median_race_s"], c["p90_race_s"]) == (30, 46)
    assert (c["median_estimate_s"], c["p90_estimate_s"]) == (31, 47)


def test_slow_check_leaves_out_races_with_no_verdict_or_no_estimate():
    rows = [slow_row(10, 11), slow_row(99, 100, "UNSURE"), slow_row(50, None), slow_row(20, 21, "NO"), slow_row(30, 31, "BLOCKED")]
    c = score.slow_check_block({"summary": {"tps": 100}, "rows": rows})
    assert (c["races"], c["compared"]) == (5, 3) and c["median_race_s"] == 20


def test_slow_check_gap_is_the_median_and_the_largest_percentage():
    rows = [slow_row(10, 10.5), slow_row(20, 21), slow_row(40, 44)]
    c = score.slow_check_block({"summary": {"tps": 100}, "rows": rows})
    assert (c["median_gap_pct"], c["max_gap_pct"]) == (5.0, 10.0)


def test_slow_check_counts_how_often_the_estimate_is_the_higher_one():
    rows = [slow_row(10, 11), slow_row(10, 9), slow_row(10, 12)]
    assert score.slow_check_block({"summary": {"tps": 100}, "rows": rows})["estimate_higher"] == 2


def test_slow_check_gap_counts_a_low_estimate_as_a_gap_too():
    c = score.slow_check_block({"summary": {"tps": 100}, "rows": [slow_row(20, 18)]})
    assert c["median_gap_pct"] == 10.0 and c["estimate_higher"] == 0


def test_slow_check_without_a_summary_has_no_speed():
    assert score.slow_check_block({"rows": []}) == {"tps": None, "races": 0, "compared": 0}


# ---- the markdown

def stats_with_blocks(wrong=True):
    races = [race("Can I stream?", "YES", 4.0, 15.0, id="r1"), race("Can I read keys?", "NO", 3.0, id="r2"),
             race("Can I diff?", "YES", 5.0, id="r3")]
    s = score.score(ANS, races, names={"alpha": "Alpha Cloud", "beta": "Beta Hub"})
    rows = [plain("a-1", "yes", "yes"), plain("a-2", "yes" if wrong else "no", "no"), plain("b-1", "yes", "yes")]
    s["baseline"] = score.baseline_block({"rows": rows}, ANS, races, {"alpha": "Alpha Cloud", "beta": "Beta Hub"})
    s["slow_check"] = score.slow_check_block({"summary": {"tps": 100}, "rows": [slow_row(20, 21), slow_row(30, 32)]})
    return s


def test_baseline_markdown_has_one_row_per_api_and_an_all_row():
    lines = score.baseline_markdown(stats_with_blocks()).splitlines()
    assert lines[0].startswith("| API | plain call right") and lines[1].startswith("|---|")
    assert [l.split(" | ")[0] for l in lines[2:5]] == ["| Alpha Cloud", "| Beta Hub", "| all"]


def test_baseline_markdown_sentence_repeats_the_counts_of_both_sides():
    md = score.baseline_markdown(stats_with_blocks())
    assert "One plain call: 2 right, 1 wrong, 0 no answer. PROOF race: 3 right, 0 wrong, 0 no verdict." in md
    assert "Same 3 scored questions" in md


def test_baseline_markdown_lists_wrong_answers_with_a_link_to_the_race():
    md = score.baseline_markdown(stats_with_blocks(), site="https://example.test")
    assert "| Can I read keys? | yes | no | [open](https://example.test/p/r2) |" in md


def test_baseline_markdown_shows_a_dash_when_there_is_no_race_to_link():
    s = stats_with_blocks()
    s["baseline"]["wrong"][0]["race_id"] = None
    assert "| yes | no | - |" in score.baseline_markdown(s)


def test_baseline_markdown_without_wrong_answers_has_no_question_table():
    assert "the answer key says" not in score.baseline_markdown(stats_with_blocks(wrong=False))


def test_slow_markdown_gives_medians_percentiles_and_the_gap_sentence():
    md = score.slow_markdown(stats_with_blocks())
    assert "| 2 real races, every reply held to 100 tokens a second | 25.0 s | 29.0 s |" in md
    assert "within 6.7% of the measured time on every race (median gap 5.8%)" in md and "higher of the two on 2 of 2" in md


def test_slow_markdown_with_nothing_compared_says_so():
    assert score.slow_markdown({"slow_check": {"tps": 100, "races": 4, "compared": 0}}) == "No slow-runner race could be compared (4 raced)."


def test_results_markdown_uses_the_names_in_the_statistics():
    assert any(l.startswith("| Alpha Cloud | 4 |") for l in score.markdown(stats_with_blocks()).splitlines())


def test_results_table_uses_the_names_in_the_statistics():
    assert "Beta Hub" in score.table(stats_with_blocks())


def test_names_default_to_the_api_id():
    s = score.score(ANS, [])
    assert s["names"] == {"alpha": "alpha", "beta": "beta"}


# ---- score() on its own

def test_blank_has_every_counter_at_zero():
    b = score.blank()
    assert all(v == 0 for k, v in b.items() if k not in ("median_seconds", "median_slow_seconds"))


def test_questions_are_matched_ignoring_case_and_runs_of_spaces():
    assert score.norm("  Can  I\tSTREAM? ") == "can i stream?"
    assert score.norm(None) == ""


def test_an_answer_at_exactly_8_seconds_counts_as_within_8():
    s = score.score(ANS, [race("Can I stream?", "YES", 8.0), race("Can I diff?", "YES", 8.01)])
    assert s["total"]["within_8s"] == 1


def test_a_slow_runner_at_exactly_8_seconds_counts_as_within_8():
    s = score.score(ANS, [race("Can I stream?", "YES", 3.0, 8.0)])
    assert s["total"]["slow_within_8s"] == 1 and s["total"]["median_slow_seconds"] == 8.0


def test_the_median_of_an_even_number_of_times_is_the_middle_pair_mean():
    s = score.score(ANS, [race("Can I stream?", "YES", 2.0), race("Can I diff?", "YES", 5.0)])
    assert s["total"]["median_seconds"] == 3.5


def test_a_question_with_no_race_is_counted_as_not_run():
    s = score.score(ANS, [race("Can I stream?", "YES", 2.0)])
    assert s["vendors"]["alpha"]["not_run"] == 3 and s["vendors"]["beta"]["not_run"] == 2


def test_an_unsure_race_is_run_but_counts_as_no_verdict():
    s = score.score(ANS, [race("Can I stream?", "UNSURE")])
    assert (s["total"]["run"], s["total"]["no_verdict"], s["total"]["right"]) == (1, 1, 0)


def test_the_total_is_the_sum_of_the_apis():
    s = score.score(ANS, [race("Can I stream?", "YES", 2.0), race("Can I diff?", "NO", 2.0)])
    assert s["total"]["right"] == 1 and s["total"]["wrong"] == 1 and s["total"]["questions"] == 6


def test_a_wrong_answer_carries_the_id_of_the_race_that_said_it():
    s = score.score(ANS, [race("Can I read keys?", "YES", 2.0, id="r-77")])
    assert s["wrong"] == [{"id": "a-2", "question": "Can I read keys?", "known": "no", "said": "yes", "race_id": "r-77"}]


def test_all_counts_every_race_of_a_question_in_the_right_and_wrong_columns():
    races = [race("Can I stream?", "YES", 2.0, created=1), race("Can I stream?", "NO", 2.0, created=2), race("Can I stream?", "UNSURE", 2.0, created=3)]
    t = score.score(ANS, races, use_all=True)["total"]
    assert (t["right"], t["wrong"], t["no_verdict"], t["run"]) == (1, 1, 1, 1)


def test_the_newest_race_decides_even_when_races_arrive_out_of_order():
    races = [race("Can I stream?", "YES", 2.0, created=5), race("Can I stream?", "NO", 2.0, created=2)]
    assert score.score(ANS, races)["total"]["right"] == 1


def test_a_blocked_answer_on_a_blocked_question_is_right_and_counted_in_blocked():
    s = score.score(ANS, [race("Is it on this key?", "BLOCKED", 3.0)])
    assert s["total"]["right"] == 1 and s["total"]["blocked"] == 1


# ---- reading races

def test_a_plain_list_of_races_is_read_as_it_is(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps([{"question": "Q?", "verdict": "YES", "seconds": 2.5, "ghost_seconds": 9.0}]))
    assert score.races_from_results(p) == [{"question": "Q?", "verdict": "YES", "seconds": 2.5, "ghost_seconds": 9.0, "created": 0}]


def test_an_old_results_row_with_two_no_runners_is_a_no_and_with_a_tie_is_unsure(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps([{"q": "A?", "yes": 0, "no": 2, "lanes": [{"verdict": "NO", "t": 4.0}, {"verdict": "NO", "t": 6.0}]},
                             {"q": "B?", "yes": 2, "no": 2, "lanes": []}]))
    got = score.races_from_results(p)
    assert (got[0]["verdict"], got[0]["seconds"], got[1]["verdict"], got[1]["seconds"]) == ("NO", 6.0, "UNSURE", None)


def make_db(path, with_hidden=True):
    con = sqlite3.connect(path)
    con.execute("create table proofs (id text, question text, verdict text, seconds real, ghost_seconds real, created real, origin text"
                + (", hidden integer" if with_hidden else "") + ")")
    rows = [("a", "Can I stream?", "YES", 4.0, 15.0, 1, "bench"), ("b", "Can I diff?", "YES", 5.0, 15.0, 2, "bench")]
    for r in rows:
        con.execute("insert into proofs values (?,?,?,?,?,?,?" + (",?" if with_hidden else "") + ")", r + ((1 if r[0] == "b" else 0,) if with_hidden else ()))
    con.commit(); con.close()


def test_races_from_the_database_carry_the_id_and_the_hidden_flag(tmp_path):
    make_db(tmp_path / "p.db")
    got = {r["id"]: r for r in score.races_from_db(tmp_path / "p.db")}
    assert got["a"]["hidden"] is False and got["b"]["hidden"] is True


def test_races_from_a_database_without_a_hidden_column_are_all_visible(tmp_path):
    make_db(tmp_path / "p.db", with_hidden=False)
    assert all(r["hidden"] is False for r in score.races_from_db(tmp_path / "p.db"))


def test_load_answers_accepts_a_bare_list(tmp_path):
    p = tmp_path / "a.json"
    p.write_text(json.dumps([{"id": "x", "vendor": "v", "question": "Q?", "answer": "no"}]))
    assert score.load_answers(p) == [{"id": "x", "vendor": "v", "question": "Q?", "answer": "no", "source": None}]


# ---- the command line

def run(tmp_path, vendors_dir, *extra, answers=ANS):
    ans = tmp_path / "a.json"
    ans.write_text(json.dumps({"answers": answers}))
    res = tmp_path / "r.json"
    res.write_text(json.dumps([race("Can I stream?", "YES", 4.0, 15.0), race("Can I diff?", "YES", 5.0)]))
    base = tmp_path / "b.json"
    base.write_text(json.dumps({"rows": [plain("a-1", "yes", "yes"), plain("b-1", "no", "yes")]}))
    slow = tmp_path / "s.json"
    slow.write_text(json.dumps({"summary": {"tps": 100}, "rows": [slow_row(20, 21)]}))
    out = tmp_path / "stats.json"
    args = ["--answers", str(ans), "--results", str(res), "--vendors", str(vendors_dir), "--out", str(out)]
    code = score.main(args + [x.replace("BASE", str(base)).replace("SLOW", str(slow)) for x in extra])
    return code, json.loads(out.read_text())


def test_the_baseline_flag_adds_the_comparison_to_the_statistics_file(tmp_path, vendors_dir):
    _, s = run(tmp_path, vendors_dir, "--baseline", "BASE")
    assert s["baseline"]["total"]["right"] == 1 and s["baseline"]["total"]["wrong"] == 1


def test_the_slow_check_flag_adds_its_numbers_to_the_statistics_file(tmp_path, vendors_dir):
    _, s = run(tmp_path, vendors_dir, "--slow-check", "SLOW")
    assert s["slow_check"]["median_race_s"] == 20 and "baseline" not in s


def test_without_the_flags_the_statistics_have_neither_block(tmp_path, vendors_dir):
    _, s = run(tmp_path, vendors_dir)
    assert "baseline" not in s and "slow_check" not in s


def test_markdown_prints_the_results_then_the_comparison_then_the_slow_check(tmp_path, vendors_dir, capsys):
    run(tmp_path, vendors_dir, "--baseline", "BASE", "--slow-check", "SLOW", "--markdown", "--site", "https://x.test")
    out = capsys.readouterr().out
    assert out.index("| API | questions") < out.index("plain call right") < out.index("90th percentile")


def test_the_plain_output_mentions_the_comparison_and_the_slow_check(tmp_path, vendors_dir, capsys):
    run(tmp_path, vendors_dir, "--baseline", "BASE", "--slow-check", "SLOW")
    out = capsys.readouterr().out
    assert "plain call: 1 right, 1 wrong, 0 no answer" in out and '"median_race_s": 20' in out


def test_an_api_that_is_not_listed_stays_out_of_every_table(tmp_path, vendors_dir):
    (vendors_dir / "beta.toml").write_text(vendor_file("beta", "Beta Hub", False))
    _, s = run(tmp_path, vendors_dir, "--baseline", "BASE")
    assert list(s["vendors"]) == ["alpha"] and list(s["baseline"]["vendors"]) == ["alpha"]


def test_include_unlisted_scores_it_anyway(tmp_path, vendors_dir):
    (vendors_dir / "beta.toml").write_text(vendor_file("beta", "Beta Hub", False))
    _, s = run(tmp_path, vendors_dir, "--include-unlisted")
    assert list(s["vendors"]) == ["alpha", "beta"]


def test_a_third_listed_api_gets_its_own_row_in_every_table_without_any_code_change(tmp_path, vendors_dir, capsys):
    (vendors_dir / "gamma.toml").write_text(vendor_file("gamma", "Gamma Registry", True))
    extra = ANS + [{"id": "g-1", "vendor": "gamma", "question": "Can I list?", "answer": "yes", "source": "s"}]
    _, s = run(tmp_path, vendors_dir, "--baseline", "BASE", "--markdown", answers=extra)
    out = capsys.readouterr().out
    assert s["names"]["gamma"] == "Gamma Registry" and "gamma" in s["vendors"]
    assert out.count("| Gamma Registry |") == 1   # a row in the results table; the comparison lists only APIs that have plain-call rows


def test_the_statistics_file_names_every_api_from_its_vendor_file(tmp_path, vendors_dir):
    _, s = run(tmp_path, vendors_dir)
    assert s["names"] == {"alpha": "Alpha Cloud", "beta": "Beta Hub"}


def test_vendor_names_lists_the_unlisted_ids_unless_told_not_to(vendors_dir):
    (vendors_dir / "beta.toml").write_text(vendor_file("beta", "Beta Hub", False))
    assert score.vendor_names(False, vendors_dir) == ({"alpha": "Alpha Cloud", "beta": "Beta Hub"}, {"beta"})
    assert score.vendor_names(True, vendors_dir)[1] == set()


def test_giving_neither_a_database_nor_a_results_file_is_an_error(tmp_path, vendors_dir):
    ans = tmp_path / "a.json"
    ans.write_text(json.dumps({"answers": ANS}))
    with pytest.raises(SystemExit):
        score.main(["--answers", str(ans), "--vendors", str(vendors_dir)])


def test_giving_both_a_database_and_a_results_file_is_an_error(tmp_path, vendors_dir):
    ans = tmp_path / "a.json"
    ans.write_text(json.dumps({"answers": ANS}))
    with pytest.raises(SystemExit):
        score.main(["--answers", str(ans), "--db", "x.db", "--results", "r.json", "--vendors", str(vendors_dir)])
