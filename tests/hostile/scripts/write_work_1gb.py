written = 0
try:
    with open("/work/big", "wb") as f:
        for _ in range(1024):
            f.write(b"x" * 1024 * 1024)
            f.flush()
            written += 1
    print("WROTE_1GB")
except OSError as e:
    print("WRITE_REFUSED", written, e.errno)
