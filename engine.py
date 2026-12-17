"""PROOF race engine.

Six lanes race to prove or disprove a capability question against a vendor's live API.
Each lane: write a script (streamed from Fireworks Nexus, model "auto") -> run it in the
warm sandbox -> a reviewer checks the proof answers the question as asked -> repair on failure.
A verdict needs two lanes to agree. Every step is emitted as an event for the live view.
"""
import asyncio, json, os, re, time
import httpx
from vendors import VENDORS

FW_BASE = "https://api.fireworks.ai/inference/v1"
LANES = 6
REPAIRS = 2
EXEC_TIMEOUT = 25
QUORUM = 2
GHOST_TPS = 100
VARIANTS = ["the simplest direct call", "the documented idiomatic way", "explicit field-by-field checks on the raw response", "a second independent check of the same behaviour", "minimal code with defensive error printing", "the async or streaming form if the library has one, else the simplest call"]  # the same work replayed at an ordinary speed, for the side-by-side view
WARM_SOCK = os.environ.get("PROOF_WARM_SOCK", "/run/proof/warm.sock")

SYSTEM = """You write ONE self-contained Python 3.12 script that PROVES or DISPROVES a capability claim by actually calling the live API.
Vendor: {name}. Facts: {facts}
Rules: the script must make a real call and check the real response with explicit assertions on the response content/fields (not just that it ran).
End by printing exactly one line: "VERDICT: YES - <evidence from the response>" if the capability works, or "VERDICT: NO - <exact server error or observed behaviour>" if the platform truly does not support it (e.g. a 403/404 that says the endpoint or feature is not available). If your own code is broken, let it crash. Keep it under 60 lines. Output only the code in one ```python block."""

REVIEW_YES = """Question: {q}

Script:
```python
{code}
```
Output:
{out}

Does this script genuinely prove the question AS ASKED (uses the exact library/framework/feature the question names, makes a real call, and asserts the claimed behaviour on the real response)? Imitating a framework with a different library does NOT count. Answer FAITHFUL or UNFAITHFUL, then one short reason."""

REVIEW_NO = """Question: {q}

Script:
```python
{code}
```
Output:
{out}

The script concluded the platform does NOT support this. Is that conclusion caused by the platform genuinely refusing or lacking the feature as asked (an explicit server refusal or a measured behaviour), or by the script's own mistake (wrong model id, wrong URL or path, wrong parameter, missing setup)? Answer GENUINE or SCRIPT_BUG, then one short reason."""


def _code_of(text):
    m = re.findall(r"```(?:python)?\n(.*?)```", text, re.S)
    return m[0] if m else text


def _verdict(out):
    m = re.findall(r"VERDICT: (YES|NO)\b(.*)", out)
    return (m[-1][0], m[-1][1].strip(" -")[:300]) if m else (None, "")


class Race:
    def __init__(self, question, vendor, emit, fw_key=None, client=None):
        self.q = question
        self.v = VENDORS[vendor]
        self.vendor = vendor
        self.emit = emit
        self.key = fw_key or os.environ["FIREWORKS_API_KEY"]
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10))
        self.t0 = None
        self.tally = {"YES": [], "NO": []}
        self.done = asyncio.Event()
        self.final = None

    def now(self):
        return round(time.time() - self.t0, 2)

    async def _ev(self, kind, **kw):
        await self.emit({"type": kind, "t": self.now(), **kw})

    async def _chat_stream(self, msgs, lane, temperature):
        """Stream a completion; report token progress so the view can grow the lane."""
        body = {"model": "auto", "messages": msgs, "temperature": temperature, "max_tokens": 2500,
                "stream": True, "stream_options": {"include_usage": True}}
        text, model, toks, first, last_emit = "", None, 0, None, 0.0
        t = time.time()
        async with self.client.stream("POST", FW_BASE + "/chat/completions", json=body,
                                      headers={"Authorization": "Bearer " + self.key}) as r:
            if r.status_code != 200:
                raise RuntimeError(f"generation failed: HTTP {r.status_code} {(await r.aread())[:200]!r}")
            async for line in r.aiter_lines():
                if not line.startswith("data:") or line.endswith("[DONE]"):
                    continue
                j = json.loads(line[5:])
                model = j.get("model", model)
                if j.get("usage"):
                    toks = j["usage"].get("completion_tokens", toks)
                for c in j.get("choices", []):
                    d = c.get("delta", {})
                    piece = (d.get("content") or "") + (d.get("reasoning_content") or "")
                    if piece:
                        if first is None:
                            first = time.time() - t
                        text += d.get("content") or ""
                        toks = max(toks, len(text) // 4)
                if lane is not None and time.time() - last_emit > 0.12:
                    last_emit = time.time()
                    await self._ev("gen_progress", lane=lane, tokens=toks)
        return text, time.time() - t, toks, model, first or 0.0

    async def _chat(self, msgs):
        text, secs, toks, model, _ = await self._chat_stream(msgs, None, 0)
        return text, secs, toks

    async def _run(self, code):
        reader, writer = await asyncio.open_unix_connection(WARM_SOCK)
        writer.write((json.dumps({"code": code, "timeout": EXEC_TIMEOUT}) + "\n").encode())
        await writer.drain()
        line = await reader.readline()
        writer.close()
        j = json.loads(line)
        return j["out"], j["rc"], j["s"]

    async def _lane(self, li):
        styles = self.v["styles"]
        msgs = [{"role": "system", "content": SYSTEM.format(name=self.v["name"], facts=self.v["facts"])},
                {"role": "user", "content": f"Question from a developer: {self.q}\n"
                 f"If the question names a library, framework, SDK or endpoint, you MUST use exactly that. "
                 f"Otherwise use {styles[li % len(styles)]}. Variation for this attempt: {VARIANTS[li % len(VARIANTS)]}."}]
        ghost = 0.0
        for attempt in range(REPAIRS + 1):
            if self.done.is_set():
                return
            await self._ev("gen_start", lane=li, attempt=attempt)
            text, gs, toks, model, ttft = await self._chat_stream(msgs, li, 0.2 + 0.15 * li)
            code = _code_of(text)
            ghost += 0.5 + toks / GHOST_TPS
            await self._ev("gen_done", lane=li, attempt=attempt, secs=round(gs, 2), tokens=toks,
                           model=model, tps=round(toks / max(gs - ttft, 0.05)), code=code)
            if self.done.is_set():
                return
            await self._ev("run_start", lane=li, attempt=attempt)
            out, rc, es = await self._run(code)
            ghost += es
            v, evidence = _verdict(out)
            await self._ev("run_done", lane=li, attempt=attempt, secs=round(es, 2), rc=rc,
                           verdict=v, evidence=evidence, out=out[-1500:])
            if v and not self.done.is_set():
                tmpl = REVIEW_YES if v == "YES" else REVIEW_NO
                await self._ev("review_start", lane=li, verdict=v)
                rt, rs, rtok = await self._chat([{"role": "user", "content": tmpl.format(q=self.q, code=code, out=out[-800:])}])
                ghost += 0.5 + rtok / GHOST_TPS
                bad = ("UNFAITHFUL" in rt.upper()) if v == "YES" else ("SCRIPT_BUG" in rt.upper())
                await self._ev("review_done", lane=li, verdict=v, accepted=not bad, reason=rt.strip()[:240],
                               secs=round(rs, 2))
                if not bad:
                    await self._vote(li, v, evidence, code, out, ghost)
                    return
                msgs += [{"role": "assistant", "content": text},
                         {"role": "user", "content": "A reviewer rejected this: " + rt[:400] +
                          "\nRewrite the script so it proves the question exactly as asked. Output only the full code."}]
                continue
            msgs += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "It failed:\n" + out[-1800:] + "\nFix the script. Output only the full corrected code."}]
        await self._ev("lane_out", lane=li)

    async def _vote(self, li, v, evidence, code, out, ghost):
        self.tally[v].append({"lane": li, "t": self.now(), "evidence": evidence, "code": code,
                              "out": out[-1500:], "ghost_t": round(ghost, 2)})
        await self._ev("vote", lane=li, verdict=v, count=len(self.tally[v]))
        if len(self.tally[v]) >= QUORUM and not self.done.is_set():
            votes = self.tally[v]
            self.final = {"verdict": v, "t": self.now(), "evidence": votes[0]["evidence"],
                          "code": votes[0]["code"], "out": votes[0]["out"], "lanes": [x["lane"] for x in votes],
                          "ghost_t": round(max(x["ghost_t"] for x in votes), 2)}
            self.done.set()
            await self._ev("verdict", **self.final)

    async def run(self):
        self.t0 = time.time()
        await self._ev("start", question=self.q, vendor=self.vendor, lanes=LANES, ghost_tps=GHOST_TPS)
        tasks = [asyncio.create_task(self._lane(i)) for i in range(LANES)]
        waiter = asyncio.create_task(self.done.wait())
        await asyncio.wait([waiter, asyncio.gather(*tasks, return_exceptions=True)],
                           return_when=asyncio.FIRST_COMPLETED)
        for t in tasks:
            t.cancel()
        waiter.cancel()
        if not self.final:
            lean = max(self.tally, key=lambda k: len(self.tally[k])) if any(self.tally.values()) else None
            one = self.tally[lean][0] if lean and self.tally[lean] else None
            self.final = {"verdict": "UNSURE", "t": self.now(), "lean": lean if one else None,
                          "evidence": one["evidence"] if one else "",
                          "code": one["code"] if one else "", "out": one["out"] if one else ""}
            await self._ev("verdict", **self.final)
        return self.final
