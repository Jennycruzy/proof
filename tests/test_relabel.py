import importlib.util, json, sqlite3, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("relabel_blocked", ROOT / "scripts" / "relabel_blocked.py")
relabel = importlib.util.module_from_spec(spec)
sys.modules["relabel_blocked"] = relabel
spec.loader.exec_module(relabel)

EVENTS = [{"type": "vote", "verdict": "NO", "lane": 0, "count": 1},
          {"type": "verdict", "verdict": "NO", "tally": {"yes": 0, "no": 2, "blocked": 0}}]


def make(path):
    con = sqlite3.connect(path)
    con.execute("create table proofs (id text primary key, question text, verdict text, evidence text, output text, "
                "origin text, created real, events text)")
    con.execute("create table question_history (race_id text primary key, verdict text, flag text)")
    rows = [
        ("plan1", "Can I embed?", "NO", "403 Your Nexus plan includes chat completions. This endpoint is not included.", "", "bench", 1),
        ("gh1", "Can I star?", "NO", "HTTP 403 Resource not accessible by personal access token", "", "bench", 2),
        ("real1", "Can I stream?", "NO", "404 model does not support streaming", "", "bench", 3),
        ("bare1", "Can I x?", "NO", "HTTP 400 Invalid request", "", "bench", 4),
        ("yes1", "Can I y?", "YES", "the plan includes it", "", "bench", 5),
    ]
    for r in rows:
        con.execute("insert into proofs values (?,?,?,?,?,?,?,?)", (*r, json.dumps(EVENTS)))
        con.execute("insert into question_history values (?,?,?)", (r[0], r[2], "yes_to_no" if r[0] == "plan1" else None))
    con.commit()
    return con


def test_dry_run_lists_the_plan_and_permission_refusals_and_changes_nothing(tmp_path, capsys):
    db = tmp_path / "p.db"
    make(db).close()
    assert relabel.main(["--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "would relabel plan1" in out and "would relabel gh1" in out
    assert "real1" not in out and "bare1" not in out and "yes1" not in out
    assert "dry run: 2 race(s)" in out
    con = sqlite3.connect(db)
    assert {r[0] for r in con.execute("select verdict from proofs where id in ('plan1','gh1')")} == {"NO"}
    assert not (tmp_path / "backups").exists()


def test_apply_relabels_the_race_its_history_and_its_timeline_after_a_backup(tmp_path):
    db = tmp_path / "p.db"
    make(db).close()
    assert relabel.main(["--db", str(db), "--apply", "--only", "plan1"]) == 0
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    assert con.execute("select verdict from proofs where id='plan1'").fetchone()[0] == "BLOCKED"
    assert con.execute("select verdict from proofs where id='gh1'").fetchone()[0] == "NO"   # not named: untouched
    h = con.execute("select verdict, flag from question_history where race_id='plan1'").fetchone()
    assert tuple(h) == ("BLOCKED", None)
    ev = json.loads(con.execute("select events from proofs where id='plan1'").fetchone()[0])
    assert ev[0]["verdict"] == "BLOCKED" and ev[1]["verdict"] == "BLOCKED"
    assert ev[1]["tally"] == {"yes": 0, "no": 0, "blocked": 2}
    assert len(list((tmp_path / "backups").glob("before-relabel-*.db"))) == 1


def test_the_patterns_do_not_match_a_missing_feature():
    for text in ("404 Not Found", "Invalid request", "model not found", "does not support this parameter"):
        assert relabel.RULE.search(text) is None
