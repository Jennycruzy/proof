import json, sqlite3

import pytest

import store
from test_rerace import Script, chosen, con, rerace  # noqa: F401
from test_relabel import EVENTS, relabel


# ---- the nightly re-race

def test_a_cap_below_zero_or_with_spaces_is_read_sensibly(monkeypatch):
    monkeypatch.setenv("PROOF_NIGHTLY_CAP", "-4")
    assert rerace.cap_from_env() == 0
    monkeypatch.setenv("PROOF_NIGHTLY_CAP", " 12 ")
    assert rerace.cap_from_env() == 12


def test_the_questions_checked_longest_ago_come_first(con):
    chosen(con, 3)
    store.record_history(con, "extra", "fireworks", "Can I do thing 0?", "YES", 1.0, 5000.0)
    assert [d[1] for d in rerace.due(con, now=9000.0)] == ["Can I do thing 1?", "Can I do thing 2?", "Can I do thing 0?"]


def test_a_question_raced_again_within_20_hours_is_left_alone(con):
    chosen(con, 2)
    store.record_history(con, "n1", "fireworks", "Can I do thing 0?", "YES", 1.0, 10000.0, "nightly")
    assert [d[1] for d in rerace.due(con, now=10000.0 + 19 * 3600)] == ["Can I do thing 1?"]
    assert len(rerace.due(con, now=10000.0 + 21 * 3600)) == 2


def test_visitor_races_are_never_raced_again(con):
    chosen(con, 2, origin="visitor")
    assert rerace.due(con, now=9000.0) == []


def test_a_question_that_was_raced_several_times_is_listed_once(con):
    chosen(con, 1)
    con.execute("insert into proofs (id,vendor,question,verdict,created,origin,hidden) values ('again','fireworks','Can I do thing 0?','NO',2000.0,'bench',0)")
    con.commit()
    assert len(rerace.due(con, now=9000.0)) == 1


async def test_a_negative_cap_races_nothing(con):
    chosen(con, 2)
    fake = Script({})
    assert (await rerace.run(con, -3, fake))["raced"] == 0 and not fake.calls


async def test_the_cap_limits_how_many_are_raced(con):
    chosen(con, 5)
    fake = Script({})
    out = await rerace.run(con, 2, fake, now=9000.0)
    assert out["raced"] == 2 and len(fake.calls) == 2


async def test_each_nightly_race_is_stored_hidden_with_origin_nightly(con):
    chosen(con, 1)
    await rerace.run(con, 1, Script({}), now=9000.0)
    row = con.execute("select origin, hidden, verdict from proofs where origin='nightly'").fetchone()
    assert tuple(row) == ("nightly", 1, "YES")


async def test_a_broken_race_is_counted_as_an_error_and_the_others_still_run(con):
    chosen(con, 3)
    out = await rerace.run(con, 3, Script({}, crash_on="Can I do thing 1?"), now=9000.0)
    assert out["errors"] == 1 and out["raced"] == 2


async def test_a_proven_answer_that_comes_back_no_is_listed_as_a_flip(con):
    chosen(con, 2)
    out = await rerace.run(con, 2, Script({"Can I do thing 0?": ["NO"]}), now=9000.0)
    assert out["flips"] == ["Can I do thing 0?"]


async def test_a_paused_service_stops_further_races_and_is_reported(con):
    chosen(con, 4)
    out = await rerace.run(con, 4, Script({}, paused_on="Can I do thing 0?"), now=9000.0)
    assert out["paused"] is True and out["raced"] <= 2


# ---- relabelling refusals about the key

def row(evidence="", output=""):
    return {"evidence": evidence, "output": output}


def test_each_wording_of_a_key_or_plan_refusal_is_matched():
    for text in ("Your plan does not include this", "This endpoint is not included", "upgrade your plan", "requires authentication",
                 "Bad credentials", "Resource not accessible by integration", "missing scope: repo", "needs the read:org scope",
                 "must have admin access", "not available on your plan", "insufficient permissions"):
        assert relabel.matches(row(text)), text


def test_a_missing_feature_and_a_bare_400_are_not_matched():
    for text in ("404 model does not support streaming", "HTTP 400 Invalid request", "field 'foo' is unknown", "422 Unprocessable"):
        assert relabel.matches(row(text)) is None, text


def test_the_end_of_the_output_is_read_when_the_evidence_is_silent():
    assert relabel.matches(row("HTTP 403", "x" * 3000 + "Bad credentials")) == "Bad credentials"


def test_a_refusal_far_back_in_a_long_output_is_not_matched():
    assert relabel.matches(row("HTTP 403", "Bad credentials" + "x" * 2000)) is None


def test_a_row_with_nothing_in_it_does_not_match():
    assert relabel.matches(row(None, None)) is None


def test_relabelling_a_timeline_turns_every_no_into_blocked_and_moves_the_tally():
    out = json.loads(relabel.relabel_events(json.dumps(EVENTS)))
    assert [e["verdict"] for e in out] == ["BLOCKED", "BLOCKED"] and out[1]["tally"] == {"yes": 0, "no": 0, "blocked": 2}


def test_relabelling_leaves_yes_events_and_other_events_alone():
    raw = json.dumps([{"type": "vote", "verdict": "YES"}, {"type": "start"}])
    assert json.loads(relabel.relabel_events(raw)) == [{"type": "vote", "verdict": "YES"}, {"type": "start"}]


def test_a_timeline_that_cannot_be_read_comes_back_as_it_was():
    assert relabel.relabel_events("{broken") == "{broken" and relabel.relabel_events(None) == "[]"


def test_only_no_races_are_candidates_and_only_filter_narrows_them(tmp_path):
    from test_relabel import make
    con = make(tmp_path / "r.db")
    con.row_factory = sqlite3.Row
    assert [r["id"] for r, _ in relabel.candidates(con)] == ["plan1", "gh1"]
    assert [r["id"] for r, _ in relabel.candidates(con, only={"gh1"})] == ["gh1"]


def test_a_dry_run_changes_nothing_and_says_how_many_would_change(tmp_path, capsys):
    from test_relabel import make
    make(tmp_path / "r.db").close()
    assert relabel.main(["--db", str(tmp_path / "r.db")]) == 0
    out = capsys.readouterr().out
    assert "dry run: 2 race(s) would change" in out
    assert sqlite3.connect(tmp_path / "r.db").execute("select count(*) from proofs where verdict='BLOCKED'").fetchone()[0] == 0


def test_with_nothing_to_relabel_the_command_says_so(tmp_path, capsys):
    con = sqlite3.connect(tmp_path / "e.db")
    con.execute("create table proofs (id text, question text, verdict text, evidence text, output text, origin text, created real, events text)")
    con.commit(); con.close()
    assert relabel.main(["--db", str(tmp_path / "e.db")]) == 0 and "nothing to relabel" in capsys.readouterr().out


def test_the_backup_taken_before_a_change_is_a_readable_copy_in_a_backups_folder(tmp_path):
    from test_relabel import make
    make(tmp_path / "r.db").close()
    copy = relabel.backup(str(tmp_path / "r.db"))
    assert copy.parent.name == "backups" and sqlite3.connect(copy).execute("select count(*) from proofs").fetchone()[0] == 5
