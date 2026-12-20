"""Questions that claim something for any, every or all cases: examples that happen to work must not settle them."""
import pytest

import engine, store
from engine import ASKS_EVERY, asks_every, cut_at_word, parse_verdict
from test_engine import FakeModel, FakeSandbox, code_block, kinds, race

EMAIL = "Can I get the email address of any GitHub user from GET /users/{username}?"


@pytest.mark.parametrize("q", [
    EMAIL,
    "Does every model accept an image in the message?",
    "Does tool calling work for all models?",
    "Is the usage field always present in a streamed reply?",
])
def test_a_claim_about_every_case_is_recognised(q):
    assert asks_every(q)


@pytest.mark.parametrize("q", [
    "Is there any way to list branches by date?",
    "Can I check my remaining quota without using up any of that quota?",
    "Can I find the licence of a repo without downloading any files?",
    "Can I page through all results of a model search?",
    "Can I fetch only the fields for all-time downloads?",
    "Can I get the number of commits each contributor made?",
])
def test_ordinary_questions_are_left_alone(q):
    assert not asks_every(q)


class Scripted(FakeSandbox):
    async def run(self, code, timeout, race):
        self.runs += 1
        if "# hand" in code:
            return {"out": "VERDICT: YES - email filled in for ['octocat', 'cli']", "rc": 0, "s": 0.1}
        return {"out": "VERDICT: NO - Not always: torvalds returned email null; 3 of 8 users had one", "rc": 0, "s": 0.1}


def strict(msgs):
    """A reviewer that follows the extra rule when it is given one."""
    text = msgs[0]["content"]
    if "hand-picked examples are UNFAITHFUL" in text:
        return "UNFAITHFUL\nonly two accounts known to work were tried"
    return "GENUINE\na real counter-example" if "The script concluded" in text else "FAITHFUL\nok"


def writer(lane, msgs):
    """Hand-picked examples first; after the reviewer sends it back, ordinary ones (a different script per runner)."""
    sent_back = any("A reviewer rejected this" in m["content"] for m in msgs)
    return f"```python\nimport requests\nrequests.get('/search/users', params={{'page': {lane}}})  # sampled\n```" if sent_back \
        else code_block("hand")


async def test_two_hand_picked_examples_no_longer_prove_a_claim_about_any_user():
    final, events, _ = await race(FakeModel(writer, strict), Scripted(), question=EMAIL)
    assert final["verdict"] == "NO" and store.not_always(final["evidence"])
    assert not [e for e in kinds(events, "review_done") if e["verdict"] == "YES" and e["accepted"]]


async def test_runners_are_told_to_look_for_a_case_that_fails_and_never_to_find_one_that_works():
    model = FakeModel(writer, strict)
    await race(model, Scripted(), question=EMAIL)
    writers = [m for m in model.prompts if m[0]["role"] == "system"]
    assert writers and all(engine.EVERY_HINT in m[0]["content"] for m in writers)
    assert not any(engine.FIND_EXAMPLE in x["content"] for m in model.prompts for x in m)


async def test_an_ordinary_question_gets_neither_rule():
    model = FakeModel(lambda lane, msgs: code_block("yes"))
    final, _, _ = await race(model)
    seen = "".join(x["content"] for m in model.prompts for x in m)
    assert final["verdict"] == "YES"
    assert engine.EVERY_HINT not in seen and engine.EVERY_YES not in seen and engine.EVERY_NO not in seen


@pytest.mark.parametrize("text,expect", [("Not always: x is null", True), ("not always - x", True),
                                         ("404 not found", False), ("It does not always work", False), (None, False)])
def test_only_evidence_that_opens_with_not_always_gets_that_stamp(text, expect):
    assert store.not_always(text) is expect


def test_long_evidence_ends_at_a_word_not_in_the_middle_of_an_address():
    out = "VERDICT: YES - returned only 100 commits " + "word " * 48 + "<https://api.github.com/repositories/212613049/commits>"
    said = parse_verdict(out)[1]
    assert len(said) <= 300 and said.endswith("word…")
    assert cut_at_word("short", 300) == "short"


def test_a_connection_failure_is_said_in_plain_words():
    out = "Traceback (most recent call last):\nrequests.exceptions.ConnectionError: HTTPSConnectionPool(host='api.github.com', port=443)"
    assert engine._crash_summary(out) == "could not connect to an address outside the API"


def test_history_carries_the_evidence_so_old_checks_get_the_right_stamp(tmp_path):
    con = store.connect(str(tmp_path / "p.db"))
    con.execute("insert into proofs (id,vendor,question,verdict,seconds,evidence,created,origin) values "
                "('a','github','Any?','NO',2.0,'Not always: one is null',5.0,'visitor')")
    store.record_history(con, "a", "github", "Any?", "NO", 2.0, 5.0)
    assert store.history_for(con, "github", "Any?")[0]["evidence"] == "Not always: one is null"


LATEST = "Does GET /repos/{owner}/{repo}/releases/latest always return a release for a public repository?"


class Missing(FakeSandbox):
    def __init__(self, worked):
        super().__init__()
        self.worked = worked

    async def run(self, code, timeout, race):
        self.runs += 1
        return {"out": f"VERDICT: NO - Not always: a/b returned HTTP 404 'Not Found'; worked for {self.worked} of 8 checked", "rc": 0, "s": 0.1}


def sampled(lane, msgs):
    return f"```python\nimport requests\nrequests.get('/repositories', params={{'since': {lane}}})\n```"


async def test_a_404_for_one_example_counts_when_the_same_call_worked_for_others():
    final, _, _ = await race(FakeModel(sampled, strict), Missing(3), question=LATEST)
    assert final["verdict"] == "NO" and store.not_always(final["evidence"])


async def test_a_404_for_every_example_still_proves_nothing():
    final, _, _ = await race(FakeModel(sampled, strict), Missing(0), question=LATEST)
    assert final["verdict"] == "UNSURE"


async def test_a_404_on_an_ordinary_question_is_still_sent_back():
    final, _, _ = await race(FakeModel(sampled, strict), Missing(3))
    assert final["verdict"] == "UNSURE"


@pytest.mark.parametrize("evidence,out,expect", [
    ("Not always: a/b 404", "VERDICT: NO - Not always: a/b 404; worked for 5 of 12 checked", True),
    ("Not always: a/b 404", "VERDICT: NO - Not always: a/b 404; worked for 0 of 8 checked", False),
    ("Not always: a/b 404", "tried 3 of 8 pages\nVERDICT: NO - Not always: a/b 404", False),
    ("a/b 404; worked for 5 of 12", "VERDICT: NO - a/b 404; worked for 5 of 12", False),
])
def test_only_a_count_where_some_worked_and_some_did_not_shows_the_path_is_right(evidence, out, expect):
    assert engine.fails_for_some(evidence, out) is expect
