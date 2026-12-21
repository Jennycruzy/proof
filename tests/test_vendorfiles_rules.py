import textwrap

import pytest

import vendorfiles
from vendorfiles import VendorFileError

R = "http://127.0.0.1:8781"
V = vendorfiles.load()


def toml(**over):
    """A small valid vendor file as text; keyword arguments replace top-level lines."""
    fields = {"id": "'acme'", "name": "'Acme'", "facts": "'Call {relay}/acme/x with the key.'", "styles": "['a', 'b']"}
    fields.update(over)
    head = "\n".join(f"{k} = {v}" for k, v in fields.items() if v is not None)
    return head + textwrap.dedent("""

        [[relay]]
        base = 'https://api.acme.example'

        [[relay.allow]]
        methods = ['get', 'head']
        path = '^x$'
    """)


def mine(code, vendor, vendors=V):
    return vendorfiles.your_version(code, vendors, vendor)


# ---- reading one file

def test_the_id_falls_back_to_the_file_name():
    assert vendorfiles.parse(toml(id=None), "from-file")["id"] == "from-file"


def test_an_id_must_start_with_a_lowercase_letter_and_stay_short():
    for bad in ("'Acme'", "'1acme'", "'ac me'", "'" + "a" * 32 + "'"):
        with pytest.raises(VendorFileError):
            vendorfiles.parse(toml(id=bad))


def test_an_id_of_31_characters_is_fine():
    assert vendorfiles.parse(toml(id="'" + "a" * 31 + "'"))["id"] == "a" * 31


def test_a_missing_name_facts_or_styles_is_an_error_naming_the_vendor():
    for field in ("name", "facts", "styles"):
        with pytest.raises(VendorFileError, match=f'"{field}" is missing'):
            vendorfiles.parse(toml(**{field: None}))


def test_an_empty_styles_list_is_an_error():
    with pytest.raises(VendorFileError):
        vendorfiles.parse(toml(styles="[]"))


def test_the_relay_address_is_put_into_the_facts_and_the_facts_are_trimmed():
    v = vendorfiles.parse(toml(facts="'  see {relay}/acme  '"), relay="http://127.0.0.1:9999")
    assert v["facts"] == "see http://127.0.0.1:9999/acme"


def test_a_file_is_not_listed_unless_it_says_so():
    assert vendorfiles.parse(toml())["listed"] is False
    assert vendorfiles.parse(toml(listed="true"))["listed"] is True


def test_issue_terms_default_to_the_lowercase_name():
    assert vendorfiles.parse(toml(name="'Acme Cloud'"))["issue_terms"] == ["acme cloud"]
    assert vendorfiles.parse(toml(issue_terms="['x']"))["issue_terms"] == ["x"]


def test_examples_and_repositories_default_to_empty_lists():
    v = vendorfiles.parse(toml())
    assert v["examples"] == [] and v["issue_repos"] == [] and v["issue_own_repos"] == []


def test_a_repository_name_must_be_owner_slash_name_and_a_wildcard_is_allowed_in_the_name():
    ok = vendorfiles.parse(toml(issue_own_repos="['octokit/*.js', 'a/*']"))
    assert ok["issue_own_repos"] == ["octokit/*.js", "a/*"]
    for bad in ("'just-a-name'", "'a/b/c'", "'a b/c'", "'/x'"):
        with pytest.raises(VendorFileError, match="bad repository name"):
            vendorfiles.parse(toml(issue_repos=f"[{bad}]"))


def test_the_route_defaults_to_the_id_and_must_be_a_plain_name():
    assert vendorfiles.parse(toml())["relay"][0]["route"] == "acme"
    with pytest.raises(VendorFileError, match="bad route"):
        vendorfiles.parse(toml().replace("[[relay]]", "[[relay]]\nroute = 'A/B'"))


def test_addresses_lose_their_trailing_slash():
    t = toml().replace("base = 'https://api.acme.example'", "base = 'https://api.acme.example/'\npublic_base = 'https://docs.acme.example/'")
    d = vendorfiles.parse(t)["relay"][0]
    assert d["base"] == "https://api.acme.example" and d["public_base"] == "https://docs.acme.example"


def test_methods_are_upper_cased_into_a_set():
    assert vendorfiles.parse(toml())["relay"][0]["allow"][0][0] == {"GET", "HEAD"}


def test_the_graphql_flag_and_key_variable_default_to_off_and_empty():
    d = vendorfiles.parse(toml())["relay"][0]
    assert d["graphql"] is False and d["key_env"] == ""


def test_a_door_with_no_allowed_call_is_an_error():
    with pytest.raises(VendorFileError, match="allow"):
        vendorfiles.parse("id='a'\nname='A'\nfacts='f'\nstyles=['s']\n[[relay]]\nbase='https://a.example'\n")


def test_an_allowed_call_needs_methods_and_a_path():
    broken = toml().replace("methods = ['get', 'head']\n", "")
    with pytest.raises(VendorFileError, match="methods"):
        vendorfiles.parse(broken)


# ---- reading the folder

def test_a_folder_is_read_in_file_name_order_and_other_files_are_ignored(tmp_path):
    (tmp_path / "b.toml").write_text(toml(id="'b'", name="'B'").replace("/acme/", "/b/"))
    (tmp_path / "a.toml").write_text(toml(id="'a'", name="'A'"))
    (tmp_path / "notes.txt").write_text("not a vendor")
    assert list(vendorfiles.load(tmp_path)) == ["a", "b"]


def test_a_syntax_error_names_the_file(tmp_path):
    (tmp_path / "oops.toml").write_text("id = = 'x'")
    with pytest.raises(VendorFileError, match="oops.toml"):
        vendorfiles.load(tmp_path)


def test_two_files_with_the_same_id_are_refused(tmp_path):
    (tmp_path / "one.toml").write_text(toml())
    (tmp_path / "two.toml").write_text(toml())
    with pytest.raises(VendorFileError, match="used twice"):
        vendorfiles.load(tmp_path)


def test_routes_map_each_route_to_its_base_key_rules_and_graphql_flag(tmp_path):
    (tmp_path / "a.toml").write_text(toml().replace("[[relay]]", "[[relay]]\nkey_env = 'ACME_KEY'\ngraphql = true"))
    base, key, rules, gql = vendorfiles.routes(vendorfiles.load(tmp_path))["acme"]
    assert (base, key, gql) == ("https://api.acme.example", "ACME_KEY", True) and rules[0][1].match("x")


def test_listed_keeps_only_the_switched_on_apis(tmp_path):
    (tmp_path / "a.toml").write_text(toml(listed="true"))
    (tmp_path / "b.toml").write_text(toml(id="'b'", listed="false").replace("/acme/", "/b/"))
    assert list(vendorfiles.listed(vendorfiles.load(tmp_path))) == ["acme"]


# ---- the files that ship

def test_every_shipped_file_names_its_credential_unless_the_api_needs_none():
    for vid, v in V.items():
        for d in v["relay"]:
            assert bool(d["key_env"]) == (vid not in ("npm", "pypi")) and d["base"].startswith("https://") and d["public_base"] == d["base"], vid


def test_every_listed_api_ships_examples_and_enough_styles_for_six_runners():
    for vid, v in vendorfiles.listed(V).items():
        assert len(v["examples"]) >= 2 and len(v["styles"]) >= 4, vid


def test_the_github_graphql_door_takes_only_a_post_to_its_root():
    base, key, rules, gql = vendorfiles.routes(V)["github-graphql"]
    assert gql is True and len(rules) == 1 and rules[0][0] == {"POST"} and rules[0][1].pattern == "^$"


def test_the_fireworks_door_allows_no_get_on_a_chat_path_and_no_post_on_models():
    rules = vendorfiles.routes(V)["fireworks"][2]
    posts = [rx for m, rx in rules if m == {"POST"}]
    gets = [rx for m, rx in rules if m == {"GET"}]
    assert any(rx.match("inference/v1/chat/completions") for rx in posts) and not any(rx.match("inference/v1/chat/completions") for rx in gets)
    assert not any(rx.match("inference/v1/models") for rx in posts)


# ---- the code as a visitor would copy it

def test_the_url_forms_with_localhost_and_the_placeholder_are_both_mapped():
    assert mine("http://localhost:8781/github/repos/x", "github") == "https://api.github.com/repos/x"
    assert mine("{relay}/github/repos/x", "github") == "https://api.github.com/repos/x"


def test_a_name_that_continues_after_the_route_with_a_dash_or_letter_is_not_touched():
    assert mine(f"{R}/fireworks-x/y", "fireworks") == f"{R}/fireworks-x/y"
    assert mine(f"{R}/fireworks_x/y", "fireworks") == f"{R}/fireworks_x/y"


def test_the_path_after_the_route_is_kept_exactly():
    assert mine(f'"{R}/github/repos/cli/cli/pulls?state=all"', "github") == '"https://api.github.com/repos/cli/cli/pulls?state=all"'


def test_a_default_value_in_a_key_lookup_is_kept():
    assert mine('os.environ.get("PROOF_RUN_KEY", "")', "github") == 'os.environ.get("GITHUB_TOKEN", "")'


def test_a_key_lookup_with_spaces_inside_the_brackets_is_mapped():
    assert mine('os.environ [ "PROOF_RUN_KEY" ]', "fireworks") == 'os.environ [ "FIREWORKS_API_KEY" ]'


def test_the_bare_key_name_in_a_string_or_f_string_is_mapped():
    assert mine('h = f"Bearer {PROOF_RUN_KEY}"', "huggingface") == 'h = f"Bearer {HF_TOKEN}"'


def test_a_longer_name_that_contains_the_key_name_is_left_alone():
    assert mine("MY_PROOF_RUN_KEY_2 = 1", "github") == "MY_PROOF_RUN_KEY_2 = 1"


def test_the_key_goes_back_to_the_variable_of_the_vendor_the_proof_is_about():
    code = 'k = os.environ["PROOF_RUN_KEY"]'
    assert [mine(code, v) for v in ("fireworks", "github", "huggingface")] == [
        'k = os.environ["FIREWORKS_API_KEY"]', 'k = os.environ["GITHUB_TOKEN"]', 'k = os.environ["HF_TOKEN"]']


def test_an_address_of_another_api_is_still_mapped_back_in_a_proof_about_this_one():
    out = mine(f'a="{R}/fireworks/inference/v1"\nb="{R}/github/zen"', "fireworks")
    assert 'a="https://api.fireworks.ai/inference/v1"' in out and 'b="https://api.github.com/zen"' in out


def test_an_unknown_vendor_id_maps_addresses_but_leaves_the_key_alone():
    out = mine(f'u="{R}/github/zen"; k=os.environ["PROOF_RUN_KEY"]', "nobody")
    assert "https://api.github.com/zen" in out and 'os.environ["PROOF_RUN_KEY"]' in out


def test_an_api_with_no_credential_variable_sends_no_key_in_copied_code(tmp_path):
    (tmp_path / "a.toml").write_text(toml())
    vs = vendorfiles.load(tmp_path)
    assert mine('k=os.environ["PROOF_RUN_KEY"]', "acme", vs) == 'k=""'


def test_an_api_with_its_own_public_address_maps_to_that(tmp_path):
    (tmp_path / "a.toml").write_text(toml().replace("base = 'https://api.acme.example'", "base = 'https://api.acme.example'\npublic_base = 'https://acme.example/api'"))
    assert mine(f"{R}/acme/x", "acme", vendorfiles.load(tmp_path)) == "https://acme.example/api/x"


def test_an_authorization_header_built_from_the_run_key_is_mapped():
    assert mine('headers={"Authorization": "Bearer " + os.environ["PROOF_RUN_KEY"]}', "github") == \
        'headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}'
