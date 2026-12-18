import pytest

import manage, store


@pytest.fixture
def db():
    con = store.connect()
    con.execute("delete from proofs")
    for i, (pid, origin, hidden) in enumerate((("m1", "visitor", 0), ("m2", "bench", 0), ("m3", "featured", 1))):
        con.execute("insert into proofs (id,vendor,question,verdict,created,origin,hidden) values (?,?,?,?,?,?,?)",
                    (pid, "github", f"Can I do thing {pid} today?", "YES", float(i), origin, hidden))
    con.commit()
    yield con
    con.close()


def state(db, pid):
    return tuple(db.execute("select origin, hidden from proofs where id=?", (pid,)).fetchone())


def test_no_command_prints_the_usage_and_fails(capsys):
    assert manage.main([]) == 2 and "manage.py hide <id>" in capsys.readouterr().out


def test_an_unknown_command_prints_the_usage_and_fails(capsys):
    assert manage.main(["delete", "m1"]) == 2 and "python manage.py list [curated|visitor|hidden]" in capsys.readouterr().out


def test_hide_takes_a_race_off_and_unhide_puts_it_back(db, capsys):
    assert manage.main(["hide", "m1"]) == 0 and state(db, "m1") == ("visitor", 1)
    assert manage.main(["unhide", "m1"]) == 0 and state(db, "m1") == ("visitor", 0)
    assert "hide: m1" in capsys.readouterr().out


def test_curate_marks_a_race_featured_and_uncurate_returns_it_to_visitor(db):
    assert manage.main(["curate", "m1"]) == 0 and state(db, "m1") == ("featured", 0)
    assert manage.main(["uncurate", "m1"]) == 0 and state(db, "m1") == ("visitor", 0)


def test_a_race_that_does_not_exist_gives_a_message_and_a_failure(db, capsys):
    assert manage.main(["hide", "nope"]) == 1 and "no stored race with id nope" in capsys.readouterr().out


def test_a_command_with_no_id_or_two_ids_is_refused(db, capsys):
    assert manage.main(["hide"]) == 2 and manage.main(["hide", "m1", "m2"]) == 2
    assert capsys.readouterr().out.count("give exactly one race id") == 2 and state(db, "m1") == ("visitor", 0)


def test_list_shows_the_curated_races_by_default(db, capsys):
    assert manage.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "m2\tgithub\tYES\tbench" in out and "m1" not in out


def test_list_visitor_shows_only_visitor_races(db, capsys):
    manage.main(["list", "visitor"])
    out = capsys.readouterr().out
    assert "m1" in out and "m2" not in out


def test_list_hidden_shows_the_hidden_ones_including_curated(db, capsys):
    manage.main(["list", "hidden"])
    out = capsys.readouterr().out
    assert "m3" in out and "m1" not in out


def test_a_listed_question_is_cut_at_70_characters(db, capsys):
    db.execute("update proofs set question=? where id='m2'", ("Q" * 100,))
    db.commit()
    manage.main(["list"])
    out = capsys.readouterr().out
    assert "Q" * 70 + "\n" in out and "Q" * 71 not in out
