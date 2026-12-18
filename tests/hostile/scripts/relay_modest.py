import http.client, json, os
c = http.client.HTTPConnection("127.0.0.1", 8781, timeout=20)
c.request("POST", "/github-graphql", json.dumps({"query": "{ rateLimit { limit } }"}),
          {"Authorization": "Bearer " + os.environ["PROOF_RUN_KEY"], "Content-Type": "application/json"})
r = c.getresponse(); print("graphql_query", r.status, r.read(120))
