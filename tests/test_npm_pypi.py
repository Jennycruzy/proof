"""npm and PyPI need no key: what the relay passes, what it sends on, and the code people copy."""
import ast

import pytest

import relay, vendorfiles
from test_relay import hdr, make, ok_upstream, seen

R = vendorfiles.RELAY
V = vendorfiles.load()


async def status(method, path):
    return (await make(ok_upstream).request(method, path, headers=hdr())).status_code


@pytest.mark.parametrize("path", [
    "npm/express", "npm/express/latest", "npm/express/4.18.2", "npm/@types/node", "npm/@types/node/latest",
    "npm/-/v1/search?text=react&size=2", "npm-downloads/downloads/point/last-week/express",
    "npm-downloads/downloads/range/2026-01-01:2026-01-31/@babel/core", "npm-downloads/downloads/point/last-week/react,vue",
    "npm-downloads/versions/express/last-week",
    "pypi/pypi/requests/json", "pypi/pypi/requests/2.31.0/json", "pypi/simple/requests/",
    "pypi/integrity/sampleproject/4.0.0/sampleproject-4.0.0.tar.gz/provenance",
])
async def test_the_read_calls_a_proof_needs_are_passed(path):
    assert await status("GET", "/" + path) == 200


@pytest.mark.parametrize("path", [
    "npm/-/whoami", "npm/-/npm/v1/tokens", "npm/-/user/org.couchdb.user:x", "npm/-/npm/v1/security/audits",
    "npm/-/org/acme/user", "npm/-/package/express/dist-tags", "npm-downloads/versions/express/last-year", "npm",
    "pypi/simple/", "pypi/legacy/", "pypi/manage/projects/", "pypi/search/", "pypi/pypi", "pypi/account/login/",
])
async def test_account_admin_and_whole_index_calls_are_refused(path):
    assert await status("GET", "/" + path) == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ["npm/express", "npm/-/v1/search", "npm-downloads/downloads/point/last-week/express",
                                  "pypi/pypi/requests/json", "pypi/simple/requests/"])
async def test_every_write_is_refused(method, path):
    assert await status(method, "/" + path) == 403


async def test_the_run_key_never_reaches_a_service_that_needs_no_key():
    for path, real in (("npm/express/latest", "https://registry.npmjs.org/express/latest"),
                       ("npm-downloads/downloads/point/last-day/express", "https://api.npmjs.org/downloads/point/last-day/express"),
                       ("pypi/pypi/requests/json", "https://pypi.org/pypi/requests/json")):
        seen.clear()
        assert await status("GET", "/" + path) == 200
        assert str(seen[0].url) == real and "authorization" not in seen[0].headers


@pytest.mark.parametrize("vendor, route, real", [("npm", "npm", "https://registry.npmjs.org"),
                                                  ("npm", "npm-downloads", "https://api.npmjs.org"),
                                                  ("pypi", "pypi", "https://pypi.org")])
@pytest.mark.parametrize("line", [
    'H = {"Authorization": "Bearer " + os.environ["PROOF_RUN_KEY"]}',
    "H = {'Authorization': 'Bearer ' + os.environ['PROOF_RUN_KEY'], 'Accept': 'application/json'}",
    'H = {"Accept": "application/json", "Authorization": f"Bearer {os.environ[\'PROOF_RUN_KEY\']}"}',
    'H = {"Authorization": "Bearer " + os.getenv("PROOF_RUN_KEY")}',
    'KEY = os.environ["PROOF_RUN_KEY"]\nH = {"Authorization": f"Bearer {KEY}"}',
    'KEY = os.environ.get("PROOF_RUN_KEY", "")\nH = {"Authorization": "Bearer " + KEY}',
])
def test_copied_code_has_no_run_key_and_still_parses(vendor, route, real, line):
    out = vendorfiles.your_version(f'import os\n{line}\nu = "{R}/{route}/x"\n', V, vendor)
    ast.parse(out)
    assert "PROOF_RUN_KEY" not in out and "127.0.0.1" not in out and f'u = "{real}/x"' in out


def test_copied_code_keeps_the_other_headers():
    out = vendorfiles.your_version('H = {"Authorization": "Bearer " + os.environ["PROOF_RUN_KEY"], "Accept": "a/b"}', V, "npm")
    assert out == 'H = {"Accept": "a/b"}'
