"""Copy the race database to a dated file and keep the newest few.

    python scripts/backup_db.py [database] [backup folder]

The copy is made with sqlite's own backup call, so it is consistent even while the server is writing,
and it is checked before older copies are removed.
"""
import os, sqlite3, sys, time
from pathlib import Path

KEEP = 3


def backup(db, folder, keep=KEEP, now=None):
    db, folder = Path(db), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ("proof-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime(now or time.time())) + ".db")
    tmp = target.with_suffix(".part")
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    check = sqlite3.connect(tmp)
    try:
        ok = check.execute("pragma integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()
    if not ok:
        tmp.unlink()
        raise RuntimeError("the copy failed its integrity check; older copies were kept")
    os.chmod(tmp, 0o600)
    tmp.rename(target)
    for old in sorted(folder.glob("proof-*.db"))[:-keep]:
        old.unlink()
    return target


if __name__ == "__main__":
    db = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PROOF_DB", "/var/lib/proof/proof.db")
    out = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("PROOF_BACKUP_DIR", "/var/backups/proof")
    print("wrote", backup(db, out))
