import json, time

import httpx
from starlette.requests import Request

import relay
from test_relay import KEY, hdr, make, ok_upstream, reply, seen


async def status(method, path, key=True, **kw):
    c = make(ok_upstream)
    r = await c.request(method, path, headers=hdr() if key else {}, **kw)
    return r.status_code


def fake_request(**headers):
    return Request({"type": "http", "method": "GET", "path": "/", "query_string": b"",
                    "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})


# ---- Fireworks: each allowed call, each refused shape

async def test_fireworks_completions_are_passed():
    assert await status("POST", "/fireworks/inference/v1/completions", json={}) == 200


async def test_fireworks_responses_are_passed():
    assert await status("POST", "/fireworks/inference/v1/responses", json={}) == 200


async def test_fireworks_embeddings_are_passed():
    assert await status("POST", "/fireworks/inference/v1/embeddings", json={}) == 200


async def test_fireworks_rerank_is_passed():
    assert await status("POST", "/fireworks/inference/v1/rerank", json={}) == 200


async def test_fireworks_model_lookup_by_id_is_passed():
    assert await status("GET", "/fireworks/inference/v1/models/accounts/fireworks/models/llama-v3") == 200


async def test_fireworks_model_id_with_a_space_or_symbol_is_refused():
    assert await status("GET", "/fireworks/inference/v1/models/a b") == 403
    assert await status("GET", "/fireworks/inference/v1/models/a;b") == 403


async def test_fireworks_model_id_longer_than_120_characters_is_refused():
    assert await status("GET", "/fireworks/inference/v1/models/" + "a" * 121) == 403
    assert await status("GET", "/fireworks/inference/v1/models/" + "a" * 120) == 200


async def test_fireworks_models_list_cannot_be_posted_to():
    assert await status("POST", "/fireworks/inference/v1/models", json={}) == 403


async def test_fireworks_head_on_models_is_refused_because_only_get_is_listed():
    assert await status("HEAD", "/fireworks/inference/v1/models") == 403


async def test_fireworks_put_patch_delete_and_options_are_refused_on_an_allowed_path():
    for m in ("PUT", "PATCH", "DELETE", "OPTIONS"):
        assert await status(m, "/fireworks/inference/v1/chat/completions") == 403, m


async def test_fireworks_trailing_slash_is_not_the_same_path():
    assert await status("POST", "/fireworks/inference/v1/chat/completions/", json={}) == 403


async def test_fireworks_other_inference_paths_are_refused():
    for p in ("audio/transcriptions", "images/generations", "fine_tuning/jobs", "files", "batches"):
        assert await status("POST", "/fireworks/inference/v1/" + p, json={}) == 403, p


async def test_fireworks_paths_outside_inference_are_refused():
    for p in ("v1/accounts", "v1/accounts/x/models", "admin/keys", ""):
        assert await status("GET", "/fireworks/" + p) == 403, p


async def test_the_query_string_is_forwarded_but_never_changes_which_path_is_allowed():
    seen.clear()
    c = make(ok_upstream)
    r = await c.get("/fireworks/inference/v1/models?page_size=5", headers=hdr())
    assert r.status_code == 200 and seen[0].url.params["page_size"] == "5"
    assert (await c.get("/fireworks/v1/accounts?path=inference/v1/models", headers=hdr())).status_code == 403


async def test_the_request_body_reaches_the_upstream_unchanged():
    seen.clear()
    c = make(ok_upstream)
    await c.post("/fireworks/inference/v1/chat/completions", headers=hdr(), json={"model": "auto", "n": 1})
    assert json.loads(seen[0].content) == {"model": "auto", "n": 1}


async def test_the_upstream_is_asked_for_an_uncompressed_reply():
    seen.clear()
    c = make(ok_upstream)
    await c.get("/github/rate_limit", headers={**hdr(), "accept-encoding": "gzip, br"})
    assert seen[0].headers["accept-encoding"] == "identity"


async def test_ordinary_headers_from_the_script_are_passed_on():
    seen.clear()
    c = make(ok_upstream)
    await c.get("/github/rate_limit", headers={**hdr(), "accept": "application/vnd.github.diff", "x-custom": "1"})
    assert seen[0].headers["accept"] == "application/vnd.github.diff" and seen[0].headers["x-custom"] == "1"


async def test_forwarding_headers_that_name_the_script_are_dropped():
    seen.clear()
    c = make(ok_upstream)
    await c.get("/github/rate_limit", headers={**hdr(), "x-forwarded-for": "1.2.3.4", "x-real-ip": "5.6.7.8", "forwarded": "for=9.9.9.9"})
    assert not any(h in seen[0].headers for h in ("x-forwarded-for", "x-real-ip", "forwarded"))


async def test_the_api_key_header_and_the_authorization_header_are_both_replaced_by_ours():
    seen.clear()
    c = make(ok_upstream)
    await c.post("/fireworks/inference/v1/messages", headers={"x-api-key": KEY, "anthropic-version": "2023-06-01"}, json={})
    assert seen[0].headers["authorization"] == "Bearer test-fireworks" and "x-api-key" not in seen[0].headers
    assert seen[0].headers["anthropic-version"] == "2023-06-01"


# ---- what comes back

async def test_the_upstream_status_and_body_come_back_unchanged():
    c = make(lambda r: reply(404, b'{"message": "Not Found"}'))
    r = await c.get("/github/repos/none/none", headers=hdr())
    assert r.status_code == 404 and r.json() == {"message": "Not Found"}


async def test_an_upstream_server_error_is_passed_through_not_hidden():
    c = make(lambda r: reply(500, b"boom"))
    r = await c.get("/github/rate_limit", headers=hdr())
    assert r.status_code == 500 and r.text == "boom"


async def test_set_cookie_from_the_upstream_never_reaches_the_script():
    c = make(lambda r: reply(200, b"{}", {"set-cookie": "session=abc", "x-ratelimit-remaining": "59"}))
    r = await c.get("/github/rate_limit", headers=hdr())
    assert "set-cookie" not in r.headers and r.headers["x-ratelimit-remaining"] == "59"


async def test_a_streamed_reply_arrives_whole():
    body = b"".join(b"data: %d\n\n" % i for i in range(50))
    c = make(lambda r: reply(200, body, {"content-type": "text/event-stream"}))
    r = await c.post("/fireworks/inference/v1/chat/completions", headers=hdr(), json={"stream": True})
    assert r.content == body and r.headers["content-type"] == "text/event-stream"


async def test_head_is_passed_to_github_as_head():
    seen.clear()
    c = make(ok_upstream)
    r = await c.head("/github/repos/cli/cli", headers=hdr())
    assert r.status_code == 200 and seen[0].method == "HEAD"


async def test_a_body_over_512_kb_is_refused_and_one_at_the_limit_is_passed():
    c = make(ok_upstream)
    big = await c.post("/fireworks/inference/v1/chat/completions", headers=hdr(), content=b"x" * (512 * 1024 + 1))
    edge = await c.post("/fireworks/inference/v1/chat/completions", headers=hdr(), content=b"x" * (512 * 1024))
    assert (big.status_code, edge.status_code) == (413, 200)


# ---- paths

def test_a_plain_path_is_clean():
    assert relay._clean_path("repos/cli/cli/pulls") == "repos/cli/cli/pulls" and relay._clean_path("") == ""


def test_dot_segments_are_not_clean():
    for p in ("..", "a/../b", "./a", "a/.", "a/./b", "../a"):
        assert relay._clean_path(p) is None, p


def test_dots_inside_a_name_are_clean():
    assert relay._clean_path("repos/o/a..b") == "repos/o/a..b" and relay._clean_path("file.v1.json") == "file.v1.json"


def test_a_double_slash_is_not_clean():
    assert relay._clean_path("a//b") is None and relay._clean_path("//a") is None


def test_a_backslash_is_not_clean():
    assert relay._clean_path("a\\b") is None


def test_control_characters_are_not_clean():
    for ch in ("\x00", "\x01", "\n", "\r", "\x1f"):
        assert relay._clean_path("a" + ch + "b") is None, repr(ch)


def test_a_percent_sign_left_after_decoding_is_not_clean():
    assert relay._clean_path("a%2fb") is None and relay._clean_path("100%") is None


async def test_an_encoded_percent_sign_in_a_path_is_refused_over_http():
    assert await status("GET", "/github/repos/o/a%2525b") == 403


async def test_a_dot_segment_hidden_by_encoding_is_refused_over_http():
    assert await status("GET", "/github/repos/%2e%2e/%2e%2e/user") == 403


# ---- GitHub: methods and the blocked first segments

async def test_github_put_patch_delete_options_are_refused():
    for m in ("PUT", "PATCH", "DELETE", "OPTIONS"):
        assert await status(m, "/github/repos/cli/cli") == 403, m


async def test_github_user_endpoints_are_refused():
    assert await status("GET", "/github/user") == 403 and await status("GET", "/github/user/keys") == 403


async def test_github_notifications_are_refused_with_a_subpath_too():
    assert await status("GET", "/github/notifications/threads/1") == 403


async def test_github_application_and_authorization_endpoints_are_refused():
    assert await status("GET", "/github/applications/abc/token") == 403
    assert await status("GET", "/github/authorizations") == 403


async def test_github_installation_and_app_endpoints_are_refused():
    for p in ("installation/repositories", "app", "app/installations", "app-manifests/abc/conversions"):
        assert await status("GET", "/github/" + p) == 403, p


async def test_github_names_that_only_start_like_a_blocked_one_are_passed():
    for p in ("users/octocat", "apps/some-app", "applications-list", "repos/user/user", "notifications-api"):
        assert await status("GET", "/github/" + p) == 200, p


async def test_github_rest_door_refuses_the_graphql_path_exactly():
    assert await status("GET", "/github/graphql") == 403 and await status("GET", "/github/graphql/x") == 200


async def test_github_repository_reads_with_deep_paths_are_passed():
    assert await status("GET", "/github/repos/cli/cli/pulls/1/files") == 200
    assert await status("GET", "/github/search/issues?q=repo:cli/cli") == 200


async def test_github_rate_limit_is_passed():
    assert await status("GET", "/github/rate_limit") == 200


# ---- GitHub GraphQL: what counts as one plain query

def gql(query, **extra):
    return {"query": query, **extra}


async def post_gql(body=None, **kw):
    c = make(ok_upstream)
    r = await c.post("/github-graphql", headers=hdr(), **({"json": body} if body is not None else kw))
    return r.status_code


async def test_graphql_a_named_query_with_variables_is_passed():
    assert await post_gql(gql("query R($o: String!) { repository(owner: $o, name: \"x\") { id } }", variables={"o": "cli"})) == 200


async def test_graphql_an_operation_name_with_one_operation_is_passed():
    assert await post_gql(gql("query A { viewer { login } }", operationName="A")) == 200


async def test_graphql_a_query_with_a_fragment_is_passed():
    assert await post_gql(gql("query { repository(owner:\"a\", name:\"b\") { ...F } } fragment F on Repository { id }")) == 200


async def test_graphql_a_fragment_with_no_operation_is_refused():
    assert await post_gql(gql("fragment F on Repository { id }")) == 403


async def test_graphql_two_queries_in_one_document_are_refused():
    assert await post_gql(gql("query A { a } query B { b }")) == 403


async def test_graphql_a_short_form_query_followed_by_a_mutation_is_refused():
    assert await post_gql(gql("{ a } mutation M { addStar(input: {}) { clientMutationId } }")) == 403


async def test_graphql_the_word_mutation_inside_a_query_field_is_passed():
    assert await post_gql(gql("query { search(query: \"mutation\", type: ISSUE, first: 1) { issueCount } }")) == 200


async def test_graphql_a_mutation_field_named_query_is_still_refused():
    assert await post_gql(gql("mutation { query }")) == 403


async def test_graphql_a_subscription_is_refused():
    assert await post_gql(gql("subscription S { a }")) == 403


async def test_graphql_a_query_that_is_not_a_string_is_refused():
    assert await post_gql({"query": 5}) == 403 and await post_gql({"query": ["{ a }"]}) == 403


async def test_graphql_a_body_with_no_query_is_refused():
    assert await post_gql({"variables": {}}) == 403


async def test_graphql_a_json_string_or_number_body_is_refused():
    assert await post_gql(content=b'"{ a }"') == 403 and await post_gql(content=b"3") == 403


async def test_graphql_a_batch_of_plain_queries_is_refused():
    assert await post_gql([gql("{ a }"), gql("{ b }")]) == 403


async def test_graphql_other_methods_are_refused():
    c = make(ok_upstream)
    for m in ("GET", "PUT", "DELETE"):
        assert (await c.request(m, "/github-graphql", headers=hdr())).status_code == 403, m


async def test_graphql_a_sub_path_is_refused():
    c = make(ok_upstream)
    assert (await c.post("/github-graphql/extra", headers=hdr(), json=gql("{ a }"))).status_code == 403


async def test_graphql_an_oversize_body_is_refused_before_it_is_read_as_graphql():
    assert await post_gql(gql("{ a }", pad="x" * (512 * 1024))) == 413


async def test_graphql_goes_to_the_graphql_address_with_our_token():
    seen.clear()
    c = make(ok_upstream)
    await c.post("/github-graphql", headers=hdr(), json=gql("{ a }"))
    assert str(seen[0].url) == "https://api.github.com/graphql" and seen[0].headers["authorization"] == "Bearer test-github"


def test_the_graphql_reason_is_none_for_a_plain_query():
    assert relay._graphql_reason(json.dumps(gql("{ viewer { login } }"))) is None


def test_the_graphql_reason_names_each_kind_of_refusal():
    assert "mutations and subscriptions" in relay._graphql_reason(json.dumps(gql("mutation { a }")))
    assert "does not parse" in relay._graphql_reason(json.dumps(gql("{{{")))
    assert "Send one GraphQL operation at a time" in relay._graphql_reason(json.dumps(gql("{ a } { b }")))
    assert "No GraphQL operation" in relay._graphql_reason(json.dumps(gql("fragment F on T { a }")))
    assert "batches are not allowed" in relay._graphql_reason(json.dumps([gql("{ a }")]))
    assert "JSON object" in relay._graphql_reason(b"nope")


# ---- Hugging Face

async def test_huggingface_listing_and_search_endpoints_are_passed():
    for p in ("api/models", "api/datasets", "api/spaces", "api/models?search=bert&sort=downloads"):
        assert await status("GET", "/huggingface/" + p) == 200, p


async def test_huggingface_per_repository_info_and_tree_are_passed():
    for p in ("api/models/gpt2/tree/main", "api/datasets/rajpurkar/squad", "api/models/openai-community/gpt2/revision/main"):
        assert await status("GET", "/huggingface/" + p) == 200, p


async def test_huggingface_head_is_passed_on_downloads():
    assert await status("HEAD", "/huggingface/openai-community/gpt2/resolve/main/config.json") == 200


async def test_huggingface_space_and_dataset_downloads_are_passed():
    assert await status("GET", "/huggingface/spaces/a/b/resolve/main/app.py") == 200
    assert await status("GET", "/huggingface/datasets/a/b/resolve/refs/pr/1/data.csv") == 200   # a revision with slashes is a normal download


async def test_huggingface_account_token_and_organisation_endpoints_are_refused():
    for p in ("api/whoami-v2", "api/organizations", "api/users/someone", "api/collections", "settings/tokens"):
        assert await status("GET", "/huggingface/" + p) == 403, p


async def test_huggingface_names_that_only_start_like_an_allowed_one_are_refused():
    assert await status("GET", "/huggingface/api/modelsx") == 403 and await status("GET", "/huggingface/api/spaces-admin") == 403


async def test_huggingface_a_download_needs_a_file_name_and_at_most_two_repository_segments():
    assert await status("GET", "/huggingface/a/b/resolve/") == 403
    assert await status("GET", "/huggingface/a/b/c/resolve/main/x") == 403


async def test_huggingface_writes_are_refused_on_every_allowed_path():
    for m in ("POST", "PUT", "PATCH", "DELETE"):
        assert await status(m, "/huggingface/api/models/gpt2") == 403, m
        assert await status(m, "/huggingface/a/b/resolve/main/x") == 403, m


async def test_huggingface_gets_the_read_only_token_of_ours_not_the_run_key():
    seen.clear()
    c = make(ok_upstream)
    await c.get("/huggingface/api/models", headers=hdr())
    assert seen[0].headers["authorization"] == "Bearer test-hf" and str(seen[0].url).startswith("https://huggingface.co/api/models")


# ---- run keys: reading them from a request

def test_the_run_key_is_found_in_the_bearer_header():
    relay.store.register("pr_a", "r", 30)
    assert relay._run_key(fake_request(authorization="Bearer pr_a")) == "pr_a"


def test_the_run_key_is_found_after_the_token_word_or_alone():
    relay.store.register("pr_b", "r", 30)
    assert relay._run_key(fake_request(authorization="token pr_b")) == "pr_b"
    assert relay._run_key(fake_request(authorization="pr_b")) == "pr_b"


def test_the_run_key_is_found_in_the_api_key_headers():
    relay.store.register("pr_c", "r", 30)
    assert relay._run_key(fake_request(**{"x-api-key": "pr_c"})) == "pr_c"
    assert relay._run_key(fake_request(**{"api-key": "pr_c"})) == "pr_c"


def test_a_live_key_wins_over_a_junk_credential_in_another_header():
    relay.store.register("pr_d", "r", 30)
    assert relay._run_key(fake_request(authorization="Bearer junk", **{"x-api-key": "pr_d"})) == "pr_d"


def test_with_no_live_key_the_first_credential_given_is_returned_to_be_refused():
    assert relay._run_key(fake_request(authorization="Bearer nothing-live")) == "nothing-live"
    assert relay._run_key(fake_request()) == ""


def test_an_expired_key_in_a_header_is_not_chosen_over_a_live_one():
    relay.store.register("pr_old", "r", 30)
    relay.store.register("pr_new", "r", 30)
    relay.store.runs["pr_old"]["until"] = time.time() - 1
    assert relay._run_key(fake_request(authorization="Bearer pr_old", **{"x-api-key": "pr_new"})) == "pr_new"


# ---- run keys: the store

def test_a_key_lasts_at_most_a_minute_whatever_ttl_is_asked():
    s = relay.Store()
    s.register("k", "r", 10_000)
    assert s.runs["k"]["until"] - time.time() <= 60.5


def test_a_key_lasts_at_least_a_second_whatever_ttl_is_asked():
    s = relay.Store()
    s.register("k", "r", -5)
    assert 0.5 < s.runs["k"]["until"] - time.time() <= 1.5


def test_registering_a_key_forgets_keys_that_ended_over_a_minute_ago_only():
    s = relay.Store()
    s.register("gone", "r", 30)
    s.register("recent", "r", 30)
    s.runs["gone"]["until"] = time.time() - 120
    s.runs["recent"]["until"] = time.time() - 5
    s.register("fresh", "r", 30)
    assert "gone" not in s.runs and "recent" in s.runs and "fresh" in s.runs


def test_the_race_table_is_cut_in_half_when_it_passes_2000_races():
    s = relay.Store()
    for i in range(2001):
        s.register(f"k{i}", f"race-{i}", 5)
    assert len(s.races) == 1001 and "race-2000" in s.races and "race-0" not in s.races


def test_admit_gives_a_401_with_the_key_hint_for_no_key():
    ok, code, msg = relay.Store().admit("")
    assert (ok, code) == (False, 401) and "PROOF_RUN_KEY" in msg


def test_admit_counts_each_allowed_call_on_the_run_the_race_and_the_day():
    s = relay.Store()
    s.daily = 0
    s.register("k", "race-x", 30)
    s.admit("k"); s.admit("k")
    assert (s.runs["k"]["calls"], s.races["race-x"], s.daily) == (2, 2, 2)


def test_admit_stops_a_run_at_its_cap_with_a_message_that_says_so():
    s = relay.Store()
    s.register("k", "r", 30)
    for _ in range(relay.CALLS_PER_RUN):
        assert s.admit("k")[0]
    ok, code, msg = s.admit("k")
    assert (ok, code) == (False, 429) and f"{relay.CALLS_PER_RUN} allowed calls" in msg


def test_admit_stops_a_race_at_its_cap_across_several_keys():
    s = relay.Store()
    for i in range(7):
        s.register(f"k{i}", "one-race", 30)
        for _ in range(20):
            s.admit(f"k{i}")
    ok, code, msg = s.admit("k6")
    assert not ok and msg == "This race has used all of its allowed calls." and s.races["one-race"] == relay.CALLS_PER_RACE


def test_admit_stops_the_day_at_its_cap(monkeypatch):
    monkeypatch.setattr(relay, "DAILY_CALLS", 2)
    s = relay.Store()
    s.daily = 0
    s.register("k", "r", 30)
    s.admit("k"); s.admit("k")
    ok, code, msg = s.admit("k")
    assert not ok and "daily call allowance" in msg


def test_a_refused_call_is_not_counted_as_a_call():
    s = relay.Store()
    s.register("k", "r", 30)
    for _ in range(relay.CALLS_PER_RUN + 3):
        s.admit("k")
    assert s.runs["k"]["calls"] == relay.CALLS_PER_RUN and s.runs["k"]["refused"] == 3


def test_a_401_does_not_count_against_any_run():
    s = relay.Store()
    s.register("k", "r", 30)
    s.admit("someone-else")
    assert s.runs["k"]["refused"] == 0 and s.runs["k"]["calls"] == 0


def test_the_day_counter_starts_again_on_a_new_day():
    s = relay.Store()
    s.register("k", "r", 30)
    s.day, s.daily = "2000-01-01", 99
    s.admit("k")
    assert s.daily == 1 and s.day != "2000-01-01"


def test_the_day_count_is_saved_every_ten_calls_and_read_back_the_same_day(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, "STATE_FILE", str(tmp_path / "daily.json"))
    s = relay.Store()
    s.daily = 0
    s.register("k", "r", 30)
    for _ in range(10):
        s.admit("k")
    assert json.loads((tmp_path / "daily.json").read_text())["count"] == 10
    assert relay.Store().daily == 10


def test_a_saved_count_from_another_day_is_ignored(tmp_path, monkeypatch):
    f = tmp_path / "daily.json"
    f.write_text(json.dumps({"day": "1999-12-31", "count": 500}))
    monkeypatch.setattr(relay, "STATE_FILE", str(f))
    assert relay.Store().daily == 0


def test_a_damaged_count_file_is_ignored(tmp_path, monkeypatch):
    f = tmp_path / "daily.json"
    f.write_text("{not json")
    monkeypatch.setattr(relay, "STATE_FILE", str(f))
    assert relay.Store().daily == 0


def test_revoking_ends_the_key_at_once():
    s = relay.Store()
    s.register("k", "r", 30)
    s.revoke("k")
    assert s.admit("k")[1] == 401


# ---- the root-only admin door and the health check

async def test_the_admin_door_registers_and_revokes_a_run_key():
    relay.store = relay.Store()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=relay.admin), base_url="http://admin")
    assert (await c.post("/register", json={"key": "pr_admin", "race": "race-z", "ttl": 20})).json() == {"ok": True}
    assert relay.store.runs["pr_admin"]["race"] == "race-z"
    relay.store.admit("pr_admin")
    assert (await c.post("/revoke", json={"key": "pr_admin"})).json() == {"ok": True, "refused": 0}
    assert "pr_admin" not in relay.store.runs


async def test_the_admin_door_names_the_race_adhoc_when_none_is_given():
    relay.store = relay.Store()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=relay.admin), base_url="http://admin")
    await c.post("/register", json={"key": "pr_adhoc"})
    assert relay.store.runs["pr_adhoc"]["race"] == "adhoc"


async def test_the_public_door_has_no_admin_routes():
    c = make(ok_upstream)
    assert (await c.post("/register", headers=hdr(), json={"key": "x"})).status_code == 404


async def test_the_health_check_counts_only_live_runs_and_is_not_logged(tmp_path, monkeypatch):
    import plog
    monkeypatch.setattr(plog, "LOG_DIR", str(tmp_path))
    c = make(ok_upstream)
    relay.store.register("pr_dead", "r", 30)
    relay.store.runs["pr_dead"]["until"] = time.time() - 1
    assert (await c.get("/_health")).json()["live_runs"] == 1
    assert not (tmp_path / "relay.log").exists()


async def test_a_refusal_for_an_unknown_vendor_still_counts_against_the_live_run():
    c = make(ok_upstream)
    await c.get("/nothing/here", headers=hdr())
    assert relay.store.runs[KEY]["refused"] == 1


# ---- a repeated query parameter, and one earlier result read back by its id

async def test_every_copy_of_a_repeated_query_parameter_reaches_the_upstream():
    seen.clear()
    c = make(ok_upstream)
    r = await c.get("/huggingface/api/models/openai-community/gpt2?expand[]=downloadsAllTime&expand[]=pipeline_tag", headers=hdr())
    assert r.status_code == 200
    assert seen[0].url.params.get_list("expand[]") == ["downloadsAllTime", "pipeline_tag"]


async def test_escaped_and_empty_query_values_reach_the_upstream_as_sent():
    seen.clear()
    c = make(ok_upstream)
    await c.get("/fireworks/inference/v1/models?q=a%2Bb%26c&empty=", headers=hdr())
    assert seen[0].url.params["q"] == "a+b&c" and seen[0].url.params["empty"] == ""


async def test_a_call_without_a_query_is_sent_without_one():
    seen.clear()
    c = make(ok_upstream)
    await c.get("/fireworks/inference/v1/models", headers=hdr())
    assert str(seen[0].url) == "https://api.fireworks.ai/inference/v1/models"


async def test_one_chat_completion_or_response_can_be_read_by_its_id():
    for p in ("chat/completions/chatcmpl-e4152829", "responses/resp_0123456789abcdef"):
        assert await status("GET", "/fireworks/inference/v1/" + p) == 200, p


async def test_the_lists_and_every_other_use_of_an_id_stay_refused():
    for method, p in (("GET", "chat/completions"), ("GET", "responses"), ("DELETE", "chat/completions/chatcmpl-e4152829"),
                      ("POST", "responses/resp_0123456789abcdef"), ("GET", "chat/completions/short"),
                      ("GET", "chat/completions/chatcmpl-e4152829/messages"), ("GET", "responses/" + "a" * 81)):
        assert await status(method, "/fireworks/inference/v1/" + p) == 403, (method, p)
