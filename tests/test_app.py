import asyncio, json, os, time

import httpx, pytest, pytest_asyncio

import app as proof_app
import engine, manage, plog, store
from engine import ModelError, PAUSED_MESSAGE


class FakeRace:
    """Stands in for the engine: no model, no sandbox. Class settings say how the race ends."""
    final = {"verdict": "YES", "t": 3.2, "ghost_t": 14.0, "evidence": "it worked", "code": "print(1)", "out": "ok",
             "lanes": [0, 1], "tally": {"yes": 2, "no": 0}}
    hold = None            # an asyncio.Event a race waits for before finishing
    started = 0

    def __init__(self, question, vendor, emit, race_id=None):
        self.q, self.emit, self.id = question, emit, race_id

    async def run(self):
        type(self).started += 1
        await self.emit({"type": "start", "t": 0, "question": self.q, "lanes": 6, "ghost_tps": 100})
        if type(self).hold is not None:
            await type(self).hold.wait()
        if self.final["verdict"] == "ERROR":
            await self.emit({"type": "error", "t": 0.1, "message": self.final["error"]})
        else:
            await self.emit({"type": "verdict", **self.final})
        return dict(self.final)


@pytest_asyncio.fixture(autouse=True)
async def _close_shared_client():
    yield
    await engine.close_client()  # the health check opens the shared client inside this test's loop


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    a = proof_app
    monkeypatch.setattr(a, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(a, "STATE_DIR", tmp_path)
    monkeypatch.setattr(a, "STATS_FILE", tmp_path / "stats.json")
    monkeypatch.setattr(a, "Race", FakeRace)
    monkeypatch.setattr(a, "PER_IP_HOUR", 8)
    monkeypatch.setattr(a, "DAILY_RACES", 60)
    monkeypatch.setattr(a, "MAX_WAITING", 10)
    monkeypatch.setattr(a, "TRUSTED_PROXY", {"127.0.0.1"})
    for d in (a.races, a.recent):
        d.clear()
    a.waiting.clear()
    a.pause.clear()
    a.daily.update({"day": a._today(), "count": 0})
    FakeRace.hold, FakeRace.started = None, 0
    FakeRace.final = {"verdict": "YES", "t": 3.2, "ghost_t": 14.0, "evidence": "it worked", "code": "print(1)",
                      "out": "ok", "lanes": [0, 1], "tally": {"yes": 2, "no": 0}}
    return a


def client(peer="127.0.0.1"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=proof_app.app, client=(peer, 5555)),
                             base_url="http://proof")


async def ask(c, q="Can I stream with the OpenAI SDK?", **headers):
    return await c.post("/api/race", json={"question": q}, headers=headers)


async def settle():
    for _ in range(200):
        if all(r["state"] == "done" for r in proof_app.races.values()):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("races did not finish")


# ---- paused mode

@pytest.mark.parametrize("status,body,account", [
    (401, "invalid api key", True), (402, "payment required", True),
    (403, "your plan does not include this model", True), (403, "forbidden path", False),
    (429, "You have exceeded your monthly quota", True), (429, "slow down, too many requests", False),
    (429, "insufficient credits", True), (500, "oops", False),
])
def test_which_model_errors_mean_the_account_is_the_problem(status, body, account):
    assert engine._model_error(status, None, body).account is account


async def test_account_error_stops_the_race_and_is_reported_as_paused():
    events = []

    async def emit(e):
        events.append(e)

    class Refused:
        async def stream(self, msgs, temperature, on_progress=None):
            raise ModelError("The model service refused our key or plan (HTTP 401)", 401, account=True)

    class Up:
        async def health(self):
            pass

        async def run(self, *a):
            raise AssertionError("nothing should run")

    final = await engine.Race("Can I stream with the OpenAI SDK?", "fireworks", emit, model=Refused(), sandbox=Up()).run()
    assert final["verdict"] == "ERROR" and final["paused"] is True and final["error"] == PAUSED_MESSAGE
    assert events[-1] == {"type": "error", "t": events[-1]["t"], "message": PAUSED_MESSAGE}
    assert not [e for e in events if e["type"] == "verdict"]


async def test_account_429_is_not_retried():
    calls = []

    class Refused:
        async def stream(self, msgs, temperature, on_progress=None):
            calls.append(1)
            raise ModelError("The model service allowance is used up (HTTP 429)", 429, 0.01, account=True)

    async def emit(e):
        pass

    class Up:
        async def health(self):
            pass

    await engine.Race("Can I stream with the OpenAI SDK?", "fireworks", emit, model=Refused(), sandbox=Up()).run()
    assert len(calls) == 1  # no retry, and the other runners never start


async def test_missing_key_is_an_account_error():
    with pytest.raises(ModelError) as e:
        await engine.FireworksModel(key="").stream([], 0)
    assert e.value.account


async def test_server_pauses_after_a_refused_race_and_says_so(fresh):
    FakeRace.final = {"verdict": "ERROR", "t": 0.1, "error": PAUSED_MESSAGE, "paused": True}
    async with client() as c:
        assert (await ask(c)).status_code == 200
        await settle()
        r = await ask(c)
        assert r.status_code == 503 and r.json()["detail"] == PAUSED_MESSAGE
        h = (await c.get("/api/health")).json()
        assert h["paused"] is True and h["status"] in ("paused", "down")
        assert FakeRace.started == 1  # the refused request never started a race


async def test_after_the_pause_one_race_may_test_the_service_again(fresh):
    proof_app.pause.set("test")
    proof_app.pause.retry_at = time.time() + 600
    async with client() as c:
        assert (await ask(c)).status_code == 503
        proof_app.pause.retry_at = time.time() - 1
        FakeRace.hold = asyncio.Event()
        assert (await ask(c, "Can I send an image and ask about it?")).status_code == 200
        assert (await ask(c, "Can I get embeddings for RAG, please?")).status_code == 503  # only one tester at a time
        FakeRace.hold.set()
        await settle()
        assert not proof_app.pause.active
        assert (await ask(c, "Can I get embeddings for RAG, please?")).status_code == 200


async def test_if_the_tester_race_fails_again_the_pause_stays(fresh):
    proof_app.pause.set("test")
    proof_app.pause.retry_at = time.time() - 1
    FakeRace.final = {"verdict": "ERROR", "t": 0.1, "error": PAUSED_MESSAGE, "paused": True}
    async with client() as c:
        assert (await ask(c)).status_code == 200
        await settle()
        assert proof_app.pause.active and proof_app.pause.retry_at > time.time()
        assert (await ask(c)).status_code == 503


def test_no_key_at_start_means_paused_for_good(monkeypatch):
    monkeypatch.delenv("FIREWORKS_API_KEY")
    p = proof_app.Pause()
    assert p.active and p.admit() == (False, False)


# ---- who is asking

async def test_spoofed_forwarding_headers_from_strangers_change_nothing(fresh):
    async with client("9.9.9.9") as c:
        for i in range(8):
            r = await ask(c, f"Can I stream number {i} with the SDK?", **{"X-Forwarded-For": f"1.1.1.{i}",
                                                                          "X-Real-IP": f"2.2.2.{i}"})
            assert r.status_code == 200
        r = await ask(c, "Can I stream the ninth time then?", **{"X-Real-IP": "3.3.3.3", "X-Forwarded-For": "4.4.4.4"})
        assert r.status_code == 429
    async with client("9.9.9.10") as c:  # another stranger has their own allowance
        assert (await ask(c)).status_code == 200


async def test_the_trusted_proxy_tells_who_the_visitor_is(fresh):
    async with client("127.0.0.1") as c:
        for i in range(8):
            assert (await ask(c, f"Can I stream number {i} with the SDK?", **{"X-Real-IP": "5.5.5.5"})).status_code == 200
        assert (await ask(c, **{"X-Real-IP": "5.5.5.5"})).status_code == 429
        assert (await ask(c, **{"X-Real-IP": "6.6.6.6"})).status_code == 200
        # a forwarded-for chain is never trusted, even from the proxy
        for i in range(9):
            r = await ask(c, f"Can I stream number {i} with the SDK?", **{"X-Real-IP": "7.7.7.7", "X-Forwarded-For": f"8.8.8.{i}"})
        assert r.status_code == 429


async def test_a_junk_real_ip_falls_back_to_the_peer_and_ipv6_counts_by_home(fresh):
    class Req:
        def __init__(self, peer, headers):
            self.client = type("C", (), {"host": peer})()
            self.headers = headers

    assert proof_app.client_ip(Req("127.0.0.1", {"x-real-ip": "not-an-ip"})) == "127.0.0.1"
    assert proof_app.client_ip(Req("127.0.0.1", {})) == "127.0.0.1"
    assert proof_app.client_ip(Req("8.8.8.8", {"x-real-ip": "1.2.3.4"})) == "8.8.8.8"
    a = proof_app.client_ip(Req("127.0.0.1", {"x-real-ip": "2001:db8:1:2:aaaa::1"}))
    b = proof_app.client_ip(Req("127.0.0.1", {"x-real-ip": "2001:db8:1:2:bbbb::9"}))
    assert a == b and a.endswith("/64")
    assert proof_app.client_ip(Req("127.0.0.1", {"x-real-ip": "::ffff:1.2.3.4"})) == "1.2.3.4"


# ---- daily cap and waiting cap

async def test_daily_cap_ends_live_races_with_a_plain_message(fresh, monkeypatch):
    monkeypatch.setattr(proof_app, "DAILY_RACES", 3)
    monkeypatch.setattr(proof_app, "PER_IP_HOUR", 100)
    async with client() as c:
        for i in range(3):
            assert (await ask(c, f"Can I stream number {i} with the SDK?")).status_code == 200
        r = await ask(c)
        assert r.status_code == 503 and "today" in r.json()["detail"]
        h = (await c.get("/api/health")).json()
        assert h["races_today"] == 3 and h["races_per_day"] == 3
    assert json.loads((proof_app.STATE_DIR / "daily-races.json").read_text())["count"] == 3


async def test_at_most_ten_races_wait_for_a_slot(fresh, monkeypatch):
    monkeypatch.setattr(proof_app, "PER_IP_HOUR", 100)
    monkeypatch.setattr(proof_app, "live", asyncio.Semaphore(1))
    FakeRace.hold = asyncio.Event()
    async with client() as c:
        codes = []
        for i in range(14):
            codes.append((await ask(c, f"Can I stream number {i} with the SDK?")).status_code)
            await asyncio.sleep(0.005)
        assert codes[:11] == [200] * 11 and codes[11:] == [503] * 3  # one running, ten waiting
        r = await ask(c)
        assert "busy" in r.json()["detail"]
        FakeRace.hold.set()
        await settle()


async def test_a_refused_race_does_not_use_up_the_visitors_hour(fresh, monkeypatch):
    monkeypatch.setattr(proof_app, "DAILY_RACES", 0)
    async with client() as c:
        for _ in range(12):
            assert (await ask(c)).status_code == 503
    assert not proof_app.recent["127.0.0.1"]


# ---- the two lists

def put(con, pid, q, origin="visitor", verdict="YES", created=None, secs=4.0, vendor="fireworks", hidden=0):
    con.execute("insert into proofs (id,vendor,question,verdict,seconds,ghost_seconds,evidence,code,output,lanes,created,origin,events,hidden)"
                " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, vendor, q, verdict, secs, 15.0, "ev", "code", "out", "[]", created or time.time(), origin,
                 json.dumps([{"type": "start", "t": 0}, {"type": "verdict", "t": secs, "verdict": verdict}]), hidden))


async def test_landing_and_answered_list_show_curated_races_only(fresh):
    with proof_app.db() as con:
        put(con, "cur1", "Can I stream with the OpenAI SDK and get usage?", origin="featured")
        put(con, "cur2", "Can I get embeddings for my pipeline today?", origin="bench", verdict="NO")
        put(con, "vis1", "Can I do something a visitor asked about today?")
    async with client() as c:
        ids = {r["id"] for r in (await c.get("/api/gallery")).json()}
        assert ids == {"cur1", "cur2"}
        assert {r["id"] for r in (await c.get("/api/gallery?list=visitor")).json()} == {"vis1"}
        assert {r["id"] for r in (await c.get("/api/featured")).json()} == {"cur1", "cur2"}
        assert (await c.get("/api/gallery?list=everything")).status_code == 422


async def test_visitor_list_drops_long_links_and_rude_words(fresh):
    long_q = "Can I stream " + "very " * 60 + "much?"
    with proof_app.db() as con:
        put(con, "ok1", "Can I stream with the OpenAI SDK please?")
        put(con, "long", long_q)
        put(con, "link1", "Can I read https://evil.example/x with the API?")
        put(con, "link2", "Does www.spam.net work for the models endpoint?")
        put(con, "link3", "Visit buy-pills.com and also can I stream things?")
        put(con, "rude", "Can I stream this you absolute shit API?")
        put(con, "spam", "Free crypto airdrop: can I stream the API now?")
        put(con, "ctl", "Can I stream\x07 with the OpenAI SDK please?")
    async with client() as c:
        assert [r["id"] for r in (await c.get("/api/gallery?list=visitor")).json()] == ["ok1"]
    assert store.visitor_ok("Can I bind a tool to ChatFireworks in LangChain?")
    assert store.visitor_ok("Does os.environ work in the sandbox, or client.chat.completions?")


async def test_hide_removes_a_race_everywhere_and_curate_promotes_one(fresh, capsys, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", proof_app.DB_PATH)
    with proof_app.db() as con:
        put(con, "a1", "Can I stream with the OpenAI SDK please?")
        put(con, "a2", "Can I get embeddings for my pipeline today?")
    async with client() as c:
        assert manage.main(["curate", "a1"]) == 0
        assert [r["id"] for r in (await c.get("/api/gallery")).json()] == ["a1"]
        assert manage.main(["hide", "a1"]) == 0
        assert (await c.get("/api/gallery")).json() == []
        assert (await c.get("/api/proof/a1")).status_code == 404
        assert (await c.get("/p/a1")).status_code == 404
        assert manage.main(["hide", "a2"]) == 0
        assert (await c.get("/api/gallery?list=visitor")).json() == []
        assert manage.main(["unhide", "a2"]) == 0
        assert [r["id"] for r in (await c.get("/api/gallery?list=visitor")).json()] == ["a2"]
    assert manage.main(["hide", "nope"]) == 1
    assert manage.main(["hide"]) == 2


async def test_gallery_limit_is_capped_at_200(fresh):
    with proof_app.db() as con:
        for i in range(230):
            put(con, f"r{i:03d}", f"Can I stream number {i} with the SDK?", origin="featured", created=1000 + i)
    async with client() as c:
        assert len((await c.get("/api/gallery?limit=9999")).json()) == 200
        assert len((await c.get("/api/gallery?limit=3")).json()) == 3
        assert len((await c.get("/api/gallery?limit=-5")).json()) == 1
        assert len((await c.get("/api/gallery")).json()) == 50
        assert len((await c.get("/api/gallery?limit=200&list=visitor")).json()) == 0


# ---- a race that is still running

async def test_a_running_race_can_be_opened_by_its_link_and_reattached(fresh):
    FakeRace.hold = asyncio.Event()
    async with client() as c:
        rid = (await ask(c, "Can I send an image and ask about it?")).json()["id"]
        await asyncio.sleep(0.05)
        p = (await c.get(f"/api/proof/{rid}")).json()
        assert p["live"] is True and p["question"].startswith("Can I send an image") and p["events"][0]["type"] == "start"
        page = await c.get(f"/p/{rid}")
        assert page.status_code == 200 and "<title>PROOF · Can I send an image" in page.text
        FakeRace.hold.set()
        await settle()
        p = (await c.get(f"/api/proof/{rid}")).json()
        assert p["verdict"] == "YES" and p["events"][-1]["type"] == "verdict"  # now from the database
        async with c.stream("GET", f"/api/race/{rid}/events") as s:
            body = (await s.aread()).decode()
        assert body.count("data:") >= 2 and '"type": "verdict"' in body


async def test_a_failed_race_is_not_stored_but_its_link_still_shows_what_happened(fresh):
    FakeRace.final = {"verdict": "ERROR", "t": 0.1, "error": PAUSED_MESSAGE, "paused": True}
    async with client() as c:
        rid = (await ask(c)).json()["id"]
        await settle()
        p = (await c.get(f"/api/proof/{rid}")).json()
        assert p["live"] is False and p["events"][-1]["type"] == "error"
        assert (await c.get("/api/gallery?list=visitor")).json() == []


async def test_the_race_table_stays_under_its_cap_with_400_races(fresh, monkeypatch):
    monkeypatch.setattr(proof_app, "PER_IP_HOUR", 10_000)
    monkeypatch.setattr(proof_app, "DAILY_RACES", 10_000)
    monkeypatch.setattr(proof_app, "MAX_WAITING", 10_000)
    monkeypatch.setattr(proof_app, "live", asyncio.Semaphore(50))
    async with client() as c:
        for i in range(400):
            assert (await ask(c, f"Can I stream number {i} with the SDK?")).status_code == 200
            if i % 50 == 49:
                await settle()
                assert len(proof_app.races) <= proof_app.MAX_KEPT
        await settle()
        proof_app._trim()
    assert len(proof_app.races) <= proof_app.MAX_KEPT == 300
    with proof_app.db() as con:
        assert con.execute("select count(*) from proofs").fetchone()[0] == 400  # evicted from memory, kept on disk


async def test_running_races_are_never_evicted(fresh, monkeypatch):
    monkeypatch.setattr(proof_app, "MAX_KEPT", 5)
    for i in range(8):
        proof_app.races[f"run{i}"] = {"state": "running", "events": [], "waiters": set()}
    for i in range(4):
        proof_app.races[f"done{i}"] = {"state": "done", "events": [], "waiters": set()}
    proof_app._trim()
    assert all(f"run{i}" in proof_app.races for i in range(8)) and not any(k.startswith("done") for k in proof_app.races)


# ---- pages, stats, logs

async def test_page_for_a_stored_race_has_its_own_title_description_and_tags(fresh):
    with proof_app.db() as con:
        put(con, "pg1", 'Can I stream "usage" <b>with</b> the SDK?', origin="featured", secs=3.84)
    async with client() as c:
        r = await c.get("/p/pg1")
        t = r.text
        assert r.status_code == 200 and t.count("<title>") == 1
        assert "<title>Proven in 3.8 s · Can I stream &quot;usage&quot; &lt;b&gt;with" in t
        assert 'property="og:title"' in t and 'property="og:description"' in t and 'name="description"' in t
        assert "<b>with</b>" not in t and 'name="twitter:card"' in t
        assert t.count('name="description"') == 1


async def test_a_not_on_this_key_race_is_shared_and_featured_with_its_own_wording(fresh):
    with proof_app.db() as con:
        put(con, "bk1", "Can I get text embeddings for my pipeline?", origin="bench", verdict="BLOCKED", secs=3.5)
    async with client() as c:
        t = (await c.get("/p/bk1")).text
        assert "<title>Not on this key in 3.5 s" in t
        assert "The API refused this key or plan. The feature may exist on other plans." in t
        assert [r["id"] for r in (await c.get("/api/featured")).json()] == ["bk1"]
        assert (await c.get("/api/gallery?list=curated")).json()[0]["verdict"] == "BLOCKED"


async def test_the_answer_key_page_lists_each_question_with_its_source_and_race(fresh, tmp_path, monkeypatch):
    key = tmp_path / "answers.json"
    key.write_text(json.dumps({"meaning": {"unclear": "no source settles it"}, "method": "read by hand", "answers": [
        {"id": "fw-1", "vendor": "fireworks", "question": "Can I stream with the OpenAI SDK?", "answer": "yes",
         "source": "https://example.org/doc", "note": "n", "also": []},
        {"id": "fw-2", "vendor": "fireworks", "question": "Can I embed?", "answer": "blocked", "source": "direct API call (logged)"}]}))
    calls = tmp_path / "calls"
    calls.mkdir()
    (calls / "fw-2-embed.txt").write_text("HTTP403")
    monkeypatch.setattr(proof_app, "ANSWERS_FILE", key)
    monkeypatch.setattr(proof_app, "HANDCALLS", calls)
    with proof_app.db() as con:
        put(con, "ans1", "Can I stream with the OpenAI SDK?", origin="bench")
    async with client() as c:
        d = (await c.get("/api/answers")).json()
        assert [a["answer"] for a in d["answers"]] == ["yes", "blocked"]
        assert d["answers"][0]["race"]["id"] == "ans1" and d["answers"][1]["race"] is None
        assert d["answers"][1]["logs"] == ["fw-2-embed.txt"]
        page = await c.get("/answers")
        assert page.status_code == 200 and "The answer key" in page.text
        assert (await c.get("/bench/handcalls/fw-2-embed.txt")).text == "HTTP403"
        assert (await c.get("/bench/handcalls/..%2Fanswers.json")).status_code == 404


async def test_the_real_answer_key_ships_with_no_keys_and_every_row_has_a_source():
    doc = json.loads(proof_app.ANSWERS_FILE.read_text())
    assert doc["answers"] and all(a["source"] and a["answer"] in ("yes", "no", "blocked", "unclear") for a in doc["answers"])
    text = proof_app.ANSWERS_FILE.read_text() + "".join(p.read_text() for p in proof_app.HANDCALLS.glob("*.txt"))
    import re
    assert not re.search(r"(fw_[A-Za-z0-9]{10}|ghp_|github_pat_|hf_[A-Za-z0-9]{10}|Bearer [A-Za-z0-9]{20})", text)


async def test_no_page_links_to_the_queue(fresh):
    async with client() as c:
        for path in ("/", "/app", "/answers"):
            assert 'href="/queue"' not in (await c.get(path)).text


async def test_unknown_pages_get_a_plain_404_card_and_api_errors_stay_json(fresh):
    async with client() as c:
        for path in ("/p/doesnotexist", "/nothing/here", "/index.php"):
            r = await c.get(path)
            assert r.status_code == 404 and "text/html" in r.headers["content-type"] and "Not found" in r.text
        r = await c.get("/api/proof/doesnotexist")
        assert r.status_code == 404 and r.json() == {"detail": "not found"}


async def test_stats_say_not_measured_until_a_scored_run_exists(fresh):
    async with client() as c:
        s = (await c.get("/api/stats")).json()
        assert s["measured"] is False and s["total"] is None and "re-run" in s["message"]
        (proof_app.STATE_DIR / "stats.json").write_text(json.dumps({"measured": True, "total": {"right": 3}}))
        assert (await c.get("/api/stats")).json()["total"] == {"right": 3}
        (proof_app.STATE_DIR / "stats.json").write_text("{broken")
        assert (await c.get("/api/stats")).json()["measured"] is False


async def test_health_flags_low_disk(fresh, monkeypatch):
    monkeypatch.setattr(proof_app.shutil, "disk_usage", lambda p: type("U", (), {"free": 500 << 20})())
    async with client() as c:
        h = (await c.get("/api/health")).json()
        assert h["disk_low"] is True and h["disk_free_gb"] == 0.5
    monkeypatch.setattr(proof_app.shutil, "disk_usage", lambda p: type("U", (), {"free": 5 << 30})())
    async with client() as c:
        assert (await c.get("/api/health")).json()["disk_low"] is False


def test_log_lines_are_json_and_never_carry_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(plog, "LOG_DIR", str(tmp_path))
    plog.log("race_start", race="abc", question="my key is ghp_" + "a" * 30, token="sk-" + "b" * 30)
    plog.log("relay_call", file="relay.log", vendor="github", status=200)
    line = json.loads((tmp_path / "proof.log").read_text().splitlines()[0])
    assert line["event"] == "race_start" and line["race"] == "abc" and "ghp_" not in str(line) and "sk-b" not in str(line)
    assert json.loads((tmp_path / "relay.log").read_text())["status"] == 200


def test_a_log_file_stops_growing_at_its_size_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(plog, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(plog, "MAX_BYTES", 300)
    for i in range(50):
        plog.log("x", i=i)
    assert (tmp_path / "proof.log").stat().st_size < 600


async def test_races_are_logged_without_code(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(plog, "LOG_DIR", str(tmp_path / "lg"))
    async with client() as c:
        await ask(c, "Can I stream with the OpenAI SDK?")
        await settle()
    lines = [json.loads(l) for l in (tmp_path / "lg" / "proof.log").read_text().splitlines()]
    kinds = [l["event"] for l in lines]
    assert "race_start" in kinds and "race_end" in kinds
    assert "print(1)" not in json.dumps(lines)
    assert [l for l in lines if l["event"] == "race_end"][0]["verdict"] == "YES"


async def test_the_hostile_test_files_named_on_the_page_are_served_as_text(fresh):
    async with client() as c:
        for name in ("run_all.py", "fork_bomb.py", "relay_calls.py", "injection_questions.py"):
            r = await c.get(f"/tests/hostile/{name}")
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain"), name
        for bad in ("../app.py", "..%2Fapp.py", "app.py", "conftest.py", "nothing.py", "fork_bomb.pyc"):
            assert (await c.get(f"/tests/hostile/{bad}")).status_code == 404, bad
    import re
    page = (proof_app.WEB / "index.html").read_text()
    for name in re.findall(r'/tests/hostile/([a-z0-9_]+\.py)', page):
        async with client() as c:
            assert (await c.get(f"/tests/hostile/{name}")).status_code == 200, name
