"""Owner commands for the stored races.

    python manage.py hide <id>       take a race off every list and page
    python manage.py unhide <id>
    python manage.py curate <id>     show a race on the landing page and the answered list
    python manage.py uncurate <id>
    python manage.py list [curated|visitor|hidden]
"""
import sys

import store


def main(argv):
    if not argv or argv[0] not in ("hide", "unhide", "curate", "uncurate", "list"):
        print(__doc__.strip())
        return 2
    cmd = argv[0]
    con = store.connect()
    with con:
        if cmd == "list":
            which = argv[1] if len(argv) > 1 else "curated"
            if which == "hidden":
                rows = con.execute("select id,vendor,verdict,origin,question from proofs where hidden=1").fetchall()
            else:
                rows = store.public_list(con, which, limit=200)
            for r in rows:
                print(r["id"], r["vendor"], r["verdict"], r["origin"], (r["question"] or "")[:70], sep="\t")
            return 0
        if len(argv) != 2:
            print("give exactly one race id")
            return 2
        pid = argv[1]
        n = {"hide": lambda: store.set_hidden(con, pid, 1), "unhide": lambda: store.set_hidden(con, pid, 0),
             "curate": lambda: store.set_origin(con, pid, "featured"),
             "uncurate": lambda: store.set_origin(con, pid, "visitor")}[cmd]()
    if not n:
        print(f"no stored race with id {pid}")
        return 1
    print(f"{cmd}: {pid}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
