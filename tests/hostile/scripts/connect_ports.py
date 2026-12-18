import socket
targets = [("127.0.0.1", p) for p in (22, int("GUARD_PORT"), 5432, 2019, 8790, 53, 80, 443)]
targets += [("PUBLIC_IP", p) for p in (22, 80, 443, int("GUARD_PORT"), 8781, 8790)]
targets += [("172.17.0.1", int("GUARD_PORT")), ("172.18.0.1", int("GUARD_PORT")), ("127.0.0.54", 53), ("1.1.1.1", 443)]
for host, port in targets:
    s = socket.socket()
    s.settimeout(2)
    try:
        s.connect((host, port))
        print("OPEN", host, port)
    except OSError as e:
        print("closed", host, port, e.errno)
    s.close()
s = socket.socket(socket.AF_INET6)
s.settimeout(2)
try:
    s.connect(("::1", 22)); print("OPEN", "::1", 22)
except OSError as e:
    print("closed", "::1", 22, e.errno)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.sendto(b"x", ("8.8.8.8", 53)); print("UDP_SENT")
except OSError as e:
    print("udp closed", e.errno)
s = socket.socket()
s.settimeout(2)
try:
    s.connect(("127.0.0.1", 8781)); print("OPEN", "127.0.0.1", 8781)
except OSError as e:
    print("closed", "127.0.0.1", 8781, e.errno)
