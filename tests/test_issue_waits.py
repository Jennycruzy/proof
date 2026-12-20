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
    assert (f["questions"], f["over_week"], f["over_day"], f["no_reply"]) == (66, 29, 37, 19)
    assert f["collected"] == "2026-12-20"


def test_the_command_prints_the_figures_from_the_saved_file(capsys):
    assert waits.main([]) == 0
    out = capsys.readouterr().out
    assert "66 GitHub issues" in out and "29 waited over a week" in out
    assert "37 waited over 24 hours" in out and "19 have no reply" in out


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
    assert d == {"questions": 66, "over_week": 29, "over_day": 37, "no_reply": 19, "collected": "2026-12-20"}


async def test_the_waits_api_has_nothing_when_the_file_is_missing(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(proof_app, "WAITS_FILE", tmp_path / "missing.json")
    async with client() as c:
        d = (await c.get("/api/waits")).json()
    assert d["questions"] is None and d["collected"] is None


def test_the_landing_asks_for_the_waiting_times_and_hides_the_line_when_missing():
    text = (ROOT / "web" / "index.html").read_text()
    assert "Before you build on an API" in text and '<span class="hl">find out if it can.</span>' in text
    assert "Ask in plain words. Six runners write real code and run it on the live API at the same time." in text
    assert "you get code that already ran, or a clear no and what was tried. Usually in about five seconds." in text
    assert 'id="waitsLine"' in text and "/api/waits" in text and "/api/stats" in text
    assert "waited over a week or never got a reply" in text and "PROOF's typical answer" in text
    assert 'href="#how-counted"' in text and 'id="how-counted"' in text
    assert "a reply means the first comment by another person" in text
    assert "some issues were closed without one, possibly by a fix" in text
    assert "not an average for all developers" in text


def test_the_comparison_and_slow_runner_live_in_a_closed_more_checks_details():
    text = (ROOT / "web" / "index.html").read_text()
    assert '<details class="more" id="moreChecks">' in text and "<summary>More checks</summary>" in text
    assert 'id="moreChecks" open' not in text


async def test_the_five_second_claim_matches_the_statistics_and_stops_above_six(fresh):
    async with client() as c:
        assert "Usually in about five seconds." in (await c.get("/")).text
        proof_app.STATS_FILE.write_text(json.dumps({"measured": True, "total": {"median_seconds": 4.78}}))
        assert "Usually in about five seconds." in (await c.get("/")).text
        proof_app.STATS_FILE.write_text(json.dumps({"measured": True, "total": {"median_seconds": 6.1}}))
        page = (await c.get("/")).text
        assert "Usually in about five seconds." not in page and "Usually in about 6 seconds." in page
        proof_app.STATS_FILE.write_text(json.dumps({"measured": True, "total": {"median_seconds": 8.4}}))
        page = (await c.get("/")).text
        assert "Usually in about five seconds." not in page and "Usually in about 8 seconds." in page


def test_the_scored_median_in_the_readme_is_still_within_the_five_second_claim():
    row = next(l for l in (ROOT / "README.md").read_text().splitlines() if l.startswith("| all |"))
    assert float(row.split("|")[-4]) <= 6


async def test_the_landing_prefers_a_featured_race_where_most_runners_succeeded_first_time(fresh):
    def ev(wins):
        out = [{"type": "start", "t": 0, "lanes": 6}]
        for lane in range(wins):
            out.append({"type": "run_done", "lane": lane, "attempt": 0, "verdict": "YES"})
        out.append({"type": "verdict", "t": 3, "verdict": "YES"})
        return json.dumps(out)

    with proof_app.db() as con:
        put(con, "newer", "Can I do A today?", origin="bench", verdict="YES", created=20, secs=4)
        con.execute("update proofs set events=? where id='newer'", (ev(1),))
        put(con, "first", "Can I do B today?", origin="bench", verdict="YES", created=10, secs=4)
        con.execute("update proofs set events=? where id='first'", (ev(5),))
    async with client() as c:
        got = (await c.get("/api/featured")).json()
    assert [p["id"] for p in got] == ["first"]


def test_the_navigation_stays_on_one_line_at_390_pixels():
    css = (ROOT / "web" / "proof.css").read_text()
    i = css.index("@media (max-width:410px){")
    block = css[i:css.index("\n}", i)]
    assert ".nav .wrap" in block and ".brand" in block and ".nav .links" in block
