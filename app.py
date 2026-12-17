"""PROOF web server: start races, stream them live, keep every result for the gallery."""
import asyncio, json, os, sqlite3, time, uuid
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from engine import Race
from vendors import VENDORS

ROOT = Path(__file__).parent
DB_PATH = os.environ.get("PROOF_DB", str(ROOT / "proof.db"))
MAX_LIVE = int(os.environ.get("PROOF_MAX_LIVE", "3"))        # races running at once, server-wide
PER_IP_HOUR = int(os.environ.get("PROOF_PER_IP_HOUR", "8"))  # races one visitor may start per hour

app = FastAPI(title="PROOF")
races: dict[str, dict] = {}
live = asyncio.Semaphore(MAX_LIVE)
recent: dict[str, deque] = defaultdict(deque)


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""create table if not exists proofs (
        id text primary key, vendor text, question text, source text, verdict text,
        seconds real, ghost_seconds real, evidence text, code text, output text,
        lanes text, created real, origin text)""")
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


async def _run_race(rid, ask: Ask, origin):
    rec = races[rid]

    async def emit(ev):
        rec["events"].append(ev)
        for w in list(rec["waiters"]):
            w.set()

    async with live:
        rec["state"] = "running"
        try:
            final = await Race(ask.question, ask.vendor, emit).run()
        except Exception as e:  # keep the page honest if something breaks mid-race
            final = {"verdict": "UNSURE", "t": 0, "evidence": f"race stopped: {type(e).__name__}"}
            await emit({"type": "verdict", "t": 0, **final})
    rec["state"] = "done"
    with db() as con:
        con.execute("insert or replace into proofs values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, ask.vendor, ask.question, ask.source, final["verdict"], final.get("t"),
                     final.get("ghost_t"), final.get("evidence", ""), final.get("code", ""),
                     final.get("out", ""), json.dumps(final.get("lanes", [])), time.time(), origin))
    for w in list(rec["waiters"]):
        w.set()


@app.post("/api/race")
async def start_race(ask: Ask, request: Request):
    if ask.vendor not in VENDORS:
        raise HTTPException(400, "unknown vendor")
    if not _allow(_client_ip(request)):
        raise HTTPException(429, "You have started a lot of races this hour. Browse the gallery, or try again later.")
    rid = uuid.uuid4().hex[:12]
    races[rid] = {"events": [], "waiters": set(), "state": "queued", "question": ask.question, "vendor": ask.vendor}
    asyncio.create_task(_run_race(rid, ask, "visitor"))
    return {"id": rid}


@app.get("/api/race/{rid}/events")
async def race_events(rid: str):
    rec = races.get(rid)
    if not rec:
        raise HTTPException(404, "race not found")

    async def stream():
        sent, waiter = 0, asyncio.Event()
        rec["waiters"].add(waiter)
        try:
            if rec["state"] == "queued":
                yield f"data: {json.dumps({'type': 'queued'})}\n\n"
            while True:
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


@app.get("/api/proof/{pid}")
def proof(pid: str):
    with db() as con:
        r = con.execute("select * from proofs where id=?", (pid,)).fetchone()
    if not r:
        raise HTTPException(404, "not found")
    return dict(r)


@app.get("/api/vendors")
def vendors():
    return [{"id": k, "name": v["name"]} for k, v in VENDORS.items()]


@app.get("/api/health")
def health():
    return {"ok": True, "live": MAX_LIVE - live._value, "races": len(races)}


WEB = ROOT / "web"
if WEB.exists():
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/")
    def landing():
        return FileResponse(WEB / "index.html")

    @app.get("/app")
    def app_page():
        return FileResponse(WEB / "app.html")
