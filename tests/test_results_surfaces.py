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


async def test_answers_of_an_api_that_is_not_listed_stay_out_of_the_answer_key(fresh, key):
    async with client() as c:
        d = (await c.get("/api/answers")).json()
    assert [a["id"] for a in d["answers"]] == ["fw-1"]


async def test_the_answer_key_names_every_listed_api(fresh, key):
    async with client() as c:
        d = (await c.get("/api/answers")).json()
    assert d["vendors"] == {"fireworks": "Fireworks AI", "github": "GitHub API"}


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
        assert [v["id"] for v in (await c.get("/api/vendors")).json()] == ["fireworks", "github"]


def test_no_page_hard_codes_the_name_of_an_api():
    for page in ("index.html", "answers.html", "app.html"):
        text = (ROOT / "web" / page).read_text()
        assert 'github: "GitHub API"' not in text and 'fireworks: "Fireworks AI"' not in text, page


def test_the_landing_reads_the_comparison_and_the_slow_check_from_the_statistics():
    text = (ROOT / "web" / "index.html").read_text()
    assert "st.baseline" in text and "st.slow_check" in text and 'id="vsBlock"' in text and 'id="slowBlock"' in text
