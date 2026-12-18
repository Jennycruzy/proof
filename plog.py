"""JSON-line logs for races and relay calls. One object per line; never keys, never full code."""
import json, os, threading, time

from redact import redact

LOG_DIR = os.environ.get("PROOF_LOG_DIR", "")
MAX_BYTES = int(os.environ.get("PROOF_LOG_MAX_BYTES", str(50 * 1024 * 1024)))  # a file this big stops growing
_lock = threading.Lock()


def _clean(v):
    if isinstance(v, str):
        return redact(v)[:300]
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in list(v.items())[:20]}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in list(v)[:20]]
    return str(v)[:100]


def log(event, file="proof.log", **fields):
    """Append one line to LOG_DIR/<file>, or to stderr when no folder is set. Never raises."""
    line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event,
                       **{k: _clean(v) for k, v in fields.items()}}, separators=(",", ":"))
    try:
        if not LOG_DIR:
            print(line, flush=True)
            return
        path = os.path.join(LOG_DIR, file)
        with _lock:
            try:
                if os.path.getsize(path) > MAX_BYTES:
                    return
            except OSError:
                pass
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(path, "a") as f:  # opened per line, so a daily rotation needs no signal
                f.write(line + "\n")
    except Exception:
        pass
