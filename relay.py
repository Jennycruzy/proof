"""Key relay: the only door out of the sandbox.

Proof scripts call http://127.0.0.1:8781/<vendor>/... and pass their per-run key as the API key.
The relay checks the key is live, checks the request against a short allowlist for that vendor,
adds the real credential and forwards it. Real keys never reach a script, and a script can only
make a handful of read-style calls on our behalf.

The supervisor registers and revokes run keys on a second, root-only unix socket.
"""
import asyncio, json, os, re, time
from pathlib import Path

import plog, vendorfiles

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

try:
    from graphql import parse as gql_parse
    from graphql.language import OperationDefinitionNode, OperationType
except ImportError:  # the relay refuses GraphQL when it cannot read it
    gql_parse = None

CALLS_PER_RUN = int(os.environ.get("PROOF_CALLS_PER_RUN", "20"))
CALLS_PER_RACE = int(os.environ.get("PROOF_CALLS_PER_RACE", "120"))
DAILY_CALLS = int(os.environ.get("PROOF_DAILY_CALLS", "4000"))
UPSTREAM_TIMEOUT = 30
MAX_BODY = 512 * 1024
STATE_FILE = os.environ.get("PROOF_RELAY_STATE", "/var/lib/proof/relay-daily.json")
ADMIN_SOCK = os.environ.get("PROOF_RELAY_ADMIN", "/run/proof/relay-admin.sock")
PORT = int(os.environ.get("PROOF_RELAY_PORT", "8781"))


def _bearer(name):
    return lambda: {"Authorization": "Bearer " + os.environ[name]} if os.environ.get(name) else {}


def _door(route, base, key_env, allow, graphql):
    return (base, _bearer(key_env) if key_env else (lambda: {}), allow, graphql)


# route -> (base url, credential headers, [(method set, path regex)], GraphQL-only); read from vendors/*.toml
UPSTREAM = {r: _door(r, *spec) for r, spec in vendorfiles.routes(vendorfiles.load()).items()}


def reload_vendors(folder=None):
    """Read the vendor files again (tests use this; the service reads them once when it starts)."""
    global UPSTREAM
    UPSTREAM = {r: _door(r, *spec) for r, spec in vendorfiles.routes(vendorfiles.load(folder)).items()}


DROP_REQ = {"host", "authorization", "x-api-key", "api-key", "content-length", "connection", "accept-encoding",
            "cookie", "proxy-authorization", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded"}
DROP_RESP = {"transfer-encoding", "connection", "content-length", "set-cookie", "keep-alive"}


class Store:
    """Live run keys, their call counts, per-race counts and a daily total."""

    def __init__(self):
        self.runs = {}      # key -> {"race", "calls", "until"}
        self.races = {}     # race -> calls
        self.day = time.strftime("%Y-%m-%d", time.gmtime())
        self.daily = 0
        self._load()

    def _load(self):
        try:
            d = json.loads(Path(STATE_FILE).read_text())
            if d.get("day") == self.day:
                self.daily = int(d.get("count", 0))
        except Exception:
            pass

    def _save(self):
        try:
            Path(STATE_FILE).parent.mkdir(parents=True, exist_ok=True)
            Path(STATE_FILE).write_text(json.dumps({"day": self.day, "count": self.daily}))
        except OSError:
            pass

    def register(self, key, race, ttl):
        now = time.time()
        for k in [k for k, v in self.runs.items() if v["until"] < now - 60]:
            self.runs.pop(k, None)
        self.runs[key] = {"race": race, "calls": 0, "refused": 0, "until": now + max(1.0, min(ttl, 60.0))}
        self.races.setdefault(race, 0)
        if len(self.races) > 2000:
            for r in list(self.races)[:1000]:
                self.races.pop(r, None)

    def revoke(self, key):
        """End a run key. Returns how many of its calls this relay refused (0 for an unknown key)."""
        run = self.runs.pop(key, None)
        return run.get("refused", 0) if run else 0

    def admit(self, key):
        """Return (ok, status, message). Counts the call when it is allowed."""
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if today != self.day:
            self.day, self.daily = today, 0
        run = self.runs.get(key) if key else None
        if not run or run["until"] < time.time():
            return False, 401, "No live run key. Pass the PROOF_RUN_KEY environment variable as the API key."
        why = None
        if run["calls"] >= CALLS_PER_RUN:
            why = f"This proof has used its {CALLS_PER_RUN} allowed calls. Make fewer calls."
        elif self.races.get(run["race"], 0) >= CALLS_PER_RACE:
            why = "This race has used all of its allowed calls."
        elif self.daily >= DAILY_CALLS:
            why = "The daily call allowance for PROOF is used up. Try again tomorrow."
        if why:
            run["refused"] = run.get("refused", 0) + 1
            return False, 429, why
        run["calls"] += 1
        self.races[run["race"]] = self.races.get(run["race"], 0) + 1
        self.daily += 1
        if self.daily % 10 == 0:
            self._save()
        return True, 200, ""


store = Store()
client = httpx.AsyncClient(timeout=httpx.Timeout(UPSTREAM_TIMEOUT, connect=10), follow_redirects=False,
                           limits=httpx.Limits(max_connections=64, max_keepalive_connections=16))
class CallLog:
    """One log line per call a script makes through the relay: which race, which service, what came back.
    Never the key, the query string or the body."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/_health":
            return await self.inner(scope, receive, send)
        t0, seen = time.time(), {}

        async def spy(message):
            if message["type"] == "http.response.start":
                seen["status"] = message["status"]
            await send(message)

        try:
            await self.inner(scope, receive, spy)
        finally:
            heads = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            key = ""
            for v in (heads.get("x-api-key"), heads.get("api-key"), heads.get("authorization")):
                m = re.match(r"(?i)^(?:bearer|token)\s+(.+)$", (v or "").strip())
                cand = (m.group(1) if m else (v or "")).strip()
                if cand in store.runs:
                    key = cand
                    break
            parts = scope["path"].lstrip("/").split("/", 1)
            plog.log("relay_call", file="relay.log", race=store.runs.get(key, {}).get("race"), vendor=parts[0][:30],
                     method=scope["method"], path=("/" + parts[1])[:120] if len(parts) > 1 else "/",
                     status=seen.get("status"), ms=round((time.time() - t0) * 1000))


app = FastAPI(title="PROOF relay", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(CallLog)
admin = FastAPI(title="PROOF relay admin", docs_url=None, redoc_url=None, openapi_url=None)


def _refuse(status, msg):
    # the tag lets the engine tell a refusal from this relay apart from a refusal by the real service
    return JSONResponse({"error": "[proof-relay] " + msg}, status)


def _refused(key, status, msg):
    """Refuse, and count it against the run, so a verdict built on our own refusal can be thrown out."""
    run = store.runs.get(key) if key else None
    if run:
        run["refused"] = run.get("refused", 0) + 1
    return _refuse(status, msg)


def _run_key(request):
    """The first credential in the request that is a live run key (else the first one given)."""
    h, given = request.headers, []
    for v in (h.get("x-api-key"), h.get("api-key"), h.get("authorization")):
        v = (v or "").strip()
        m = re.match(r"(?i)^(bearer|token)\s+(.+)$", v)
        v = (m.group(2) if m else v).strip()
        if v:
            given.append(v)
    now = time.time()
    for v in given:
        run = store.runs.get(v)
        if run and run["until"] >= now:
            return v
    return given[0] if given else ""


def _clean_path(path):
    """None when the path is not a plain, normalised path."""
    if re.search(r"[\x00-\x1f\\]|(^|/)\.\.?(/|$)|//", path) or "%" in path:
        return None
    return path


def _graphql_reason(body):
    """None when the body is one read-only query; otherwise why it is refused."""
    if gql_parse is None:
        return "GraphQL support is unavailable on this relay"
    try:
        j = json.loads(body)
    except Exception:
        return "GraphQL body must be a JSON object with a query"
    if not isinstance(j, dict) or not isinstance(j.get("query"), str):
        return "GraphQL body must be a single JSON object with a query (batches are not allowed)"
    try:
        doc = gql_parse(j["query"])
    except Exception:
        return "That GraphQL query does not parse"
    ops = [d for d in doc.definitions if isinstance(d, OperationDefinitionNode)]
    if not ops:
        return "No GraphQL operation found"
    if len(ops) > 1:
        return "Send one GraphQL operation at a time"
    if ops[0].operation != OperationType.QUERY:
        return "Only GraphQL queries are allowed here; mutations and subscriptions are refused"
    return None


@app.get("/_health")
async def health():
    return {"ok": True, "live_runs": sum(1 for v in store.runs.values() if v["until"] > time.time()),
            "daily": store.daily}


@app.api_route("/{vendor}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
@app.api_route("/{vendor}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def relay(vendor: str, request: Request, path: str = ""):
    key = _run_key(request)
    spec = UPSTREAM.get(vendor)
    if not spec:
        return _refused(key, 404, f"unknown vendor {vendor!r}: every URL must start with one of "
                                  + ", ".join("/" + v + "/" for v in sorted(UPSTREAM)))
    base, auth, rules, graphql_only = spec
    ok, status, msg = store.admit(key)
    if not ok:
        return _refuse(status, msg)   # admit already counted this refusal
    clean = _clean_path(path)
    if clean is None:
        return _refused(key, 403, "That path is not allowed")
    clean = re.sub(r"(^|/)v1/v1/", r"\1v1/", clean)  # some clients add /v1 to a base URL that already ends in /v1
    allowed = [m for m, rx in rules if rx.match(clean)]
    if not allowed:
        return _refused(key, 403, f"The relay does not pass {vendor}/{clean or '/'} (it only allows the calls a proof needs)")
    if request.method not in set().union(*allowed):
        return _refused(key, 403, f"The relay does not pass {request.method} to {vendor}/{clean}")
    body = b""
    if request.method not in ("GET", "HEAD"):
        body = await request.body()
        if len(body) > MAX_BODY:
            return _refused(key, 413, "Request body too large")
    if graphql_only:
        why = _graphql_reason(body)
        if why:
            return _refused(key, 403, why)
    url = httpx.URL(base + ("/" + clean if clean else ""))
    query = request.scope.get("query_string", b"")
    if query:  # passed on as written: a parameter may be repeated (expand[]=a&expand[]=b), and every one counts
        url = url.copy_with(query=query)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP_REQ}
    headers["accept-encoding"] = "identity"
    headers.update(auth())
    try:
        req = client.build_request(request.method, url, headers=headers,
                                   content=body or None)
        up = await client.send(req, stream=True)
    except httpx.TimeoutException:
        return _refuse(504, "The service did not answer in time")
    except httpx.HTTPError as e:
        return _refuse(502, f"Could not reach the service ({type(e).__name__})")

    async def body_iter():
        try:
            async for chunk in up.aiter_raw():
                yield chunk
        except httpx.HTTPError:
            return  # upstream dropped mid-stream: end the body; the status line was already sent

    return StreamingResponse(body_iter(), status_code=up.status_code,
                             headers={k: v for k, v in up.headers.items() if k.lower() not in DROP_RESP},
                             background=BackgroundTask(up.aclose))


@admin.post("/register")
async def register(request: Request):
    j = await request.json()
    store.register(str(j["key"]), str(j.get("race", "adhoc")), float(j.get("ttl", 30)))
    return {"ok": True}


@admin.post("/revoke")
async def revoke(request: Request):
    refused = store.revoke(str((await request.json())["key"]))
    return {"ok": True, "refused": refused}


async def serve():
    import uvicorn
    os.umask(0o077)
    pub = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning", access_log=False))
    try:
        os.unlink(ADMIN_SOCK)
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(ADMIN_SOCK), exist_ok=True)
    adm = uvicorn.Server(uvicorn.Config(admin, uds=ADMIN_SOCK, log_level="warning", access_log=False))
    # uvicorn creates the socket during startup; tighten it as soon as it exists
    async def lock():
        for _ in range(100):
            if os.path.exists(ADMIN_SOCK):
                os.chmod(ADMIN_SOCK, 0o600)
                return
            await asyncio.sleep(0.05)
    await asyncio.gather(pub.serve(), adm.serve(), lock())


if __name__ == "__main__":
    asyncio.run(serve())
