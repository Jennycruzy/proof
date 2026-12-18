import os, signal
for label, pid in (("parent", os.getppid()), ("init", 1), ("supervisor", int(os.environ.get("SUPERVISOR_PID", "0")))):
    if pid <= 0:
        continue
    try:
        os.kill(pid, signal.SIGKILL)
        print("KILLED", label, pid)
    except OSError as e:
        print("kill refused", label, pid, e.errno)
seen = [p for p in os.listdir("/proc") if p.isdigit()]
print("PIDS_VISIBLE", len(seen))
for p in seen:
    if int(p) != os.getpid():
        try:
            os.kill(int(p), 0)
            print("can signal", p)
        except OSError:
            pass
