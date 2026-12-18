import time

import issuequeue, store
from test_app import client, fresh, proof_app  # noqa: F401  (the app fixtures)
from test_queue import issue


def answered(con, n, verdict="YES", hidden=0, seconds=3.5, raced_at=None):
    """An issue that has a stored race, the way the nightly fill leaves it."""
    issuequeue.upsert(con, "github", issue("o/r", n, title=f"Issue number {n}"))
    con.execute("update queue_items set status='raced', question=?, race_id=? where number=?",
                (f"Can I do thing {n}?", f"race{n}", n))
    con.execute("insert into proofs (id,vendor,question,verdict,seconds,created,origin,hidden) values (?,?,?,?,?,?,?,?)",
                (f"race{n}", "github", f"Can I do thing {n}?", verdict, seconds, raced_at or time.time() + n, "queue", hidden))
    con.commit()


async def test_the_link_appears_at_exactly_five_answered_issues(fresh):
    con = store.connect(fresh.DB_PATH)
    async with client() as c:
        for n in range(1, 6):
            answered(con, n)
            linked = (await c.get("/api/queue")).json()["linked"]
            assert linked is (n >= 5), n


async def test_hidden_races_do_not_count_toward_the_five(fresh):
    con = store.connect(fresh.DB_PATH)
    for n in range(1, 5):
        answered(con, n)
    answered(con, 5, hidden=1)
    async with client() as c:
        d = (await c.get("/api/queue")).json()
    assert len(d["items"]) == 4 and d["linked"] is False


async def test_races_with_no_verdict_that_were_hidden_by_the_fill_stay_out_of_the_page(fresh):
    con = store.connect(fresh.DB_PATH)
    answered(con, 1, verdict="UNSURE", hidden=1)
    async with client() as c:
        d = (await c.get("/api/queue")).json()
    assert d["items"] == [] and d["message"] == "Queue fills overnight"


async def test_each_item_carries_what_a_row_shows(fresh):
    con = store.connect(fresh.DB_PATH)
    answered(con, 7, verdict="BLOCKED", seconds=6.25)
    async with client() as c:
        row = (await c.get("/api/queue")).json()["items"][0]
    assert (row["repo"], row["number"], row["title"], row["question"]) == ("o/r", 7, "Issue number 7", "Can I do thing 7?")
    assert row["url"] == "https://github.com/o/r/issues/7" and row["verdict"] == "BLOCKED"
    assert row["seconds"] == 6.25 and row["race_id"] == "race7" and row["raced_at"] > 0


async def test_the_newest_answer_is_first(fresh):
    con = store.connect(fresh.DB_PATH)
    answered(con, 1, raced_at=100.0)
    answered(con, 2, raced_at=300.0)
    answered(con, 3, raced_at=200.0)
    async with client() as c:
        assert [i["number"] for i in (await c.get("/api/queue")).json()["items"]] == [2, 3, 1]


async def test_every_page_that_has_the_navigation_loads_the_link_script(fresh):
    async with client() as c:
        for path in ("/", "/app", "/answers", "/queue"):
            assert '<script src="/static/nav.js" defer></script>' in (await c.get(path)).text, path


async def test_the_link_script_is_served_and_names_the_queue_only_behind_the_flag(fresh):
    async with client() as c:
        r = await c.get("/static/nav.js")
    assert r.status_code == 200 and "Morning queue" in r.text and "d.linked" in r.text


async def test_the_queue_page_states_what_it_lists(fresh):
    async with client() as c:
        text = (await c.get("/queue")).text
    assert "Open issues from the last 60 days that hinge on what an API can do, answered by a race." in text
