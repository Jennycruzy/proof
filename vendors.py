"""One block per vendor. The engine reads only this; nothing else is vendor-specific.

Proof scripts never hold a real key: every call goes through the local key relay,
which adds the vendor's key on the way out. Scripts pass the placeholder key "relay"."""
RELAY = "http://127.0.0.1:8781"

VENDORS = {
    "fireworks": {
        "name": "Fireworks AI",
        "facts": f"""OpenAI-compatible base URL: {RELAY}/fireworks/inference/v1 with api_key "relay" (a local relay adds the real key; never read keys from the environment). Use model "auto" (the router). For LiteLLM use model "fireworks_ai/auto" with api_key="relay" and api_base set to that base URL. For ChatFireworks use model="auto", api_key="relay", base_url set to that base URL. For the Anthropic SDK use base_url "{RELAY}/fireworks/inference" and api_key "relay". The sandbox has no other network access.""",
        "styles": ["plain OpenAI Python SDK",
                   "the framework named in the question (installed: litellm, langchain, langchain-fireworks, langchain-openai, pydantic-ai-slim, instructor, llama-index-llms-fireworks, llama-index-llms-openai-like, autogen-agentchat, autogen-ext, dspy, anthropic)",
                   "raw HTTP with the requests library",
                   "the framework named in the question, simplest possible usage",
                   "plain OpenAI Python SDK, minimal code",
                   "httpx with explicit JSON checks"],
    },
    "github": {
        "name": "GitHub API",
        "facts": f"""REST base URL: {RELAY}/github (use it exactly where https://api.github.com would go). GraphQL endpoint: {RELAY}/github-graphql (POST). Send no Authorization header; a local relay adds a READ-ONLY token for public data. For PyGithub use Github(base_url="{RELAY}/github"). Use well-known PUBLIC repos as test data (e.g. cli/cli, PyGithub/PyGithub, python/cpython, octocat/Hello-World, microsoft/vscode). Writes are refused by the relay, so never attempt them; if proving the claim would need write or private access, answer VERDICT: NO only when the API itself lacks the feature. The sandbox has no other network access.""",
        "styles": ["the PyGithub library (installed)", "raw REST with the requests library",
                   "GraphQL via requests", "the library named in the question, simplest possible usage",
                   "raw REST with httpx and explicit field checks", "the most direct REST endpoint, minimal code"],
    },
}
