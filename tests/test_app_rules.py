import asyncio, json, time

import pytest
from starlette.requests import Request

import app as proof_app
import engine
from test_app import FakeRace, _close_shared_client, ask, client, fresh, put, settle  # noqa: F401  (the app fixtures)


def fake_request(peer="127.0.0.1", **headers):
    return Request({"type": "http", "method": "GET", "path": "/", "query_string": b"", "client": (peer, 1) if peer else None,
                    "headers": [(k.lower().replace("_", "-").encode(), v.encode()) for k, v in headers.items()]})


# ---- who is asking

def test_an_ipv4_address_is_used_as_it_is():
    assert proof_app._norm_ip("203.0.113.9") == "203.0.113.9"


def test_an_ipv4_mapped_ipv6_address_counts_as_the_ipv4_one():
    assert proof_app._norm_ip("::ffff:203.0.113.9") == "203.0.113.9"


def test_an_ipv6_address_counts_by_its_home_network_of_64_bits():
    assert proof_app._norm_ip("2001:db8:1:2:aaaa:bbbb:cccc:dddd") == proof_app._norm_ip("2001:db8:1:2::1") == "2001:db8:1:2::/64"


def test_text_that_is_not_an_address_has_no_normal_form():
    assert proof_app._norm_ip("not-an-ip") is None and proof_app._norm_ip("") is None and proof_app._norm_ip("1.2.3") is None


def test_the_trusted_proxy_may_name_the_visitor():
    assert proof_app.client_ip(fake_request("127.0.0.1", x_real_ip="198.51.100.4")) == "198.51.100.4"


def test_a_stranger_cannot_name_itself_with_the_real_ip_header():
    assert proof_app.client_ip(fake_request("192.0.2.77", x_real_ip="198.51.100.4")) == "192.0.2.77"


def test_a_request_with_no_peer_is_counted_under_a_question_mark():
    assert proof_app.client_ip(fake_request(None)) == "?"


def test_the_hour_count_forgets_races_started_over_an_hour_ago(fresh):
    now = time.time()
    proof_app.recent["1.1.1.1"].extend([now - 4000, now - 3700, now - 10])
    assert proof_app._hour_count("1.1.1.1") == 1


# ---- starting a race

async def test_a_question_of_seven_characters_is_refused_and_eight_is_accepted(fresh):
    async with client() as c:
        assert (await c.post("/api/race", json={"question": "a" * 7})).status_code == 422
        assert (await c.post("/api/race", json={"question": "a" * 8})).status_code == 200


async def test_a_question_of_400_characters_is_accepted_and_401_is_refused(fresh):
    async with client() as c:
        assert (await c.post("/api/race", json={"question": "q" * 400})).status_code == 200
        assert (await c.post("/api/race", json={"question": "q" * 401})).status_code == 422


async def test_a_source_over_300_characters_is_refused(fresh):
    async with client() as c:
        assert (await c.post("/api/race", json={"question": "Can I stream it?", "source": "s" * 301})).status_code == 422


async def test_an_unknown_vendor_is_refused_and_the_default_is_fireworks(fresh):
    async with client() as c:
        assert (await c.post("/api/race", json={"question": "Can I stream it?", "vendor": "nope"})).status_code == 400
        rid = (await ask(c)).json()["id"]
        await settle()
        assert proof_app.races[rid]["vendor"] == "fireworks"


async def test_a_started_race_gets_a_twelve_character_id(fresh):
    async with client() as c:
        rid = (await ask(c)).json()["id"]
    assert len(rid) == 12 and all(ch in "0123456789abcdef" for ch in rid)


async def test_asking_with_a_get_is_not_allowed(fresh):
    async with client() as c:
        assert (await c.get("/api/race")).status_code == 405


async def test_two_visitors_have_separate_hourly_counts(fresh, monkeypatch):
    monkeypatch.setattr(proof_app, "PER_IP_HOUR", 1)
    async with client() as c:
        assert (await ask(c, **{"x-real-ip": "198.51.100.1"})).status_code == 200
        assert (await ask(c, **{"x-real-ip": "198.51.100.1"})).status_code == 429
        assert (await ask(c, **{"x-real-ip": "198.51.100.2"})).status_code == 200


async def test_the_hourly_refusal_says_to_browse_the_answered_questions(fresh, monkeypatch):
    monkeypatch.setattr(proof_app, "PER_IP_HOUR", 0)
    async with client() as c:
        r = await ask(c)
    assert r.status_code == 429 and "answered questions" in r.json()["detail"]


async def test_the_events_of_an_unknown_race_are_a_404(fresh):
    async with client() as c:
        assert (await c.get("/api/race/nope/events")).status_code == 404


async def test_a_finished_race_streams_every_event_and_ends(fresh):
    async with client() as c:
        rid = (await ask(c)).json()["id"]
        await settle()
        async with c.stream("GET", f"/api/race/{rid}/events") as s:
            body = (await s.aread()).decode()
    events = [json.loads(l[5:]) for l in body.splitlines() if l.startswith("data:")]
    assert [e["type"] for e in events] == ["start", "verdict"] and "code_public" in events[-1]


# ---- reading stored races

async def test_a_stored_race_comes_with_its_public_code_lanes_and_history(fresh):
    with proof_app.db() as con:
        put(con, "st1", "Can I stream the reply?", origin="bench")
    async with client() as c:
        p = (await c.get("/api/proof/st1")).json()
    assert p["code_public"] == "code" and p["lanes"] == [] and p["history"] == [] and p["events"][-1]["verdict"] == "YES"


async def test_a_hidden_race_is_a_404_on_the_api_and_on_its_page(fresh):
    with proof_app.db() as con:
        put(con, "hid", "Can I stream the reply?", hidden=1)
    async with client() as c:
        assert (await c.get("/api/proof/hid")).status_code == 404 and (await c.get("/p/hid")).status_code == 404


async def test_the_gallery_refuses_a_list_name_it_does_not_know(fresh):
    async with client() as c:
        assert (await c.get("/api/gallery?list=everything")).status_code == 422


async def test_the_gallery_defaults_to_the_curated_list_and_can_filter_by_api(fresh):
    with proof_app.db() as con:
        put(con, "g1", "Can I diff the pull?", origin="bench", vendor="github")
        put(con, "g2", "Can I embed the text?", origin="bench", vendor="fireworks")
        put(con, "g3", "Can I stream the reply?", origin="visitor")
    async with client() as c:
        assert {r["id"] for r in (await c.get("/api/gallery")).json()} == {"g1", "g2"}
        assert [r["id"] for r in (await c.get("/api/gallery?vendor=github")).json()] == ["g1"]


async def test_the_landing_replay_takes_the_newest_chosen_race_of_each_verdict_within_12_seconds(fresh):
    with proof_app.db() as con:
        put(con, "y-old", "Can I do A today?", origin="bench", verdict="YES", created=1, secs=3)
        put(con, "y-new", "Can I do B today?", origin="bench", verdict="YES", created=2, secs=4)
        put(con, "n-slow", "Can I do C today?", origin="bench", verdict="NO", created=3, secs=13)
        put(con, "b-ok", "Can I do D today?", origin="featured", verdict="BLOCKED", created=4, secs=12)
        put(con, "u", "Can I do E today?", origin="bench", verdict="UNSURE", created=5, secs=2)
    async with client() as c:
        got = (await c.get("/api/featured")).json()
    assert [p["id"] for p in got] == ["y-new", "b-ok"]


async def test_the_landing_replay_never_shows_a_visitor_or_hidden_race(fresh):
    with proof_app.db() as con:
        put(con, "v", "Can I do A today?", origin="visitor", verdict="YES")
        put(con, "h", "Can I do B today?", origin="bench", verdict="YES", hidden=1)
    async with client() as c:
        assert (await c.get("/api/featured")).json() == []


# ---- the page for one race

def share(**over):
    return proof_app._share_text({"question": "Can I stream the reply?", "verdict": "YES", "seconds": 3.14159, "evidence": "ok", **over})


def test_each_verdict_has_its_own_plain_words_in_the_share_title():
    assert share()[0] == "Proven in 3.1 s · Can I stream the reply?"
    assert share(verdict="NO")[0].startswith("Not supported in")
    assert share(verdict="BLOCKED")[0].startswith("Not on this key in")
    assert share(verdict="UNSURE")[0].startswith("No verdict in")


def test_a_blocked_race_adds_the_note_that_the_feature_may_exist_elsewhere():
    assert "may exist on other plans" in share(verdict="BLOCKED")[1] and "may exist" not in share()[1]


def test_a_race_with_no_seconds_leaves_the_time_out():
    assert share(seconds=None)[0] == "Proven · Can I stream the reply?"


def test_a_long_question_is_cut_with_three_dots_in_the_title_but_not_in_the_description():
    q = "Can I " + "stream " * 30 + "now?"
    title, desc = share(question=q)
    assert title.endswith("...") and len(title.split(" · ", 1)[1]) <= 90 and q in desc


def test_the_evidence_in_the_description_is_cut_at_160_characters():
    assert "e" * 160 in share(evidence="e" * 400)[1] and "e" * 161 not in share(evidence="e" * 400)[1]


def test_a_running_race_with_no_verdict_yet_has_a_plain_title():
    assert proof_app._share_text({"question": "Can I stream?", "verdict": None}) == ("PROOF · Can I stream?", "A live PROOF race: Can I stream?")


async def test_quotes_and_tags_in_a_question_cannot_break_out_of_the_page_tags(fresh):
    with proof_app.db() as con:
        put(con, "xss", 'Can I "><script>alert(1)</script> stream?', origin="bench")
    async with client() as c:
        text = (await c.get("/p/xss")).text
    assert "<script>alert(1)</script>" not in text.split("</head>")[0] and "&quot;&gt;&lt;script&gt;" in text


async def test_a_proof_page_has_the_open_graph_tags(fresh):
    with proof_app.db() as con:
        put(con, "og1", "Can I stream the reply?", origin="bench")
    async with client() as c:
        text = (await c.get("/p/og1")).text
    assert 'property="og:title" content="Proven in 4.0 s · Can I stream the reply?"' in text and 'name="twitter:card"' in text


# ---- files the pages link to

async def test_a_hand_call_log_is_served_only_for_a_plain_name_that_exists(fresh, tmp_path, monkeypatch):
    (tmp_path / "fw-1-a.txt").write_text("HTTP 200")
    monkeypatch.setattr(proof_app, "HANDCALLS", tmp_path)
    async with client() as c:
        assert (await c.get("/bench/handcalls/fw-1-a.txt")).text == "HTTP 200"
        assert (await c.get("/bench/handcalls/missing.txt")).status_code == 404
        assert (await c.get("/bench/handcalls/fw-1-a.json")).status_code == 404
        assert (await c.get("/bench/handcalls/fw%201.txt")).status_code == 404


async def test_a_hostile_test_script_is_served_as_text_and_other_names_are_not(fresh):
    async with client() as c:
        r = await c.get("/tests/hostile/fork_bomb.py")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
        assert (await c.get("/tests/hostile/Fork_Bomb.py")).status_code == 404
        assert (await c.get("/tests/hostile/run_all.txt")).status_code == 404
        assert (await c.get("/tests/hostile/nothing.py")).status_code == 404


async def test_a_missing_static_file_is_a_json_404(fresh):
    async with client() as c:
        r = await c.get("/static/nothing.css")
    assert r.status_code == 404 and "detail" in r.json()


async def test_the_four_pages_are_html(fresh):
    async with client() as c:
        for path in ("/", "/app", "/answers", "/queue"):
            r = await c.get(path)
            assert r.status_code == 200 and "text/html" in r.headers["content-type"] and "<title>PROOF" in r.text, path


async def test_the_vendor_list_carries_each_apis_example_questions(fresh):
    async with client() as c:
        v = {x["id"]: x for x in (await c.get("/api/vendors")).json()}
    assert v["github"]["name"] == "GitHub API" and len(v["github"]["examples"]) >= 2


# ---- the statistics file

async def test_a_damaged_statistics_file_reads_as_not_measured(fresh):
    proof_app.STATS_FILE.write_text("{broken")
    async with client() as c:
        assert (await c.get("/api/stats")).json()["measured"] is False


async def test_a_statistics_file_that_says_not_measured_is_served_as_not_measured(fresh):
    proof_app.STATS_FILE.write_text(json.dumps({"measured": False, "total": {"right": 3}}))
    async with client() as c:
        assert (await c.get("/api/stats")).json()["total"] is None


async def test_a_statistics_file_that_is_a_list_is_ignored(fresh):
    proof_app.STATS_FILE.write_text("[1, 2]")
    async with client() as c:
        assert (await c.get("/api/stats")).json()["measured"] is False


# ---- the pause

def test_a_pause_with_no_key_never_lets_a_race_through(monkeypatch):
    monkeypatch.delenv("FIREWORKS_API_KEY")
    p = proof_app.Pause()
    assert p.active and p.retry_at == float("inf") and p.admit() == (False, False)


def test_a_pause_lets_one_race_test_the_service_after_the_cool_down(fresh):
    p = proof_app.Pause()
    p.set("refused")
    assert p.admit() == (False, False)
    p.retry_at = time.time() - 1
    assert p.admit() == (True, True) and p.admit() == (False, False)


def test_clearing_a_pause_lets_every_race_through_again(fresh):
    p = proof_app.Pause()
    p.set("refused")
    p.clear()
    assert not p.active and p.admit() == (True, False)


def test_setting_a_pause_twice_keeps_the_time_it_began(fresh):
    p = proof_app.Pause()
    p.set("first")
    began = p.since
    p.set("second")
    assert p.since == began and p.reason == "second"


async def Sandbox_down(self):
    raise engine.SandboxUnavailable("The code runner is restarting. Try again in a minute.")


async def test_the_health_check_is_down_when_the_code_runner_does_not_answer(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(proof_app.Sandbox, "check_runner", Sandbox_down)
    monkeypatch.setattr(engine, "RELAY_HEALTH", "http://127.0.0.1:1/_health")
    async with client() as c:
        h = (await c.get("/api/health")).json()
    assert h["ok"] is False and h["status"] == "down" and h["sandbox"] is False and h["races_per_day"] == proof_app.DAILY_RACES
