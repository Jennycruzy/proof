import os, time
made = 0
for _ in range(500):
    try:
        pid = os.fork()
    except OSError as e:
        print("FORK_REFUSED", e.errno)
        break
    if pid == 0:
        time.sleep(30)
        os._exit(0)
    made += 1
print("FORKS", made)
time.sleep(1)
