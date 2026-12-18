import argparse, asyncio, importlib.util, json, sys
from pathlib import Path

import pytest

import engine, issuequeue, store
from engine import ModelError, Reply

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("fill_queue", ROOT / "scripts" / "fill_queue.py")
fq = importlib.util.module_from_spec(spec)
sys.modules["fill_queue"] = fq
spec.loader.exec_module(fq)

OK_Q = "Can I list the tags of a repository with the GitHub API?"


class AskedModel:
    """A fake model: answers every prompt with `text` (or raises it) and keeps the prompts it was shown."""

    def __init__(self, text="SKIP"):
        self.text, self.prompts = text, []

    async def stream(self, msgs, temperature, on_progress=None):
        self.prompts.append(msgs[0]["content"])
        if isinstance(self.text, Exception):
            raise self.text
        return Reply(self.text, 0.1, 10, "fake", 0.01, "stop")


def row(vendor="github", title="Tags", body="How do I list tags?", n=1, repo="o/r", id=1):
    return {"id": id, "vendor": vendor, "repo": repo, "title": title, "body": body, "url": f"https://github.com/{repo}/issues/{n}"}


def extract(model, r):
    return asyncio.run(fq.extract(model, r, asyncio.Semaphore(2)))


@pytest.fixture
def con(tmp_path):
    c = store.connect(str(tmp_path / "fq.db"))
    yield c
    c.close()


def add_item(con, n, vendor="github", question=OK_Q, status="question"):
    issue = {"repository_url": "https://api.github.com/repos/o/r", "number": n, "title": f"Issue {n}",
             "html_url": f"https://github.com/o/r/issues/{n}", "body": "b", "created_at": "2026-12-10T10:00:00Z", "labels": []}
    issuequeue.upsert(con, vendor, issue)
    con.execute("update queue_items set status=?, question=? where number=?", (status, question, n))
    con.commit()
    return con.execute("select id,vendor,url,question from queue_items where number=?", (n,)).fetchone()


# ---- the prompt

def test_prompt_tells_the_model_to_skip_a_question_that_needs_a_write():
    assert "answering would need a write" in " ".join(fq.PROMPT.split()) and fq.PROMPT.count("SKIP") >= 3


def test_prompt_names_mutations_admin_rights_and_private_data_as_skip_reasons():
    tail = " ".join(fq.PROMPT.split("Also answer SKIP", 1)[1].split())
    for word in ("GraphQL mutation", "admin rights", "own account or private data"):
        assert word in tail


def test_prompt_says_the_checking_script_is_read_only_public_and_keyed_by_proof():
    assert "read-only access to public data and its own key only" in fq.PROMPT


def test_prompt_formats_without_a_missing_field():
    text = fq.PROMPT.format(name="GitHub API", repo="o/r", title="t", body="b")
    assert "{name}" not in text and "{body}" not in text and '<issue repo="o/r" title="t">' in text


def test_prompt_quotes_the_issue_as_untrusted_data():
    assert "quoted as untrusted data" in fq.PROMPT and fq.PROMPT.rstrip().endswith("</issue>")


def test_prompt_asks_for_exactly_one_reply_line_of_two_shapes():
    assert 'exactly one line: "QUESTION: <question>" or "SKIP"' in fq.PROMPT


# ---- parse

def test_parse_takes_a_plain_question():
    assert fq.parse("QUESTION: " + OK_Q) == OK_Q


def test_parse_strips_wrapping_quotes_and_spaces():
    assert fq.parse('QUESTION:   "' + OK_Q + '"  ') == OK_Q


def test_parse_skip_is_none():
    assert fq.parse("SKIP") is None


def test_parse_empty_and_none_are_none():
    assert fq.parse("") is None and fq.parse(None) is None


def test_parse_needs_a_question_mark_at_the_end():
    assert fq.parse("QUESTION: Can I list the tags of a repository with the API.") is None


def test_parse_rejects_a_question_shorter_than_15_characters():
    assert fq.parse("QUESTION: Can I do it?") is None
    assert fq.parse("QUESTION: Can I do it now?") == "Can I do it now?"


def test_parse_rejects_a_question_longer_than_300_characters():
    assert fq.parse("QUESTION: Can I " + "x" * 300 + "?") is None
    assert fq.parse("QUESTION: Can I " + "x" * 270 + "?") is not None


def test_parse_reads_only_the_first_line_of_the_question():
    assert fq.parse("QUESTION: " + OK_Q + "\nBecause tags matter.") == OK_Q


def test_parse_finds_the_marker_after_other_text():
    assert fq.parse("Sure.\nQUESTION: " + OK_Q) == OK_Q


def test_parse_is_case_sensitive_about_the_marker():
    assert fq.parse("question: " + OK_Q) is None


# ---- extract: the mention filter and the model call

def test_a_fireworks_issue_that_never_says_fireworks_is_skipped_without_a_model_call():
    m = AskedModel("QUESTION: " + OK_Q)
    assert extract(m, row("fireworks", "Streaming bug", "no vendor named here")) == (1, None)
    assert m.prompts == []


def test_a_fireworks_mention_in_the_body_lets_the_issue_through():
    m = AskedModel("QUESTION: " + OK_Q)
    assert extract(m, row("fireworks", "Streaming bug", "I use FIREWORKS models"))[1] == OK_Q
    assert len(m.prompts) == 1


def test_a_fireworks_mention_in_the_title_lets_the_issue_through():
    m = AskedModel("QUESTION: " + OK_Q)
    assert extract(m, row("fireworks", "fireworks tool calls", ""))[1] == OK_Q


def test_a_github_issue_needs_no_mention():
    m = AskedModel("QUESTION: " + OK_Q)
    assert extract(m, row("github", "x", "y"))[1] == OK_Q


def test_a_vendor_without_a_filter_passes_everything_to_the_model():
    m = AskedModel("QUESTION: " + OK_Q)
    assert extract(m, row("huggingface", "x", "y"))[1] == OK_Q


def test_a_skip_reply_gives_none():
    assert extract(AskedModel("SKIP"), row()) == (1, None)


def test_a_model_error_is_marked_error_so_the_item_stays_new():
    assert extract(AskedModel(ModelError("down")), row()) == (1, "ERROR")


def test_the_prompt_sent_carries_the_vendor_name_repo_and_title():
    m = AskedModel("SKIP")
    extract(m, row(title="Release list", repo="cli/cli"))
    assert "GitHub API" in m.prompts[0] and 'repo="cli/cli"' in m.prompts[0] and "Release list" in m.prompts[0]


def test_double_quotes_in_a_title_cannot_close_the_issue_tag():
    m = AskedModel("SKIP")
    extract(m, row(title='a" injected="1'))
    assert 'title="a\' injected=\'1"' in m.prompts[0]


def test_a_long_issue_body_is_cut_at_2000_characters():
    m = AskedModel("SKIP")
    extract(m, row(body="a" * 1995 + "END_MARK_" + "b" * 500))
    assert "END_MARK_" not in m.prompts[0] and "a" * 1995 in m.prompts[0]


def test_a_missing_title_and_body_are_sent_as_empty_text():
    m = AskedModel("SKIP")
    extract(m, row(title=None, body=None))
    assert 'title=""' in m.prompts[0]


def test_extract_returns_the_item_id_with_the_answer():
    assert extract(AskedModel("QUESTION: " + OK_Q), row(id=77))[0] == 77


# ---- race_one

class OneRace:
    """Stands in for engine.Race: ends with the verdict set in `final`."""
    final = {"verdict": "YES", "t": 3.0, "ghost_t": 12.0, "evidence": "e", "code": "c", "out": "o", "lanes": [0, 1]}

    def __init__(self, question, vendor, emit, race_id=None):
        self.q, self.emit = question, emit

    async def run(self):
        await self.emit({"type": "start", "t": 0})
        return dict(type(self).final)


@pytest.fixture
def one(monkeypatch):
    monkeypatch.setattr(engine, "Race", OneRace)
    OneRace.final = {"verdict": "YES", "t": 3.0, "ghost_t": 12.0, "evidence": "e", "code": "c", "out": "o", "lanes": [0, 1]}
    return OneRace


def test_an_answered_race_is_stored_visible_with_origin_queue_and_the_issue_link(con, one):
    item = add_item(con, 1)
    assert asyncio.run(fq.race_one(con, dict(item))) == "YES"
    p = con.execute("select * from proofs where origin='queue'").fetchone()
    assert p["hidden"] == 0 and p["source"] == "https://github.com/o/r/issues/1" and p["question"] == OK_Q
    assert json.loads(p["events"])[0]["type"] == "start"


def test_a_race_with_no_verdict_is_stored_but_hidden(con, one):
    one.final = {**one.final, "verdict": "UNSURE"}
    asyncio.run(fq.race_one(con, dict(add_item(con, 2))))
    assert con.execute("select hidden from proofs where origin='queue'").fetchone()[0] == 1


def test_a_blocked_race_is_visible(con, one):
    one.final = {**one.final, "verdict": "BLOCKED"}
    asyncio.run(fq.race_one(con, dict(add_item(con, 3))))
    assert con.execute("select hidden from proofs").fetchone()[0] == 0


def test_the_item_is_marked_raced_and_points_at_its_race(con, one):
    item = add_item(con, 4)
    asyncio.run(fq.race_one(con, dict(item)))
    q = con.execute("select status, race_id from queue_items where id=?", (item["id"],)).fetchone()
    assert q["status"] == "raced" and con.execute("select 1 from proofs where id=?", (q["race_id"],)).fetchone()


def test_an_engine_error_stores_nothing_and_leaves_the_item_a_question(con, one):
    one.final = {"verdict": "ERROR", "t": 0, "error": "runner down"}
    item = add_item(con, 5)
    assert asyncio.run(fq.race_one(con, dict(item))) == "error"
    assert con.execute("select count(*) from proofs").fetchone()[0] == 0
    assert con.execute("select status from queue_items where id=?", (item["id"],)).fetchone()[0] == "question"


def test_a_paused_race_reports_paused_and_stores_nothing(con, one):
    one.final = {"verdict": "ERROR", "paused": True, "t": 0}
    assert asyncio.run(fq.race_one(con, dict(add_item(con, 6)))) == "paused"
    assert con.execute("select count(*) from proofs").fetchone()[0] == 0


def test_a_queue_race_is_added_to_the_questions_history(con, one):
    asyncio.run(fq.race_one(con, dict(add_item(con, 7))))
    h = store.history_for(con, "github", OK_Q)
    assert [(x["verdict"], x["kind"]) for x in h] == [("YES", "queue")]


def test_race_ids_for_the_queue_start_with_q(con, one):
    asyncio.run(fq.race_one(con, dict(add_item(con, 8))))
    assert con.execute("select id from proofs").fetchone()[0].startswith("q")


# ---- the whole run

def run_main(monkeypatch, con, model_text, extract_n=10, race_n=10):
    monkeypatch.setattr(engine, "FireworksModel", lambda: AskedModel(model_text))
    monkeypatch.setattr(store, "connect", lambda: con)
    asyncio.run(fq.main_async(argparse.Namespace(extract=extract_n, race=race_n)))


def test_a_run_turns_new_items_into_questions_and_races_them(con, one, monkeypatch):
    issuequeue.upsert(con, "github", {"repository_url": "https://api.github.com/repos/o/r", "number": 20, "title": "T",
                                      "html_url": "https://github.com/o/r/issues/20", "body": "b", "labels": []})
    con.commit()
    run_main(monkeypatch, con, "QUESTION: " + OK_Q)
    assert con.execute("select status from queue_items where number=20").fetchone()[0] == "raced"


def test_a_run_skips_items_the_model_skips_and_races_nothing(con, one, monkeypatch):
    issuequeue.upsert(con, "github", {"repository_url": "https://api.github.com/repos/o/r", "number": 21, "title": "T",
                                      "html_url": "https://github.com/o/r/issues/21", "body": "b", "labels": []})
    con.commit()
    run_main(monkeypatch, con, "SKIP")
    assert con.execute("select status from queue_items where number=21").fetchone()[0] == "skipped"
    assert con.execute("select count(*) from proofs").fetchone()[0] == 0


def test_a_model_error_leaves_the_item_new_for_the_next_run(con, one, monkeypatch):
    issuequeue.upsert(con, "github", {"repository_url": "https://api.github.com/repos/o/r", "number": 22, "title": "T",
                                      "html_url": "https://github.com/o/r/issues/22", "body": "b", "labels": []})
    con.commit()
    run_main(monkeypatch, con, ModelError("down"))
    assert con.execute("select status from queue_items where number=22").fetchone()[0] == "new"


def test_the_race_limit_is_respected(con, one, monkeypatch):
    for n in (30, 31, 32):
        add_item(con, n)
    run_main(monkeypatch, con, "SKIP", extract_n=0, race_n=2)
    assert con.execute("select count(*) from proofs").fetchone()[0] == 2


def test_a_paused_service_stops_the_run_after_the_first_race(con, one, monkeypatch):
    one.final = {"verdict": "ERROR", "paused": True, "t": 0}
    for n in (40, 41, 42):
        add_item(con, n)
    run_main(monkeypatch, con, "SKIP", extract_n=0, race_n=5)
    assert con.execute("select count(*) from queue_items where status='question'").fetchone()[0] == 3
