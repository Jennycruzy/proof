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


def test_the_router_and_usage_links_point_at_the_request_body():
    assert '"model": "auto"' in lines("engine.py", 211) and '"include_usage": True' in lines("engine.py", 212)


def test_the_finish_reason_and_retry_links_point_at_that_handling():
    assert 'rep.finish == "length"' in lines("engine.py", 371, 375) and "RETRY_AFTER_CAP" in lines("engine.py", 333, 343)


def test_the_pause_links_point_at_the_pause_code():
    assert 'pause.set("the model service refused' in lines("app.py", 233, 234) and "class Pause" in lines("app.py", 36, 66)
    assert "account=True" in lines("engine.py", 187, 200) and "self.account_error" in lines("engine.py", 431, 435)


def test_the_parallel_and_model_id_links_point_at_the_lane_start_and_the_event():
    assert "asyncio.create_task(self._lane_safe" in lines("engine.py", 471) and "model=rep.model" in lines("engine.py", 368, 370)
    assert "MAX_LIVE" in lines("app.py", 17)


def test_the_endpoint_links_point_at_the_vendor_file_rules():
    assert "Anthropic SDK" in lines("vendors/fireworks.toml", 6) and "messages" in lines("vendors/fireworks.toml", 53)


def test_the_readme_has_no_internal_labels_or_other_projects():
    for word in ("round ", "G1", "F4", "SPEC", "HANDOFF", "brief"):
        assert word not in README, word
