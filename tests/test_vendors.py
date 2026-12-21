import subprocess, sys, textwrap
from pathlib import Path

import httpx, pytest

import engine, relay, vendorfiles
from test_app import FakeRace, client, fresh  # noqa: F401  (the app fixtures)
from test_relay import KEY, hdr, make, ok_upstream, seen

ROOT = Path(__file__).resolve().parent.parent

NEW = textwrap.dedent("""
    id = 'acme'
    name = 'Acme Search'
    listed = true
    facts = 'Call {relay}/acme/v1/search with the key from PROOF_RUN_KEY.'
    styles = ['plain requests', 'httpx']
    examples = ['Can I search by tag?']

    [[relay]]
    base = 'https://api.acme.example'
    key_env = 'ACME_TOKEN'

    [[relay.allow]]
    methods = ['GET']
    path = '^v1/search$'
""")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A copy of the real vendor files, so a test can add one and read them again."""
    d = tmp_path / "vendors"
    d.mkdir()
    for f in (ROOT / "vendors").glob("*.toml"):
        (d / f.name).write_text(f.read_text())
    yield d
    engine.reload_vendors()
    relay.reload_vendors()


def test_the_real_vendor_files_load_and_are_listed():
    v = vendorfiles.load(ROOT / "vendors")
    assert {"fireworks", "github", "huggingface"} <= set(v)
    assert v["fireworks"]["listed"] and v["github"]["listed"] and v["huggingface"]["listed"]
    assert "{relay}" not in v["fireworks"]["facts"] and "127.0.0.1:8781" in v["fireworks"]["facts"]
    routes = vendorfiles.routes(v)
    assert set(routes) == {"fireworks", "github", "github-graphql", "huggingface", "npm", "npm-downloads", "pypi"}


async def test_a_new_vendor_file_is_picked_up_by_relay_and_engine_without_code_changes(folder, monkeypatch):
    monkeypatch.setenv("ACME_TOKEN", "acme-real-key")
    (folder / "acme.toml").write_text(NEW)
    relay.reload_vendors(folder)
    engine.reload_vendors(folder)
    # relay: the new route is open for exactly what the file allows, with the file's own credential
    seen.clear()
    c = make(ok_upstream)
    r = await c.get("/acme/v1/search?q=x", headers=hdr())
    assert r.status_code == 200
    assert str(seen[0].url) == "https://api.acme.example/v1/search?q=x"
    assert seen[0].headers["authorization"] == "Bearer acme-real-key"
    assert (await c.get("/acme/v1/admin", headers=hdr())).status_code == 403
    assert (await c.post("/acme/v1/search", headers=hdr(), json={})).status_code == 403
    # engine: the facts and styles reach the runner's prompt
    assert engine.VENDORS["acme"]["name"] == "Acme Search"
    assert "127.0.0.1:8781/acme/v1/search" in engine.VENDORS["acme"]["facts"]
    sent = []

    class Model:
        async def stream(self, msgs, temperature, progress):
            sent.append(msgs)
            raise engine.ModelError("stop here", status=500)

    async def emit(ev):
        pass

    race = engine.Race("Can I search by tag?", "acme", emit, model=Model(), sandbox=object())
    race.t0 = 0
    with pytest.raises(engine.ModelError):
        await race._lane(0)
    assert "Acme Search" in sent[0][0]["content"] and "/acme/v1/search" in sent[0][0]["content"]


def test_a_fresh_start_reads_the_folder_named_in_the_environment(folder, tmp_path):
    (folder / "acme.toml").write_text(NEW)
    code = "import engine, relay; print('acme' in engine.VENDORS, 'acme' in relay.UPSTREAM)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "PROOF_VENDOR_DIR": str(folder), "PROOF_STATE_DIR": str(tmp_path),
                              "PROOF_LOG_DIR": str(tmp_path / "l"), "PROOF_RELAY_STATE": str(tmp_path / "r.json")})
    assert out.stdout.strip() == "True True", out.stderr


@pytest.mark.parametrize("text,why", [
    ("name = 'x'\nfacts = 'f'\nstyles = ['a']\n", "relay"),
    ("name = 'x'\nfacts = 'f'\nstyles = ['a']\n[[relay]]\nbase = 'http://plain.example'\n[[relay.allow]]\nmethods = ['GET']\npath = '^a$'\n", "https"),
    ("name = 'x'\nfacts = 'f'\nstyles = ['a']\n[[relay]]\nbase = 'https://a.example'\n[[relay.allow]]\nmethods = ['GET']\npath = '('\n", "pattern"),
    ("name = 'x'\nstyles = ['a']\n[[relay]]\nbase = 'https://a.example'\n[[relay.allow]]\nmethods = ['GET']\npath = '^a$'\n", "facts"),
])
def test_a_broken_vendor_file_stops_the_start_and_names_the_file(tmp_path, text, why):
    (tmp_path / "bad.toml").write_text(text)
    with pytest.raises(vendorfiles.VendorFileError) as e:
        vendorfiles.load(tmp_path)
    assert "bad.toml" in str(e.value) and why in str(e.value)


def test_two_files_cannot_claim_the_same_route(tmp_path):
    (tmp_path / "a.toml").write_text(NEW)
    (tmp_path / "b.toml").write_text(NEW.replace("id = 'acme'", "id = 'other'").replace("[[relay]]", "[[relay]]\nroute = 'acme'"))
    with pytest.raises(vendorfiles.VendorFileError):
        vendorfiles.load(tmp_path)


async def test_an_unlisted_vendor_is_refused_by_the_race_endpoint_and_hidden_from_the_list(fresh, monkeypatch):
    monkeypatch.setitem(engine.VENDORS["huggingface"], "listed", False)
    assert engine.VENDORS["huggingface"]["listed"] is False
    async with client() as c:
        r = await c.post("/api/race", json={"question": "Can I list the files of a model?", "vendor": "huggingface"})
        assert r.status_code == 400
        names = [v["id"] for v in (await c.get("/api/vendors")).json()]
        assert "huggingface" not in names and {"fireworks", "github"} <= set(names)
        assert FakeRace.started == 0


async def test_listing_a_vendor_makes_it_race_and_appear(fresh, folder):
    (folder / "huggingface.toml").write_text((folder / "huggingface.toml").read_text().replace("listed = false", "listed = true"))
    engine.reload_vendors(folder)
    async with client() as c:
        assert "huggingface" in [v["id"] for v in (await c.get("/api/vendors")).json()]
        r = await c.post("/api/race", json={"question": "Can I list the files of a model?", "vendor": "huggingface"})
        assert r.status_code == 200


async def test_rerank_is_passed_on_with_our_key_and_nothing_else_near_it():
    seen.clear()
    c = make(ok_upstream)
    r = await c.post("/fireworks/inference/v1/rerank", headers=hdr(), json={"model": "auto"})
    assert r.status_code == 200
    assert str(seen[0].url) == "https://api.fireworks.ai/inference/v1/rerank"
    assert seen[0].headers["authorization"] == "Bearer test-fireworks"
    assert (await c.get("/fireworks/inference/v1/rerank", headers=hdr())).status_code == 403
    assert (await c.post("/fireworks/inference/v1/rerank/x", headers=hdr(), json={})).status_code == 403
    assert len(seen) == 1
