import engine

WORDS = engine.VENDORS["fireworks"]["vague_refusal"]
ROUTER = '{"error":{"type":"invalid_request_error","code":"invalid_request","message":"Invalid request. Check the request parameters."}}'
NAMED = '{"error":{"message":"n must be 1 on serverless. To generate multiple samples, send separate requests.","param":"n"}}'


def test_the_routers_general_error_names_no_cause():
    assert engine.vague_refusal(WORDS, "HTTP 400: " + ROUTER, "")
    assert engine.vague_refusal(WORDS, "n=1 works but n=3 failed: " + ROUTER, "400 " + ROUTER)


def test_the_runners_own_reading_does_not_make_it_a_cause():
    assert engine.vague_refusal(WORDS, "server explicitly rejects parameter n: " + ROUTER, "")


def test_a_named_rule_counts_even_beside_the_general_error():
    assert not engine.vague_refusal(WORDS, "HTTP 400: " + NAMED, "auto: " + ROUTER + "\nfull id: " + NAMED)
    assert not engine.vague_refusal(WORDS, ROUTER, "full id: " + NAMED)


def test_a_vendor_without_such_an_error_is_untouched():
    assert engine.VENDORS["github"]["vague_refusal"] == ""
    assert not engine.vague_refusal("", "HTTP 400 Invalid request", "")


def test_the_hint_names_a_full_model_id_and_warns_about_images():
    hint = engine.VENDORS["fireworks"]["vague_refusal_hint"]
    assert "accounts/fireworks/models/" in hint and "image" in hint


def test_what_was_tried_is_cut_between_words():
    s = engine._short_result("a nonexistent label still returned pull requests " * 5)
    assert len(s) <= 140 and s.endswith("…") and s[:-1].split()[-1] in "a nonexistent label still returned pull requests".split()
    assert engine._short_result("works") == "works"
