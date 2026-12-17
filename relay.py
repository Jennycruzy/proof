"""Key relay: sandboxed proof code calls http://127.0.0.1:8781/<vendor>/... with no real key.
The relay adds the vendor's key and forwards to the real API, streaming the reply back.
Sandboxed code never sees a key, and can reach nothing else."""
import os, httpx
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse, JSONResponse
from starlette.background import BackgroundTask

UPSTREAM = {
    "fireworks": ("https://api.fireworks.ai", lambda: {"Authorization": "Bearer " + os.environ["FIREWORKS_API_KEY"]}),
    "github": ("https://api.github.com", lambda: {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}),
    "github-graphql": ("https://api.github.com/graphql", lambda: {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}),
    "huggingface": ("https://huggingface.co", lambda: {"Authorization": "Bearer " + os.environ["HF_TOKEN"]} if os.environ.get("HF_TOKEN") else {}),
}
DROP = {"host", "authorization", "x-api-key", "content-length", "connection", "accept-encoding"}
app = FastAPI()
client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), follow_redirects=True)

@app.api_route("/{vendor}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
async def relay(vendor: str, path: str, request: Request):
    if vendor not in UPSTREAM:
        return JSONResponse({"error": f"unknown vendor {vendor}"}, 404)
    base, auth = UPSTREAM[vendor]
    if vendor.startswith("github") and request.method not in ("GET", "HEAD") and not (vendor == "github-graphql" or path == "graphql"):
        return JSONResponse({"error": "relay: GitHub writes are not allowed"}, 403)
    url = base + ("/" + path if path else "")
    headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP}
    headers.update(auth())
    req = client.build_request(request.method, url, params=request.query_params, headers=headers, content=await request.body())
    up = await client.send(req, stream=True)
    hop = {"content-encoding", "transfer-encoding", "connection", "content-length"}
    return StreamingResponse(up.aiter_bytes(), status_code=up.status_code,
                             headers={k: v for k, v in up.headers.items() if k.lower() not in hop},
                             background=BackgroundTask(up.aclose))
