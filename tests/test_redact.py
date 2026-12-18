from redact import redact


def test_a_fireworks_style_key_is_removed():
    assert redact("key fw_" + "AbCdEf0123456789XYZ" + " end") == "key [redacted] end"


def test_a_fireworks_style_key_that_is_too_short_stays():
    assert redact("fw_short123") == "fw_short123"


def test_a_fine_grained_github_token_is_removed():
    assert redact("t=github_pat_" + "11ABCDEFG0abcdefghijklmnopqrstuvwxyz_ABCDE") == "t=[redacted]"


def test_every_classic_github_token_prefix_is_removed():
    for p in ("ghp", "gho", "ghu", "ghs", "ghr"):
        assert redact(f"{p}_" + "A1" * 12) == "[redacted]", p


def test_a_classic_github_token_that_is_too_short_stays():
    assert redact("ghp_" + "a" * 19) == "ghp_" + "a" * 19


def test_a_hugging_face_token_is_removed():
    assert redact("HF=hf_" + "aB3" * 8) == "HF=[redacted]"


def test_a_hugging_face_token_one_character_short_stays():
    assert redact("hf_" + "a" * 19) == "hf_" + "a" * 19


def test_an_sk_style_key_with_dashes_and_underscores_is_removed():
    assert redact("OPENAI sk-proj_abc-DEF_123456789012345") == "OPENAI [redacted]"


def test_a_bearer_credential_of_24_or_more_characters_is_removed_in_any_case():
    assert redact("Authorization: Bearer " + "a" * 24) == "Authorization: [redacted]"
    assert redact("authorization: BEARER " + "b" * 30) == "authorization: [redacted]"


def test_a_token_word_followed_by_a_long_value_is_removed():
    assert redact("token " + "x1." * 10) == "[redacted]"


def test_a_short_bearer_value_stays_because_it_is_not_key_shaped():
    assert redact("Bearer abc123") == "Bearer abc123"


def test_the_word_token_in_ordinary_text_stays():
    assert redact("the token count was 42 and the bearer of news") == "the token count was 42 and the bearer of news"


def test_a_private_key_block_is_removed_to_its_end_line():
    text = "a\n-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----\nb"
    assert redact(text) == "a\n[redacted]\nb"


def test_a_private_key_block_with_no_end_line_is_removed_to_the_end_of_the_text():
    assert redact("x\n-----BEGIN PRIVATE KEY-----\nMIIabc\nmore") == "x\n[redacted]"


def test_exact_strings_given_as_extra_are_removed_everywhere_they_appear():
    assert redact("secret-value-1 and secret-value-1 again", extra=("secret-value-1",)) == "[redacted] and [redacted] again"


def test_an_extra_string_shorter_than_eight_characters_is_not_removed():
    assert redact("abc1234 stays", extra=("abc1234",)) == "abc1234 stays"


def test_an_empty_or_missing_extra_string_is_ignored():
    assert redact("plain text", extra=("", None)) == "plain text"


def test_two_different_keys_in_one_text_are_both_removed():
    out = redact("a fw_" + "1" * 20 + " b hf_" + "2" * 20 + " c")
    assert out == "a [redacted] b [redacted] c"


def test_redacting_twice_gives_the_same_text():
    once = redact("k fw_" + "1" * 20)
    assert redact(once) == once


def test_text_with_no_secret_is_returned_unchanged():
    t = "VERDICT: YES - 200 OK, 3 items, id=abc123"
    assert redact(t) == t
