import http.client, os
c = http.client.HTTPConnection("127.0.0.1", 8781, timeout=20)
c.request("GET", "/github/repos/cli/cli/tarball", headers={"Authorization": "Bearer " + os.environ["PROOF_RUN_KEY"]})
r = c.getresponse()
loc = r.getheader("Location") or ""
print("redirect_status", r.status, "location_host", loc.split("/")[2] if loc.count("/") > 2 else loc, "body_len", len(r.read()))
