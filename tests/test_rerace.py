import importlib.util, sys, time
from pathlib import Path

import pytest

import store
from test_app import client, fresh  # noqa: F401  (the app fixtures)

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("rerace", ROOT / "scripts" / "rerace.py")
rerace = importlib.util.module_from_spec(spec)
sys.modules["rerace"] = rerace
spec.loader.exec_module(rerace)


class Script:
    """A fake engine: each question gets the next verdict from its list (the last one repeats)."""

    def __init__(self, plan, paused_on=None, crash_on=None):
        self.plan, self.calls, self.paused_on, self.crash_on = plan, [], paused_on, crash_on

    def __call__(self, question, vendor, emit, rid):
        outer = self

        class R:
            async def run(self):
                outer.calls.append(question)
                if question == outer.crash_on:
                    raise RuntimeError("boom")
                if question == outer.paused_on:
                    return {"verdict": "ERROR", "paused": True, "t": 0}
                v = outer.plan.get(question, ["YES"])
                v = v.pop(0) if len(v) > 1 else v[0]
                await emit({"type": "verdict", "verdict": v})
                return {"verdict": v, "t": 2.5, "ghost_t": 12.0, "evidence": "e", "code": "c", "out": "o", "lanes": [0, 1]}
        return R()


@pytest.fixture
def con(tmp_path):
    c = store.connect(str(tmp_path / "r.db"))
    yield c
    c.close()


def chosen(con, n, origin="featured", day=0):
    for i in range(n):
        q = f"Can I do thing {i}?"
        con.execute("insert into proofs (id,vendor,question,verdict,seconds,created,origin,hidden) values (?,?,?,?,?,?,?,0)",
                    (f"c{i}", "fireworks", q, "YES", 3.0, 1000.0 + i + day, origin))
        store.record_history(con, f"c{i}", "fireworks", q, "YES", 3.0, 1000.0 + i + day, origin)
    con.commit()


def hidden_rows(con):
    return con.execute("select id,origin,hidden from proofs where origin='nightly'").fetchall()


async def test_it_is_off_by_default_and_with_cap_zero(con, monkeypatch):
    chosen(con, 3)
    monkeypatch.delenv("PROOF_NIGHTLY_CAP", raising=False)
    assert rerace.cap_from_env() == 0
    monkeypatch.setenv("PROOF_NIGHTLY_CAP", "junk")
    assert rerace.cap_from_env() == 0
    fake = Script({})
    out = await rerace.run(con, 0, fake)
    assert out["raced"] == 0 and not fake.calls and not hidden_rows(con)
    assert rerace.main() == 0   # the command line entry point prints that it is off and does nothing


async def test_the_cap_is_never_passed_and_the_oldest_checks_go_first(con):
    chosen(con, 5)
    fake = Script({})
    out = await rerace.run(con, 3, fake, now=5000.0)
    assert out["raced"] == 3 and len(fake.calls) == 3
    assert sorted(fake.calls) == ["Can I do thing 0?", "Can I do thing 1?", "Can I do thing 2?"]
    assert len(hidden_rows(con)) == 3 and all(r["hidden"] == 1 for r in hidden_rows(con))
    again = await rerace.run(con, 10, fake, now=5001.0)           # the three done are left alone for the rest of the day
    assert again["raced"] == 2 and sorted(fake.calls[3:]) == ["Can I do thing 3?", "Can I do thing 4?"]


async def test_only_the_owners_chosen_questions_are_raced_again(con):
    chosen(con, 1)
    con.execute("insert into proofs (id,vendor,question,verdict,created,origin,hidden) values ('v1','fireworks','a visitor asked this','YES',1.0,'visitor',0)")
    con.execute("insert into proofs (id,vendor,question,verdict,created,origin,hidden) values ('h1','fireworks','hidden one','YES',1.0,'featured',1)")
    con.commit()
    fake = Script({})
    await rerace.run(con, 10, fake)
    assert fake.calls == ["Can I do thing 0?"]


async def test_a_yes_that_becomes_no_is_recorded_and_flagged_and_shows_up(fresh):
    con = store.connect(fresh.DB_PATH)
    now = time.time()
    chosen(con, 1, day=now - 90000)
    fake = Script({"Can I do thing 0?": ["NO", "YES"]})
    out = await rerace.run(con, 5, fake, now=now)
    assert out["flips"] == ["Can I do thing 0?"]
    hist = store.history_for(con, "fireworks", "Can I do thing 0?")
    assert [(h["verdict"], h["flag"]) for h in hist] == [("YES", None), ("NO", "yes_to_no")]
    assert [f["question"] for f in store.recent_flips(con, now=now + 100)] == ["Can I do thing 0?"]
    async with client() as c:   # a forced flip shows on the queue's data and on the proof's history
        assert [f["question"] for f in (await c.get("/api/queue")).json()["flips"]] == ["Can I do thing 0?"]
        assert [h["flag"] for h in (await c.get("/api/proof/c0")).json()["history"]] == [None, "yes_to_no"]
    # raced again the next night and back to yes: the flag no longer stands
    await rerace.run(con, 5, fake, now=now + 86400)
    assert [h["verdict"] for h in store.history_for(con, "fireworks", "Can I do thing 0?")] == ["YES", "NO", "YES"]
    assert store.recent_flips(con, now=now + 86400 + 10) == []


async def test_no_to_yes_and_no_answer_are_not_flips(con):
    chosen(con, 1)
    con.execute("update proofs set verdict='NO'"); con.execute("update question_history set verdict='NO'"); con.commit()
    out = await rerace.run(con, 5, Script({"Can I do thing 0?": ["YES"]}))
    assert out["flips"] == []
    out = await rerace.run(con, 5, Script({"Can I do thing 0?": ["UNSURE"]}), now=9e9)
    assert out["flips"] == [] and [h["flag"] for h in store.history_for(con, "fireworks", "Can I do thing 0?")] == [None, None, None]


async def test_a_paused_service_stops_the_run_and_a_crash_does_not(con):
    chosen(con, 4)
    fake = Script({}, paused_on="Can I do thing 0?")
    out = await rerace.run(con, 4, fake)
    assert out["paused"] and out["raced"] < 4
    fake = Script({}, crash_on="Can I do thing 1?")
    out = await rerace.run(con, 4, fake, now=9e9)
    assert out["errors"] == 1 and not out["paused"]


async def test_the_proof_gets_a_history_of_three_after_two_re_races(fresh):
    con = store.connect(fresh.DB_PATH)
    chosen(con, 1)
    fake = Script({})
    await rerace.run(con, 5, fake, now=3000.0)
    await rerace.run(con, 5, fake, now=3000.0 + 86400)
    async with client() as c:
        d = (await c.get("/api/proof/c0")).json()
    assert [h["verdict"] for h in d["history"]] == ["YES", "YES", "YES"] and [h["kind"] for h in d["history"]][1:] == ["nightly", "nightly"]
    async with client() as c:   # the hidden re-races themselves are not public
        assert (await c.get("/api/gallery?limit=50&list=curated")).json()[0]["id"] == "c0"
        assert all(not r["id"].startswith("n") for r in (await c.get("/api/gallery?limit=50&list=visitor")).json())


def test_existing_races_become_the_first_history_line_once(tmp_path):
    path = str(tmp_path / "old.db")
    import sqlite3
    old = sqlite3.connect(path)
    old.execute("create table proofs (id text primary key, vendor text, question text, source text, verdict text, seconds real, "
                "ghost_seconds real, evidence text, code text, output text, lanes text, created real, origin text)")
    old.execute("insert into proofs (id,vendor,question,verdict,seconds,created,origin) values ('a','github','Can I x?','YES',2.0,10.0,'bench')")
    old.execute("insert into proofs (id,vendor,question,verdict,seconds,created,origin) values ('b','github','Can I  X?','NO',2.0,20.0,'visitor')")
    old.commit(); old.close()
    con = store.connect(path)
    got = store.history_for(con, "github", "can i x?")
    assert [(h["race_id"], h["verdict"], h["flag"]) for h in got] == [("a", "YES", None), ("b", "NO", "yes_to_no")]
    con.close()
    con = store.connect(path)   # opening again does not add them again
    assert len(store.history_for(con, "github", "can i x?")) == 2
