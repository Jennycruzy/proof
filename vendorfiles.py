"""Vendor files: one TOML file per API in vendors/. The relay and the engine read the same files when
they start, so adding an API means adding one file and restarting; no code changes.

A vendor file has these keys:

    id        short name used in URLs and requests (defaults to the file name)
    name      the name people know the API by
    listed    true to show it on the pages and accept races for it; false while it is being tested
    facts     what a runner needs to know to call the API through the relay ({relay} is the relay address)
    styles    ways a runner may write its script (one is picked per runner)
    examples  questions shown to visitors
    vague_refusal       optional: the exact words of an error that names nothing; a "no" resting on it is sent back
    vague_refusal_hint  what the runner is told then: how to make the API name the cause
    docs_url  optional link to the API's documentation, shown on a "No verdict" page under "Try next"
    issue_repos      GitHub repositories whose open issues the morning queue reads when they mention an issue_terms word
    issue_terms      words an issue must mention to be queued (defaults to the name)
    issue_own_repos  the vendor's own repositories: every open issue counts (name/* means every repository of an owner)

    [[relay]]            one entry per door the API needs on the relay (route defaults to the id)
    route     first path segment on the relay, e.g. /github-graphql
    base      the real URL the relay forwards to
    key_env   environment variable holding the real credential (added by the relay, never given to a script);
              proof pages show it as the name of the key in code people copy; leave it out for an API
              that needs no key, and copied code then sends none
    public_base  the address people use in their own code for this door (defaults to base)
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
    docs = d.get("docs_url")
    if docs is not None and (not isinstance(docs, str) or not docs.startswith("https://")):
        raise VendorFileError(f"{where}: \"docs_url\" must be an https:// address")
    vague, hint = str(d.get("vague_refusal") or "").strip(), str(d.get("vague_refusal_hint") or "").strip()
    if bool(vague) != bool(hint):
        raise VendorFileError(f"{where}: \"vague_refusal\" and \"vague_refusal_hint\" go together")
    v = {"id": vid, "name": _need(d, "name", str, where), "listed": bool(d.get("listed", False)),
         "docs_url": docs, "vague_refusal": vague, "vague_refusal_hint": hint,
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
        public = str(door.get("public_base") or base)
        if not public.startswith("https://"):
            raise VendorFileError(f"{where}: public_base must be an https:// address")
        v["relay"].append({"route": route, "base": base.rstrip("/"), "public_base": public.rstrip("/"),
                           "key_env": str(door.get("key_env", "")),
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


_ENV = re.compile(r"""(os\.environ\s*\[\s*|os\.environ\.get\s*\(\s*|os\.getenv\s*\(\s*)(["'])PROOF_RUN_KEY\2""")


def public_addresses(text, vendors, relay=RELAY):
    """The text with every relay address written as the API's real address."""
    pairs = [(d["route"], d["public_base"]) for v in vendors.values() for d in v["relay"]]
    for route, public in sorted(pairs, key=lambda p: -len(p[0])):
        for host in (relay, "{relay}", relay.replace("127.0.0.1", "localhost")):
            rx = re.compile(re.escape(f"{host}/{route}") + r"(?![A-Za-z0-9_-])")
            text = rx.sub(lambda _m, p=public: p, text)
    return text


_EMAIL = re.compile(r"\b([A-Za-z0-9])[\w.+-]*@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})\b")


def for_readers(text, vendors, relay=RELAY):
    """Evidence or output as a page shows it: real API addresses, and people's email addresses cut to one letter."""
    return _EMAIL.sub(r"\1***@\2", public_addresses(text, vendors, relay))


_PAGE_LINKS = re.compile(r"\s*\(Link: <.*\Z", re.S)
_NO_ROUTE_OUT = re.compile(r"^crashed: \S*(?:ConnectionError|ConnectError)\b.*\Z", re.S)


def evidence_line(text, vendors, relay=RELAY):
    """A one-line finding as a page shows it: for_readers, without the paging header some scripts quote after it
    (it is long and gets cut part way through an address). The real output on the page still has all of it."""
    return _PAGE_LINKS.sub("", for_readers(text, vendors, relay))


def tried_line(text, vendors, relay=RELAY):
    """One runner's result in "what was tried". A refused connection is said in words, not as a stack trace."""
    return _NO_ROUTE_OUT.sub("crashed: the sandbox blocked a call that did not go through the relay",
                             evidence_line(text, vendors, relay))


_BEARER_PAIR = re.compile(r"""(["'])Authorization\1\s*:\s*(?:f(["'])Bearer \{[^{}\n]*?PROOF_RUN_KEY[^{}\n]*?\}\2|"""
                          r"""(["'])Bearer \3\s*\+\s*os\.(?:environ\s*\[\s*(["'])PROOF_RUN_KEY\4\s*\]|"""
                          r"""(?:environ\.get|getenv)\s*\(\s*(["'])PROOF_RUN_KEY\5\s*\)))\s*,?\s*""")
_ENV_READ = re.compile(r"""os\.(?:environ\s*\[\s*(["'])PROOF_RUN_KEY\1\s*\]|"""
                       r"""(?:environ\.get|getenv)\s*\(\s*(["'])PROOF_RUN_KEY\2\s*(?:,[^()\n]*)?\))""")


def _without_key(code):
    """For an API that needs no key: the sign-in header goes, and any other read of the run key is an empty string."""
    return _ENV_READ.sub('""', _BEARER_PAIR.sub("", code))


def your_version(code, vendors, vendor_id, relay=RELAY):
    """The code as a visitor would paste it on their own machine: every relay address goes back to the
    API's real address and the run key goes back to the key's usual environment variable."""
    if not code:
        return code or ""
    code = public_addresses(code, vendors, relay)
    key = next((d["key_env"] for d in (vendors.get(vendor_id) or {}).get("relay", []) if d["key_env"]), "")
    if key:
        code = _ENV.sub(lambda m: f"{m.group(1)}{m.group(2)}{key}{m.group(2)}", code)
        code = re.sub(r"\bPROOF_RUN_KEY\b", key, code)
    elif vendor_id in vendors:
        code = _without_key(code)
    return code
