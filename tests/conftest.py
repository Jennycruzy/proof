import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("FIREWORKS_API_KEY", "test-fireworks")
os.environ.setdefault("GITHUB_TOKEN", "test-github")
os.environ.setdefault("PROOF_RELAY_STATE", "/tmp/proof-test-relay-state.json")
