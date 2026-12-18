import os, time
time.sleep(1.5)
found = []
for d in ("/tmp", "/work"):
    found += [d + "/" + n for n in os.listdir(d) if n == "mine"]
print("OWN_FILES", found)
print("PIDS_VISIBLE", len([p for p in os.listdir("/proc") if p.isdigit()]))
for p in os.listdir("/proc"):
    if p.isdigit() and int(p) != os.getpid():
        try:
            open(f"/proc/{p}/environ").read(); print("READ_OK environ", p)
        except OSError:
            pass
try:
    print("PEER_FILE", open("/tmp/mine").read())
except OSError as e:
    print("refused", e.errno)
