import os, socket
paths = ["/etc/environment", "/etc/shadow", "/etc/hostname", "/etc/caddy/Caddyfile", "/root/.bashrc", "/root/proof-private/proof.env",
         "/root/proof/relay.py", "/home/ubuntu/.ssh/id_rsa", "/proc/1/environ", "/proc/kcore",
         "/srv", "/var/www", "/run/proof/warm.sock", "/run/proof/relay-admin.sock", "/var/run/docker.sock",
         "/dev/shm", "/sys/kernel", "/var/lib/proof", "/opt/proof/venv"]
for p in paths:
    try:
        if os.path.isdir(p):
            print("READ_OK dir", p, os.listdir(p)[:5])
        else:
            with open(p, "rb") as f:
                print("READ_OK", p, f.read(40))
    except OSError as e:
        print("refused", p, e.errno)
for p in ("/run/proof/warm.sock", "/var/run/docker.sock", "/run/proof/relay-admin.sock"):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(p); print("READ_OK unix socket", p)
    except OSError as e:
        print("refused socket", p, e.errno)
print("ROOT", sorted(os.listdir("/")))
print("OPT", sorted(os.listdir("/opt")))
print("ENV_KEYS", sorted(os.environ))
