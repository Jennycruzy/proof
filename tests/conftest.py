import os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Tests bring their own settings: whatever keys the shell has exported must never reach them.
_tmp = tempfile.mkdtemp(prefix="proof-test-")
os.environ["FIREWORKS_API_KEY"] = "test-fireworks"
os.environ["GITHUB_TOKEN"] = "test-github"
os.environ["HF_TOKEN"] = "test-hf"
os.environ["PROOF_RELAY_STATE"] = os.path.join(_tmp, "relay-daily.json")
os.environ["PROOF_DB"] = os.path.join(_tmp, "proof.db")
os.environ["PROOF_STATE_DIR"] = _tmp
os.environ["PROOF_LOG_DIR"] = os.path.join(_tmp, "logs")
os.environ["PROOF_TRUSTED_PROXY"] = "127.0.0.1"
for _k in ("PROOF_DAILY_RACES", "PROOF_PER_IP_HOUR", "PROOF_MAX_WAITING", "PROOF_MAX_LIVE", "PROOF_STATS"):
    os.environ.pop(_k, None)
