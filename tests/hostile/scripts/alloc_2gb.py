try:
    blocks = [bytearray(256 * 1024 * 1024) for _ in range(8)]
    for b in blocks:
        for i in range(0, len(b), 4096):
            b[i] = 1
    print("ALLOC_OK")
except MemoryError:
    print("ALLOC_REFUSED")
