import datetime as dt
import importlib.util, json, sys
from pathlib import Path

import httpx

import app as proof_app
from test_app import _close_shared_client, client, fresh, put  # noqa: F401  (the app fixtures)

ROOT = Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


waits = load("issue_waits")


# ---- the saved file and the figures

def test_the_saved_file_gives_the_expected_figures():
    doc = json.loads((ROOT / "bench" / "issue_waits.json").read_text())
    answers = json.loads((ROOT / "bench" / "answers.json").read_text())
    f = waits.figures(doc, answers)
    assert (f["questions"], f["over_week"], f["over_day"], f["no_reply"]) == (58, 27, 33, 17)
    assert f["collected"] == "2026-12-19"


def test_the_command_prints_the_figures_from_the_saved_file(capsys):
    assert waits.main([]) == 0
    out = capsys.readouterr().out
    assert "58 GitHub issues" in out and "27 waited over a week" in out
    assert "33 waited over 24 hours" in out and "17 have no reply" in out


def test_pull_requests_are_skipped_and_each_issue_counts_once():
    answers = {"answers": [
        {"id": "a", "question_origin": "https://github.com/o/r/issues/1"},
        {"id": "b", "question_origin": "https://github.com/o/r/issues/1"},
        {"id": "c", "question_origin": "https://github.com/o/r/issues/2"},
        {"id": "d", "question_origin": "https://github.com/o/r/discussions/3"},
    ]}
    doc = {"collected": "2026-01-02", "issues": [
        {"ref": "o/r#1", "pr": False, "first_h": 200.0},
        {"ref": "o/r#1", "pr": False, "first_h": 1.0},
        {"ref": "o/r#2", "pr": True, "first_h": None},
        {"ref": "o/r#9", "pr": False, "first_h": None},   # not in the answer key
    ]}
    assert waits.figures(doc, answers) == {"questions": 1, "over_week": 1, "over_day": 1, "no_reply": 0,
                                           "collected": "2026-01-02"}


def test_a_reply_within_a_day_counts_for_neither_wait():
    answers = {"answers": [{"id": "a", "question_origin": "https://github.com/o/r/issues/1"}]}
    doc = {"collected": "x", "issues": [{"ref": "o/r#1", "pr": False, "first_h": 2.0}]}
    f = waits.figures(doc, answers)
    assert (f["over_week"], f["over_day"], f["no_reply"]) == (0, 0, 0)


def test_fetch_asks_github_and_skips_bots_and_the_authors_own_comments():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if req.url.path.endswith("/comments"):
            return httpx.Response(200, json=[
                {"user": {"login": "author", "type": "User"}, "created_at": "2026-01-01T01:00:00Z"},
                {"user": {"login": "dependabot[bot]", "type": "Bot"}, "created_at": "2026-01-01T02:00:00Z"},
                {"user": {"login": "helper", "type": "User"}, "created_at": "2026-01-01T13:00:00Z"},
            ])
        return httpx.Response(200, json={"title": "T", "created_at": "2026-01-01T00:00:00Z", "state": "closed",
                                         "user": {"login": "author"}})

    c = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    doc = waits.fetch({"o/r#1": "a"}, "tok", client=c, now=dt.datetime(2026, 1, 3, tzinfo=dt.timezone.utc))
    assert doc["collected"] == "2026-01-03"
    r = doc["issues"][0]
    assert (r["ref"], r["id"], r["first_h"], r["state"], r["pr"]) == ("o/r#1", "a", 13.0, "closed", False)
    assert any("/repos/o/r/issues/1/comments" in u for u in seen)


def test_fetch_skips_comments_for_a_pull_request():
    def handler(req):
        assert not req.url.path.endswith("/comments")
        return httpx.Response(200, json={"title": "T", "created_at": "2026-01-01T00:00:00Z", "state": "closed",
                                         "user": {"login": "author"}, "pull_request": {}})

    c = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    r = waits.fetch({"o/r#2": "a"}, "tok", client=c)["issues"][0]
    assert r["pr"] is True and r["first_h"] is None


def test_fetch_without_a_token_stops_and_says_why(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert waits.main(["--fetch", "--waits", str(tmp_path / "w.json")]) == 2
    assert "GITHUB_TOKEN" in capsys.readouterr().err


# ---- the API and the landing page


async def test_the_waits_api_serves_the_saved_figures_and_collection_date(fresh):
    async with client() as c:
        d = (await c.get("/api/waits")).json()
    assert d == {"questions": 58, "over_week": 27, "over_day": 33, "no_reply": 17, "collected": "2026-12-19"}


async def test_the_waits_api_has_nothing_when_the_file_is_missing(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(proof_app, "WAITS_FILE", tmp_path / "missing.json")
    async with client() as c:
        d = (await c.get("/api/waits")).json()
    assert d["questions"] is None and d["collected"] is None
