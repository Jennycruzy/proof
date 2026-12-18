import sqlite3

import pytest

import issuequeue, store


@pytest.fixture
def con(tmp_path):
    c = store.connect(str(tmp_path / "s.db"))
    yield c
    c.close()


def put(con, pid, question="Can I stream the reply?", origin="visitor", verdict="YES", created=100.0, vendor="fireworks", hidden=0, seconds=3.0):
    con.execute("insert into proofs (id,vendor,question,verdict,seconds,created,origin,hidden) values (?,?,?,?,?,?,?,?)",
                (pid, vendor, question, verdict, seconds, created, origin, hidden))
    con.commit()


# ---- what a visitor's question may look like on the public list

def test_a_question_of_200_characters_is_shown_and_201_is_not():
    assert store.visitor_ok("a" * 200) and not store.visitor_ok("a" * 201)


def test_links_in_every_form_keep_a_question_off_the_list():
    for q in ("see http://x.test", "see https://x.test", "go to www.example", "msg me t.me/abc", "visit shop.com now", "a.io is great"):
        assert not store.visitor_ok(q), q


def test_a_plain_dotted_word_is_not_a_link():
    assert store.visitor_ok("Does model.generate() accept a seed?") and store.visitor_ok("Version 1.2 of the SDK?")


def test_rude_and_spam_words_keep_a_question_off_the_list_in_any_case():
    for q in ("free CASINO chips?", "Nude photos api?", "airdrop claim?", "xxx endpoint?"):
        assert not store.visitor_ok(q), q


def test_a_word_that_merely_contains_a_bad_word_is_fine():
    assert store.visitor_ok("Can the classic assistant reuse a session?") and store.visitor_ok("Does Scunthorpe have a retrievable ID?")


def test_control_characters_keep_a_question_off_the_list():
    assert not store.visitor_ok("a\x00b") and not store.visitor_ok("a\x1bb") and not store.visitor_ok("a\x7fb")


def test_a_newline_or_tab_inside_a_question_is_allowed():
    assert store.visitor_ok("Can I do\nthis?\tyes")


def test_an_empty_or_missing_question_is_shown_as_nothing_wrong_with_it():
    assert store.visitor_ok("") and store.visitor_ok(None)


# ---- the two public lists

def test_the_curated_list_has_the_three_chosen_origins_and_nothing_else(con):
    for i, o in enumerate(("bench", "queue", "featured", "visitor", "nightly")):
        put(con, o, origin=o, created=i)
    assert {r["id"] for r in store.public_list(con, "curated")} == {"bench", "queue", "featured"}


def test_the_visitor_list_takes_races_with_no_origin_too(con):
    put(con, "v1", origin="visitor")
    con.execute("insert into proofs (id,vendor,question,verdict,created) values ('v2','fireworks','Can I do the thing?','YES',50)")
    con.commit()
    assert {r["id"] for r in store.public_list(con, "visitor")} == {"v1", "v2"}


def test_hidden_races_are_on_no_list(con):
    put(con, "h", origin="bench", hidden=1)
    put(con, "w", origin="visitor", hidden=1)
    assert store.public_list(con, "curated") == [] and store.public_list(con, "visitor") == []


def test_the_vendor_filter_keeps_only_that_api(con):
    put(con, "a", origin="bench", vendor="github")
    put(con, "b", origin="bench", vendor="fireworks")
    assert [r["id"] for r in store.public_list(con, "curated", vendor="github")] == ["a"]


def test_lists_are_newest_first(con):
    for i, t in enumerate((10.0, 30.0, 20.0)):
        put(con, f"r{i}", origin="bench", created=t)
    assert [r["id"] for r in store.public_list(con, "curated")] == ["r1", "r2", "r0"]


def test_the_limit_is_kept_between_1_and_200(con):
    for i in range(5):
        put(con, f"r{i}", origin="bench", created=i)
    assert len(store.public_list(con, "curated", limit=0)) == 1 and len(store.public_list(con, "curated", limit=999)) == 5


def test_the_visitor_list_filters_after_reading_so_rude_races_do_not_use_up_the_limit(con):
    for i in range(4):
        put(con, f"bad{i}", question="free casino now?", created=100 + i)
    put(con, "good", question="Can I list the tags?", created=1)
    assert [r["id"] for r in store.public_list(con, "visitor", limit=1)] == ["good"]


def test_a_row_of_a_public_list_has_the_fields_the_pages_use(con):
    put(con, "x", origin="bench")
    assert set(store.public_list(con, "curated")[0]) == {"id", "vendor", "question", "source", "verdict", "seconds", "ghost_seconds", "evidence", "created", "origin"}


def test_set_origin_and_set_hidden_say_how_many_races_they_changed(con):
    put(con, "x")
    assert store.set_origin(con, "x", "bench") == 1 and store.set_origin(con, "nope", "bench") == 0
    assert store.set_hidden(con, "x") == 1 and con.execute("select hidden from proofs where id='x'").fetchone()[0] == 1
    assert store.set_hidden(con, "x", 0) == 1 and store.set_hidden(con, "nope") == 0


# ---- a question's history

def test_the_key_of_a_question_ignores_case_and_spacing_and_keeps_the_vendor():
    assert store.qkey("github", " Can  I\nDO it? ") == store.qkey("github", "can i do it?")
    assert store.qkey("github", "Q?") != store.qkey("fireworks", "Q?")


def test_a_race_that_ended_in_an_error_or_has_no_question_is_not_a_check(con):
    assert store.record_history(con, "r1", "github", "Q one?", "ERROR", 1, 10) is None
    assert store.record_history(con, "r2", "github", "", "YES", 1, 10) is None
    assert con.execute("select count(*) from question_history").fetchone()[0] == 0


def test_all_four_verdicts_are_recorded(con):
    for i, v in enumerate(("YES", "NO", "BLOCKED", "UNSURE")):
        store.record_history(con, f"r{i}", "github", "Q one?", v, 1, 10 + i)
    assert [h["verdict"] for h in store.history_for(con, "github", "Q one?")] == ["YES", "NO", "BLOCKED", "UNSURE"]


def test_a_first_yes_is_not_a_flip(con):
    assert store.record_history(con, "r1", "github", "Q one?", "YES", 1, 10) is None


def test_a_yes_followed_by_a_no_is_flagged_as_a_flip(con):
    store.record_history(con, "r1", "github", "Q one?", "YES", 1, 10)
    assert store.record_history(con, "r2", "github", "Q one?", "NO", 1, 20) == store.FLIP


def test_a_yes_followed_by_blocked_or_unsure_is_not_a_flip(con):
    store.record_history(con, "r1", "github", "Q one?", "YES", 1, 10)
    assert store.record_history(con, "r2", "github", "Q one?", "BLOCKED", 1, 20) is None
    assert store.record_history(con, "r3", "github", "Q one?", "UNSURE", 1, 30) is None


def test_an_unsure_between_a_yes_and_a_no_does_not_hide_the_flip(con):
    store.record_history(con, "r1", "github", "Q one?", "YES", 1, 10)
    store.record_history(con, "r2", "github", "Q one?", "UNSURE", 1, 20)
    assert store.record_history(con, "r3", "github", "Q one?", "NO", 1, 30) == store.FLIP


def test_the_same_race_recorded_twice_is_one_line(con):
    store.record_history(con, "r1", "github", "Q one?", "YES", 1, 10)
    store.record_history(con, "r1", "github", "Q one?", "YES", 1, 10)
    assert len(store.history_for(con, "github", "Q one?")) == 1


def test_history_is_oldest_first_and_limited_to_the_latest_checks(con):
    for i in range(5):
        store.record_history(con, f"r{i}", "github", "Q one?", "YES", 1, 10 + i)
    got = store.history_for(con, "github", "Q one?", limit=3)
    assert [h["race_id"] for h in got] == ["r2", "r3", "r4"]


def test_history_of_a_question_does_not_mix_with_another_apis_same_words(con):
    store.record_history(con, "r1", "github", "Q one?", "YES", 1, 10)
    assert store.history_for(con, "fireworks", "Q one?") == []


def test_only_chosen_questions_show_up_as_recent_flips(con):
    put(con, "r1", "Q chosen?", origin="bench", verdict="NO", created=20)
    put(con, "r2", "Q visitor?", origin="visitor", verdict="NO", created=20)
    for rid, q in (("a", "Q chosen?"), ("c", "Q visitor?")):
        store.record_history(con, rid + "1", "fireworks", q, "YES", 1, 10)
        store.record_history(con, rid + "2", "fireworks", q, "NO", 1, 20)
    assert [f["race_id"] for f in store.recent_flips(con, days=7, now=30)] == ["a2"]


def test_a_flip_older_than_the_window_is_not_reported(con):
    put(con, "r1", "Q chosen?", origin="bench", verdict="NO", created=20)
    store.record_history(con, "a1", "fireworks", "Q chosen?", "YES", 1, 10)
    store.record_history(con, "a2", "fireworks", "Q chosen?", "NO", 1, 20)
    assert store.recent_flips(con, days=1, now=20 + 2 * 86400) == [] and len(store.recent_flips(con, days=3, now=20 + 2 * 86400)) == 1


def test_a_later_yes_clears_the_flip(con):
    put(con, "r1", "Q chosen?", origin="bench", verdict="NO", created=20)
    for i, (v, t) in enumerate((("YES", 10), ("NO", 20), ("YES", 30))):
        store.record_history(con, f"a{i}", "fireworks", "Q chosen?", v, 1, t)
    assert store.recent_flips(con, now=40) == []


# ---- opening the database

def test_an_old_table_without_the_newer_columns_gets_them(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("create table proofs (id text primary key, vendor text, question text, source text, verdict text, seconds real, "
                "ghost_seconds real, evidence text, code text, output text, lanes text, created real, origin text)")
    old.execute("insert into proofs (id,vendor,question,verdict,seconds,created,origin) values ('o1','github','Q old?','YES',2,5,'bench')")
    old.commit(); old.close()
    c = store.connect(path)
    cols = {r[1] for r in c.execute("pragma table_info(proofs)")}
    assert {"events", "hidden"} <= cols and c.execute("select hidden from proofs").fetchone()[0] == 0
    assert [h["race_id"] for h in store.history_for(c, "github", "Q old?")] == ["o1"]


def test_opening_the_database_twice_does_not_repeat_the_history_seed(tmp_path):
    path = str(tmp_path / "twice.db")
    c = store.connect(path)
    put(c, "r1", "Q seeded?", created=5)
    c.close()
    c2 = store.connect(path)
    assert c2.execute("select count(*) from question_history").fetchone()[0] == 0   # the seed ran on the first, empty open only


def test_the_history_seed_leaves_out_hidden_races(tmp_path):
    path = str(tmp_path / "seed.db")
    old = sqlite3.connect(path)
    old.execute("create table proofs (id text primary key, vendor text, question text, source text, verdict text, seconds real, "
                "ghost_seconds real, evidence text, code text, output text, lanes text, created real, origin text, events text, hidden integer not null default 0)")
    old.execute("insert into proofs (id,vendor,question,verdict,created,hidden) values ('shown','github','Q a?','YES',1,0)")
    old.execute("insert into proofs (id,vendor,question,verdict,created,hidden) values ('secret','github','Q b?','YES',2,1)")
    old.commit(); old.close()
    c = store.connect(path)
    assert [r[0] for r in c.execute("select race_id from question_history")] == ["shown"]


# ---- the morning queue table

def issue(n, title="Streaming fails", body="b", labels=(), **extra):
    return {"repository_url": "https://api.github.com/repos/o/r", "number": n, "title": title, "html_url": f"https://github.com/o/r/issues/{n}",
            "body": body, "created_at": "2026-12-10T10:00:00Z", "labels": list(labels), **extra}


def test_an_excerpt_has_line_endings_made_plain_and_is_trimmed_and_cut():
    assert issuequeue.excerpt("  a\r\nb\rc  ") == "a\nb\nc"
    assert len(issuequeue.excerpt("x" * 5000)) == issuequeue.EXCERPT == 2000
    assert issuequeue.excerpt(None) == ""


def test_a_new_issue_is_stored_as_new_and_a_known_one_is_seen(con):
    assert issuequeue.upsert(con, "github", issue(1)) == "new" and issuequeue.upsert(con, "github", issue(1)) == "seen"
    assert con.execute("select count(*), min(status) from queue_items").fetchone()[:] == (1, "new")


def test_a_title_is_cut_at_300_characters(con):
    issuequeue.upsert(con, "github", issue(1, title="t" * 400))
    assert len(con.execute("select title from queue_items").fetchone()[0]) == 300


def test_labels_may_be_dicts_or_strings_and_at_most_twenty_are_kept(con):
    issuequeue.upsert(con, "github", issue(1, labels=[{"name": f"l{i}"} for i in range(30)]))
    issuequeue.upsert(con, "github", issue(2, labels=["bug", "docs"]))
    rows = {r["number"]: r["labels"] for r in con.execute("select number, labels from queue_items")}
    assert len(__import__("json").loads(rows[1])) == 20 and __import__("json").loads(rows[2]) == ["bug", "docs"]


def test_the_same_number_in_two_repositories_is_two_items(con):
    issuequeue.upsert(con, "github", issue(1))
    other = issue(1)
    other["repository_url"] = "https://api.github.com/repos/p/q"
    assert issuequeue.upsert(con, "github", other) == "new"


def test_counts_group_the_items_by_status(con):
    for n in (1, 2, 3):
        issuequeue.upsert(con, "github", issue(n))
    con.execute("update queue_items set status='skipped' where number=3")
    assert issuequeue.counts(con) == {"new": 2, "skipped": 1}


def test_extract_new_cuts_a_question_to_400_characters_and_trims_it(con):
    issuequeue.upsert(con, "github", issue(1))
    issuequeue.extract_new(con, lambda it: "  " + "q" * 500 + "  ")
    assert len(con.execute("select question from queue_items").fetchone()[0]) == 400


def test_extract_new_leaves_items_that_are_not_new_alone(con):
    issuequeue.upsert(con, "github", issue(1))
    con.execute("update queue_items set status='skipped'")
    assert issuequeue.extract_new(con, lambda it: "Can I?") == (0, 0)


def test_extract_new_respects_its_limit_and_goes_in_id_order(con):
    for n in (1, 2, 3):
        issuequeue.upsert(con, "github", issue(n))
    seen = []
    issuequeue.extract_new(con, lambda it: seen.append(it["number"]) or None, limit=2)
    assert seen == [1, 2]


def test_mark_raced_says_whether_an_item_was_found(con):
    issuequeue.upsert(con, "github", issue(1))
    assert issuequeue.mark_raced(con, 1, "r1") == 1 and issuequeue.mark_raced(con, 999, "r1") == 0


def test_answered_skips_items_that_are_not_raced_or_whose_race_is_missing(con):
    issuequeue.upsert(con, "github", issue(1))
    issuequeue.upsert(con, "github", issue(2))
    con.execute("update queue_items set status='raced', race_id='ghost' where number=2")
    assert issuequeue.answered(con) == []


def test_answered_limit_is_between_1_and_200(con):
    for n in range(1, 4):
        issuequeue.upsert(con, "github", issue(n))
        put(con, f"r{n}", created=n)
        issuequeue.mark_raced(con, n, f"r{n}")
    assert len(issuequeue.answered(con, limit=0)) == 1 and len(issuequeue.answered(con, limit=10_000)) == 3
