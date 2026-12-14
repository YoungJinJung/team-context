"""Check that interactive controls refer to elements present in the document."""
from html.parser import HTMLParser
from pathlib import Path
import re


class Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        self.ids.extend(value for name, value in attrs if name == 'id')


def test_script_selectors_exist_and_ids_are_unique():
    root = Path(__file__).resolve().parent.parent
    html = (root / 'index.html').read_text()
    parser = Ids()
    parser.feed(html)
    scripts = sorted((root / 'ui').glob('*.js'))
    # Every script the page loads, and only those, must be checked.
    assert [f'/ui/{script.name}' for script in scripts] == sorted(re.findall(r'<script src="([^"]+)">', html))
    for script in scripts:
        selectors = re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", script.read_text())
        assert selectors, script.name
        assert set(selectors) <= set(parser.ids), script.name
    assert len(parser.ids) == len(set(parser.ids))


def test_page_has_nothing_inline_for_the_csp_to_block():
    html = (Path(__file__).resolve().parent.parent / 'index.html').read_text()
    assert '<script>' not in html and '<style' not in html
    assert not re.search(r'\s(style|on[a-z]+)=', html)
    assert 'javascript:' not in html
