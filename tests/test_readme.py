import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()
LINK = re.compile(r"\]\(([A-Za-z0-9_./-]+)#L(\d+)(?:-L(\d+))?\)")


def lines(path, first, last=None):
    rows = (ROOT / path).read_text().splitlines()
    return "\n".join(rows[int(first) - 1:int(last or first)])


def test_every_image_in_the_readme_exists():
    for path in re.findall(r"!\[[^\]]*\]\((docs/[^)]+)\)", README):
        assert (ROOT / path).is_file() and (ROOT / path).stat().st_size > 5000, path


def test_the_readme_shows_at_least_eight_screenshots():
    assert len(set(re.findall(r"!\[[^\]]*\]\((docs/[^)]+\.png)\)", README))) >= 8


def test_every_file_and_line_link_points_inside_the_file():
    links = LINK.findall(README)
    assert len(links) >= 25
    for path, first, last in links:
        total = len((ROOT / path).read_text().splitlines())
        assert 1 <= int(first) <= int(last or first) <= total, (path, first, last)


def linked(row, path):
    """The code that the README row starting with `row` links to in `path`, one string per link."""
    line = next(l for l in README.splitlines() if l.startswith("| " + row))
    return [lines(p, a, b or None) for p, a, b in LINK.findall(line) if p == path]


def one_has(found, text):
    return any(text in x for x in found)


def test_the_router_and_usage_links_point_at_the_request_body():
    assert one_has(linked("Model `auto`", "engine.py"), '"model": "auto"')
    assert one_has(linked("`stream_options`", "engine.py"), '"include_usage": True')


def test_the_finish_reason_and_retry_links_point_at_that_handling():
    assert one_has(linked("`finish_reason`", "engine.py"), 'rep.finish == "length"')
    assert one_has(linked("One retry after a rate limit", "engine.py"), "RETRY_AFTER_CAP")


def test_the_pause_links_point_at_the_pause_code():
    row = "Plan and allowance errors pause the site"
    assert one_has(linked(row, "app.py"), 'pause.set("the model service refused')
    assert one_has(linked(row, "engine.py"), "account=True") and one_has(linked(row, "engine.py"), "self.account_error")


def test_the_parallel_and_model_id_links_point_at_the_lane_start_and_the_event():
    assert one_has(linked("Parallel calls", "engine.py"), "asyncio.create_task(self._lane_safe")
    assert one_has(linked("The routed model id, per runner", "engine.py"), "model=rep.model")
    assert one_has(linked("Parallel calls", "app.py"), "MAX_LIVE")


def test_the_endpoint_links_point_at_the_vendor_file_rules():
    found = linked("OpenAI- and Anthropic-compatible endpoints", "vendors/fireworks.toml")
    assert one_has(found, "Anthropic SDK") and one_has(found, "messages")


def test_the_readme_has_no_internal_labels_or_other_projects():
    for word in ("round ", "G1", "F4", "SPEC", "HANDOFF", "brief"):
        assert word not in README, word
