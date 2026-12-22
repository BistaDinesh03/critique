"""Static HTML tests asserting the footer GitHub link is present, correct, and safe on every page."""

from html.parser import HTMLParser
from pathlib import Path

import pytest

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
REPO_URL = "https://github.com/BistaDinesh03/critique"

PAGES = [
    "index.html",
    "discover.html",
    "my_projects.html",
    "project_detail.html",
    "project_results.html",
    "404.html",
]


class _FooterGitHubLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._footer_depth = 0
        self._svg_depth = 0
        self._current_link = None
        self.links = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        classes = attr_map.get("class", "").split()

        if tag == "footer":
            if self._footer_depth > 0 or "site-footer" in classes:
                self._footer_depth += 1
            return

        if self._footer_depth == 0:
            return

        if tag == "svg":
            self._svg_depth += 1
            return

        if tag == "a" and "footer-github" in classes:
            self._current_link = {"attrs": attr_map, "text_parts": []}

    def handle_data(self, data):
        if self._current_link is not None and self._svg_depth == 0:
            self._current_link["text_parts"].append(data)

    def handle_endtag(self, tag):
        if self._footer_depth == 0:
            return

        if tag == "svg" and self._svg_depth > 0:
            self._svg_depth -= 1
            return

        if tag == "a" and self._current_link is not None:
            self._current_link["text"] = "".join(self._current_link.pop("text_parts")).strip()
            self.links.append(self._current_link)
            self._current_link = None
            return

        if tag == "footer":
            self._footer_depth -= 1


@pytest.mark.parametrize("page", PAGES)
def test_footer_github_link_is_present_correct_and_safe(page):
    html = (FRONTEND_DIR / page).read_text(encoding="utf-8")
    parser = _FooterGitHubLinkParser()
    parser.feed(html)

    assert len(parser.links) == 1, (
        f"{page}: expected exactly 1 .footer-github link inside footer.site-footer, "
        f"found {len(parser.links)}"
    )

    link = parser.links[0]
    attrs = link["attrs"]

    assert attrs.get("href") == REPO_URL
    assert attrs.get("target") == "_blank"
    assert attrs.get("rel") == "noopener noreferrer"
    assert attrs.get("aria-label", "").strip()
    assert "GitHub" in link["text"]
