"""PROOF web server: start races, stream them live, keep every result for the gallery."""
import asyncio, hashlib, html, importlib.util, ipaddress, json, os, re, shutil, time, uuid, math
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import engine, issuequeue, plog, store, vendorfiles
from engine import PAUSED_MESSAGE, Race, Sandbox, SandboxUnavailable

ROOT = Path(__file__).parent
DB_PATH = store.DB_PATH
MAX_LIVE = int(os.environ.get("PROOF_MAX_LIVE", "3"))          # races running at once, server-wide
PER_IP_HOUR = int(os.environ.get("PROOF_PER_IP_HOUR", "8"))    # races one visitor may start per hour
MAX_WAITING = int(os.environ.get("PROOF_MAX_WAITING", "10"))   # races allowed to wait for a free slot
DAILY_RACES = int(os.environ.get("PROOF_DAILY_RACES", "60"))   # races the whole site starts per day (UTC)
TRUSTED_PROXY = {p.strip() for p in os.environ.get("PROOF_TRUSTED_PROXY", "").split(",") if p.strip()}
STATE_DIR = Path(os.environ.get("PROOF_STATE_DIR", str(Path(DB_PATH).parent)))
STATS_FILE = Path(os.environ.get("PROOF_STATS", str(STATE_DIR / "stats.json")))
QUEUE_LINK_MIN = 5         # answered issues a page needs before the navigation links to it
MAX_KEPT = 300             # finished races kept in memory; they live on in the database
GALLERY_MAX = 200          # most rows any list request may return
PAUSE_RETRY = 900          # after a pause, one race may try again this many seconds later
LOW_DISK = 1 << 30         # bytes free under which health raises the disk flag
WEB = ROOT / "web"
ANSWERS_FILE = ROOT / "bench" / "answers.json"
WAITS_FILE = ROOT / "bench" / "issue_waits.json"
HANDCALLS = ROOT / "bench" / "handcalls"
FAST_CLAIM_S = 6           # the landing page says "about five seconds" only while the median stays under this


# ---------------------------------------------------------------- state

class Pause:
    """Live races stop when the model service refuses our key or says the allowance is gone. After a
    cool-down one race is let through to find out whether it works again (no separate probe call)."""

    def __init__(self):
        self.reason, self.since, self.retry_at, self.probing = None, None, 0.0, False
        if not os.environ.get("FIREWORKS_API_KEY"):
            self.set("no model key is set", forever=True)

    def set(self, reason, forever=False):
        self.reason, self.since, self.probing = reason, self.since or time.time(), False
        self.retry_at = float("inf") if forever else time.time() + PAUSE_RETRY
        plog.log("paused", reason=reason)

    def clear(self):
        if self.reason:
            plog.log("resumed")
        self.reason, self.since, self.retry_at, self.probing = None, None, 0.0, False

    @property
    def active(self):
        return self.reason is not None

    def admit(self):
        """True when a race may start; marks the race as the probe when it is the one let through."""
        if not self.active:
            return True, False
        if time.time() >= self.retry_at and not self.probing:
            self.probing = True
            return True, True
        return False, False


races: dict[str, dict] = {}
live = asyncio.Semaphore(MAX_LIVE)
waiting: list[str] = []  # race ids in line for a free slot, first in line first
recent: dict[str, deque] = defaultdict(deque)
pause = Pause()
disk = {"low": False, "free": None}


def _disk_check():
    try:
        free = shutil.disk_usage(STATE_DIR if STATE_DIR.exists() else ROOT).free
    except OSError:
        return
    disk["free"], disk["low"] = free, free < LOW_DISK
    if disk["low"] and time.time() - disk.get("logged", 0) > 3600:
        disk["logged"] = time.time()
        plog.log("disk_low", free_mb=free // (1 << 20))


async def _disk_watch():
    while True:
        _disk_check()
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_):
    task = asyncio.create_task(_disk_watch())
    yield
    task.cancel()
    await engine.close_client()


app = FastAPI(title="PROOF", lifespan=lifespan)


def db():
    return store.connect(DB_PATH)


_WAITS_MOD = None


def _issue_waits():
    """scripts/issue_waits.py, which reads bench/issue_waits.json (scripts/ is not a package)."""
    global _WAITS_MOD
    if _WAITS_MOD is None:
        spec = importlib.util.spec_from_file_location("issue_waits", ROOT / "scripts" / "issue_waits.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _WAITS_MOD = mod
    return _WAITS_MOD


def _json_file(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


class Ask(BaseModel):
    question: str = Field(min_length=8, max_length=400)
    vendor: str = "fireworks"
    source: str | None = Field(default=None, max_length=300)


# ---------------------------------------------------------------- who is asking

def _norm_ip(text):
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) + "/64"  # one home, one visitor
    return str(ip)


def client_ip(request: Request):
    """The visitor's address. Only the reverse proxy we trust may say who the visitor is (X-Real-IP);
    from anyone else the TCP peer is the answer and every forwarding header is ignored."""
    peer = request.client.host if request.client else "?"
    if peer in TRUSTED_PROXY:
        given = _norm_ip(request.headers.get("x-real-ip", "").strip())
        if given:
            return given
    return _norm_ip(peer) or peer


def _hour_count(ip):
    q, now = recent[ip], time.time()
    while q and now - q[0] > 3600:
        q.popleft()
    return len(q)


# ---------------------------------------------------------------- the daily cap

def _today():
    return time.strftime("%Y-%m-%d", time.gmtime())


def _daily_load():
    try:
        d = json.loads((STATE_DIR / "daily-races.json").read_text())
        if d.get("day") == _today():
            return int(d.get("count", 0))
    except Exception:
        pass
    return 0


daily = {"day": _today(), "count": _daily_load()}


def _daily_count():
    if daily["day"] != _today():
        daily["day"], daily["count"] = _today(), 0
    return daily["count"]


def _daily_add():
    _daily_count()
    daily["count"] += 1
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "daily-races.json").write_text(json.dumps(daily))
    except OSError:
        pass


# ---------------------------------------------------------------- running races

def _wake(rec):
    for w in list(rec["waiters"]):
        w.set()


def _renumber():
    for i, rid in enumerate(waiting, 1):
        rec = races.get(rid)
        if rec and rec.get("position") != i:
            rec["position"] = i
            _wake(rec)


def _trim():
    """Keep memory bounded: drop the oldest finished races once there are too many."""
    if len(races) <= MAX_KEPT:
        return
    for k in [k for k, v in races.items() if v["state"] == "done"]:
        if len(races) <= MAX_KEPT:
            break
        races.pop(k, None)


async def _run_race(rid, ask: Ask, origin, probe=False):
    rec = races[rid]

    async def emit(ev):
        rec["events"].append(ev)
        if ev.get("type") in ("lane_error", "error"):
            plog.log("race_" + ev["type"], race=rid, lane=ev.get("lane"), reason=ev.get("reason") or ev.get("message"))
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
            plog.log("race_crash", race=rid, kind=type(e).__name__)
            final = {"verdict": "ERROR", "t": 0, "error": "Something went wrong on our side. Please try again."}
            await emit({"type": "error", "t": 0, "message": final["error"]})
    finally:
        live.release()
    if final.get("paused"):
        pause.set("the model service refused our key or allowance")
    elif probe:
        pause.clear()  # the race got far enough to talk to the model service, so it is back
    rec["state"] = "done"
    plog.log("race_end", race=rid, vendor=ask.vendor, verdict=final["verdict"], secs=final.get("t"),
             tally=final.get("tally"), lanes=final.get("lanes"), paused=bool(final.get("paused")),
             error=final.get("error"))
    if final["verdict"] == "ERROR":  # a race that never really ran is not a result: keep it out of the gallery
        _wake(rec)
        return
    with db() as con:
        con.execute("insert or replace into proofs (id,vendor,question,source,verdict,seconds,ghost_seconds,"
                    "evidence,code,output,lanes,created,origin,events) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, ask.vendor, ask.question, ask.source, final["verdict"], final.get("t"),
                     final.get("ghost_t"), final.get("evidence", ""), final.get("code", ""),
                     final.get("out", ""), json.dumps(final.get("lanes", [])), rec["created"], origin,
                     json.dumps(rec["events"])))
        store.record_history(con, rid, ask.vendor, ask.question, final["verdict"], final.get("t"), rec["created"], origin)
    _wake(rec)


def _refusal(ip, probe_ok):
    """Why a new race cannot start right now, as (status, message), or None."""
    if not probe_ok:
        return 503, PAUSED_MESSAGE
    if _hour_count(ip) >= PER_IP_HOUR:
        first = recent[ip][0] if recent[ip] else time.time()
        mins = max(1, math.ceil((first + 3600 - time.time()) / 60))
        return 429, (f"You have started {PER_IP_HOUR} races this hour. You can start the next one in {mins} "
                     f"minute{'' if mins == 1 else 's'}; the answered questions all still replay.")
    if _daily_count() >= DAILY_RACES:
        return 503, "PROOF has run all the live races it can today. Answered races still replay; live ones are back tomorrow."
    if len(waiting) >= MAX_WAITING:
        return 503, "PROOF is busy right now. Please try again in a minute."
    return None


@app.post("/api/race")
async def start_race(ask: Ask, request: Request):
    v = engine.VENDORS.get(ask.vendor)
    if not v or not v["listed"]:
        raise HTTPException(400, "unknown vendor")
    ip = client_ip(request)
    probe_ok, probe = pause.admit()
    no = _refusal(ip, probe_ok)
    if no:
        if probe:  # the race that was let through to test the service did not start: allow the next one
            pause.probing = False
        plog.log("race_refused", status=no[0], ip=hashlib.sha256(ip.encode()).hexdigest()[:10])
        raise HTTPException(*no)
    recent[ip].append(time.time())
    _daily_add()
    rid = uuid.uuid4().hex[:12]
    races[rid] = {"events": [], "waiters": set(), "state": "queued", "question": ask.question,
                  "vendor": ask.vendor, "created": time.time()}
    _trim()
    plog.log("race_start", race=rid, vendor=ask.vendor, question=ask.question[:200],
             ip=hashlib.sha256(ip.encode()).hexdigest()[:10], probe=probe)
    asyncio.create_task(_run_race(rid, ask, "visitor", probe))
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
                    yield f"data: {json.dumps(_yours(rec['events'][sent], rec['vendor']))}\n\n"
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
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- lists and single proofs

@app.get("/api/gallery")
def gallery(vendor: str | None = None, limit: int = 50, which: str = Query("curated", alias="list", pattern="^(curated|visitor)$")):
    """list=curated: the races the owner chose. list=visitor: what visitors asked, short and clean ones only."""
    with db() as con:
        rows = store.public_list(con, which, vendor, min(max(limit, 1), GALLERY_MAX))
    return [{**r, "evidence": vendorfiles.evidence_line(r["evidence"] or "", engine.VENDORS)} for r in rows]


def _yours(ev, vendor):
    """An event with the API's real address in its evidence and output; a verdict also carries its code the way a
    visitor would copy it."""
    for k, shown in (("evidence", vendorfiles.evidence_line), ("out", vendorfiles.for_readers)):
        if isinstance(ev.get(k), str):
            ev = {**ev, k: shown(ev[k], engine.VENDORS)}
    if isinstance(ev.get("tried"), list):
        ev = {**ev, "tried": [{**t, "result": vendorfiles.tried_line(t.get("result") or "", engine.VENDORS)}
                              for t in ev["tried"]]}
    if ev.get("type") == "verdict" and ev.get("code"):
        ev = {**ev, "code_public": vendorfiles.your_version(ev["code"], engine.VENDORS, vendor)}
    return ev


def _norm_q(q):
    return re.sub(r"\s+", " ", q or "").strip().casefold()


def _origin_issue(con, r):
    """The GitHub issue a question came from, when we know it: a queue item, or a bench question listed in
    bench/issue_waits.json. known_wait says whether first_h is real (null there means no reply yet)."""
    r = dict(r)
    if r.get("origin") == "queue":
        q = con.execute("select repo, number, url, created from queue_items where race_id=?",
                        (r.get("id"),)).fetchone()
        if q and q["url"]:
            return {"url": q["url"], "created": q["created"], "state": None, "first_h": None,
                    "known_wait": False, "ref": f"{q['repo']}#{q['number']}"}
        return None
    answers, waits = _json_file(ANSWERS_FILE), _json_file(WAITS_FILE)
    if not answers or not waits:
        return None
    mine = _norm_q(r.get("question"))
    mod = _issue_waits()
    for a in answers.get("answers", []):
        if _norm_q(a.get("question")) != mine:
            continue
        ref = mod.ref_of(a.get("question_origin"))
        if not ref:
            continue
        for w in waits.get("issues", []):
            if w.get("ref") == ref and not w.get("pr"):
                return {"url": a["question_origin"], "created": w.get("created"), "state": w.get("state"),
                        "first_h": w.get("first_h"), "known_wait": True, "ref": ref}
    return None


def _full(r, history=True):
    d = dict(r)
    d["events"] = [_yours(e, d.get("vendor")) for e in json.loads(d.get("events") or "[]")]
    d["code_public"] = vendorfiles.your_version(d.get("code") or "", engine.VENDORS, d.get("vendor"))
    d["evidence"] = vendorfiles.evidence_line(d.get("evidence") or "", engine.VENDORS)
    d["output"] = vendorfiles.for_readers(d.get("output") or "", engine.VENDORS)
    d["lanes"] = json.loads(d.get("lanes") or "[]")
    with db() as con:
        d["issue"] = _origin_issue(con, r)
        if history:   # every check of this question so far, oldest first
            d["history"] = store.history_for(con, d.get("vendor"), d.get("question"))
    return d


def _stored(pid):
    with db() as con:
        r = con.execute("select * from proofs where id=?", (pid,)).fetchone()
    return r if r and not r["hidden"] else None


def _memory(pid):
    """A race that is running now, or finished but not stored (a failed one): its events so far."""
    rec = races.get(pid)
    if not rec:
        return None
    return {"id": pid, "question": rec["question"], "vendor": rec["vendor"], "created": rec["created"],
            "verdict": None, "events": list(rec["events"]), "lanes": [], "live": rec["state"] != "done",
            "state": rec["state"]}


@app.get("/api/proof/{pid}")
def proof(pid: str):
    r = _stored(pid)
    if r:
        return _full(r)
    m = _memory(pid)
    if m:
        return m
    raise HTTPException(404, "not found")


def _most_first_script(events):
    """True when most runners' very first script ran and printed a verdict, with no repair round needed."""
    lanes = next((e.get("lanes") for e in events if e.get("type") == "start"), 6) or 6
    won = sum(1 for e in events
              if e.get("type") == "run_done" and e.get("verdict") and e.get("attempt", 0) == 0)
    return won * 2 > lanes


@app.get("/api/featured")
def featured():
    """The newest proven YES, honest NO and not-on-this-key among the owner's chosen races, for the landing
    replay. When a choice exists, a race is preferred where most runners succeeded on their first script."""
    out = []
    marks = ",".join("?" * len(store.CURATED_ORIGINS))
    with db() as con:
        for v in ("YES", "NO", "BLOCKED"):
            rows = con.execute(f"select * from proofs where verdict=? and hidden=0 and events is not null and seconds<=12 "
                               f"and origin in ({marks}) order by created desc limit 30",
                               (v, *store.CURATED_ORIGINS)).fetchall()
            pick = next((r for r in rows if _most_first_script(json.loads(r["events"] or "[]"))), None) or \
                (rows[0] if rows else None)
            if pick:
                out.append(_full(pick))
    return out


@app.get("/api/queue")
def queue():
    """Issues that have a real, visible race. Nothing is listed until a race has answered one; the navigation
    links to the page (`linked`) only once there are enough answered issues to make it worth opening."""
    with db() as con:
        items = issuequeue.answered(con)
        flips = store.recent_flips(con)
    return {"items": items, "flips": flips, "message": None if items else "Queue fills overnight",
            "linked": len(items) >= QUEUE_LINK_MIN}


@app.get("/api/answers")
def answers():
    """The public answer key: each scored question with its known answer, its source and the race that answered it."""
    try:
        doc = json.loads(ANSWERS_FILE.read_text())
    except (OSError, ValueError):
        return {"meaning": {}, "method": None, "vendors": {}, "answers": []}
    shown = {k: v["name"] for k, v in engine.VENDORS.items() if v["listed"]}   # an API that is not listed stays out
    logs = sorted(p.name for p in HANDCALLS.glob("*.txt")) if HANDCALLS.is_dir() else []
    latest, unsure = {}, {}
    with db() as con:
        # a race without a verdict has no page to open, but the key still says it was raced
        for r in con.execute("select vendor,question,seconds from proofs where hidden=1 and verdict='UNSURE' and origin='bench' order by created"):
            unsure[store.qkey(r["vendor"], r["question"])] = {"id": None, "verdict": "UNSURE", "seconds": r["seconds"]}
        for r in con.execute("select id,vendor,question,verdict,seconds from proofs where hidden=0 and origin='bench' order by created"):
            latest[store.qkey(r["vendor"], r["question"])] = {"id": r["id"], "verdict": r["verdict"], "seconds": r["seconds"]}
    out = []
    for a in doc.get("answers", []):
        if a.get("vendor") not in shown:
            continue
        out.append({"id": a.get("id"), "vendor": a.get("vendor"), "question": a.get("question"), "answer": a.get("answer"),
                    "source": a.get("source"), "note": a.get("note"), "also": a.get("also") or [],
                    "docs_answer": a.get("docs_answer"), "question_origin": a.get("question_origin"),
                    "logs": [n for n in logs if n.startswith(str(a.get("id")) + "-")],
                    "race": latest.get(store.qkey(a.get("vendor"), a.get("question")))
                    or unsure.get(store.qkey(a.get("vendor"), a.get("question")))})
    return {"meaning": doc.get("meaning", {}), "method": doc.get("method"), "vendors": shown, "answers": out}


@app.get("/api/vendors")
def vendors():
    return [{"id": k, "name": v["name"], "examples": v["examples"], "docs_url": v.get("docs_url")}
            for k, v in engine.VENDORS.items() if v["listed"]]


@app.get("/api/waits")
def waits():
    """How long developers waited on the GitHub issues our test questions came from, from the saved file."""
    doc, answers = _json_file(WAITS_FILE), _json_file(ANSWERS_FILE)
    if doc is None or answers is None:
        return {"questions": None, "over_week": None, "over_day": None, "no_reply": None, "collected": None}
    return _issue_waits().figures(doc, answers)


@app.get("/api/stats")
def stats():
    """Benchmark numbers from the last scored run; plain 'not measured yet' fields when there is none."""
    try:
        d = json.loads(STATS_FILE.read_text())
        if isinstance(d, dict) and d.get("measured"):
            return d
    except (OSError, ValueError):
        pass
    return {"measured": False, "message": "Benchmark being re-run on the live engine", "vendors": {}, "total": None}


@app.get("/api/health")
async def health():
    """ok only when the code runner and the key relay both answer; paused when live races are switched off."""
    sb, ok = Sandbox(), {}
    for name, check in (("sandbox", sb.check_runner), ("relay", sb.check_relay)):
        try:
            await check()
            ok[name] = True
        except SandboxUnavailable:
            ok[name] = False
    _disk_check()
    up = all(ok.values())
    return {"ok": up, "status": "down" if not up else "paused" if pause.active else "ok",
            "paused": pause.active, "paused_since": pause.since, **ok,
            "disk_low": disk["low"], "disk_free_gb": round((disk["free"] or 0) / (1 << 30), 1),
            "live": MAX_LIVE - live._value, "waiting": len(waiting), "races": len(races),
            "races_today": _daily_count(), "races_per_day": DAILY_RACES}


# ---------------------------------------------------------------- pages

def _page(name, title=None, description=None, status=200):
    """A page from web/, with its own title and description when given (text only)."""
    text = (WEB / name).read_text()
    if title:
        text = re.sub(r"<title>.*?</title>", lambda _: f"<title>{html.escape(title)}</title>", text, count=1, flags=re.S)
        t, d = html.escape(title, quote=True), html.escape(description or "", quote=True)
        tags = (f'<meta name="description" content="{d}">\n<meta property="og:type" content="website">\n'
                f'<meta property="og:site_name" content="PROOF">\n<meta property="og:title" content="{t}">\n'
                f'<meta property="og:description" content="{d}">\n<meta name="twitter:card" content="summary">\n')
        text = text.replace("</head>", tags + "</head>", 1)
    return HTMLResponse(text, status_code=status)


def _share_text(p):
    """Title and description for /p/{id}: the question and what the race found, nothing else."""
    q = " ".join((p["question"] or "").split())
    short = q if len(q) <= 90 else q[:87].rstrip() + "..."
    v, secs = p.get("verdict"), p.get("seconds")
    said = {"YES": "Proven", "NO": "Not supported", "BLOCKED": "Not on this key", "UNSURE": "No verdict"}.get(v)
    if v == "NO" and store.not_always(p.get("evidence")):
        said = "Not always"
    if not said:
        return f"PROOF · {short}", f"A live PROOF race: {q}"
    when = f" in {secs:.1f} s" if secs else ""
    evidence = " ".join((p.get("evidence") or "").split())[:160]
    note = " The API refused this key or plan. The feature may exist on other plans." if v == "BLOCKED" else ""
    return f"{said}{when} · {short}", f"{said}{when}. {q}{note}" + (f" {evidence}" if evidence else "")


if WEB.exists():
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/")
    def landing():
        text = (WEB / "index.html").read_text()
        st = _json_file(STATS_FILE)
        med = ((st or {}).get("total") or {}).get("median_seconds") if isinstance(st, dict) and st.get("measured") else None
        if med is not None and med > FAST_CLAIM_S:  # the lede's "about five seconds" must match the statistics
            text = text.replace("Usually in about five seconds.", f"Usually in about {med:.0f} seconds.")
        return HTMLResponse(text)

    @app.get("/app")
    def app_page():
        return FileResponse(WEB / "app.html")

    @app.get("/queue")
    def queue_page():
        return FileResponse(WEB / "queue.html")  # the navigation links here only when /api/queue says linked

    @app.get("/answers")
    def answers_page():
        return FileResponse(WEB / "answers.html")

    @app.get("/bench/handcalls/{name}")
    def handcall_file(name: str):
        """The raw replies of the direct API calls the answer key cites, as plain text."""
        if re.fullmatch(r"[A-Za-z0-9_.-]+\.txt", name) and (HANDCALLS / name).is_file():
            return FileResponse(HANDCALLS / name, media_type="text/plain; charset=utf-8")
        raise HTTPException(404, "not found")

    @app.get("/tests/hostile/{name}")
    def hostile_test_file(name: str):
        """The hostile test scripts the safety section names, shown as plain text."""
        if re.fullmatch(r"[a-z0-9_]+\.py", name):
            for folder in (ROOT / "tests" / "hostile", ROOT / "tests" / "hostile" / "scripts"):
                if (folder / name).is_file():
                    return FileResponse(folder / name, media_type="text/plain; charset=utf-8")
        raise HTTPException(404, "not found")

    @app.get("/p/{pid}")
    def proof_page(pid: str):
        r = _stored(pid)
        p = dict(r) if r else _memory(pid)
        if not p:
            return _page("404.html", status=404)
        title, desc = _share_text(p)
        return _page("app.html", title, desc)

    @app.exception_handler(404)
    async def not_found(request: Request, exc):
        if request.url.path.startswith("/api/") or request.url.path.startswith("/static/"):
            return JSONResponse({"detail": getattr(exc, "detail", "not found")}, status_code=404)
        return _page("404.html", status=404)
