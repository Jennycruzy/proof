import asyncio, importlib.util, json, sys
from pathlib import Path

import pytest

import engine
from engine import ModelError, Reply

ROOT = Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


baseline = load("baseline")
slow_check = load("slow_check")


def item(id="x-1", vendor="github", answer="yes", q="Can I list the tags?"):
    return {"id": id, "vendor": vendor, "answer": answer, "question": q}


class Said:
    """A fake model that answers every plain-call prompt with `text`, or raises it."""

    def __init__(self, text):
        self.text, self.prompts = text, []

    async def stream(self, msgs, temperature, on_progress=None):
        self.prompts.append((msgs, temperature))
        if isinstance(self.text, Exception):
            raise self.text
        return Reply(self.text, 0.2, 31, "fake-router/model-7", 0.05, "stop")


def ask(model, it):
    return asyncio.run(baseline.ask(model, it, asyncio.Semaphore(1)))


# ---- baseline: reading the reply

def test_a_plain_yes_is_read_as_yes():
    assert baseline.parse("ANSWER: YES\nIt does.") == "yes"


def test_a_plain_no_and_blocked_are_read():
    assert baseline.parse("ANSWER: NO\nIt does not.") == "no"
    assert baseline.parse("ANSWER: BLOCKED\nNot on free plans.") == "blocked"


def test_a_reply_with_no_answer_line_gives_none():
    assert baseline.parse("I think it probably works.") is None
    assert baseline.parse("") is None and baseline.parse(None) is None


def test_the_answer_may_come_after_other_words_and_a_space_is_optional():
    assert baseline.parse("Thinking... ANSWER:NO because") == "no"


def test_a_word_that_only_starts_like_yes_is_not_an_answer():
    assert baseline.parse("ANSWER: YESTERDAY") is None


def test_lowercase_answers_are_not_accepted():
    assert baseline.parse("answer: yes") is None


def test_the_first_answer_line_wins_when_there_are_two():
    assert baseline.parse("ANSWER: NO\nANSWER: YES") == "no"


# ---- baseline: the prompt and one question

def test_the_prompt_says_nothing_can_be_run_and_asks_for_one_line():
    assert "you cannot run code" in baseline.PROMPT and '"ANSWER: YES", "ANSWER: NO" or "ANSWER: BLOCKED"' in baseline.PROMPT


def test_a_question_is_sent_once_with_the_vendor_name_at_temperature_zero():
    m = Said("ANSWER: YES\nok")
    ask(m, item(vendor="fireworks", q="Can I stream?"))
    msgs, temp = m.prompts[0]
    assert len(m.prompts) == 1 and temp == 0 and "Fireworks AI" in msgs[0]["content"] and "Can I stream?" in msgs[0]["content"]


def test_the_plain_call_has_no_system_prompt_or_vendor_facts():
    m = Said("ANSWER: YES")
    ask(m, item())
    msgs, _ = m.prompts[0]
    assert [x["role"] for x in msgs] == ["user"] and "PROOF_RUN_KEY" not in msgs[0]["content"]


def test_a_row_keeps_the_known_answer_what_was_said_tokens_and_model():
    row = ask(Said("ANSWER: NO\nbecause"), item(id="gh-9", answer="yes"))
    assert (row["id"], row["known"], row["said"], row["tokens"], row["model"]) == ("gh-9", "yes", "no", 31, "fake-router/model-7")


def test_a_model_error_becomes_a_row_with_no_answer_and_the_reason():
    row = ask(Said(ModelError("The model service had an error (HTTP 500)")), item())
    assert row["said"] is None and row["tokens"] == 0 and row["model"] is None and row["reply"].startswith("ERROR The model service")


def test_only_the_last_600_characters_of_a_reply_are_kept():
    row = ask(Said("ANSWER: YES\n" + "z" * 900), item())
    assert len(row["reply"]) == 600 and row["said"] == "yes"


# ---- baseline: scoring

def rows(*pairs):
    return [{"known": k, "said": s} for k, s in pairs]


def test_score_counts_a_matching_answer_as_right():
    assert baseline.score(rows(("yes", "yes"), ("no", "no"), ("blocked", "blocked")))["right"] == 3


def test_score_counts_a_different_answer_as_wrong():
    assert baseline.score(rows(("yes", "no"), ("blocked", "yes")))["wrong"] == 2


def test_score_counts_a_missing_answer_as_no_answer_only_on_scored_questions():
    s = baseline.score(rows(("yes", None), ("unclear", None)))
    assert (s["no_answer"], s["not_scored"]) == (1, 1)


def test_score_never_scores_an_unclear_question_even_when_answered():
    s = baseline.score(rows(("unclear", "yes")))
    assert (s["right"], s["wrong"], s["not_scored"]) == (0, 0, 1)


def test_score_asked_is_the_number_of_rows():
    assert baseline.score(rows(("yes", "yes"), ("no", "yes"), ("unclear", None)))["asked"] == 3


def test_score_of_nothing_is_all_zero():
    assert baseline.score([]) == {"right": 0, "wrong": 0, "no_answer": 0, "not_scored": 0, "asked": 0}


# ---- baseline: the whole command

def test_the_command_writes_the_rows_and_a_summary_and_prints_the_misses(tmp_path, monkeypatch, capsys):
    answers = tmp_path / "a.json"
    answers.write_text(json.dumps({"answers": [item("a-1", "github", "yes"), item("a-2", "github", "no", "Can I delete?")]}))
    out = tmp_path / "b.json"
    monkeypatch.setattr(engine, "FireworksModel", lambda: Said("ANSWER: YES\nok"))
    monkeypatch.setattr(sys, "argv", ["baseline.py", "--answers", str(answers), "--out", str(out), "--parallel", "2"])
    baseline.main()
    doc = json.loads(out.read_text())
    assert doc["summary"] == {"right": 1, "wrong": 1, "no_answer": 0, "not_scored": 0, "asked": 2}
    assert [r["id"] for r in doc["rows"]] == ["a-1", "a-2"]
    assert "miss a-2 known no said yes" in capsys.readouterr().out


def test_the_command_does_not_list_unclear_questions_as_misses(tmp_path, monkeypatch, capsys):
    answers = tmp_path / "a.json"
    answers.write_text(json.dumps([item("a-1", "github", "unclear")]))
    monkeypatch.setattr(engine, "FireworksModel", lambda: Said("ANSWER: NO"))
    monkeypatch.setattr(sys, "argv", ["baseline.py", "--answers", str(answers), "--out", str(tmp_path / "b.json")])
    baseline.main()
    assert "miss" not in capsys.readouterr().out


def test_no_more_than_the_given_number_of_questions_run_at_once():
    live = {"now": 0, "peak": 0}

    class Slow:
        async def stream(self, msgs, temperature, on_progress=None):
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
            await asyncio.sleep(0.02)
            live["now"] -= 1
            return Reply("ANSWER: YES", 0.02, 5, "m", 0.0, "stop")

    async def go():
        gate = asyncio.Semaphore(2)
        return await asyncio.gather(*(baseline.ask(Slow(), item(f"x-{i}"), gate) for i in range(6)))

    assert len(asyncio.run(go())) == 6 and live["peak"] == 2


# ---- slow check: the wait maths, with a clock the test controls

class Clock:
    def __init__(self):
        self.now, self.slept = 1000.0, []

    def time(self):
        return self.now

    async def sleep(self, s):
        self.slept.append(s)
        self.now += s


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(slow_check.time, "time", c.time)
    monkeypatch.setattr(slow_check.asyncio, "sleep", c.sleep)
    return c


def throttled(monkeypatch, clock, tokens, took, tps=100):
    """A Throttled model whose real reply has `tokens` tokens and took `took` seconds."""
    async def fake(self, msgs, temperature, on_progress=None, effort=None, limit=None):
        clock.now += took
        return Reply("text", took, tokens, "m", 0.0, "stop")
    monkeypatch.setattr(engine.FireworksModel, "stream", fake)
    return slow_check.Throttled(tps)


def stream(m):
    return asyncio.run(m.stream([{"role": "user", "content": "q"}], 0))


def test_a_short_wait_is_added_when_the_reply_came_faster_than_the_speed(monkeypatch, clock):
    stream(throttled(monkeypatch, clock, tokens=200, took=0.5))
    assert clock.slept == [pytest.approx(1.5)]


def test_no_wait_is_added_when_the_reply_was_already_slower(monkeypatch, clock):
    stream(throttled(monkeypatch, clock, tokens=50, took=3.0))
    assert clock.slept == []


def test_a_reply_that_took_exactly_as_long_as_the_speed_allows_adds_nothing(monkeypatch, clock):
    stream(throttled(monkeypatch, clock, tokens=100, took=1.0))
    assert clock.slept == []


def test_a_reply_with_no_tokens_adds_nothing(monkeypatch, clock):
    stream(throttled(monkeypatch, clock, tokens=0, took=0.2))
    assert clock.slept == []


def test_the_wait_scales_with_the_requested_speed(monkeypatch, clock):
    stream(throttled(monkeypatch, clock, tokens=300, took=0.0, tps=50))
    assert clock.slept == [pytest.approx(6.0)]


def test_the_reply_time_afterwards_is_the_whole_throttled_time(monkeypatch, clock):
    rep = stream(throttled(monkeypatch, clock, tokens=200, took=0.5))
    assert rep.secs == pytest.approx(2.0, abs=0.001)


def test_the_reply_text_and_token_count_pass_through_unchanged(monkeypatch, clock):
    rep = stream(throttled(monkeypatch, clock, tokens=200, took=0.5))
    assert (rep.text, rep.tokens, rep.model, rep.finish) == ("text", 200, "m", "stop")


def test_the_speed_is_kept_on_the_model():
    assert slow_check.Throttled(40).tps == 40


# ---- slow check: one race and the whole command

class Finished:
    """Stands in for engine.Race: ends with a fixed result."""
    result = {"verdict": "YES", "t": 12.5, "ghost_t": 13.4}
    made = []

    def __init__(self, question, vendor, emit, model=None, race_id=None, deadline=None):
        type(self).made.append({"q": question, "vendor": vendor, "model": model, "id": race_id, "deadline": deadline})

    async def run(self):
        return dict(type(self).result)


@pytest.fixture
def fake_race(monkeypatch):
    Finished.made = []
    Finished.result = {"verdict": "YES", "t": 12.5, "ghost_t": 13.4}
    monkeypatch.setattr(engine, "Race", Finished)
    return Finished


def test_one_race_reports_the_engine_time_and_the_computed_slow_time(fake_race):
    row = asyncio.run(slow_check.one(item("fw-02", "fireworks"), 100))
    assert (row["id"], row["verdict"], row["engine_t"], row["estimate_seconds"]) == ("fw-02", "YES", 12.5, 13.4)


def test_one_race_uses_the_throttled_model_and_a_long_deadline(fake_race):
    asyncio.run(slow_check.one(item(), 80))
    made = fake_race.made[0]
    assert isinstance(made["model"], slow_check.Throttled) and made["model"].tps == 80 and made["deadline"] == 300


def test_one_race_gets_an_id_that_cannot_collide_with_a_stored_proof(fake_race):
    asyncio.run(slow_check.one(item(), 100))
    asyncio.run(slow_check.one(item(), 100))
    ids = [m["id"] for m in fake_race.made]
    assert all(i.startswith("s") and len(i) == 12 for i in ids) and ids[0] != ids[1]


def test_races_run_one_at_a_time_in_the_order_given(fake_race):
    rows = asyncio.run(slow_check.main_async([item("a", q="Q one?"), item("b", q="Q two?")], 100))
    assert [r["id"] for r in rows] == ["a", "b"] and [m["q"] for m in fake_race.made] == ["Q one?", "Q two?"]


def run_command(tmp_path, monkeypatch, ids, items):
    answers = tmp_path / "a.json"
    answers.write_text(json.dumps({"answers": items}))
    out = tmp_path / "s.json"
    monkeypatch.setattr(sys, "argv", ["slow_check.py", "--answers", str(answers), "--ids", ids, "--out", str(out), "--tps", "100"])
    slow_check.main()
    return json.loads(out.read_text())


def test_the_command_summarises_the_races_it_ran(tmp_path, monkeypatch, fake_race, capsys):
    doc = run_command(tmp_path, monkeypatch, "a,b", [item("a"), item("b"), item("c")])
    s = doc["summary"]
    assert (s["tps"], s["races"], s["compared"], s["median_measured"], s["median_estimate"]) == (100, 2, 2, 12.5, 13.4)
    assert s["median_gap_pct"] == 7.2 and [r["id"] for r in doc["rows"]] == ["a", "b"]


def test_the_command_leaves_out_races_without_a_verdict_from_the_summary(tmp_path, monkeypatch, fake_race):
    fake_race.result = {"verdict": "UNSURE", "t": 40.0, "ghost_t": None}
    s = run_command(tmp_path, monkeypatch, "a", [item("a")])["summary"]
    assert s == {"tps": 100, "races": 1, "compared": 0}


def test_asking_for_an_id_that_is_not_in_the_key_stops_the_command(tmp_path, monkeypatch, fake_race):
    with pytest.raises(KeyError):
        run_command(tmp_path, monkeypatch, "nope", [item("a")])
