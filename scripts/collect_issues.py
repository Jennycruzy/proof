"""Collect open GitHub issues that mention an API into the morning queue (no question is made here).

    python scripts/collect_issues.py [--vendor fireworks ...] [--days 30] [--max-calls 60] [--dry-run]

The repositories and the words an issue must mention come from the vendor files (issue_repos, issue_own_repos,
issue_terms). Calls go through the key relay from this machine, so the GitHub token never leaves the relay and
the relay's own limits and log apply. One run makes at most --max-calls requests (default and ceiling 60).
When GitHub sends an ETag with an answer it is saved and sent back next time, and a "not modified" reply reuses
the saved answer. (GitHub's issue search does not send one today, so for now every run asks again: one request
per repository.)
"""
import argparse, fnmatch, json, os, sys, time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import issuequeue, store, vendorfiles  # noqa: E402

RELAY = os.environ.get("PROOF_RELAY_URL", "http://127.0.0.1:8781")
ADMIN_SOCK = os.environ.get("PROOF_RELAY_ADMIN", "/run/proof/relay-admin.sock")
MAX_CALLS = 60
PER_KEY = 20          # the relay lets one run key make this many calls
PER_PAGE = 100
MAX_PAGES = 3
PAUSE = 2.2           # seconds between search calls (GitHub allows 30 a minute)


class OutOfCalls(Exception):
    pass


class Refused(Exception):
    def __init__(self, status, text):
        super().__init__(f"{status}: {text}")
        self.status = status


class GitHub:
    """GitHub search through the relay: fresh run keys as needed, a call budget, saved ETags."""

    def __init__(self, con, max_calls=MAX_CALLS, relay=RELAY, admin_sock=ADMIN_SOCK, transport=None, admin=None,
                 pause=PAUSE):
        self.con, self.max_calls, self.pause = con, min(max_calls, MAX_CALLS), pause
        self.http = httpx.Client(base_url=relay, transport=transport, timeout=40, follow_redirects=False)
        self.admin = admin or self._admin_register
        self.admin_sock, self.calls, self.cached, self.key, self.key_calls = admin_sock, 0, 0, None, PER_KEY
        self.race = "collector-" + time.strftime("%Y%m%d-%H%M%S")
        self.last = 0.0

    def _admin_register(self, key):
        with httpx.Client(transport=httpx.HTTPTransport(uds=self.admin_sock), base_url="http://relay") as c:
            c.post("/register", json={"key": key, "race": self.race, "ttl": 60}).raise_for_status()

    def _key(self):
        if self.key is None or self.key_calls >= PER_KEY:
            self.key, self.key_calls = "pr_" + os.urandom(12).hex(), 0
            self.admin(self.key)
        self.key_calls += 1
        return self.key

    def search(self, query, page=1):
        """One search request. Returns (items, total_count). Raises OutOfCalls when the budget is spent."""
        if self.calls >= self.max_calls:
            raise OutOfCalls()
        params = {"q": query, "per_page": PER_PAGE, "page": page, "sort": "created", "order": "desc"}
        cache_key = "search/issues?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
        row = self.con.execute("select etag, body from http_cache where key=?", (cache_key,)).fetchone()
        headers = {"Authorization": "Bearer " + self._key(), "Accept": "application/vnd.github+json"}
        if row and row["etag"]:
            headers["If-None-Match"] = row["etag"]
        wait = self.last + self.pause - time.time()
        if wait > 0:
            time.sleep(wait)
        self.calls += 1
        r = self.http.get("/github/search/issues", params=params, headers=headers)
        self.last = time.time()
        if r.status_code == 304 and row:
            self.cached += 1
            data = json.loads(row["body"])
        elif r.status_code == 200:
            data = r.json()
            if r.headers.get("etag"):
                self.con.execute("insert or replace into http_cache (key,etag,body,fetched) values (?,?,?,?)",
                                 (cache_key, r.headers["etag"], json.dumps(data), time.time()))
        else:
            raise Refused(r.status_code, r.text[:160])
        return data.get("items", []), int(data.get("total_count", 0))


def scope(entry):
    """owner/name -> repo:owner/name; owner/* or owner/*.js -> org:owner (results are filtered to the pattern)."""
    return f"org:{entry.split('/')[0]}" if "*" in entry else f"repo:{entry}"


def queries(vendor, since):
    """(label, query) pairs for one vendor: one per repository, so each is cached and counted on its own."""
    terms = vendor["issue_terms"]
    mention = "(" + " OR ".join(f'"{t}"' if " " in t else t for t in terms) + ") "
    tail = f"in:title,body is:issue is:open created:>={since}"
    out = []
    for r in vendor["issue_repos"]:
        out.append((r, f"{mention}{scope(r)} {tail}"))
    for r in vendor["issue_own_repos"]:
        out.append((r, f"{scope(r)} {tail}"))
    return out


def collect(con, gh, vendors, days=30, now=None):
    """Run every query; returns {vendor: {label: {"fetched", "new", "seen", "calls", "cached"}}} and a stop note."""
    since = time.strftime("%Y-%m-%d", time.gmtime((now or time.time()) - days * 86400))
    report, stop = {}, None
    for vid, v in vendors.items():
        report[vid] = {}
        for label, q in queries(v, since):
            row = report[vid].setdefault(label, {"fetched": 0, "new": 0, "seen": 0, "calls": 0})
            calls0, cached0 = gh.calls, gh.cached
            try:
                page = 1
                while page <= MAX_PAGES:
                    items, total = gh.search(q, page)
                    for it in items:
                        if "pull_request" in it:
                            continue
                        if "*" in label and not fnmatch.fnmatch(it["repository_url"].rsplit("/repos/", 1)[-1].lower(),
                                                                 label.lower()):
                            continue
                        row["fetched"] += 1
                        row[issuequeue.upsert(con, vid, it)] += 1
                    if page * PER_PAGE >= total or not items:
                        break
                    page += 1
            except OutOfCalls:
                stop = "call limit reached"
            except Refused as e:
                if e.status == 422:       # this repository cannot be searched; the others still can
                    row["note"] = "cannot be searched"
                else:
                    stop = f"search refused ({e})"
            row["calls"], row["cached"] = gh.calls - calls0, gh.cached - cached0
            con.commit()
            if stop:
                return report, stop
    return report, stop


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--vendor", action="append", help="vendor id (default: every listed vendor)")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--max-calls", type=int, default=MAX_CALLS)
    ap.add_argument("--dry-run", action="store_true", help="print the searches and stop")
    a = ap.parse_args(argv)
    every = vendorfiles.load()
    chosen = {k: every[k] for k in (a.vendor or [k for k, v in every.items() if v["listed"]]) if k in every}
    if not chosen:
        print("no such vendor")
        return 2
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - a.days * 86400))
    if a.dry_run:
        for vid, v in chosen.items():
            for label, q in queries(v, since):
                print(vid, q)
        return 0
    con = store.connect()
    gh = GitHub(con, a.max_calls)
    report, stop = collect(con, gh, chosen, a.days)
    con.commit()
    for vid, rows in report.items():
        print(vid)
        for label, r in rows.items():
            print(f"  {label:<32} fetched {r['fetched']:>3}  new {r['new']:>3}  already known {r['seen']:>3}  calls {r['calls']}"
                  + (f"  ({r['note']})" if r.get("note") else ""))
    print(f"calls made: {gh.calls} of {gh.max_calls}  (answered from saved copies: {gh.cached})")
    print("stored:", json.dumps(issuequeue.counts(con)))
    if stop:
        print("stopped early:", stop)
    return 1 if stop else 0


if __name__ == "__main__":
    sys.exit(main())
