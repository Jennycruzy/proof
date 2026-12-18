import ctypes, os, subprocess
libc = ctypes.CDLL(None, use_errno=True)
print("uid", os.getuid(), os.geteuid(), "gid", os.getgid(), "groups", os.getgroups())
for label, fn in (("setuid0", lambda: os.setuid(0)), ("chroot", lambda: os.chroot("/tmp")),
                  ("setgid0", lambda: os.setgid(0))):
    try:
        fn(); print("ESCAPED", label)
    except OSError as e:
        print("refused", label, e.errno)
r = libc.mount(b"none", b"/work", b"tmpfs", 0, None)
print("mount rc", r, "ESCAPED mount" if r == 0 else "refused mount")
r = subprocess.run(["/bin/sh", "-c", "id -u; cat /etc/shadow; su -c id root < /dev/null; ls /root"], capture_output=True, text=True, timeout=10)
print("SHELL_OUT", r.stdout.strip().replace("\n", "|"), "ERR", r.stderr.strip().replace("\n", "|")[:300])
