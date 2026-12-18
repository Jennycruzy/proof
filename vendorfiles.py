"""Vendor files: one TOML file per API in vendors/. The relay and the engine read the same files when
they start, so adding an API means adding one file and restarting; no code changes.

A vendor file has these keys:

    id        short name used in URLs and requests (defaults to the file name)
    name      the name people know the API by
    listed    true to show it on the pages and accept races for it; false while it is being tested
    facts     what a runner needs to know to call the API through the relay ({relay} is the relay address)
    styles    ways a runner may write its script (one is picked per runner)
    examples  questions shown to visitors
    issue_repos      GitHub repositories whose open issues the morning queue reads when they mention an issue_terms word
    issue_terms      words an issue must mention to be queued (defaults to the name)
    issue_own_repos  the vendor's own repositories: every open issue counts (name/* means every repository of an owner)

    [[relay]]            one entry per door the API needs on the relay (route defaults to the id)
    route     first path segment on the relay, e.g. /github-graphql
    base      the real URL the relay forwards to
    key_env   environment variable holding the real credential (added by the relay, never given to a script)
    graphql   true when the body must be one read-only GraphQL query

    [[relay.allow]]      one entry per allowed call
    methods   list of HTTP methods
    path      regular expression matched against the path after the route (no leading slash)

The relay refuses everything that no entry allows.
"""
import os, re, tomllib
from pathlib import Path

RELAY = "http://127.0.0.1:8781"
VENDOR_DIR = Path(os.environ.get("PROOF_VENDOR_DIR", str(Path(__file__).parent / "vendors")))
ID = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.*-]+$")


class VendorFileError(ValueError):
    pass


def _need(d, key, kind, where):
    v = d.get(key)
    if not isinstance(v, kind) or (isinstance(v, (str, list)) and not v):
        raise VendorFileError(f"{where}: \"{key}\" is missing or has the wrong type")
    return v


def parse(text, fallback_id="", relay=RELAY):
    """One vendor file's text -> the vendor dict used by the engine and the relay."""
    d = tomllib.loads(text)
    vid = d.get("id") or fallback_id
    if not ID.match(str(vid)):
        raise VendorFileError(f"bad vendor id {vid!r}")
    where = f"vendor {vid}"
    repos = [str(r) for r in d.get("issue_repos", [])]
    own = [str(r) for r in d.get("issue_own_repos", [])]
    for r in repos + own:
        if not REPO.match(r):
            raise VendorFileError(f"{where}: bad repository name {r!r}")
    v = {"id": vid, "name": _need(d, "name", str, where), "listed": bool(d.get("listed", False)),
         "facts": _need(d, "facts", str, where).replace("{relay}", relay).strip(),
         "styles": [str(s) for s in _need(d, "styles", list, where)],
         "examples": [str(s) for s in d.get("examples", [])],
         "issue_repos": repos, "issue_own_repos": own,
         "issue_terms": [str(t) for t in d.get("issue_terms", [])] or [str(d["name"]).lower()], "relay": []}
    for door in _need(d, "relay", list, where):
        route = door.get("route") or vid
        if not ID.match(str(route)):
            raise VendorFileError(f"{where}: bad route {route!r}")
        allow = []
        for a in _need(door, "allow", list, where):
            methods = {str(m).upper() for m in _need(a, "methods", list, where)}
            try:
                rx = re.compile(_need(a, "path", str, where))
            except re.error as e:
                raise VendorFileError(f"{where}: bad path pattern ({e})")
            allow.append((methods, rx))
        base = _need(door, "base", str, where)
        if not base.startswith("https://"):
            raise VendorFileError(f"{where}: base must be an https:// address")
        v["relay"].append({"route": route, "base": base.rstrip("/"), "key_env": str(door.get("key_env", "")),
                           "graphql": bool(door.get("graphql", False)), "allow": allow})
    return v


def load(folder=None, relay=RELAY):
    """Every vendor file in the folder, by id. A broken file stops the start with its name in the message."""
    out, taken = {}, {}
    for f in sorted(Path(folder or VENDOR_DIR).glob("*.toml")):
        try:
            v = parse(f.read_text(), f.stem, relay)
        except (tomllib.TOMLDecodeError, VendorFileError) as e:
            raise VendorFileError(f"{f.name}: {e}") from None
        if v["id"] in out:
            raise VendorFileError(f"{f.name}: id {v['id']!r} is used twice")
        for door in v["relay"]:
            if door["route"] in taken:
                raise VendorFileError(f"{f.name}: route {door['route']!r} is used twice")
            taken[door["route"]] = v["id"]
        out[v["id"]] = v
    return out


def routes(vendors):
    """Relay routes: route -> (base, key_env, allow rules, graphql)."""
    return {d["route"]: (d["base"], d["key_env"], d["allow"], d["graphql"])
            for v in vendors.values() for d in v["relay"]}


def listed(vendors):
    return {k: v for k, v in vendors.items() if v["listed"]}
