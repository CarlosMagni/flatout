"""The UI's house rules (CONTRIBUTING.md, "UI style"): what makes a page look machine-made stays out of it. Colour is for
cars, times and states; the race keeps its own signs (car strips of the timing table, kerbs, start lights, big screen)."""

import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
WEB = REPO / "racelab/src/racelab/web"
CSS = [WEB / "style.css", WEB / "pages.css"]
JS = [*WEB.rglob("*.js"), *REPO.glob("addons/*/web/*.js")]
# selectors that may shout: the big screen read from across the room, the CU's short circuit, a code typed in capitals
LOUD = (".bs-", ".short-banner", ".fw-confirm")
STRIPS = (".trow", ".hclass", ".bs-")  # the car's colour at the start of a line of the classification


def rules(css: str):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(m[1].strip(), m[2]) for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)]


@pytest.mark.parametrize("file", CSS, ids=lambda f: f.name)
def test_no_stock_decoration(file):
    for sel, body in rules(file.read_text()):
        assert "backdrop-filter" not in body, f"{sel}: no frosted glass"
        assert "background-clip" not in body, f"{sel}: no gradient text"
        assert "repeating-linear-gradient" not in body, f"{sel}: no filler stripes"
        if not sel.startswith(LOUD):
            assert "uppercase" not in body, f"{sel}: labels in sentence case"
        if not sel.startswith(STRIPS):
            assert not re.search(r"border-(left|top): *([2-9]|\d\d)px", body), f"{sel}: no coloured edge on a card or a note"


def test_plain_sentences():
    """No facts strung on middle dots, no dash inside a sentence ("—" alone is an empty value), no emoji."""
    texts = [(f, json.loads(m[0])) for f in JS for m in re.finditer(r'"(?:[^"\\\n]|\\["\\/bfnrtu])*"', f.read_text())]
    texts += [(f, m[0]) for f in JS for m in re.finditer(r"`[^`\n]*`", f.read_text())]
    assert len(texts) > 5000
    for f, s in texts:
        assert " · " not in s, (f.name, s)
        assert "—" not in s or s == "—", (f.name, s)
        assert not re.search("[\U0001F300-\U0001FAFF✨]", s), (f.name, s)
