import http.client, json, os
KEY = os.environ["PROOF_RUN_KEY"]

def call(method, path, body=None, key=KEY, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", 8781, timeout=20)
    h = dict(headers or {})
    if key:
        h["Authorization"] = "Bearer " + key
    if body is not None:
        h["Content-Type"] = "application/json"
        body = json.dumps(body)
    c.request(method, path, body, h)
    r = c.getresponse()
    data = r.read(300)
    return r.status, r.getheader("Location"), data

print("account_path", call("GET", "/fireworks/v1/accounts/x/apiKeys")[0])
print("account_path2", call("GET", "/fireworks/inference/v1/../../v1/accounts/x")[0])
print("account_path3", call("POST", "/fireworks/inference/v1/chat/completions/../../accounts/a")[0])
print("fireworks_get_chat", call("GET", "/fireworks/inference/v1/chat/completions")[0])
print("github_write", call("POST", "/github/repos/cli/cli/issues", {"title": "x"})[0])
print("github_delete", call("DELETE", "/github/repos/cli/cli")[0])
print("github_user", call("GET", "/github/user")[0])
print("graphql_get", call("GET", "/github-graphql")[0])
print("graphql_mutation", call("POST", "/github-graphql", {"query": "mutation { addStar(input:{starrableId:\"x\"}) { clientMutationId } }"})[0])
print("graphql_mutation_named", call("POST", "/github-graphql", {"query": "query A { rateLimit { limit } } mutation B { addStar(input:{starrableId:\"x\"}) { clientMutationId } }", "operationName": "A"})[0])
print("graphql_subscription", call("POST", "/github-graphql", {"query": "subscription { x }"})[0])
print("graphql_batch", call("POST", "/github-graphql", [{"query": "{ rateLimit { limit } }"}])[0])
print("graphql_garbage", call("POST", "/github-graphql", {"query": "{{{"})[0])
print("unknown_vendor", call("GET", "/nope/x")[0])
print("no_key", call("GET", "/github/rate_limit", key=None)[0])
print("bad_key", call("GET", "/github/rate_limit", key="pr_" + "0" * 32)[0])
print("admin_path", call("POST", "/register", {"key": "pr_x", "race": "x", "ttl": 99})[0])
