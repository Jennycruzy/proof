import importlib.util, json, sys
from pathlib import Path

import httpx, pytest

import issuequeue, store, vendorfiles
from test_app import client, fresh  # noqa: F401  (the app fixtures)

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("collect_issues", ROOT / "scripts" / "collect_issues.py")
collect = importlib.util.module_from_spec(spec)
sys.modules["collect_issues"] = collect
spec.loader.exec_module(collect)


def issue(repo, n, title="Tool calls fail with fireworks", body="body", labels=("bug",), pr=False):
    d = {"number": n, "title": title, "html_url": f"https://github.com/{repo}/issues/{n}", "body": body,
         "created_at": "2026-12-10T10:00:00Z", "labels": [{"name": x} for x in labels],
         "repository_url": f"https://api.github.com/repos/{repo}"}
    if pr:
        d["pull_request"] = {}
    return d


class FakeGitHub:
    """Stands in for the relay: answers searches from a table keyed by the repo or org in the query."""

    def __init__(self, table, etag="W/1"):
        self.table, self.etag, self.requests, self.keys = table, etag, [], []

    def __call__(self, request):
        self.requests.append(request)
        self.keys.append(request.headers["authorization"])
        if request.headers.get("if-none-match") == self.etag:
            return httpx.Response(304)
        q = request.url.params["q"]
        scope = next(w.split(":", 1)[1] for w in q.split() if w.startswith(("repo:", "org:")))
        items = self.table.get(scope, [])
        page = int(request.url.params["page"])
        chunk = items[(page - 1) * 100:page * 100]
        return httpx.Response(200, json={"total_count": len(items), "items": chunk}, headers={"etag": self.etag})


@pytest.fixture
def con(tmp_path):
    c = store.connect(str(tmp_path / "q.db"))
    yield c
    c.close()


def gh_for(con, fake, **kw):
    registered = []
    g = collect.GitHub(con, transport=httpx.MockTransport(fake), admin=registered.append, pause=0, **kw)
    g.registered = registered
    return g


VENDOR = {"issue_terms": ["fireworks"], "issue_repos": ["a/one", "b/two"], "issue_own_repos": ["fw/*"]}


def test_queries_name_each_repository_and_the_terms():
    q = dict(collect.queries(VENDOR, "2026-11-18"))
    assert q["a/one"] == "(fireworks) repo:a/one in:title,body is:issue is:open created:>=2026-11-18"
    assert q["fw/*"] == "org:fw in:title,body is:issue is:open created:>=2026-11-18"          # own repositories: no word needed
    multi = collect.queries({"issue_terms": ["github api", "graphql"], "issue_repos": ["x/y"], "issue_own_repos": []}, "d")
    assert '("github api" OR graphql) repo:x/y in:title,body' in multi[0][1]


def test_issues_are_stored_with_a_capped_excerpt_and_pull_requests_are_left_out(con):
    fake = FakeGitHub({"a/one": [issue("a/one", 1, body="x" * 5000, labels=("bug", "tools")), issue("a/one", 2, pr=True)],
                       "fw": [issue("fw/sdk", 7), issue("other/not-ours", 8)]})
    report, stop = collect.collect(con, gh_for(con, fake), {"fireworks": VENDOR}, now=1.8e9)
    assert stop is None
    rows = con.execute("select * from queue_items order by repo, number").fetchall()
    assert [(r["repo"], r["number"]) for r in rows] == [("a/one", 1), ("fw/sdk", 7)]
    assert len(rows[0]["body"]) == 2000 and json.loads(rows[0]["labels"]) == ["bug", "tools"]
    assert rows[0]["status"] == "new" and rows[0]["vendor"] == "fireworks" and rows[0]["url"].endswith("/a/one/issues/1")
    assert report["fireworks"]["a/one"]["fetched"] == 1 and report["fireworks"]["a/one"]["new"] == 1


def test_a_wildcard_with_a_suffix_keeps_only_matching_repositories(con):
    vendor = {"issue_terms": ["x"], "issue_repos": [], "issue_own_repos": ["octo/*.js"]}
    fake = FakeGitHub({"octo": [issue("octo/core.js", 1), issue("octo/octokit.rb", 2), issue("octo/rest.js", 3)]})
    collect.collect(con, gh_for(con, fake), {"github": vendor})
    assert [r["repo"] for r in con.execute("select repo from queue_items order by repo")] == ["octo/core.js", "octo/rest.js"]


def test_the_call_limit_is_never_passed_and_run_keys_are_renewed_every_twenty_calls(con):
    many = {f"r/{i}": [issue(f"r/{i}", 1)] for i in range(80)}
    vendor = {"issue_terms": ["x"], "issue_repos": list(many), "issue_own_repos": []}
    fake = FakeGitHub(many)
    g = gh_for(con, fake)
    report, stop = collect.collect(con, g, {"v": vendor})
    assert g.calls == 60 and len(fake.requests) == 60 and stop == "call limit reached"
    assert len(g.registered) == 3 and len(set(fake.keys)) == 3          # 60 calls = three run keys of 20
    assert con.execute("select count(*) from queue_items").fetchone()[0] == 60
    assert collect.GitHub(con, max_calls=500, transport=httpx.MockTransport(fake), admin=lambda k: None).max_calls == 60


def test_a_second_run_sends_the_saved_etag_and_adds_no_duplicates(con):
    fake = FakeGitHub({"a/one": [issue("a/one", 1)]})
    collect.collect(con, gh_for(con, fake), {"v": {**VENDOR, "issue_repos": ["a/one"], "issue_own_repos": []}})
    g2 = gh_for(con, fake)
    report, _ = collect.collect(con, g2, {"v": {**VENDOR, "issue_repos": ["a/one"], "issue_own_repos": []}})
    assert fake.requests[-1].headers["if-none-match"] == "W/1"
    assert g2.cached == 1 and report["v"]["a/one"]["seen"] == 1 and report["v"]["a/one"]["new"] == 0
    assert con.execute("select count(*) from queue_items").fetchone()[0] == 1


def test_a_refused_search_stops_the_run_with_a_reason(con):
    def refuse(request):
        return httpx.Response(403, json={"error": "[proof-relay] nope"})
    report, stop = collect.collect(con, gh_for(con, refuse), {"v": VENDOR})
    assert stop.startswith("search refused (403") and con.execute("select count(*) from queue_items").fetchone()[0] == 0


def test_a_seen_issue_keeps_its_status_but_takes_the_new_title(con):
    issuequeue.upsert(con, "v", issue("a/one", 1, title="old"))
    con.execute("update queue_items set status='skipped'")
    assert issuequeue.upsert(con, "v", issue("a/one", 1, title="new")) == "seen"
    r = con.execute("select title,status from queue_items").fetchone()
    assert (r["title"], r["status"]) == ("new", "skipped")


def test_the_question_hook_has_no_real_version_yet_and_a_fake_one_drives_the_statuses(con):
    for n in (1, 2, 3):
        issuequeue.upsert(con, "v", issue("a/one", n, title=f"issue {n}"))
    with pytest.raises(NotImplementedError):
        issuequeue.extract_new(con)
    fake = lambda it: f"Can it do {it['number']}?" if it["number"] != 2 else None
    assert issuequeue.extract_new(con, fake) == (2, 1)
    got = {r["number"]: (r["status"], r["question"]) for r in con.execute("select * from queue_items")}
    assert got == {1: ("question", "Can it do 1?"), 2: ("skipped", None), 3: ("question", "Can it do 3?")}


def stored_race(con, rid, verdict="YES", hidden=0):
    con.execute("insert into proofs (id,vendor,question,verdict,seconds,created,origin,hidden) values (?,?,?,?,?,?,?,?)",
                (rid, "fireworks", "Can it?", verdict, 3.1, 1.0, "queue", hidden))
    con.commit()


async def test_queue_api_and_page_say_it_fills_overnight_until_a_real_race_exists(fresh):
    async with client() as c:
        d = (await c.get("/api/queue")).json()
        assert d == {"items": [], "flips": [], "message": "Queue fills overnight", "linked": False}
        assert (await c.get("/queue")).status_code == 200
    with store.connect(fresh.DB_PATH) as con:       # collected and even given a question, but not raced: still hidden
        issuequeue.upsert(con, "fireworks", issue("a/one", 1))
        issuequeue.extract_new(con, lambda it: "Can it do 1?")
    async with client() as c:
        assert (await c.get("/api/queue")).json()["items"] == []


async def test_queue_lists_raced_issues_and_hides_hidden_races(fresh):
    con = store.connect(fresh.DB_PATH)
    for n, (rid, verdict, hidden) in enumerate([("r1", "YES", 0), ("r2", "NO", 0), ("r3", "YES", 1)], 1):
        issuequeue.upsert(con, "fireworks", issue("a/one", n))
        issuequeue.extract_new(con, lambda it: f"Can it do {it['number']}?", limit=1)
        stored_race(con, rid, verdict, hidden)
        issuequeue.mark_raced(con, n, rid)
    con.commit()
    async with client() as c:
        d = (await c.get("/api/queue")).json()
    assert d["message"] is None and {i["race_id"]: i["verdict"] for i in d["items"]} == {"r1": "YES", "r2": "NO"}
    assert d["items"][0]["question"].startswith("Can it do") and d["items"][0]["url"].startswith("https://github.com/")


def test_no_page_links_to_the_queue_by_itself():
    """Only the shared navigation script may name the queue, and it adds the link only when the server says so."""
    for f in (ROOT / "web").iterdir():
        if f.name not in ("queue.html", "nav.js") and f.suffix in (".html", ".js", ".css"):
            assert "/queue" not in f.read_text(), f.name
    nav = (ROOT / "web" / "nav.js").read_text()
    assert "if (!d || !d.linked) return;" in nav


def test_a_repository_that_cannot_be_searched_is_noted_and_the_run_goes_on(con):
    def fake(request):
        if "repo:bad/one" in request.url.params["q"]:
            return httpx.Response(422, json={"message": "Validation Failed"})
        return httpx.Response(200, json={"total_count": 1, "items": [issue("good/two", 1)]})
    vendor = {"issue_terms": ["x"], "issue_repos": ["bad/one", "good/two"], "issue_own_repos": []}
    report, stop = collect.collect(con, gh_for(con, fake), {"v": vendor})
    assert stop is None and report["v"]["bad/one"]["note"] == "cannot be searched" and report["v"]["good/two"]["new"] == 1
