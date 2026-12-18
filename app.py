"""PROOF web server: start races, stream them live, keep every result for the gallery."""
import asyncio, json, os, sqlite3, time, uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path


from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import engine
from engine import Race, Sandbox, SandboxUnavailable
from vendors import VENDORS

ROOT = Path(__file__).parent
DB_PATH = os.environ.get("PROOF_DB", str(ROOT / "proof.db"))
MAX_LIVE = int(os.environ.get("PROOF_MAX_LIVE", "3"))        # races running at once, server-wide
PER_IP_HOUR = int(os.environ.get("PROOF_PER_IP_HOUR", "8"))  # races one visitor may start per hour
MAX_WAITING = int(os.environ.get("PROOF_MAX_WAITING", "20"))  # races allowed to wait for a free slot


@asynccontextmanager
async def lifespan(_):
    yield
    await engine.close_client()


app = FastAPI(title="PROOF", lifespan=lifespan)
races: dict[str, dict] = {}
live = asyncio.Semaphore(MAX_LIVE)
waiting: list[str] = []  # race ids in line for a free slot, first in line first
recent: dict[str, deque] = defaultdict(deque)


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""create table if not exists proofs (
        id text primary key, vendor text, question text, source text, verdict text,
        seconds real, ghost_seconds real, evidence text, code text, output text,
        lanes text, created real, origin text)""")
    cols = {r[1] for r in con.execute("pragma table_info(proofs)")}
    if "events" not in cols:  # full race timeline, so any proof can be replayed later
        con.execute("alter table proofs add column events text")
    return con


class Ask(BaseModel):
    question: str = Field(min_length=8, max_length=400)
    vendor: str = "fireworks"
    source: str | None = Field(default=None, max_length=300)


def _client_ip(request: Request):
    fwd = request.headers.get("x-forwarded-for")
    return (fwd.split(",")[0].strip() if fwd else request.client.host) or "?"


def _allow(ip):
    q, now = recent[ip], time.time()
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= PER_IP_HOUR:
        return False
    q.append(now)
    return True


def _wake(rec):
    for w in list(rec["waiters"]):
        w.set()


def _renumber():
    for i, rid in enumerate(waiting, 1):
        rec = races.get(rid)
        if rec and rec.get("position") != i:
            rec["position"] = i
            _wake(rec)


async def _run_race(rid, ask: Ask, origin):
    rec = races[rid]

    async def emit(ev):
        rec["events"].append(ev)
        _wake(rec)

    waiting.append(rid)
    _renumber()
    try:
        await live.acquire()
    finally:
        waiting.remove(rid)
        _renumber()
    try:
        rec["state"] = "running"
        try:
            final = await Race(ask.question, ask.vendor, emit, race_id=rid).run()
        except Exception as e:  # say so plainly if something breaks mid-race; never call it "no verdict"
            final = {"verdict": "ERROR", "t": 0, "error": "Something went wrong on our side. Please try again."}
            await emit({"type": "error", "t": 0, "message": final["error"]})
    finally:
        live.release()
    rec["state"] = "done"
    if final["verdict"] == "ERROR":  # a race that never really ran is not a result: keep it out of the gallery
        _wake(rec)
        return
    with db() as con:
        con.execute("insert or replace into proofs (id,vendor,question,source,verdict,seconds,ghost_seconds,"
                    "evidence,code,output,lanes,created,origin,events) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, ask.vendor, ask.question, ask.source, final["verdict"], final.get("t"),
                     final.get("ghost_t"), final.get("evidence", ""), final.get("code", ""),
                     final.get("out", ""), json.dumps(final.get("lanes", [])), time.time(), origin,
                     json.dumps(rec["events"])))
    _wake(rec)


@app.post("/api/race")
async def start_race(ask: Ask, request: Request):
    if ask.vendor not in VENDORS:
        raise HTTPException(400, "unknown vendor")
    if not _allow(_client_ip(request)):
        raise HTTPException(429, "You have started a lot of races this hour. Browse the gallery, or try again later.")
    if len(waiting) >= MAX_WAITING:
        raise HTTPException(503, "PROOF is busy right now. Please try again in a minute.")
    rid = uuid.uuid4().hex[:12]
    races[rid] = {"events": [], "waiters": set(), "state": "queued", "question": ask.question, "vendor": ask.vendor}
    if len(races) > 300:  # keep memory bounded; finished races live on in the database
        for old in [k for k, v in races.items() if v["state"] == "done"][:100]:
            races.pop(old, None)
    asyncio.create_task(_run_race(rid, ask, "visitor"))
    return {"id": rid}


@app.get("/api/race/{rid}/events")
async def race_events(rid: str):
    rec = races.get(rid)
    if not rec:
        raise HTTPException(404, "race not found")

    async def stream():
        sent, waiter, shown = 0, asyncio.Event(), None
        rec["waiters"].add(waiter)
        try:
            while True:
                if rec["state"] == "queued" and rec.get("position") != shown:
                    shown = rec.get("position")  # place in line; sent live, not stored with the race
                    yield f"data: {json.dumps({'type': 'queued', 'position': shown})}\n\n"
                while sent < len(rec["events"]):
                    yield f"data: {json.dumps(rec['events'][sent])}\n\n"
                    sent += 1
                if rec["state"] == "done" and sent >= len(rec["events"]):
                    break
                waiter.clear()
                try:
                    await asyncio.wait_for(waiter.wait(), 15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            rec["waiters"].discard(waiter)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/gallery")
def gallery(vendor: str | None = None, limit: int = 200):
    with db() as con:
        q = "select id,vendor,question,source,verdict,seconds,ghost_seconds,evidence,created from proofs"
        rows = con.execute(q + (" where vendor=?" if vendor else "") + " order by created desc limit ?",
                           ((vendor, limit) if vendor else (limit,))).fetchall()
    return [dict(r) for r in rows]


def _full(r):
    d = dict(r)
    d["events"] = json.loads(d.get("events") or "[]")
    d["lanes"] = json.loads(d.get("lanes") or "[]")
    return d


@app.get("/api/proof/{pid}")
def proof(pid: str):
    with db() as con:
        r = con.execute("select * from proofs where id=?", (pid,)).fetchone()
    if not r:
        raise HTTPException(404, "not found")
    return _full(r)


@app.get("/api/featured")
def featured():
    """The newest proven YES and the newest honest NO that carry a full timeline, for the landing replay."""
    out = []
    with db() as con:
        for v in ("YES", "NO"):
            r = con.execute("select * from proofs where verdict=? and events is not null and seconds<=12 "
                            "order by created desc limit 1", (v,)).fetchone()
            if r:
                out.append(_full(r))
    return out


@app.get("/api/vendors")
def vendors():
    return [{"id": k, "name": v["name"], "examples": v.get("examples", [])} for k, v in VENDORS.items()]


@app.get("/api/health")
async def health():
    """ok only when the code runner and the key relay both answer."""
    sb, ok = Sandbox(), {}
    for name, check in (("sandbox", sb.check_runner), ("relay", sb.check_relay)):
        try:
            await check()
            ok[name] = True
        except SandboxUnavailable:
            ok[name] = False
    return {"ok": all(ok.values()), **ok, "live": MAX_LIVE - live._value, "waiting": len(waiting),
            "races": len(races)}


WEB = ROOT / "web"
if WEB.exists():
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/")
    def landing():
        return FileResponse(WEB / "index.html")

    @app.get("/app")
    def app_page():
        return FileResponse(WEB / "app.html")

    @app.get("/p/{pid}")
    def proof_page(pid: str):
        return FileResponse(WEB / "app.html")
