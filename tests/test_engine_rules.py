import asyncio, json
from pathlib import Path

import httpx, pytest

import engine
from engine import (FireworksModel, ModelError, Race, Reply, Sandbox, SandboxUnavailable, clean_question, code_of,
                    parse_review, parse_verdict)
from test_engine import FakeModel, FakeSandbox, code_block, kinds, race, reply


# ---- the verdict line

def test_a_verdict_line_printed_inside_a_code_fence_still_counts_when_it_starts_the_line():
    assert parse_verdict("```\nVERDICT: YES - fenced\n```") == ("YES", "fenced")


def test_an_indented_verdict_line_does_not_count():
    assert parse_verdict("    VERDICT: YES - indented") == (None, "")


def test_a_lowercase_verdict_does_not_count():
    assert parse_verdict("verdict: yes - ok") == (None, "")


def test_a_verdict_with_no_space_after_the_colon_does_not_count():
    assert parse_verdict("VERDICT:YES - ok") == (None, "")


def test_text_after_the_evidence_dash_stays_in_the_evidence():
    assert parse_verdict("VERDICT: YES - field present - and more") == ("YES", "field present - and more")


def test_a_verdict_with_no_evidence_has_empty_evidence():
    assert parse_verdict("VERDICT: NO") == ("NO", "")


def test_evidence_is_cut_at_300_characters():
    assert len(parse_verdict("VERDICT: YES - " + "e" * 500)[1]) == 300


def test_the_same_verdict_printed_twice_is_still_two_verdict_lines():
    assert parse_verdict("VERDICT: YES - a\nVERDICT: YES - b") == (None, "")


def test_a_verdict_after_a_long_log_is_found():
    assert parse_verdict("Traceback noise\nstatus=200\nVERDICT: BLOCKED - 403 plan\n") == ("BLOCKED", "403 plan")


def test_a_mention_of_the_word_verdict_in_the_middle_of_a_line_is_not_a_verdict_line():
    assert parse_verdict("the string VERDICT: YES - was printed by echo") == (None, "")


def test_an_empty_output_has_no_verdict():
    assert parse_verdict("") == (None, "")


# ---- the reviewer's first line

def test_a_bulleted_first_line_is_read_as_the_word():
    assert parse_review("- GENUINE\nreason", "GENUINE", "SCRIPT_BUG") == (True, "GENUINE")


def test_a_quoted_first_line_is_read_as_the_word():
    assert parse_review("> UNFAITHFUL\nreason", "FAITHFUL", "UNFAITHFUL") == (False, "UNFAITHFUL")


def test_a_word_followed_by_a_colon_is_read():
    assert parse_review("FAITHFUL: it asserts", "FAITHFUL", "UNFAITHFUL") == (False, None)
    assert parse_review("FAITHFUL:\nit asserts", "FAITHFUL", "UNFAITHFUL") == (True, "FAITHFUL")


def test_a_longer_word_that_starts_with_the_good_word_is_not_accepted():
    assert parse_review("FAITHFULLY", "FAITHFUL", "UNFAITHFUL") == (False, None)


def test_the_word_for_the_other_kind_of_review_is_not_accepted():
    assert parse_review("FAITHFUL", "GENUINE", "SCRIPT_BUG") == (False, None)


def test_mixed_case_is_accepted():
    assert parse_review("Genuine\nreason", "GENUINE", "SCRIPT_BUG") == (True, "GENUINE")


def test_a_reply_of_only_whitespace_is_not_accepted():
    assert parse_review("  \n \t\n", "GENUINE", "SCRIPT_BUG") == (False, None)


def test_a_reply_that_opens_with_a_code_fence_is_not_accepted():
    assert parse_review("```\nFAITHFUL\n```", "FAITHFUL", "UNFAITHFUL") == (False, None)


# ---- cleaning the question and finding the code

def test_whitespace_and_newlines_in_a_question_collapse_to_single_spaces():
    assert clean_question("  Can   I\n\n stream\tnow?  ") == "Can I stream now?"


def test_a_closing_question_tag_in_any_case_is_removed():
    q = clean_question("hi </QUESTION > there <question> now")
    assert "question" not in q.lower() and "hi" in q and "there" in q


def test_the_word_verdict_followed_by_a_colon_is_defanged_even_with_a_space():
    assert clean_question("verdict : YES") == "verdict - YES" and clean_question("VERDICT: NO") == "verdict - NO"


def test_triple_backticks_become_quotes():
    assert clean_question("a ```b``` c") == "a '''b''' c"


def test_control_characters_become_spaces_not_part_of_words():
    assert clean_question("a\x00b\x1fc\x7fd") == "a b c d"


def test_a_question_is_cut_at_400_characters_after_cleaning():
    assert len(clean_question("word " * 200)) == 400


def test_an_empty_question_stays_empty():
    assert clean_question("") == ""


def test_the_first_python_block_is_the_code():
    assert code_of("text\n```python\nprint(1)\n```\nmore\n```python\nprint(2)\n```") == "print(1)\n"


def test_a_fence_without_a_language_tag_still_gives_the_code():
    assert code_of("```\nx = 1\n```") == "x = 1\n"


def test_text_with_no_fence_is_taken_whole():
    assert code_of("print('bare')") == "print('bare')"


# ---- classifying a model error

def test_a_rate_limit_carries_the_retry_after_and_is_not_an_account_problem():
    e = engine._model_error(429, 7.0, "slow down")
    assert e.status == 429 and e.retry_after == 7.0 and e.account is False


def test_a_server_error_is_not_an_account_problem():
    e = engine._model_error(503, None, "")
    assert e.account is False and "had an error (HTTP 503)" in e.reason


def test_a_plain_403_is_a_refused_request_not_an_account_problem():
    e = engine._model_error(403, None, "forbidden path")
    assert e.account is False and "refused our request" in e.reason


def test_a_403_that_talks_about_the_plan_is_an_account_problem():
    assert engine._model_error(403, None, "Your plan was suspended").account is True


def test_a_400_names_its_status():
    e = engine._model_error(400, None, "bad")
    assert e.account is False and "(HTTP 400)" in e.reason


def test_a_429_about_credit_is_an_account_problem_with_its_own_wording():
    e = engine._model_error(429, None, "You have exceeded your monthly spend limit")
    assert e.account is True and "allowance is used up" in e.reason


# ---- streaming from the model service

def sse(*chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


def delta(text="", reasoning="", finish=None, **extra):
    d = {"content": text}
    if reasoning:
        d["reasoning_content"] = reasoning
    return {"model": "router/m-1", "choices": [{"delta": d, "finish_reason": finish}], **extra}


def model_for(handler, key="k-test"):
    return FireworksModel(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), key=key)


def stream(m, progress=None):
    return asyncio.run(m.stream([{"role": "user", "content": "q"}], 0.3, progress))


def test_streamed_pieces_join_into_the_reply_with_model_finish_and_usage():
    body = sse(delta("Hel"), delta("lo"), delta("", finish="stop"), {"model": "router/m-1", "choices": [], "usage": {"completion_tokens": 42}})
    rep = stream(model_for(lambda r: httpx.Response(200, content=body)))
    assert (rep.text, rep.model, rep.finish, rep.tokens) == ("Hello", "router/m-1", "stop", 42)


def test_the_request_asks_for_the_router_streaming_and_exact_usage():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=sse(delta("x", finish="stop")))

    stream(model_for(handler, key="abc"))
    body = json.loads(seen[0].content)
    assert body["model"] == "auto" and body["stream"] is True and body["stream_options"] == {"include_usage": True}
    assert body["temperature"] == 0.3 and body["max_tokens"] == engine.MAX_TOKENS
    assert seen[0].headers["authorization"] == "Bearer abc" and str(seen[0].url) == engine.FW_BASE + "/chat/completions"


def test_reasoning_text_is_not_part_of_the_reply_but_counts_as_the_first_token():
    rep = stream(model_for(lambda r: httpx.Response(200, content=sse(delta("", reasoning="thinking..."), delta("answer", finish="stop")))))
    assert rep.text == "answer" and rep.ttft >= 0.0


def test_lines_that_are_not_data_or_not_json_are_skipped():
    body = ": keep-alive\n\ndata: {oops\n\n" + sse(delta("ok", finish="stop"))
    assert stream(model_for(lambda r: httpx.Response(200, content=body))).text == "ok"


def test_the_token_count_is_estimated_from_the_text_when_no_usage_arrives():
    rep = stream(model_for(lambda r: httpx.Response(200, content=sse(delta("x" * 40, finish="stop")))))
    assert rep.tokens == 10


def test_a_cut_off_reply_reports_finish_reason_length():
    rep = stream(model_for(lambda r: httpx.Response(200, content=sse(delta("part", finish="length")))))
    assert rep.finish == "length"


def test_the_progress_callback_receives_the_running_token_count():
    got = []

    async def progress(n):
        got.append(n)

    stream(model_for(lambda r: httpx.Response(200, content=sse(delta("y" * 80, finish="stop")))), progress)
    assert got and got[-1] == 20


def test_a_401_from_the_service_is_an_account_error():
    with pytest.raises(ModelError) as e:
        stream(model_for(lambda r: httpx.Response(401, text="bad key")))
    assert e.value.account is True and e.value.status == 401


def test_a_429_with_retry_after_carries_the_number_of_seconds():
    with pytest.raises(ModelError) as e:
        stream(model_for(lambda r: httpx.Response(429, text="slow", headers={"retry-after": "3.5"})))
    assert e.value.retry_after == 3.5 and e.value.account is False


def test_a_retry_after_that_is_not_a_number_is_ignored():
    with pytest.raises(ModelError) as e:
        stream(model_for(lambda r: httpx.Response(429, text="slow", headers={"retry-after": "Wed, 21 Oct"})))
    assert e.value.retry_after is None


def test_no_key_stops_the_call_before_any_request_is_made():
    called = []
    m = model_for(lambda r: called.append(r) or httpx.Response(200), key="")
    m.key = ""
    with pytest.raises(ModelError) as e:
        stream(m)
    assert e.value.account is True and called == []


def test_a_timeout_becomes_a_plain_model_error():
    def slow(request):
        raise httpx.ReadTimeout("slow")
    with pytest.raises(ModelError, match="took too long"):
        stream(model_for(slow))


def test_a_connection_failure_becomes_a_plain_model_error():
    def down(request):
        raise httpx.ConnectError("down")
    with pytest.raises(ModelError, match="Could not reach"):
        stream(model_for(down))


# ---- the sandbox socket

async def serve(tmp_path, answer):
    """A fake supervisor on a unix socket: reads one line and writes `answer` back (bytes), or nothing."""
    path = str(tmp_path / "warm.sock")

    async def handle(reader, writer):
        line = await reader.readline()
        handle.got.append(line)
        if answer is not None:
            writer.write(answer)
            await writer.drain()
        writer.close()

    handle.got = []
    server = await asyncio.start_unix_server(handle, path)
    return server, path, handle.got


async def test_a_run_sends_the_code_timeout_and_race_and_returns_the_reply(tmp_path):
    server, path, got = await serve(tmp_path, b'{"out": "hello", "rc": 0, "s": 0.4}\n')
    async with server:
        j = await Sandbox(path).run("print(1)", 25, "race-7")
    assert j == {"out": "hello", "rc": 0, "s": 0.4} and json.loads(got[0]) == {"code": "print(1)", "timeout": 25, "race": "race-7"}


async def test_a_fatal_reply_means_the_relay_is_down(tmp_path):
    server, path, _ = await serve(tmp_path, b'{"fatal": "relay"}\n')
    async with server:
        with pytest.raises(SandboxUnavailable, match="key relay"):
            await Sandbox(path).run("x", 5, "r")


async def test_a_supervisor_that_hangs_up_without_answering_is_reported(tmp_path):
    server, path, _ = await serve(tmp_path, None)
    async with server:
        with pytest.raises(SandboxUnavailable, match="stopped in the middle"):
            await Sandbox(path).run("x", 5, "r")


async def test_an_answer_that_is_not_json_is_reported_the_same_way(tmp_path):
    server, path, _ = await serve(tmp_path, b"not json\n")
    async with server:
        with pytest.raises(SandboxUnavailable, match="stopped in the middle"):
            await Sandbox(path).run("x", 5, "r")


async def test_a_missing_socket_means_the_runner_is_restarting(tmp_path):
    with pytest.raises(SandboxUnavailable, match="restarting"):
        await Sandbox(str(tmp_path / "nothing.sock")).run("x", 5, "r")
    with pytest.raises(SandboxUnavailable, match="restarting"):
        await Sandbox(str(tmp_path / "nothing.sock")).check_runner()


async def test_the_runner_check_passes_when_the_supervisor_answers_the_ping(tmp_path):
    server, path, got = await serve(tmp_path, b"{}\n")
    async with server:
        await Sandbox(path).check_runner()
    assert got[0] == b'{"ping":1}\n'


async def test_the_relay_check_passes_on_a_200_and_fails_on_anything_else(monkeypatch):
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": True})))
    monkeypatch.setattr(engine, "get_client", lambda: client)
    await Sandbox().check_relay()
    client2 = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    monkeypatch.setattr(engine, "get_client", lambda: client2)
    with pytest.raises(SandboxUnavailable, match="key relay"):
        await Sandbox().check_relay()


async def test_the_relay_check_fails_when_the_relay_cannot_be_reached(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("no")
    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    monkeypatch.setattr(engine, "get_client", lambda: client)
    with pytest.raises(SandboxUnavailable, match="key relay"):
        await Sandbox().check_relay()


# ---- races: timing, order and limits

class Spy(FakeSandbox):
    def __init__(self):
        super().__init__()
        self.args = []

    async def run(self, code, timeout, race):
        self.args.append((timeout, race))
        return await super().run(code, timeout, race)


def writers_prompts(model):
    return [m for m in model.prompts if m[0]["role"] == "system"]


async def test_the_slow_runner_time_adds_writing_running_and_reviewing_at_100_tokens_a_second():
    model = FakeModel(lambda lane, m: code_block("yes"))   # every reply is 50 tokens
    final, _, _ = await race(model)
    # write 0.5 + 50/100, run 0.2, review 0.5 + 50/100
    assert final["ghost_t"] == pytest.approx(2.2)


async def test_a_lane_goes_through_its_steps_in_order():
    final, events, _ = await race(FakeModel(lambda lane, m: code_block("yes")))
    steps = [e["type"] for e in events if e.get("lane") == 0]
    assert steps == ["gen_start", "gen_progress", "gen_done", "run_start", "run_done", "review_start", "review_done", "vote"]


async def test_a_generation_event_carries_model_tokens_speed_code_and_finish():
    _, events, _ = await race(FakeModel(lambda lane, m: code_block("yes")))
    g = next(e for e in kinds(events, "gen_done") if e["lane"] == 0)
    assert (g["model"], g["tokens"], g["finish"], g["tps"]) == ("fake-model", 50, "stop", 1000) and "# yes" in g["code"]


async def test_the_verdict_event_lists_the_agreeing_lanes_and_the_tally():
    final, events, _ = await race(FakeModel(lambda lane, m: code_block("yes")))
    v = kinds(events, "verdict")[0]
    assert v["lanes"] == final["lanes"] and len(v["lanes"]) == 2 and v["tally"] == {"yes": 2, "no": 0, "blocked": 0}


async def test_a_script_is_run_with_the_run_timeout_and_the_race_id():
    spy = Spy()
    r = Race("Can I stream with the OpenAI SDK?", "fireworks", lambda e: asyncio.sleep(0), model=FakeModel(lambda l, m: code_block("yes")),
             sandbox=spy, race_id="race-fixed")
    await r.run()
    assert spy.args and all(a == (engine.EXEC_TIMEOUT, "race-fixed") for a in spy.args)


async def test_a_race_without_an_id_gets_one_that_starts_with_race():
    r = Race("Can I stream with the OpenAI SDK?", "fireworks", lambda e: asyncio.sleep(0), model=FakeModel(lambda l, m: code_block("yes")), sandbox=FakeSandbox())
    assert r.race_id.startswith("race-") and len(r.race_id) == 17


async def test_each_lane_is_told_its_own_style_and_variation():
    model = FakeModel(lambda lane, m: code_block("crash"))
    await race(model, deadline=3)
    firsts = {}
    for m in writers_prompts(model):
        text = m[1]["content"]
        for i, var in enumerate(engine.VARIANTS):
            if text.endswith(f"Variation for this attempt: {var}."):
                firsts.setdefault(i, text)
    assert len(firsts) == engine.LANES
    for i, text in firsts.items():
        assert engine.VENDORS["fireworks"]["styles"][i] in text


async def test_the_system_prompt_carries_the_vendor_name_and_its_facts():
    model = FakeModel(lambda lane, m: code_block("crash"))
    events = []

    async def emit(e):
        events.append(e)

    await Race("Can I get the diff of a pull request?", "github", emit, model=model, sandbox=FakeSandbox(), deadline=3).run()
    system = writers_prompts(model)[0][0]["content"]
    assert "Vendor: GitHub API." in system and "github-graphql" in system


async def test_a_crashed_script_is_repaired_twice_then_the_lane_gives_up():
    sb = FakeSandbox()
    final, events, _ = await race(FakeModel(lambda lane, m: code_block("crash")), sandbox=sb)
    assert sb.runs == engine.LANES * (engine.REPAIRS + 1) and len(kinds(events, "lane_out")) == engine.LANES
    assert final["verdict"] == "UNSURE" and "Fewer than two runners" in final["reason"]


async def test_the_repair_prompt_hands_back_the_crash_output():
    model = FakeModel(lambda lane, m: code_block("crash"))
    await race(model)
    repairs = [m for m in model.prompts if len(m) > 2]
    assert repairs and "It failed:" in repairs[0][-1]["content"] and "KeyError" in repairs[0][-1]["content"]


async def test_one_agreeing_runner_alone_leans_but_is_no_verdict():
    def writer(lane, m):
        return code_block("yes") if lane == 0 else code_block("crash")
    final, _, _ = await race(FakeModel(writer))
    assert final["verdict"] == "UNSURE" and final["lean"] == "YES" and final["tally"]["yes"] == 1
    assert final["evidence"] == "the field was present" and "# yes" in final["code"]


async def test_a_unsure_race_with_no_votes_has_no_lean_and_empty_evidence():
    final, _, _ = await race(FakeModel(lambda lane, m: code_block("crash")))
    assert final["lean"] is None and final["evidence"] == "" and final["code"] == ""


async def test_the_runner_that_voted_first_gives_the_code_and_evidence_shown():
    def writer(lane, m):
        return code_block("yes") if lane in (2, 3) else code_block("crash")
    final, _, _ = await race(FakeModel(writer))
    assert final["lanes"] == [2, 3] and final["verdict"] == "YES"


async def test_an_account_error_is_reported_with_the_paused_message_and_flag():
    final, events, _ = await race(FakeModel(lambda lane, m: ModelError("key refused", 401, account=True)))
    assert final["verdict"] == "ERROR" and final["paused"] is True and final["error"] == engine.PAUSED_MESSAGE
    assert kinds(events, "error")[0]["message"] == engine.PAUSED_MESSAGE


async def test_an_error_race_has_no_tally_and_no_code_to_store():
    final, _, _ = await race(FakeModel(lambda lane, m: ModelError("key refused", 401, account=True)))
    assert "tally" not in final and "code" not in final


async def test_a_verdict_that_arrives_after_the_race_ended_changes_nothing():
    final, events, r = await race(FakeModel(lambda lane, m: code_block("yes")))
    before = dict(r.final)
    await r._vote(5, "NO", "late", "c", "o", 1.0)
    await r._vote(4, "NO", "late", "c", "o", 1.0)
    assert r.final == before and len(kinds(events, "verdict")) == 1


# ---- the patterns that tell a refusal about the key from a missing feature

def test_these_refusals_are_about_the_key():
    for text in ("HTTP 401 on /v1/x", "Unauthorized", "requires authentication", "Resource not accessible by personal access token",
                 "insufficient scope for this call", "this endpoint is not included in your plan", "must have access to the repository"):
        assert engine.AUTH_REFUSAL.search(text), text


def test_these_refusals_are_not_about_the_key():
    for text in ("404 not found", "model not found", "unknown field 'foo'", "HTTP 422 unprocessable", "the response has no usage field"):
        assert not engine.AUTH_REFUSAL.search(text), text


def test_these_outputs_show_a_script_that_left_by_the_wrong_door():
    for text in ("Temporary failure in name resolution", "Name or service not known", "Network is unreachable", "unknown vendor 'api'"):
        assert engine.OFF_ROUTE.search(text), text


def test_an_ordinary_error_is_not_an_off_route_error():
    assert not engine.OFF_ROUTE.search("KeyError: 'choices'")


# ---- the runner's script is written without a thinking phase

def test_a_runner_asks_for_no_thinking_and_a_reviewer_does_not():
    seen = []

    def handler(r):
        seen.append(json.loads(r.content))
        return httpx.Response(200, content=sse(delta("x", finish="stop")))

    m = model_for(handler)
    asyncio.run(m.write([{"role": "user", "content": "q"}], 0.2))
    stream(model_for(handler))
    assert seen[0]["reasoning_effort"] == "none" and "reasoning_effort" not in seen[1]


def test_a_model_that_refuses_the_setting_is_asked_again_without_it():
    seen = []

    def handler(r):
        seen.append(json.loads(r.content))
        if "reasoning_effort" in seen[-1]:
            return httpx.Response(400, text="unsupported parameter")
        return httpx.Response(200, content=sse(delta("ok", finish="stop")))

    assert asyncio.run(model_for(handler).write([{"role": "user", "content": "q"}], 0.2)).text == "ok"
    assert len(seen) == 2


def test_other_errors_are_not_asked_twice():
    seen = []

    def handler(r):
        seen.append(1)
        return httpx.Response(401, text="bad key")

    with pytest.raises(engine.ModelError):
        asyncio.run(model_for(handler).write([{"role": "user", "content": "q"}], 0.2))
    assert len(seen) == 1


def test_calls_made_names_graphql_and_skips_library_addresses():
    bases = ["http://127.0.0.1:8781/github", "http://127.0.0.1:8781/github-graphql", "http://127.0.0.1:8781/fireworks"]
    assert engine.calls_made('httpx.post("http://127.0.0.1:8781/github-graphql", json={"query": q})', bases) == ["POST /graphql"]
    code = 'client = OpenAI(base_url="http://127.0.0.1:8781/fireworks/inference/v1")\nclient.chat.completions.create(model="auto")'
    assert engine.calls_made(code, bases) == ["client.chat.completions.create"]
    assert engine._short_result('GET /x -> 404 {') == "GET /x -> 404" and engine._short_result("{") == "no clear output"


# ---- a repair thinks first, with room to finish

def test_a_thinking_reply_gets_more_room_and_no_effort_setting():
    seen = []

    def handler(r):
        seen.append(json.loads(r.content))
        return httpx.Response(200, content=sse(delta("x", finish="stop")))

    m = model_for(handler)
    asyncio.run(m.think([{"role": "user", "content": "q"}], 0.2))
    assert seen[0]["max_tokens"] == engine.THINK_TOKENS > engine.MAX_TOKENS and "reasoning_effort" not in seen[0]


class TwoWays(FakeModel):
    """Remembers which way each runner's script and each review was asked for."""

    def __init__(self, *a):
        super().__init__(*a)
        self.ways = []

    async def _ask(self, how, msgs, temperature, on_progress):
        kind = "review" if "The script concluded" in msgs[-1]["content"] or "Does this script genuinely" in msgs[-1]["content"] else "script"
        self.ways.append((kind, how, len(msgs)))
        return await FakeModel.stream(self, msgs, temperature, on_progress)

    async def write(self, msgs, temperature, on_progress=None):
        return await self._ask("write", msgs, temperature, on_progress)

    async def think(self, msgs, temperature, on_progress=None):
        return await self._ask("think", msgs, temperature, on_progress)

    async def stream(self, msgs, temperature, on_progress=None):
        return await self._ask("stream", msgs, temperature, on_progress)


async def test_the_first_script_is_written_straight_away_and_repairs_think():
    m = TwoWays(lambda lane, msgs: code_block("crash"))
    await race(m)
    assert {w for w in m.ways if w[2] == 2} == {("script", "write", 2)}
    assert {w[1] for w in m.ways if w[2] > 2} == {"think"}


async def test_a_repair_that_ran_out_of_room_is_followed_by_one_that_does_not_think():
    def writer(lane, msgs):
        return engine.Reply("", 0.05, 8000, "fake", 0.01, "length") if len(msgs) == 4 else code_block("crash")
    m = TwoWays(writer)
    await race(m)
    assert {w[1] for w in m.ways if w[2] == 4} == {"think"} and {w[1] for w in m.ways if w[2] == 6} == {"write"}


# ---- a reviewer reply nobody can read

async def test_an_empty_review_is_asked_once_more_and_the_second_reply_counts():
    seen = {}

    def reviewer(m):
        key = m[0]["content"]
        seen[key] = seen.get(key, 0) + 1
        return "" if seen[key] == 1 else "FAITHFUL\nit asserts the field"
    m = TwoWays(lambda lane, msgs: code_block(f"yes {lane}"), reviewer)
    final, events, _ = await race(m)
    assert final["verdict"] == "YES" and {"stream", "think"} == {w[1] for w in m.ways if w[0] == "review"}
    assert all(e["asked_again"] and not e["unparsed"] for e in kinds(events, "review_done"))


async def test_a_review_that_stays_unreadable_is_asked_twice_at_most_and_never_accepted():
    m = TwoWays(lambda lane, msgs: code_block("yes"), lambda msgs: "I think it might be fine")
    final, events, _ = await race(m)
    done = kinds(events, "review_done")
    assert final["verdict"] == "UNSURE" and final["tally"]["yes"] == 0
    assert all(e["unparsed"] and not e["accepted"] for e in done)
    assert sum(w[0] == "review" for w in m.ways) == 2 * len(done)


async def test_a_clear_rejection_is_not_asked_again():
    m = TwoWays(lambda lane, msgs: code_block("yes"), lambda msgs: "UNFAITHFUL\nno assertion")
    _, events, _ = await race(m)
    assert not any(e["asked_again"] for e in kinds(events, "review_done"))
    assert {w[1] for w in m.ways if w[0] == "review"} == {"stream"}


# ---- an example that does not have what was asked about

@pytest.mark.parametrize("text", [
    "AssertionError: the list is empty", "Could not resolve to a Release with the tag v0", "0 matching files returned",
    "no webhooks found for this repository", "verified: None", "results: []",
    "The script only checked arbitrary old releases", "the chosen model contains no adapter files"])
def test_these_suggest_the_example_lacked_the_thing(text):
    assert engine.example_may_be_wrong(text)


@pytest.mark.parametrize("text", ["KeyError: 'choices'", "SyntaxError: invalid syntax", "HTTP 422 unknown field 'foo'",
                                  "Invalid model id", "", None])
def test_these_say_nothing_about_the_example(text):
    assert not engine.example_may_be_wrong(text)


class Says(FakeSandbox):
    def __init__(self, out, rc=0):
        super().__init__()
        self.out, self.rc = out, rc

    async def run(self, code, timeout, race):
        return {"out": self.out, "rc": self.rc, "s": 0.1}


async def test_a_failed_assertion_sends_the_runner_to_find_a_real_example():
    m = FakeModel(lambda lane, msgs: code_block("x"))
    await race(m, sandbox=Says("Traceback\nAssertionError: no labels on this item", 1))
    repairs = [p[-1]["content"] for p in writers_prompts(m) if len(p) > 2]
    assert repairs and all(engine.FIND_EXAMPLE in r for r in repairs)


async def test_a_broken_script_is_not_told_to_look_for_another_example():
    m = FakeModel(lambda lane, msgs: code_block("crash"))
    await race(m)
    assert not any(engine.FIND_EXAMPLE in p[-1]["content"] for p in writers_prompts(m))


async def test_a_no_rejected_for_its_example_is_sent_to_find_one_and_never_counts():
    m = FakeModel(lambda lane, msgs: code_block("x"), lambda msgs: "SCRIPT_BUG\nthe chosen item has no attachments")
    final, _, _ = await race(m, sandbox=Says("VERDICT: NO - attachments field is empty"))
    assert final["verdict"] == "UNSURE" and final["tally"]["no"] == 0
    assert any(engine.FIND_EXAMPLE in p[-1]["content"] for p in writers_prompts(m))


# ---- a download the API hands out on another host

def test_a_signed_download_address_is_proof_but_other_redirects_are_not():
    assert "signed, temporary download address" in engine.REVIEW_YES
    assert "login page" in engine.REVIEW_YES and "moved API path proves nothing" in engine.REVIEW_YES
    assert "what the file contains still needs the file" in engine.REVIEW_YES


async def test_a_runner_that_followed_a_download_off_the_api_is_told_to_assert_the_address():
    m = FakeModel(lambda lane, msgs: code_block("x"))
    await race(m, sandbox=Says("ConnectionError: Failed to resolve 'files.example.net'", 1))
    r = [p[-1]["content"] for p in writers_prompts(m) if len(p) > 2][0]
    assert "signature or expiry" in r and "was not opened" in r


# ---- a 404 on the very path the question asked about

ASKED = "Can I fetch a past chat completion again by its id (GET /chat/completions/{id})?"
CALLED = 'import requests\nrequests.get(f"http://127.0.0.1:8781/fireworks/inference/v1/chat/completions/{cid}")'
BASES = ["http://127.0.0.1:8781/fireworks"]


@pytest.mark.parametrize("question", [ASKED, ASKED.replace("{id}", "<id>"), ASKED.replace("{id}", ":id")])
def test_a_missing_route_that_the_question_names_is_an_answer(question):
    assert engine.asked_path_missing(question, CALLED, "404 Path not found", BASES)


@pytest.mark.parametrize("question,code,evidence", [
    (ASKED, CALLED, "404 Not Found"),
    (ASKED, CALLED, "404 completion not found"),
    (ASKED, CALLED.replace("chat/completions", "completions"), "404 Path not found"),
    ("Can I fetch a past chat completion again by its id?", CALLED, "404 Path not found"),
    ("Can I use /chat/completions with tools?", CALLED, "404 Path not found"),
    (ASKED, "", "404 Path not found"),
    (ASKED, CALLED, ""),
])
def test_a_guessed_path_or_a_missing_item_is_still_not_an_answer(question, code, evidence):
    assert not engine.asked_path_missing(question, code, evidence, BASES)


class SameReply(FakeSandbox):
    async def run(self, code, timeout, race):
        return {"out": "VERDICT: NO - 404 Path not found", "rc": 0, "s": 0.1}


async def test_two_different_scripts_on_the_named_path_settle_a_no_but_copies_do_not():
    def block(lib):
        return "```python\n" + CALLED.replace("requests", lib) + "\n```"
    final, _, _ = await race(FakeModel(lambda lane, msgs: block("httpx" if lane % 2 else "requests")), sandbox=SameReply(), question=ASKED)
    assert final["verdict"] == "NO"
    final, _, _ = await race(FakeModel(lambda lane, msgs: block("requests")), sandbox=SameReply(), question=ASKED)
    assert final["verdict"] == "UNSURE"


# ---- an empty list for one of several things asked

def test_one_empty_field_is_accepted_only_beside_a_filled_one():
    assert "at least one is filled in as asked" in engine.REVIEW_YES
    assert "If every one is empty, or a field is missing, that is not proof" in engine.REVIEW_YES


def test_the_search_for_an_example_has_an_end():
    assert "at most 8 candidates" in engine.FIND_EXAMPLE and "which one was empty" in engine.FIND_EXAMPLE


# ---- a usage counter that every runner shares

@pytest.mark.parametrize("text", [
    "304 returned empty body but rate limit still decreased on conditional requests (4850 -> 4846)",
    "ETag gave 304 but X-RateLimit-Remaining dropped by 2 (4841 -> 4839), so it still costs rate limit",
    "304 returned but rate limit was still consumed: remaining 4831 -> 4829",
    "AssertionError: rate limit consumed: 4858 -> 4854", "the request still counts against the quota"])
def test_a_counter_that_went_down_is_recognised(text):
    assert engine.counter_moved(text)


@pytest.mark.parametrize("text", [
    "429 API rate limit exceeded", "the rate limit is 30 requests per minute", "422 Only the first 1000 search results are available",
    "page size capped at 100", "x-ratelimit-remaining header is missing", "max_tokens was ignored", "", None])
def test_a_limit_that_did_not_move_is_not(text):
    assert not engine.counter_moved(text)


async def test_a_no_from_a_shared_counter_never_counts_and_the_runner_learns_how_to_test_it():
    m = FakeModel(lambda lane, msgs: code_block(f"x{lane}"))
    final, events, _ = await race(m, sandbox=Says("VERDICT: NO - 304 but x-ratelimit-remaining dropped 4850 -> 4846"))
    assert final["verdict"] == "UNSURE" and final["tally"]["no"] == 0 and not kinds(events, "review_start")
    repairs = [p[-1]["content"] for p in writers_prompts(m) if len(p) > 2]
    assert repairs and all(engine.SHARED_COUNTER in r for r in repairs)
    assert all("same usage counter" in t["result"] for t in final["tried"])


async def test_a_yes_rejected_because_the_counter_moved_is_told_the_same():
    m = FakeModel(lambda lane, msgs: code_block("yes"), lambda msgs: "UNFAITHFUL\nthe rate limit remaining dropped from 10 to 8")
    await race(m)
    assert any(engine.SHARED_COUNTER in p[-1]["content"] for p in writers_prompts(m))
