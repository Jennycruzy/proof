import pytest

import vendorfiles

R = "http://127.0.0.1:8781"
V = vendorfiles.load()


def mine(code, vendor):
    return vendorfiles.your_version(code, V, vendor)


@pytest.mark.parametrize("ran, want", [
    (f'base_url="{R}/fireworks/inference/v1"', 'base_url="https://api.fireworks.ai/inference/v1"'),
    (f"base_url='{R}/fireworks/inference'", "base_url='https://api.fireworks.ai/inference'"),
    ('base_url="{relay}/fireworks/inference/v1"', 'base_url="https://api.fireworks.ai/inference/v1"'),
    (f'u = "{R}/fireworks/inference/v1/chat/completions"', 'u = "https://api.fireworks.ai/inference/v1/chat/completions"'),
    ('http://localhost:8781/fireworks/inference/v1', 'https://api.fireworks.ai/inference/v1'),
])
def test_fireworks_addresses_go_back_to_the_real_one(ran, want):
    assert mine(ran, "fireworks") == want


def test_fireworks_keys_become_the_usual_variable():
    ran = 'k1 = os.environ["PROOF_RUN_KEY"]\nk2 = os.getenv("PROOF_RUN_KEY")\nk3 = os.environ.get(\'PROOF_RUN_KEY\')\n'
    out = mine(ran, "fireworks")
    assert 'os.environ["FIREWORKS_API_KEY"]' in out and 'os.getenv("FIREWORKS_API_KEY")' in out
    assert "os.environ.get('FIREWORKS_API_KEY')" in out and "PROOF_RUN_KEY" not in out


def test_github_rest_and_graphql_do_not_trip_over_each_other():
    ran = f'a="{R}/github/repos/cli/cli"\nb="{R}/github-graphql"\nc="{{relay}}/github"\nt=os.environ["PROOF_RUN_KEY"]'
    out = mine(ran, "github")
    assert 'a="https://api.github.com/repos/cli/cli"' in out
    assert 'b="https://api.github.com/graphql"' in out
    assert 'c="https://api.github.com"' in out
    assert 'os.environ["GITHUB_TOKEN"]' in out and "127.0.0.1" not in out and "PROOF_RUN_KEY" not in out


def test_hugging_face_addresses_and_token():
    ran = f'HfApi(endpoint="{R}/huggingface", token=os.getenv("PROOF_RUN_KEY"))\nget("{R}/huggingface/api/models/gpt2")'
    out = mine(ran, "huggingface")
    assert 'endpoint="https://huggingface.co"' in out and 'get("https://huggingface.co/api/models/gpt2")' in out
    assert 'os.getenv("HF_TOKEN")' in out and "127.0.0.1" not in out and "PROOF_RUN_KEY" not in out


@pytest.mark.parametrize("vendor", ["fireworks", "github", "huggingface"])
def test_code_with_nothing_to_map_is_unchanged(vendor):
    code = 'import requests\nprint(requests.get("https://example.com/x").status_code)\nprint("github-graphql")\n'
    assert mine(code, vendor) == code
    assert mine("", vendor) == "" and mine(None, vendor) == ""


def test_a_longer_route_name_is_not_cut_short():
    assert mine(f"{R}/githubx/y", "github") == f"{R}/githubx/y"


def test_public_base_defaults_to_base_and_must_be_https(tmp_path):
    t = ("id='z'\nname='Z'\nfacts='f'\nstyles=['s']\n[[relay]]\nbase='https://api.z.example'\n[[relay.allow]]\n"
         "methods=['GET']\npath='^a$'\n")
    assert vendorfiles.parse(t)["relay"][0]["public_base"] == "https://api.z.example"
    with pytest.raises(vendorfiles.VendorFileError):
        vendorfiles.parse(t.replace("base='https://api.z.example'", "base='https://api.z.example'\npublic_base='http://x'"))


# ---- through the app (fixtures come from test_app)
from test_app import FakeRace, client, fresh, ask, settle  # noqa: E402,F401


async def test_a_stored_proof_and_its_verdict_event_carry_the_copy_ready_code(fresh):
    FakeRace.final = {**FakeRace.final, "code": f'c = OpenAI(base_url="{R}/fireworks/inference/v1", api_key=os.environ["PROOF_RUN_KEY"])'}
    async with client() as c:
        rid = (await ask(c, "Can I stream with the OpenAI SDK?")).json()["id"]
        await settle()
        p = (await c.get(f"/api/proof/{rid}")).json()
    want = 'c = OpenAI(base_url="https://api.fireworks.ai/inference/v1", api_key=os.environ["FIREWORKS_API_KEY"])'
    assert p["code"].count("127.0.0.1") == 1 and p["code_public"] == want
    assert p["events"][-1]["code_public"] == want
