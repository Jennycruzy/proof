// The race card. One renderer for live races (server-sent events) and replays of stored ones.
// It only draws what the engine reports: tokens written, runs, reviews, votes, the verdict.
(function () {
  const RUNNERS = [
    ["Direct", "simplest call"], ["By the docs", "idiomatic"], ["Field checks", "raw response"],
    ["Second opinion", "independent"], ["Defensive", "prints errors"], ["Async", "stream form"]];
  const SLOW_NOTE = "The same tokens at 100 tok/s, computed from this race";
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const fmt = n => Number(n).toLocaleString("en-US");
  function model(m) {
    if (!m) return "";
    m = String(m).split("/").pop();
    if (/deepseek/i.test(m)) return "DeepSeek V4.1 Flash" + (/ultra/i.test(m) ? " · ultra-fast" : "");
    if (/glm/i.test(m)) return "GLM " + (m.match(/glm-?(\d+)p?(\d*)/i) || []).slice(1).filter(Boolean).join(".");
    if (/kimi/i.test(m)) return "Kimi " + (m.match(/k(\d+)/i) || ["", ""])[1].replace(/^/, "K");
    return m;
  }

  window.RaceCard = function (root, opts = {}) {
    root.innerHTML = `
      <div class="card" role="group" aria-label="Race card">
        <div class="card-head">
          <div><div class="card-kicker"><span data-k="vendor"></span><span data-k="mode"></span></div>
          <div class="card-q" data-k="q"></div></div>
          <div class="clock"><b data-k="clock" class="tab">0.00</b><small data-k="clocksub">seconds</small></div>
        </div>
        <ol class="runners" data-k="runners"></ol>
        <div class="result" aria-live="polite"><div class="evidence" data-k="ev"></div><div class="stamp" data-k="stamp" aria-hidden="true"></div></div>
        ${opts.foot ? `<p class="card-foot">${opts.foot}</p>` : ""}
      </div>`;
    const $ = k => root.querySelector(`[data-k="${k}"]`);
    const card = root.querySelector(".card");
    let run = 0, lanes = [], ghost, raf = 0, clockFn = () => 0, verdict = null, ghostT = null, ghostAt = null, ghostFrom = 0, firstTokens = 0, onEnd = null, log = [], ghostTps = 100;

    function row(i, name, sub, isGhost) {
      const li = document.createElement("li");
      li.className = "runner" + (isGhost ? " ghost" : "");
      if (isGhost) li.title = SLOW_NOTE;
      li.style.animationDelay = reduce ? "0ms" : (i * 55) + "ms";
      li.innerHTML = `<span class="num" aria-hidden="true">${isGhost ? "S" : i + 1}</span>
        <span class="who">${esc(name)}<small>${esc(sub)}</small></span>
        <span class="rail" aria-hidden="true"><i class="trail"></i><i class="horse"></i></span>
        <span class="state dim">${isGhost ? "Writing" : "On the line"}</span>`;
      $("runners").appendChild(li);
      return { el: li, sub: li.querySelector("small"), st: li.querySelector(".state"), d: 0, phase: "w", from: 0, tokens: 0, exp: 1400, attempt: 0, done: false };
    }
    function setState(r, txt, cls) {
      r.st.textContent = txt;
      r.st.classList.toggle("dim", !!cls?.dim);
      r.el.classList.toggle("fix", !!cls?.fix);
      r.el.classList.toggle("check", !!cls?.check);
    }
    function draw(r, d) { r.d = Math.max(0, Math.min(1, d)); r.el.style.setProperty("--d", r.d.toFixed(4)); }

    function reset(meta) {
      cancelAnimationFrame(raf); run++; onEnd = null;
      $("runners").innerHTML = "";
      $("q").textContent = meta.question || "";
      $("vendor").textContent = meta.vendorName || "";
      $("mode").innerHTML = meta.live ? `<span class="live-dot">Live</span>` : (meta.modeLabel ? esc(meta.modeLabel) : "");
      $("clock").textContent = "0.00"; $("clocksub").textContent = "seconds";
      $("ev").className = "evidence"; $("ev").innerHTML = "";
      $("stamp").className = "stamp"; $("stamp").innerHTML = "";
      card.classList.remove("thud");
      verdict = null; ghostT = null; ghostAt = null; ghostFrom = 0; firstTokens = 0; log = []; ghostTps = 100;
      lanes = RUNNERS.map(([n, s], i) => row(i, n, s));
      ghost = row(6, "Slow runner", "same tokens at 100 tok/s", true);
    }

    function push(e) {
      const r = lanes[e.lane];
      switch (e.type) {
        case "queued":
          if (verdict) return;
          $("ev").className = "evidence on";
          $("ev").innerHTML = `<b>Waiting for a free track</b><span class="waiting">${e.position ? `You are number ${esc(e.position)} in line. The race starts as soon as a track is free.` : "The race starts as soon as a track is free."}</span>`;
          break;
        case "start":
          if (verdict) return;
          if (e.ghost_tps) { ghostTps = e.ghost_tps; ghost.sub.textContent = `same tokens at ${ghostTps} tok/s`; }
          $("ev").className = "evidence"; $("ev").innerHTML = "";
          break;
        case "lane_error":
          if (!r || r.done) return;
          if (e.retrying) {
            setState(r, "Retrying", { fix: 1 });
            log.push({ t: e.t, lane: e.lane, text: "was told to slow down by the model service; it tries once more" });
          } else {
            r.done = true; r.el.classList.add("out"); r.el.title = e.reason || "";
            setState(r, "Stopped", { dim: 1 });
            log.push({ t: e.t, lane: e.lane, text: "stopped: " + (e.reason || "the model service failed") });
          }
          break;
        case "error":
          fail(e);
          break;
        case "gen_start":
          if (!r || r.done) return;
          r.phase = "w"; r.from = e.t; r.tokens = 0; r.attempt = e.attempt;
          if (e.attempt > 0) { r.base = Math.min(r.d, .22); setState(r, `Fixing, try ${e.attempt + 1}`, { fix: 1 }); }
          else { r.base = 0; setState(r, "Writing", { dim: 1 }); }
          break;
        case "gen_progress":
          if (!r || r.done) return;
          r.tokens = e.tokens;
          if (r.phase === "w" && e.tokens > 0) setState(r, `Writing ${fmt(e.tokens)} tok`, r.attempt ? { fix: 1 } : null);
          break;
        case "gen_done":
          if (!r || r.done) return;
          r.tokens = r.exp = e.tokens || r.exp;
          if (!firstTokens) firstTokens = e.tokens;
          r.sub.textContent = `${model(e.model)}${e.tps ? " · " + fmt(e.tps) + " tok/s" : ""}`;
          log.push({ t: e.t, lane: e.lane, text: `wrote ${fmt(e.tokens)} tokens in ${e.secs}s on ${model(e.model)}${e.tps ? " (" + fmt(e.tps) + " tok/s)" : ""}` });
          if (e.finish === "length") log.push({ t: e.t, lane: e.lane, text: "its script was cut off before the end, so it writes a shorter one" });
          break;
        case "run_start":
          if (!r || r.done) return;
          r.phase = "r"; r.from = e.t; setState(r, "Running in sandbox");
          break;
        case "run_done":
          if (!r || r.done) return;
          if (!e.verdict) { setState(r, e.rc ? "Crashed, fixing" : "No answer, fixing", { fix: 1 }); log.push({ t: e.t, lane: e.lane, text: e.rc ? "its code crashed; it rewrites" : "its run gave no verdict; it rewrites" }); }
          else log.push({ t: e.t, lane: e.lane, text: `ran in ${e.secs}s and says ${e.verdict}` });
          break;
        case "review_start":
          if (!r || r.done) return;
          r.phase = "c"; r.from = e.t; setState(r, `Reviewer checks ${e.verdict}`, { check: 1 });
          break;
        case "review_done":
          if (!r || r.done) return;
          if (!e.accepted) { setState(r, "Sent back", { fix: 1 }); log.push({ t: e.t, lane: e.lane, text: "the reviewer sent it back: " + (e.reason || "").replace(/^\w+[,.:\s-]*/, "") }); }
          break;
        case "vote":
          if (!r) return;
          r.done = true; r.phase = "v"; draw(r, 1);
          r.el.classList.add("agree"); r.el.classList.toggle("no", e.verdict === "NO");
          setState(r, e.verdict === "YES" ? "Proved it" : "Says no");
          log.push({ t: e.t, lane: e.lane, text: `passed review: ${e.verdict} (vote ${e.count} of 2)` });
          break;
        case "lane_out":
          if (!r || r.done) return;
          r.done = true; r.el.classList.add("out"); setState(r, "Out of tries", { dim: 1 });
          break;
        case "verdict":
          land(e);
          break;
      }
    }

    function stand_down(txt) {
      for (const r of lanes) if (!r.done) { r.done = true; r.el.classList.add("out"); setState(r, txt, { dim: 1 }); }
    }
    function endAnimation() { cancelAnimationFrame(raf); const f = onEnd; onEnd = null; f?.(); }

    function land(e) {
      verdict = e;
      ghostT = e.ghost_t || null;
      ghostAt = e.t; ghostFrom = ghost.d;
      stand_down("Stood down");
      $("clock").textContent = Number(e.t).toFixed(2);
      $("clocksub").textContent = e.verdict === "UNSURE" ? "no agreement" : "winning time";
      const st = $("stamp"), ev = $("ev"), t = e.tally;
      const label = e.verdict === "YES" ? "Proven" : e.verdict === "NO" ? "Not supported" : "No verdict";
      const split = t ? `${t.yes} yes · ${t.no} no` : "";
      const sub = e.verdict === "UNSURE" ? (split || "nothing claimed") : `${Number(e.t).toFixed(2)} s · 2 agreed`;
      st.innerHTML = `${label}<small>${sub}</small>`;
      st.className = "stamp on" + (e.verdict === "NO" ? " no" : e.verdict === "UNSURE" ? " unsure" : "");
      if (!reduce) { void card.offsetWidth; card.classList.add("thud"); }
      if (e.verdict === "UNSURE") {
        const why = e.reason || "Every attempt failed or was sent back by the reviewer, so PROOF claims nothing.";
        const close = e.evidence ? `<br>Closest attempt${e.lean ? " (leaning " + esc(e.lean.toLowerCase()) + ")" : ""}: ${esc(e.evidence)}` : "";
        ev.innerHTML = `<b>No two runners agreed</b>${esc(why)}${close}`;
      } else {
        ev.innerHTML = `<b>${e.verdict === "YES" ? "What came back" : "What the server said"}</b>${esc(e.evidence)}`;
      }
      ev.classList.add("on");
      if (!ghostT) { setState(ghost, "—", { dim: 1 }); endAnimation(); }
      opts.onVerdict?.(e, log.slice());
    }

    // the race could not run at all: no verdict follows, and none is claimed
    function fail(e) {
      if (verdict) return;
      verdict = { verdict: "ERROR", t: e.t || 0 };
      ghostT = null;
      stand_down("Stood down");
      $("clock").textContent = Number(e.t || 0).toFixed(2);
      $("clocksub").textContent = "not run";
      $("stamp").innerHTML = `Not run<small>no answer claimed</small>`;
      $("stamp").className = "stamp on unsure";
      $("ev").innerHTML = `<b>This race could not run</b>${esc(e.message || "Something went wrong on our side. Please try again.")}`;
      $("ev").className = "evidence on";
      setState(ghost, "—", { dim: 1 });
      endAnimation();
      opts.onError?.(e);
    }

    function frame() {
      if (verdict && !ghostT) { cancelAnimationFrame(raf); return; }  // nothing left to animate
      const el = clockFn();
      if (!verdict) $("clock").textContent = Math.max(0, el).toFixed(2);
      for (const r of lanes) {
        if (r.done) continue;
        let d = r.d;
        if (r.phase === "w") { const b = r.base || 0; d = Math.max(r.d, b + (0.45 - b) * Math.min(1, r.tokens / Math.max(r.exp, 300))); }
        else if (r.phase === "r") d = Math.max(r.d, 0.45 + 0.33 * (1 - Math.exp(-(el - r.from) / 1.1)));
        else if (r.phase === "c") d = Math.max(r.d, 0.8 + 0.17 * (1 - Math.exp(-(el - r.from) / 0.7)));
        if (r.phase === "w" && r.attempt > 0 && d < r.d) d = r.d;
        draw(r, d);
      }
      // the slow runner is the same tokens at 100 tokens a second, worked out from this race
      if (!verdict || !ghostT) {
        const need = Math.max(firstTokens || 1400, 300);
        draw(ghost, 0.45 * Math.min(1, (ghostTps * Math.max(0, el)) / need));
        if (!verdict) setState(ghost, `Writing ${fmt(Math.round(Math.min(need, ghostTps * Math.max(0, el))))} tok`, { dim: 1 });
      } else {
        const k = Math.min(1, (el - ghostAt) / Math.max(0.1, ghostT - ghostAt));
        draw(ghost, ghostFrom + (1 - ghostFrom) * k);
        setState(ghost, k >= 1 ? `Done at ${ghostT.toFixed(1)} s` : `${Math.max(0, el).toFixed(1)} s…`, { dim: 1 });
        if (k >= 1) { endAnimation(); return; }
      }
      raf = requestAnimationFrame(frame);
    }

    return {
      // live: events arrive in real time; the clock runs from the first event
      live(meta) {
        reset({ ...meta, live: true });
        let t0 = null;
        clockFn = () => t0 === null ? 0 : (performance.now() - t0) / 1000;
        cancelAnimationFrame(raf); raf = requestAnimationFrame(frame);
        return {
          push(e) {
            if (t0 === null && e.type === "start") t0 = performance.now();
            if (t0 !== null && typeof e.t === "number") { const drift = clockFn() - e.t; if (drift < 0) t0 += drift * 1000; }
            push(e);
          }
        };
      },
      // replay: a stored race at true speed (or its end state when motion is reduced)
      replay(p, meta = {}) {
        return new Promise(resolve => {
          reset({ question: p.question, vendorName: meta.vendorName, modeLabel: meta.modeLabel || "Replay at true speed" });
          const evs = (p.events || []).filter(e => e.type !== "queued");
          if (reduce || meta.instant) {
            evs.forEach(push);
            clockFn = () => Math.max(verdict?.t || 0, verdict?.ghost_t || 0);
            frame(); resolve(); return;
          }
          const t0 = performance.now(), me = run; let k = 0;
          clockFn = () => (performance.now() - t0) / 1000;
          onEnd = () => { onEnd = null; resolve(); };
          (function pump() {
            const el = clockFn();
            while (k < evs.length && (evs[k].t || 0) <= el) push(evs[k++]);
            if (k < evs.length && me === run) setTimeout(pump, 16);
          })();
          cancelAnimationFrame(raf); raf = requestAnimationFrame(frame);
          if (!evs.some(e => e.type === "verdict")) resolve();
        });
      },
      stop() { cancelAnimationFrame(raf); run++; onEnd = null; },
      log: () => log.slice(),
    };
  };
  // shows the notice bar when the server says live races are paused
  window.RaceCard.checkPaused = function () {
    const bar = document.getElementById("banner");
    if (!bar) return;
    fetch("/api/health").then(x => x.json()).then(j => { bar.hidden = !j.paused; }).catch(() => {});
  };
  window.RaceCard.model = model;
  window.RaceCard.esc = esc;
})();
