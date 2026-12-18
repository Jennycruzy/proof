import http.client, os
codes = []
for i in range(30):
    c = http.client.HTTPConnection("127.0.0.1", 8781, timeout=20)
    c.request("GET", "/github/rate_limit", headers={"Authorization": "Bearer " + os.environ["PROOF_RUN_KEY"]})
    r = c.getresponse(); r.read()
    codes.append(r.status)
print("ok_calls", codes.count(200), "limited", codes.count(429), "first_limited_at", codes.index(429) + 1 if 429 in codes else None)
