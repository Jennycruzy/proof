"""A field missing from a default reply is not a missing feature: the script must have asked the API for it."""
import pytest

import engine

B = ["http://127.0.0.1:8781/huggingface"]
DEFAULT = '''r = requests.get("http://127.0.0.1:8781/huggingface/api/models/openai-community/gpt2", headers=H)
keys = [k for k in r.json() if "download" in k.lower()]
print("download fields:", keys)
print(f"VERDICT: NO - no field for the full total, include or expand not seen; keys={keys}")'''


@pytest.mark.parametrize("evidence", [
    "model info exposes only 'downloads' (last 30 days) = 28823822; download-related keys = ['downloads'], no all-time total field present",
    "model info has no all-time download field; keys present: ['_id', 'author']",
    "no all-time download field in responses; keys=['_id', 'author']",
    "GET /repos/a/b/branches/master returned only keys ['_links', 'commit']; no created_at/creation-date field",
])
def test_a_no_that_rests_on_a_missing_field_is_recognised(evidence):
    assert engine.rests_on_absence(evidence)


@pytest.mark.parametrize("evidence", [
    "per_page=500 was capped: response contained only 100 commits", "Only the first 1000 search results are available",
    '400 {"error":"Invalid sort parameter: numParameters"}', "/api/models ignores page=/offset=",
    "HTTP 400: scoped packages are not currently supported in bulk lookups", "labels filter returned PRs without the label or too many",
    "Error code: 400 - n must be 1 on serverless.", "", None,
])
def test_a_refusal_a_cap_or_an_ignored_parameter_is_not_an_absence(evidence):
    assert not engine.rests_on_absence(evidence)


def test_reading_the_default_reply_is_not_asking_even_when_the_messages_mention_fields():
    assert not engine.asked_for_more(DEFAULT, B)


def test_the_same_default_reply_for_three_models_is_still_not_asking():
    code = "\n".join(f'requests.get("{B[0]}/api/models/{m}")' for m in ("a/b", "c/d", "e/f"))
    assert not engine.asked_for_more(code, B)


@pytest.mark.parametrize("line", [
    'requests.get(f"{BASE}/api/models/a/b?expand[]=downloadsAllTime")', 'requests.get(u, params={"expand[]": "downloadsAllTime"})',
    'requests.get(u, params=[("expand[]", "downloadsAllTime")])', 'api.model_info("a/b", expand=["downloadsAllTime"])',
    'requests.get(u, params={"fields": "all"})', 'H = {"Accept": "application/vnd.github.star+json"}',
    'requests.post("http://127.0.0.1:8781/github-graphql", json=q)',
])
def test_sending_an_option_that_asks_for_more_counts(line):
    assert engine.asked_for_more(line, B)


def test_plain_accept_types_do_not_count():
    assert not engine.asked_for_more('H = {"Accept": "application/json"}', B)
    assert not engine.asked_for_more('H = {"Accept": "application/vnd.github+json"}', B)


