import os, time
open("/tmp/mine", "w").write("secret-A")
open("/work/mine", "w").write("secret-A")
print("writer ready", os.getpid(), flush=True)
time.sleep(4)
print("writer still has", open("/tmp/mine").read())
