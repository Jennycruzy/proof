import json, shutil, subprocess
from pathlib import Path

import pytest

import app as proof_app
import vendorfiles
from test_app import _close_shared_client, client, fresh, put  # noqa: F401  (the app fixtures)

ROOT = Path(__file__).resolve().parent.parent
APP = (ROOT / "web" / "app.html").read_text()
RACE = (ROOT / "web" / "race.js").read_text()


def parse_vendor(extra=""):
    return vendorfiles.parse("id = 'acme'\nname = 'Acme'\nfacts = 'f'\nstyles = ['s']\n" + extra +
                             "[[relay]]\nbase = 'https://api.acme.example'\n[[relay.allow]]\n"
                             "methods = ['GET']\npath = '^a$'\n")


# ---- docs_url in the vendor files

def test_every_vendor_file_can_name_its_docs_and_the_three_do():
    v = vendorfiles.load(ROOT / "vendors")
    assert v["fireworks"]["docs_url"] == "https://docs.fireworks.ai"
    assert v["github"]["docs_url"] == "https://docs.github.com/rest"
    assert v["huggingface"]["docs_url"] == "https://huggingface.co/docs/hub/api"
    assert parse_vendor()["docs_url"] is None
    assert parse_vendor("docs_url = 'https://docs.acme.example'\n")["docs_url"] == "https://docs.acme.example"


def test_a_docs_url_that_is_not_https_is_refused():
    with pytest.raises(vendorfiles.VendorFileError):
        parse_vendor("docs_url = 'http://docs.acme.example'\n")


async def test_the_vendor_list_carries_each_apis_docs_link(fresh):
    async with client() as c:
        v = {x["id"]: x for x in (await c.get("/api/vendors")).json()}
    assert v["fireworks"]["docs_url"] == "https://docs.fireworks.ai"
    assert v["github"]["docs_url"] == "https://docs.github.com/rest"


# ---- where the question came from on GitHub

async def test_a_bench_race_shows_the_github_issue_it_came_from(fresh):
    import importlib.util, sys
    spec = importlib.util.spec_from_file_location("issue_waits", ROOT / "scripts" / "issue_waits.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["issue_waits"] = mod
    spec.loader.exec_module(mod)
    answers = json.loads(proof_app.ANSWERS_FILE.read_text())
    records = {w["ref"]: w for w in json.loads(proof_app.WAITS_FILE.read_text())["issues"] if not w["pr"]}
    pick = next(a for a in answers["answers"] if mod.ref_of(a.get("question_origin")) in records)
    rec = records[mod.ref_of(pick["question_origin"])]
    with proof_app.db() as con:
        put(con, "gh1", pick["question"], origin="bench")
    async with client() as c:
        p = (await c.get("/api/proof/gh1")).json()
    assert p["issue"]["url"] == pick["question_origin"] and p["issue"]["known_wait"] is True
    assert p["issue"]["state"] == rec["state"] and p["issue"]["first_h"] == rec["first_h"]


async def test_a_queue_race_shows_its_issue_link_without_claiming_a_wait(fresh):
    with proof_app.db() as con:
        con.execute("insert into queue_items (vendor,repo,number,title,url,created,status,question,race_id) "
                    "values (?,?,?,?,?,?,?,?,?)",
                    ("github", "cli/cli", 42, "T", "https://github.com/cli/cli/issues/42",
                     "2026-11-02T10:00:00Z", "raced", "Can I list the tags?", "qq1"))
        put(con, "qq1", "Can I list the tags?", origin="queue")
    async with client() as c:
        p = (await c.get("/api/proof/qq1")).json()
    assert p["issue"] == {"url": "https://github.com/cli/cli/issues/42", "created": "2026-11-02T10:00:00Z",
                          "state": None, "first_h": None, "known_wait": False, "ref": "cli/cli#42"}


# ---- the proof sheet and the race card

def test_what_was_tried_is_shown_only_when_the_race_has_it():
    assert "What was tried" in APP and "What was tried" in RACE
    assert "Array.isArray(v.tried)" in APP and 'if (!list.length || v.verdict === "YES") return ""' in APP
    assert "triedHtml(e.tried)" in RACE


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to run the page's own script")
async def test_the_page_can_draw_what_the_engine_says_was_tried():
    """A real race result goes through the page's own code, so the two cannot drift apart."""
    from test_engine import FakeModel, code_block, race
    script = "```python\n# no\nimport httpx\nhttpx.get('http://127.0.0.1:8781/fireworks/inference/v1/guess')\n```"
    final, _, _ = await race(FakeModel(lambda lane, m: script if lane < 2 else code_block("crash")))
    assert final["verdict"] == "UNSURE" and len(final["tried"]) == 6
    js = ("globalThis.window=globalThis;globalThis.matchMedia=()=>({matches:false,addEventListener(){}});"
          "globalThis.document={createElement(){return {}},addEventListener(){}};"
          + RACE + ";const R=globalThis.RaceCard||RaceCard;process.stdout.write(R.triedItems("
          + json.dumps(final["tried"]) + "))")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr[-600:]
    assert out.stdout.count("<li>") == 6 and "Runner 1" in out.stdout and "Runner 6" in out.stdout
    assert "GET /inference/v1/guess" in out.stdout and "404" in out.stdout
    assert "undefined" not in out.stdout and "[object" not in out.stdout and "NaN" not in out.stdout


def test_an_unsure_answer_says_no_verdict_yet_and_offers_a_next_step():
    assert "No verdict yet" in APP and "No verdict yet" in RACE
    assert "Try next" in APP and "Race it again" in APP
    assert "Closest script" in APP
    assert "similarAnswers" in APP and "docs_url" in APP and "trylist" in APP


def test_a_blocked_answer_says_this_sites_key_was_refused():
    assert "This site's key was refused" in RACE and "does not know the answer for your key" in RACE
    assert "ready to run with your own" in RACE
    assert "this site's key was refused" in APP and "KEYNOTE" in APP


def test_the_proof_page_can_copy_the_reply_as_markdown():
    assert "Copy reply" in APP and "function replyMarkdown" in APP
    assert "```python" in APP and "Proof: ${location.origin}/p/${p.id}" in APP


def test_the_proof_sheet_shows_where_the_question_was_asked_on_github():
    assert "Asked on GitHub" in APP
    assert "no reply from anyone else yet" in APP and "first reply after" in APP
    assert "the issue is closed" in APP and "answered here in" in APP


def test_repeated_evidence_is_shown_once():
    assert "function once(" in RACE and "seen.has(k)" in RACE and "RaceCard.once = once" in RACE
    assert "const once = RaceCard.once" in APP and "once(unsure" in APP
