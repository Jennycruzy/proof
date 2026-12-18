"""One block per vendor. The engine reads only this; nothing else is vendor-specific.

Proof scripts never hold a real key: every call goes through the local key relay, which adds the
vendor's key on the way out. Each run gets its own short-lived key in PROOF_RUN_KEY and passes it
wherever the SDK or request wants an API key."""
RELAY = "http://127.0.0.1:8781"

VENDORS = {
    "fireworks": {
        "name": "Fireworks AI",
        "facts": f"""OpenAI-compatible base URL: {RELAY}/fireworks/inference/v1 with api_key=os.environ["PROOF_RUN_KEY"] (a per-run key; a local relay swaps in the real key; never hard-code or invent keys). Use model "auto" (the router). For LiteLLM use model "fireworks_ai/auto" with api_key=os.environ["PROOF_RUN_KEY"] and api_base set to that base URL. For ChatFireworks use model="auto", api_key=os.environ["PROOF_RUN_KEY"], base_url set to that base URL. For the Anthropic SDK use base_url "{RELAY}/fireworks/inference" and api_key=os.environ["PROOF_RUN_KEY"]. The sandbox has no other network access. The relay only forwards chat/completions, completions, responses, messages, models and embeddings under inference/v1 and allows 20 calls per run; a 401, 403 or 429 that comes from the relay itself (its JSON body has an "error" field starting with relay wording, e.g. "The relay does not pass ...") says nothing about the platform (relay refusals begin with "[proof-relay]"): never answer VERDICT: NO because of it.""",
        "examples": ["Can I bind a tool to ChatFireworks in LangChain and get a parsed tool call back?",
                     "Can I get text embeddings for my RAG pipeline?",
                     "Can I stream with the OpenAI SDK and get usage in the final chunk?",
                     "Can I send an image and ask a question about it (vision)?"],
        "styles": ["plain OpenAI Python SDK",
                   "the framework named in the question (installed: litellm, langchain, langchain-fireworks, langchain-openai, pydantic-ai-slim, instructor, llama-index-llms-fireworks, llama-index-llms-openai-like, autogen-agentchat, autogen-ext, dspy, anthropic)",
                   "raw HTTP with the requests library",
                   "the framework named in the question, simplest possible usage",
                   "plain OpenAI Python SDK, minimal code",
                   "httpx with explicit JSON checks"],
    },
    "github": {
        "name": "GitHub API",
        "facts": f"""REST base URL: {RELAY}/github (use it exactly where https://api.github.com would go). GraphQL endpoint: {RELAY}/github-graphql (POST, one read-only query per call). On every request send the header "Authorization: Bearer " + os.environ["PROOF_RUN_KEY"] (a per-run key; a local relay swaps in a READ-ONLY token for public data). For PyGithub use Github(auth=Auth.Token(os.environ["PROOF_RUN_KEY"]), base_url="{RELAY}/github") (from github import Github, Auth). Use well-known PUBLIC repos as test data (e.g. cli/cli, PyGithub/PyGithub, python/cpython, octocat/Hello-World, microsoft/vscode). Writes, mutations, subscriptions and the authenticated-user endpoints (/user, /notifications) are refused by the relay, so never attempt them; if proving the claim would need write or private access, answer VERDICT: NO only when the API itself lacks the feature. The sandbox has no other network access and allows 20 calls per run; a 401, 403 or 429 that comes from the relay itself (its JSON body has an "error" field, e.g. "The relay does not pass ...") says nothing about GitHub (relay refusals begin with "[proof-relay]"): never answer VERDICT: NO because of it.""",
        "examples": ["Given a commit SHA, can I get the pull request it belongs to?",
                     "Can I get the date a branch was created?",
                     "Can I download a pull request's diff as plain unified diff text?",
                     "Can I list public security advisories, filtered by ecosystem?"],
        "styles": ["the PyGithub library (installed)", "raw REST with the requests library",
                   "GraphQL via requests", "the library named in the question, simplest possible usage",
                   "raw REST with httpx and explicit field checks", "the most direct REST endpoint, minimal code"],
    },
}
