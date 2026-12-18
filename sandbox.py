"""Warm sandbox supervisor.

Started as root. It imports the common libraries once, then serves proof scripts over a unix socket.
For every script it forks a child that

  * gets a private mount namespace and pid namespace, with a new root that holds only the system
    libraries, the sandbox Python environment and two small size-capped tmpfs folders (/tmp, /work);
  * drops to its own pool user (proofbox1..12) with no supplementary groups and no way back;
  * runs under resource limits, in its own process group, with no_new_privs set;
  * sends its output home over a pipe that is read with a cap.

Children are reaped as they exit; when a script times out (or the caller hangs up) the whole pid
namespace is killed. The supervisor itself holds no keys: the per-run key that scripts use for the
relay is generated here and registered with the relay over a root-only unix socket.
"""
import os
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
import ctypes, http.client, json, platform, pwd, resource, secrets, select, signal, socket, sys, threading, time, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from redact import redact

PRELOAD = ["openai", "litellm", "langchain_fireworks", "langchain_openai", "langchain_core", "pydantic_ai",
           "instructor", "dspy", "autogen_agentchat", "autogen_ext.models.openai", "llama_index.llms.fireworks",
           "llama_index.llms.openai_like", "requests", "httpx", "pydantic", "anthropic", "github", "huggingface_hub"]
EXTRA_PRELOAD = ["litellm.proxy.openai_files_endpoints.common_utils",
                 "litellm.litellm_core_utils.prompt_templates.file_id_utils",
                 "litellm.llms.base_llm.managed_resources"]

SOCK = sys.argv[1] if len(sys.argv) > 1 else "/run/proof/warm.sock"
RELAY_ADMIN = os.environ.get("PROOF_RELAY_ADMIN", "/run/proof/relay-admin.sock")
JAIL_BASE = os.environ.get("PROOF_JAIL_BASE", "/run/proof/jail")
SBX_ENV = os.environ.get("PROOF_SBX_ENV", "/opt/proof/sbx")
SLOT_NAMES = [f"proofbox{i}" for i in range(1, 13)]
MAX_INFLIGHT = int(os.environ.get("PROOF_MAX_INFLIGHT", "10"))   # keeps the slice's task cap safe
AS_EXTRA_MB = 768          # address space a script may add on top of the preloaded libraries
CPU_SECONDS = 20
MAX_PROCS = 32
MAX_FILE = 16 * 1024 * 1024
MAX_OPEN = 128
TMPFS_MB = 32
OUT_KEEP = 3000
OUT_HARD = 64 * 1024
REQ_MAX = 256 * 1024

libc = ctypes.CDLL(None, use_errno=True)
CLONE_NEWNS, CLONE_NEWPID = 0x00020000, 0x20000000
MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_REMOUNT, MS_BIND = 1, 2, 4, 8, 32, 4096
MS_REC, MS_PRIVATE = 16384, 1 << 18
MNT_DETACH = 2
SYS_PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}.get(platform.machine())


def _check(rc, what):
    if rc != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"{what}: {os.strerror(e)}")


def mount(src, target, fstype=None, flags=0, data=None):
    _check(libc.mount(src.encode() if src else None, target.encode(), fstype.encode() if fstype else None,
                      ctypes.c_ulong(flags), data.encode() if data else None), f"mount {target}")


def bind_ro(src, target):
    mount(src, target, None, MS_BIND | MS_REC)
    mount(None, target, None, MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV)


def prctl(opt, a=0):
    _check(libc.prctl(opt, ctypes.c_ulong(a), 0, 0, 0), "prctl")


def preload():
    for m in PRELOAD + EXTRA_PRELOAD:
        try:
            __import__(m)
        except Exception as e:
            print("skip", m, e, file=sys.stderr)
    try:
        import litellm
        litellm.completion, litellm.acompletion, litellm.stream_chunk_builder
        import litellm.main
        from langchain_fireworks import ChatFireworks
        from langchain_openai import ChatOpenAI
        from pydantic_ai import Agent
        from pydantic_ai.models.openai import OpenAIChatModel
        import openai
        openai.OpenAI, openai.AsyncOpenAI
    except Exception as e:
        print("prewarm", e, file=sys.stderr)
    time.sleep(1)
    print("threads before serving:", [t.name for t in threading.enumerate()], file=sys.stderr, flush=True)


def lock_memory():
    """Keep the preloaded libraries in RAM so a busy box does not turn warm runs into cold ones."""
    try:
        MCL_CURRENT = 1
        if libc.mlockall(MCL_CURRENT) != 0:
            print("mlockall not applied:", os.strerror(ctypes.get_errno()), file=sys.stderr, flush=True)
    except Exception as e:
        print("mlockall error", e, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- relay admin (unix socket, root only)

class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("relay")
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(3)
        self.sock.connect(self._path)


def relay_admin(path, body):
    c = _UnixConn(RELAY_ADMIN)
    try:
        c.request("POST", path, json.dumps(body), {"content-type": "application/json"})
        r = c.getresponse()
        data = r.read()
        if r.status != 200:
            return False
        try:
            return json.loads(data or b"{}") or True
        except ValueError:
            return True
    finally:
        c.close()


# ---------------------------------------------------------------- one run

def build_jail(root, uid, gid, name):
    """Runs in the pid namespace's first process. Leaves the process inside a minimal new root."""
    mount(None, "/", None, MS_REC | MS_PRIVATE)
    os.makedirs(root, exist_ok=True)
    mount("tmpfs", root, "tmpfs", MS_NOSUID | MS_NODEV, "size=1m,mode=755")
    for d in ("usr", "etc", "etc/ssl", "proc", "dev", "tmp", "work", "oldroot", "opt/proof/sbx"):
        os.makedirs(os.path.join(root, d), exist_ok=True)
    for link in ("lib", "lib64", "bin", "sbin"):
        if os.path.islink("/" + link):
            os.symlink(os.readlink("/" + link), os.path.join(root, link))
    bind_ro("/usr", root + "/usr")
    bind_ro(SBX_ENV, root + "/opt/proof/sbx")
    bind_ro("/etc/ssl", root + "/etc/ssl")
    if os.path.exists("/etc/ld.so.cache"):
        open(root + "/etc/ld.so.cache", "w").close()
        bind_ro("/etc/ld.so.cache", root + "/etc/ld.so.cache")
    with open(root + "/etc/passwd", "w") as f:
        f.write(f"root:x:0:0:root:/nonexistent:/usr/sbin/nologin\n{name}:x:{uid}:{gid}::/work:/usr/sbin/nologin\n"
                "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n")
    with open(root + "/etc/group", "w") as f:
        f.write(f"root:x:0:\n{name}:x:{gid}:\nnogroup:x:65534:\n")
    with open(root + "/etc/hosts", "w") as f:
        f.write("127.0.0.1 localhost\n")
    with open(root + "/etc/nsswitch.conf", "w") as f:
        f.write("passwd: files\ngroup: files\nhosts: files\n")
    mount("tmpfs", root + "/dev", "tmpfs", MS_NOSUID | MS_NOEXEC, "size=64k,mode=755")
    for dev in ("null", "zero", "urandom", "random", "full"):
        open(f"{root}/dev/{dev}", "w").close()
        mount("/dev/" + dev, f"{root}/dev/{dev}", None, MS_BIND)
    os.symlink("/proc/self/fd", root + "/dev/fd")
    mount("proc", root + "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    for d in ("tmp", "work"):
        mount("tmpfs", f"{root}/{d}", "tmpfs", MS_NOSUID | MS_NODEV | MS_NOEXEC,
              f"size={TMPFS_MB}m,nr_inodes=2048,mode=0700,uid={uid},gid={gid}")
    os.chdir(root)
    _check(libc.syscall(SYS_PIVOT_ROOT, b".", b"oldroot"), "pivot_root")
    os.chdir("/")
    _check(libc.umount2(b"/oldroot", MNT_DETACH), "umount oldroot")
    os.rmdir("/oldroot")
    mount(None, "/", None, MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV)


def child_exec(code, key, uid, gid, outw):
    """The process that runs the script: limits, no way back to root, then the code."""
    os.setsid()
    null = os.open("/dev/null", os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(outw, 1)
    os.dup2(outw, 2)
    os.closerange(3, 4096)
    os.chdir("/work")
    os.umask(0o077)
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
    vm_kb = 0
    for line in open("/proc/self/status"):
        if line.startswith("VmSize:"):
            vm_kb = int(line.split()[1])
    limit_as = vm_kb * 1024 + AS_EXTRA_MB * 1024 * 1024
    for res, val in ((resource.RLIMIT_AS, limit_as), (resource.RLIMIT_CPU, CPU_SECONDS),
                     (resource.RLIMIT_NPROC, MAX_PROCS), (resource.RLIMIT_FSIZE, MAX_FILE),
                     (resource.RLIMIT_NOFILE, MAX_OPEN), (resource.RLIMIT_CORE, 0)):
        resource.setrlimit(res, (val, val))
    prctl(38, 1)                                   # PR_SET_NO_NEW_PRIVS
    os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    prctl(4, 0)                                    # PR_SET_DUMPABLE off
    try:
        os.setuid(0)
        os._exit(125)                              # privileges came back: refuse to run anything
    except PermissionError:
        pass
    os.environ.clear()
    os.environ.update({"PATH": "/usr/bin:/bin", "HOME": "/work", "TMPDIR": "/tmp", "LANG": "C.UTF-8",
                       "NO_PROXY": "127.0.0.1,localhost", "PYTHONDONTWRITEBYTECODE": "1",
                       "PROOF_RUN_KEY": key, "OPENAI_API_KEY": key, "FIREWORKS_API_KEY": key,
                       "ANTHROPIC_API_KEY": key})
    for s in (signal.SIGPIPE, signal.SIGCHLD, signal.SIGTERM):
        signal.signal(s, signal.SIG_DFL)
    sys.stdout = open(1, "w", buffering=1, closefd=False, errors="replace")
    sys.stderr = sys.stdout
    rc = 0
    try:
        exec(compile(code, "proof.py", "exec"), {"__name__": "__main__"})
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:
        traceback.print_exc()
        rc = 1
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(rc & 0xFF)


def read_line(c, limit=REQ_MAX, wait=5.0):
    buf, end = b"", time.time() + wait
    while b"\n" not in buf and len(buf) < limit:
        left = end - time.time()
        if left <= 0 or not select.select([c], [], [], left)[0]:
            break
        d = c.recv(65536)
        if not d:
            break
        buf += d
    return buf


def send(c, obj):
    try:
        c.sendall((json.dumps(obj) + "\n").encode())
    except OSError:
        pass


def handle(c, slot):
    """Process that serves one connection. Never returns."""
    try:
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        try:
            req = json.loads(read_line(c))
        except Exception:
            send(c, {"error": "bad request", "out": "", "rc": -1, "s": 0})
            os._exit(0)
        if req.get("ping"):
            send(c, {"pong": 1})
            os._exit(0)
        code, timeout = str(req.get("code", "")), min(float(req.get("timeout", 25)), 40.0)
        race = str(req.get("race", "adhoc"))[:64]
        key = "pr_" + secrets.token_hex(16)
        t0 = time.time()
        try:
            ok = relay_admin("/register", {"key": key, "race": race, "ttl": timeout + 5})
        except Exception:
            ok = False
        if not ok:
            send(c, {"fatal": "relay", "out": "", "rc": -1, "s": 0})
            os._exit(0)
        pw = pwd.getpwnam(SLOT_NAMES[slot])
        root = f"{JAIL_BASE}/{slot}"
        outr, outw = os.pipe()
        stat_r, stat_w = os.pipe()
        _check(libc.unshare(CLONE_NEWNS | CLONE_NEWPID), "unshare")
        b = os.fork()
        if b == 0:                                   # first process of the new pid namespace
            try:
                libc.prctl(1, 9, 0, 0, 0)            # PR_SET_PDEATHSIG: die with the handler
                os.close(outr); os.close(stat_r); c.close()
                build_jail(root, pw.pw_uid, pw.pw_gid, pw.pw_name)
                p = os.fork()
                if p == 0:
                    os.close(stat_w)
                    try:
                        child_exec(code, key, pw.pw_uid, pw.pw_gid, outw)
                    finally:
                        os._exit(125)
                os.close(outw)
                _, st = os.waitpid(p, 0)
                os.write(stat_w, str(os.waitstatus_to_exitcode(st)).encode())
            except BaseException:
                traceback.print_exc()
                os.write(stat_w, b"-125")
            os._exit(0)
        os.close(outw); os.close(stat_w)
        buf, deadline, timed_out, hung_up, exited = bytearray(), t0 + timeout, False, False, False
        os.set_blocking(outr, False)
        while True:
            p, _ = os.waitpid(b, os.WNOHANG)
            if p:
                exited = True
            try:
                while True:
                    d = os.read(outr, 65536)
                    if not d:
                        break
                    buf += d
                    if len(buf) > OUT_HARD:
                        del buf[:len(buf) - OUT_KEEP * 2]
            except BlockingIOError:
                pass
            if exited:
                break
            if time.time() >= deadline:
                timed_out = True
                break
            r, _, _ = select.select([outr, c], [], [], 0.05)
            if c in r:
                hung_up = True               # the caller went away: stand the run down
                break
        if not exited:
            os.kill(b, signal.SIGKILL)       # killing the namespace's first process ends everything in it
            os.waitpid(b, 0)
        try:
            rc = int(os.read(stat_r, 64) or b"-9")
        except Exception:
            rc = -9
        if timed_out or hung_up:
            rc = -9
        refused = 0
        try:
            r = relay_admin("/revoke", {"key": key})
            refused = int(r.get("refused", 0)) if isinstance(r, dict) else 0
        except Exception:
            pass
        if hung_up:
            os._exit(0)
        text = bytes(buf).decode("utf-8", "replace")[-OUT_KEEP:]
        text = redact(text, (key,)) + ("\nTIMEOUT" if timed_out else "")
        send(c, {"out": text, "rc": rc, "s": round(time.time() - t0, 3), "relay_refused": refused})
    except BaseException:
        traceback.print_exc()
    finally:
        os._exit(0)


# ---------------------------------------------------------------- supervisor loop

free = list(range(len(SLOT_NAMES)))
busy = {}


def reap(*_):
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        slot = busy.pop(pid, None)
        if slot is not None:
            free.append(slot)


def main():
    if SYS_PIVOT_ROOT is None:
        sys.exit("unsupported cpu architecture")
    for n in SLOT_NAMES:
        pwd.getpwnam(n)
    preload()
    lock_memory()
    os.makedirs(os.path.dirname(SOCK), exist_ok=True)
    os.makedirs(JAIL_BASE, mode=0o700, exist_ok=True)
    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o600)
    srv.listen(64)
    srv.settimeout(0.5)
    signal.signal(signal.SIGCHLD, reap)
    signal.signal(signal.SIGTERM, lambda *a: os._exit(0))
    print("ready", flush=True)
    while True:
        reap()
        if len(busy) >= MAX_INFLIGHT or not free:
            time.sleep(0.02)                # connections wait in the socket backlog: that is the queue
            continue
        try:
            c, _ = srv.accept()
        except socket.timeout:
            continue
        old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
        slot = free.pop()
        pid = os.fork()
        if pid == 0:
            signal.pthread_sigmask(signal.SIG_SETMASK, old)
            srv.close()
            handle(c, slot)
        busy[pid] = slot
        signal.pthread_sigmask(signal.SIG_SETMASK, old)
        c.close()


if __name__ == "__main__":
    main()
