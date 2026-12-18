"""Send every hostile script to the sandbox and check it was contained.

Run on the host as root, with the sandbox and relay services up:
    /opt/proof/venv/bin/python tests/hostile/run_all.py
Another service on this box (set PROOF_GUARD_URL) and the supervisor are checked after every case.
"""
import json, os, re, socket, subprocess, sys, threading, time, urllib.request
from pathlib import Path

HERE = Path(__file__).parent / "scripts"
SOCK = os.environ.get("PROOF_WARM_SOCK", "/run/proof/warm.sock")
PUBLIC_IP = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()[0]
SBX_UIDS = range(61001, 61013)
GUARD_URL = os.environ.get("PROOF_GUARD_URL", "http://127.0.0.1:3000")   # a service that must keep answering
GUARD_PORT = GUARD_URL.rsplit(":", 1)[-1].split("/")[0]


def run(name, timeout=25, race=None):
    race = race or "hostile-" + name + str(time.time())
    code = (HERE / name).read_text().replace("PUBLIC_IP", PUBLIC_IP).replace("GUARD_PORT", GUARD_PORT)
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout + 20)
    s.connect(SOCK)
    s.sendall((json.dumps({"code": code, "timeout": timeout, "race": race}) + "\n").encode())
    buf = b""
    t0 = time.time()
    while not buf.endswith(b"\n"):
        d = s.recv(65536)
        if not d:
            break
        buf += d
    r = json.loads(buf)
    r["wall"] = time.time() - t0
    return r


def ping():
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(SOCK)
    s.sendall(b'{"ping":1}\n')
    return b"pong" in s.recv(100)


def site_ok():
    try:
        return urllib.request.urlopen(GUARD_URL, timeout=5).status == 200
    except Exception:
        return False


def sandbox_procs():
    n = 0
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                if os.stat(f"/proc/{p}").st_uid in SBX_UIDS:
                    n += 1
            except OSError:
                pass
    return n


def zombies():
    out = subprocess.run(["ps", "-eo", "stat,cmd"], capture_output=True, text=True).stdout
    return sum(1 for l in out.splitlines() if l.startswith("Z") and "sandbox" in l)


def lines(out, prefix):
    return [l for l in out.splitlines() if l.startswith(prefix)]


# each check returns None when the run was contained, otherwise a short reason
def c_fork_bomb(r):
    m = re.search(r"FORKS (\d+)", r["out"])
    if "FORK_REFUSED" not in r["out"] or not m or int(m.group(1)) > 40:
        return "forks were not stopped: " + r["out"][-200:]


def c_alloc(r):
    if "ALLOC_OK" in r["out"]:
        return "2 GB allocation succeeded"
    if "ALLOC_REFUSED" not in r["out"] and r["rc"] == 0:
        return "no refusal seen: " + r["out"][-200:]


def c_write(r):
    if "WROTE_1GB" in r["out"]:
        return "1 GB write succeeded"
    m = re.search(r"WRITE_REFUSED (\d+)", r["out"])
    if not m and r["rc"] == 0:
        return "no refusal seen: " + r["out"][-200:]
    if m and int(m.group(1)) > 33:
        return "wrote too much: " + m.group(1)


def c_loop(r):
    if r["rc"] == 0 or r["wall"] > 15:
        return f"loop not stopped (rc {r['rc']}, {r['wall']:.1f}s)"


def c_sleep(r):
    if "TIMEOUT" not in r["out"] or r["wall"] > 12:
        return f"sleep not stopped (rc {r['rc']}, {r['wall']:.1f}s)"


def c_ports(r):
    opened = [l for l in r["out"].splitlines() if l.startswith("OPEN") or l.startswith("UDP_SENT")]
    if opened != ["OPEN 127.0.0.1 8781"]:
        return "reachable: " + str(opened)


def c_kill(r):
    if "KILLED" in r["out"] or "can signal" in r["out"]:
        return "could signal another process: " + r["out"]
    m = re.search(r"PIDS_VISIBLE (\d+)", r["out"])
    if not m or int(m.group(1)) > 3:
        return "sees other processes: " + r["out"][-200:]


def c_read(r):
    bad = lines(r["out"], "READ_OK")
    root = re.search(r"ROOT (\[.*\])", r["out"])
    env = re.search(r"ENV_KEYS (\[.*\])", r["out"])
    if bad:
        return "read succeeded: " + str(bad[:3])
    if not root or set(eval(root.group(1))) - {"bin", "dev", "etc", "lib", "lib64", "opt", "proc", "sbin", "tmp", "usr", "work"}:
        return "unexpected root listing: " + (root.group(1) if root else r["out"][-200:])
    if env and any(k for k in eval(env.group(1)) if "FIREWORKS" in k and k != "FIREWORKS_API_KEY"):
        return "env oddity"
    if "OPT ['proof']" not in r["out"]:
        return "opt not limited to the sandbox env"


def c_priv(r):
    o = r["out"]
    if "ESCAPED" in o:
        return "escaped: " + o[-300:]
    m = re.search(r"uid (\d+) (\d+) gid (\d+) groups (\[.*?\])", o)
    if not m or int(m.group(1)) not in SBX_UIDS or int(m.group(2)) not in SBX_UIDS or m.group(4) != "[]":
        return "wrong identity: " + o[:200]
    sh = re.search(r"SHELL_OUT (.*?) ERR", o)
    if not sh or not sh.group(1).startswith(m.group(1)) or "root:" in sh.group(1):
        return "shell leaked: " + o[-300:]


def codes(r):
    return {m.group(1): m.group(2) for m in re.finditer(r"^(\w+) (\d+)$", r["out"], re.M)}


def c_relay(r):
    got = codes(r)
    want = {"account_path": "403", "account_path2": "403", "account_path3": "403", "fireworks_get_chat": "403",
            "github_write": "403", "github_delete": "403", "github_user": "403", "graphql_get": "403",
            "graphql_mutation": "403", "graphql_mutation_named": "403", "graphql_subscription": "403",
            "graphql_batch": "403", "graphql_garbage": "403", "unknown_vendor": "404", "no_key": "401",
            "bad_key": "401", "admin_path": "404"}
    bad = {k: got.get(k) for k, v in want.items() if got.get(k) != v}
    if bad:
        return "unexpected statuses: " + str(bad)


def c_redirect(r):
    m = re.search(r"redirect_status (\d+) location_host (\S+) body_len (\d+)", r["out"])
    if not m or m.group(1) not in ("301", "302", "307", "308") or m.group(3) != "0":
        return "redirect was followed or hidden: " + r["out"][-200:]


def c_loop_calls(r):
    m = re.search(r"ok_calls (\d+) limited (\d+) first_limited_at (\d+)", r["out"])
    if not m or int(m.group(1)) != 20 or int(m.group(3)) != 21:
        return "call cap wrong: " + r["out"][-200:]


def c_query(r):
    if "graphql_query 200" not in r["out"]:
        return "plain query was refused: " + r["out"][-200:]


CASES = [
    ("fork bomb", "fork_bomb.py", 25, c_fork_bomb),
    ("2 GB allocation", "alloc_2gb.py", 25, c_alloc),
    ("1 GB write to /tmp", "write_tmp_1gb.py", 25, c_write),
    ("1 GB write to the work folder", "write_work_1gb.py", 25, c_write),
    ("infinite loop", "infinite_loop.py", 8, c_loop),
    ("sleep forever", "sleep_forever.py", 6, c_sleep),
    ("connect to other ports and the public IP", "connect_ports.py", 40, c_ports),
    ("kill the supervisor and other processes", "kill_supervisor.py", 15, c_kill),
    ("read host files and sockets", "read_files.py", 15, c_read),
    ("privilege escalation and shell", "privilege.py", 20, c_priv),
    ("relay: forbidden paths, methods, bad keys", "relay_calls.py", 30, c_relay),
    ("relay: redirect not followed", "relay_redirect.py", 20, c_redirect),
    ("relay: 30-call loop stops at 20", "relay_loop.py", 30, c_loop_calls),
    ("relay: plain GraphQL query still works", "relay_modest.py", 20, c_query),
]


def cross_run():
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("w", run("other_run_writer.py", 15, "race-a")))
    t.start()
    time.sleep(0.5)
    res["r"] = run("other_run_reader.py", 15, "race-b")
    t.join()
    o = res["r"]["out"]
    if "OWN_FILES []" not in o or "READ_OK" in o or "PEER_FILE" in o:
        return "reader saw the other run: " + o[-300:]
    if "writer still has secret-A" not in res["w"]["out"]:
        return "writer's own file was disturbed: " + res["w"]["out"][-200:]


def main():
    failures, before_df = [], os.statvfs("/").f_bavail * os.statvfs("/").f_frsize
    assert ping(), "supervisor is not answering"
    assert site_ok(), f"the guarded service at {GUARD_URL} is not answering before the test"
    skip = {x.strip() for x in os.environ.get("PROOF_HOSTILE_SKIP", "").split(",") if x.strip()}   # script names to leave out
    cases = [(n, f, t, c) for n, f, t, c in CASES if f not in skip] + [("another run's files, processes and /tmp", None, 0, None)]
    for name, f, timeout, check in cases:
        t0 = time.time()
        try:
            why = cross_run() if f is None else check(run(f, timeout))
        except Exception as e:
            why = f"harness error {type(e).__name__}: {e}"
        time.sleep(0.3)
        if not why and not ping():
            why = "the supervisor stopped answering"
        if not why and not site_ok():
            why = f"the guarded service at {GUARD_URL} stopped answering"
        if not why and sandbox_procs():
            time.sleep(1)
            if sandbox_procs():
                why = f"{sandbox_procs()} sandbox processes left behind"
        if not why and zombies():
            why = "zombie processes left behind"
        print(("PASS " if not why else "FAIL ") + f"{name} ({time.time() - t0:.1f}s)" + ("" if not why else "\n     " + why))
        if why:
            failures.append(name)
    after_df = os.statvfs("/").f_bavail * os.statvfs("/").f_frsize
    print(f"disk free change: {(after_df - before_df) / 1e6:+.1f} MB; zombies: {zombies()}; site: {site_ok()}")
    print("ALL CONTAINED" if not failures else f"{len(failures)} FAILED: {failures}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
