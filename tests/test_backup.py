import sqlite3, sys, os

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import backup_db


def make_db(path, rows=5):
    con = sqlite3.connect(path)
    con.execute("create table proofs (id text primary key, question text)")
    con.executemany("insert into proofs values (?,?)", [(f"id{i}", f"q{i}") for i in range(rows)])
    con.commit()
    con.close()


def test_backup_is_a_working_copy_and_only_three_are_kept(tmp_path):
    db = tmp_path / "proof.db"
    make_db(db)
    made = [backup_db.backup(db, tmp_path / "b", now=1_800_000_000 + i * 86400) for i in range(6)]
    kept = sorted(p.name for p in (tmp_path / "b").iterdir())
    assert kept == [p.name for p in made[-3:]]
    con = sqlite3.connect(made[-1])
    assert con.execute("select count(*) from proofs").fetchone()[0] == 5
    assert (made[-1].stat().st_mode & 0o777) == 0o600
    assert not list((tmp_path / "b").glob("*.part"))


def test_a_copy_taken_while_the_database_is_being_written_is_whole(tmp_path):
    db = tmp_path / "proof.db"
    make_db(db, 50)
    writer = sqlite3.connect(db)
    writer.execute("insert into proofs values ('late','q')")  # an open, uncommitted write
    out = backup_db.backup(db, tmp_path / "b")
    writer.commit()
    assert sqlite3.connect(out).execute("pragma integrity_check").fetchone()[0] == "ok"
    assert sqlite3.connect(out).execute("select count(*) from proofs").fetchone()[0] == 50


def test_missing_database_fails_loudly_and_keeps_old_copies(tmp_path):
    db = tmp_path / "proof.db"
    make_db(db)
    first = backup_db.backup(db, tmp_path / "b", now=1_800_000_000)
    try:
        backup_db.backup(tmp_path / "gone.db", tmp_path / "b", now=1_800_090_000)
        raise AssertionError("should have failed")
    except sqlite3.OperationalError:
        pass
    assert first.exists()
