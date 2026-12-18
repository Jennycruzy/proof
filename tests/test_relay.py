import httpx, pytest

import relay

KEY = "pr_testkey"


def make(handler):
    """Point the relay at a fake upstream and give it a registered run key."""
    relay.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    relay.store = relay.Store()
    relay.store.register(KEY, "race-1", 30)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=relay.app), base_url="http://relay")


def reply(status=200, body=b'{"ok": true}', headers=None):
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))


def ok_upstream(request):
    seen.append(request)
    return reply()


seen = []


def hdr(key=KEY):
    return {"Authorization": "Bearer " + key} if key else {}


async def test_account_paths_are_refused():
    seen.clear()
    c = make(ok_upstream)
    for path in ("/fireworks/v1/accounts/x/apiKeys", "/fireworks/inference/v1/../../v1/accounts/x",
                 "/fireworks/inference/v1/chat/completions/extra", "/fireworks/inference/v1//chat/completions"):
        r = await c.post(path, headers=hdr(), json={})
        assert r.status_code == 403, path
        assert "error" in r.json()
    assert not seen


async def test_fireworks_allowed_paths_get_our_key_not_the_run_key():
    seen.clear()
    c = make(ok_upstream)
    r = await c.post("/fireworks/inference/v1/chat/completions", headers=hdr(), json={"model": "auto"})
    assert r.status_code == 200
    assert seen[0].headers["authorization"] == "Bearer test-fireworks"
    assert str(seen[0].url) == "https://api.fireworks.ai/inference/v1/chat/completions"
    r = await c.get("/fireworks/inference/v1/models", headers=hdr())
    assert r.status_code == 200
    r = await c.get("/fireworks/inference/v1/chat/completions", headers=hdr())
    assert r.status_code == 403


async def test_anthropic_style_header_is_accepted():
    c = make(ok_upstream)
    r = await c.post("/fireworks/inference/v1/messages", headers={"x-api-key": KEY}, json={})
    assert r.status_code == 200


async def test_github_reads_only():
    c = make(ok_upstream)
    assert (await c.get("/github/repos/cli/cli", headers=hdr())).status_code == 200
    assert (await c.post("/github/repos/cli/cli/issues", headers=hdr(), json={})).status_code == 403
    assert (await c.delete("/github/repos/cli/cli", headers=hdr())).status_code == 403
    assert (await c.get("/github/user", headers=hdr())).status_code == 403
    assert (await c.get("/github/notifications", headers=hdr())).status_code == 403
    assert (await c.get("/github/graphql", headers=hdr())).status_code == 403


@pytest.mark.parametrize("query,allowed", [
    ("{ viewer { login } }", True),
    ("query A { rateLimit { limit } }", True),
    ("mutation { addStar(input: {starrableId: \"x\"}) { clientMutationId } }", False),
    ("query A { rateLimit { limit } } mutation B { addStar(input: {starrableId: \"x\"}) { clientMutationId } }", False),
    ("subscription { x }", False),
    ("{{{", False),
    ("", False),
])
async def test_graphql_only_plain_queries(query, allowed):
    c = make(ok_upstream)
    r = await c.post("/github-graphql", headers=hdr(), json={"query": query})
    assert (r.status_code == 200) is allowed


async def test_graphql_batch_and_wrong_shapes_are_refused():
    c = make(ok_upstream)
    assert (await c.post("/github-graphql", headers=hdr(), json=[{"query": "{ a }"}])).status_code == 403
    assert (await c.post("/github-graphql", headers=hdr(), content=b"not json")).status_code == 403
    assert (await c.get("/github-graphql", headers=hdr())).status_code == 403


async def test_huggingface_allowlist():
    c = make(ok_upstream)
    assert (await c.get("/huggingface/api/models/gpt2", headers=hdr())).status_code == 200
    assert (await c.get("/huggingface/gpt2/resolve/main/config.json", headers=hdr())).status_code == 200
    assert (await c.get("/huggingface/datasets/a/b/resolve/main/x", headers=hdr())).status_code == 200
    assert (await c.post("/huggingface/api/models/gpt2", headers=hdr(), json={})).status_code == 403
    assert (await c.get("/huggingface/api/whoami-v2", headers=hdr())).status_code == 403
    assert (await c.get("/huggingface/settings/tokens", headers=hdr())).status_code == 403


async def test_no_key_or_wrong_key_is_401():
    c = make(ok_upstream)
    assert (await c.get("/github/rate_limit")).status_code == 401
    assert (await c.get("/github/rate_limit", headers=hdr("pr_other"))).status_code == 401
    assert (await c.get("/github/rate_limit", headers={"Authorization": "relay"})).status_code == 401


async def test_revoked_and_expired_keys_stop_working():
    c = make(ok_upstream)
    relay.store.revoke(KEY)
    assert (await c.get("/github/rate_limit", headers=hdr())).status_code == 401
    relay.store.register("pr_short", "r", 1)
    relay.store.runs["pr_short"]["until"] -= 5
    assert (await c.get("/github/rate_limit", headers=hdr("pr_short"))).status_code == 401


async def test_per_run_cap_is_20():
    c = make(ok_upstream)
    codes = [(await c.get("/github/rate_limit", headers=hdr())).status_code for _ in range(30)]
    assert codes[:20] == [200] * 20 and set(codes[20:]) == {429}


async def test_per_race_cap_is_120_and_daily_cap(monkeypatch):
    c = make(ok_upstream)
    for i in range(7):
        relay.store.register(f"pr_k{i}", "race-2", 30)
    codes = []
    for i in range(7):
        codes += [(await c.get("/github/rate_limit", headers=hdr(f"pr_k{i}"))).status_code for _ in range(20)]
    assert codes.count(200) == 120 and codes.count(429) == 20
    monkeypatch.setattr(relay, "DAILY_CALLS", 3)
    c = make(ok_upstream)
    relay.store.daily = 0
    codes = [(await c.get("/github/rate_limit", headers=hdr())).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


async def test_redirects_are_not_followed_and_no_key_goes_on():
    seen.clear()

    def handler(request):
        seen.append(request)
        return reply(302, b"", {"location": "https://evil.example/x"})

    c = make(handler)
    r = await c.get("/github/repos/cli/cli/tarball", headers=hdr())
    assert r.status_code == 302
    assert len(seen) == 1 and "evil.example" not in str(seen[0].url)


async def test_upstream_errors_become_clean_json():
    def down(request):
        raise httpx.ConnectError("boom")

    def slow(request):
        raise httpx.ReadTimeout("slow")

    r = await make(down).get("/github/rate_limit", headers=hdr())
    assert r.status_code == 502 and "error" in r.json()
    r = await make(slow).get("/github/rate_limit", headers=hdr())
    assert r.status_code == 504 and "error" in r.json()


async def test_script_cannot_supply_credentials_or_cookies():
    seen.clear()
    c = make(ok_upstream)
    await c.get("/github/rate_limit", headers={**hdr(), "x-api-key": "zzz", "cookie": "a=b", "Proxy-Authorization": "q"})
    h = seen[0].headers
    assert h["authorization"] == "Bearer test-github"
    assert "cookie" not in h and "x-api-key" not in h and "proxy-authorization" not in h


async def test_health_needs_no_key():
    c = make(ok_upstream)
    assert (await c.get("/_health")).json()["ok"] is True


async def test_doubled_v1_from_client_libraries_is_folded():
    seen.clear()
    c = make(ok_upstream)
    r = await c.post("/fireworks/inference/v1/v1/chat/completions", headers=hdr(), json={})
    assert r.status_code == 200 and str(seen[0].url) == "https://api.fireworks.ai/inference/v1/chat/completions"


async def test_refusals_carry_the_relay_tag():
    c = make(ok_upstream)
    for r in (await c.get("/github/user", headers=hdr()), await c.get("/github/rate_limit")):
        assert r.json()["error"].startswith("[proof-relay] ")


async def test_every_call_is_logged_without_keys_or_query(tmp_path, monkeypatch):
    import json, plog
    monkeypatch.setattr(plog, "LOG_DIR", str(tmp_path))
    c = make(ok_upstream)
    await c.get("/github/repos/cli/cli/pulls?state=all&per_page=1", headers=hdr())
    await c.post("/fireworks/v1/accounts/x", headers=hdr(), json={})
    await c.get("/github/repos/cli/cli", headers=hdr("not-a-live-key"))
    lines = [json.loads(l) for l in (tmp_path / "relay.log").read_text().splitlines()]
    assert [l["status"] for l in lines] == [200, 403, 401]
    assert lines[0]["race"] == "race-1" and lines[0]["path"] == "/repos/cli/cli/pulls" and lines[0]["vendor"] == "github"
    assert lines[2]["race"] is None
    text = (tmp_path / "relay.log").read_text()
    assert KEY not in text and "not-a-live-key" not in text and "per_page" not in text


async def test_revoke_reports_how_many_calls_the_relay_refused():
    c = make(ok_upstream)
    relay.store.register("pr_count", "race-9", 30)
    for _ in range(22):                                     # 20 allowed, 2 over the per-run cap
        await c.get("/github/rate_limit", headers=hdr("pr_count"))
    await c.get("/github/user/keys", headers=hdr("pr_count"))   # path refusal counts too
    assert relay.store.revoke("pr_count") == 3
    assert relay.store.revoke("pr_unknown") == 0


async def test_unknown_vendor_names_the_routes_that_exist():
    c = make(ok_upstream)
    r = await c.get("/api/models/gpt2", headers=hdr())
    assert r.status_code == 404 and "/github/" in r.json()["error"] and "/fireworks/" in r.json()["error"]
