import json
from pathlib import Path

import pytest

import engine
from test_app import client, fresh, proof_app  # noqa: F401  (the app fixtures)

ROOT = Path(__file__).resolve().parent.parent

KEY = {"meaning": {"yes": "y"}, "method": "m", "answers": [
    {"id": "fw-1", "vendor": "fireworks", "question": "Can I stream?", "answer": "yes", "source": "https://example.test/a"},
    {"id": "hf-1", "vendor": "huggingface", "question": "Can I list files?", "answer": "yes", "source": "https://example.test/b"},
    {"id": "zz-1", "vendor": "not-a-vendor", "question": "Mystery?", "answer": "no", "source": "s"},
]}


@pytest.fixture
def key(tmp_path, monkeypatch):
    f = tmp_path / "answers.json"
    f.write_text(json.dumps(KEY))
    monkeypatch.setattr(proof_app, "ANSWERS_FILE", f)
    monkeypatch.setattr(proof_app, "HANDCALLS", tmp_path / "none")


async def test_answers_of_an_api_that_is_not_listed_stay_out_of_the_answer_key(fresh, key, monkeypatch):
    monkeypatch.setitem(engine.VENDORS["huggingface"], "listed", False)
    async with client() as c:
        d = (await c.get("/api/answers")).json()
    assert [a["id"] for a in d["answers"]] == ["fw-1"]


async def test_the_answer_key_names_every_listed_api(fresh, key):
    async with client() as c:
        d = (await c.get("/api/answers")).json()
    assert d["vendors"] == {"fireworks": "Fireworks AI", "github": "GitHub API", "huggingface": "Hugging Face Hub",
                                "npm": "npm registry", "pypi": "PyPI"}


async def test_switching_an_api_on_adds_its_answers_and_its_name_by_itself(fresh, key, monkeypatch):
    monkeypatch.setitem(engine.VENDORS["huggingface"], "listed", True)
    async with client() as c:
        d = (await c.get("/api/answers")).json()
    assert [a["id"] for a in d["answers"]] == ["fw-1", "hf-1"] and d["vendors"]["huggingface"] == "Hugging Face Hub"


async def test_an_answer_for_an_api_with_no_vendor_file_is_never_shown(fresh, key, monkeypatch):
    monkeypatch.setitem(engine.VENDORS["huggingface"], "listed", True)
    async with client() as c:
        assert "zz-1" not in [a["id"] for a in (await c.get("/api/answers")).json()["answers"]]


async def test_a_missing_answer_key_still_has_the_vendors_field(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(proof_app, "ANSWERS_FILE", tmp_path / "missing.json")
    async with client() as c:
        assert (await c.get("/api/answers")).json() == {"meaning": {}, "method": None, "vendors": {}, "answers": []}


async def test_the_statistics_pass_the_plain_call_and_slow_check_blocks_through(fresh):
    stats = {"measured": True, "vendors": {}, "total": {"right": 1}, "names": {"fireworks": "Fireworks AI"},
             "baseline": {"total": {"right": 2, "wrong": 1, "no_answer": 0}, "vendors": {}, "wrong": []},
             "slow_check": {"tps": 100, "races": 5, "compared": 5, "median_race_s": 21.45}}
    (proof_app.STATS_FILE).write_text(json.dumps(stats))
    async with client() as c:
        got = (await c.get("/api/stats")).json()
    assert got["baseline"]["total"]["wrong"] == 1 and got["slow_check"]["median_race_s"] == 21.45
    assert got["names"] == {"fireworks": "Fireworks AI"}


async def test_the_vendor_list_for_the_pages_has_only_listed_apis(fresh):
    async with client() as c:
        assert [v["id"] for v in (await c.get("/api/vendors")).json()] == ["fireworks", "github", "huggingface", "npm", "pypi"]


def test_no_page_hard_codes_the_name_of_an_api():
    for page in ("index.html", "answers.html", "app.html"):
        text = (ROOT / "web" / page).read_text()
        assert 'github: "GitHub API"' not in text and 'fireworks: "Fireworks AI"' not in text, page


def test_the_landing_reads_the_comparison_and_the_slow_check_from_the_statistics():
    text = (ROOT / "web" / "index.html").read_text()
    assert "st.baseline" in text and "st.slow_check" in text and 'id="vsBlock"' in text and 'id="slowBlock"' in text


def test_the_plain_call_comparison_counts_only_the_apis_asked_both_ways():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import score
    row = lambda r, w, n: {"right": r, "wrong": w, "no_verdict": n}
    stats = {"vendors": {"fireworks": row(26, 0, 1), "github": row(19, 0, 1), "huggingface": row(15, 0, 0)}, "total": row(60, 0, 2),
             "baseline": {"total": {"right": 42, "wrong": 4, "no_answer": 1}, "wrong": [],
                          "vendors": {v: {"right": 1, "wrong": 0, "no_answer": 0} for v in ("fireworks", "github")}}}
    assert score.same_questions(stats) == row(45, 0, 2)
    assert "PROOF race: 45 right, 0 wrong, 2 no verdict. Same 47 scored questions" in score.baseline_markdown(stats)


def test_a_page_shows_the_real_address_of_the_api_not_the_relay():
    ev = proof_app._yours({"type": "verdict", "evidence": "HEAD http://127.0.0.1:8781/huggingface/a/b/resolve/main/x gave 307",
                           "out": "http://127.0.0.1:8781/github/repos/a/b"}, "huggingface")
    assert ev["evidence"] == "HEAD https://huggingface.co/a/b/resolve/main/x gave 307" and ev["out"] == "https://api.github.com/repos/a/b"


def test_a_page_never_shows_a_whole_email_address():
    ev = proof_app._yours({"type": "run_done", "evidence": "octocat has some.one+x@mail.example.com", "out": "{'email': 'a@b.io'}"}, "github")
    assert ev["evidence"] == "octocat has s***@mail.example.com" and ev["out"] == "{'email': 'a***@b.io'}"


async def test_the_answer_lists_do_not_show_a_whole_email_address_either(fresh):
    with proof_app.db() as con:
        con.execute("insert into proofs (id,vendor,question,verdict,seconds,evidence,output,events,lanes,created,origin) values "
                    "('mail1','github','Can I get an email?','YES',2.0,'got someone@mail.example.com','someone@mail.example.com','[]','[]',5.0,'bench')")
    async with client() as c:
        page = (await c.get("/api/proof/mail1")).text
        rows = (await c.get("/api/gallery?list=curated")).text
    assert "someone@" not in page + rows


def test_a_finding_is_shown_without_a_cut_header_or_a_stack_trace():
    cut = "only 100 commits (Link: <https://api.github.com/x?page=2>; rel=\"next\", <https://api.github.com/reposit)"
    crash = "crashed: requests.exceptions.ConnectionError: HTTPSConnectionPool(host=\"api.github.com\", port=443): Max retries"
    ev = proof_app._yours({"type": "verdict", "evidence": cut, "out": cut,
                           "tried": [{"lane": 5, "calls": [], "result": crash}, {"lane": 1, "calls": [], "result": "works"}]}, "github")
    assert ev["evidence"] == "only 100 commits" and ev["out"] == cut      # the real output stays whole
    assert ev["tried"][0]["result"] == "crashed: the sandbox blocked a call that did not go through the relay"
    assert ev["tried"][1]["result"] == "works"


async def test_the_live_feed_asks_proxies_not_to_compress_it(fresh):
    proof_app.races["feed1"] = {"events": [{"type": "verdict", "verdict": "YES", "t": 1.0}], "waiters": set(), "state": "done",
                                "question": "Can I?", "vendor": "github", "created": 1.0}
    async with client() as c:
        r = await c.get("/api/race/feed1/events")
    assert "no-transform" in r.headers["cache-control"]   # a proxy that compresses the feed holds it back until the race ends
