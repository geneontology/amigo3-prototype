"""Render docs/images/pattern-glyphs.png: every pattern class's glyph, from the schema.

    uv run python scripts/render_glyph_legend.py

Glyphs come from each class's `glyph` / `glyph_wrapper` annotation in schema/biology.yaml
(amigo3.patterns.pattern_classes) and are drawn by the app's own web/glyphs.js.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

from amigo3.patterns import pattern_classes

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs/images/pattern-glyphs.png"


def page() -> str:
    classes = [c for c in pattern_classes().values() if c["glyph"]]
    examples = [
        (
            "Regulation of a term with no pattern",
            {"frame": "process", "mark": "term", "badge": "none", "wrap": ["regulation"]},
        ),
        (
            "Positive regulation of T cell differentiation",
            {"frame": "process", "mark": "differentiation", "badge": "cell", "wrap": ["positive"]},
        ),
        (
            "Negative regulation of D-glucose transmembrane transport",
            {"frame": "process", "mark": "transmembrane", "badge": "chemical", "wrap": ["negative"]},
        ),
        (
            "Positive regulation of negative regulation of binding",
            {"frame": "function", "mark": "binding", "badge": "chemical", "wrap": ["negative", "positive"]},
        ),
        ("Binding a protein", {"frame": "function", "mark": "binding", "badge": "protein", "wrap": []}),
    ]
    script = (ROOT / "src/amigo3/web/glyphs.js").read_text()
    data = json.dumps(
        {
            "classes": [
                {"title": c["title"], "name": c["name"], "depth": len(c["lineage"]) - 1, "glyph": c["glyph"]}
                for c in classes
            ],
            "examples": examples,
        }
    )
    return f"""<!doctype html><meta charset="utf-8">
<style>
body {{ margin: 0; padding: 28px 32px; font: 14px/1.35 Lato, Helvetica, Arial, sans-serif; color: #1d2a44; background: #fff; width: 1100px; }}
h2 {{ font: 600 17px Raleway, Lato, sans-serif; color: #00174f; margin: 0 0 12px; }}
.grid {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 14px 18px; margin-bottom: 26px; }}
.item {{ display: flex; gap: 10px; align-items: center; }}
.item svg {{ color: #00174f; flex: none; }}
.item small {{ display: block; font: 11px ui-monospace, Menlo, monospace; color: #5a6680; }}
</style>
<h2>Pattern classes</h2><div class="grid" id="classes"></div>
<h2>Composed: badges from what a definition names, wrappers from regulation</h2><div class="grid" id="examples"></div>
<script>{script}</script>
<script>
const d = {data};
const item = (spec, title, note) => `<div class="item">${{AmigoGlyphs.svg(spec, {{size: 44, label: title}})}}<div>${{title}}<small>${{note}}</small></div></div>`;
document.getElementById('classes').innerHTML = d.classes.map(c => item(c.glyph, c.title, c.name)).join('');
document.getElementById('examples').innerHTML = d.examples.map(([t, g]) => item(g, t, [g.frame, g.mark, g.badge, ...g.wrap].join(' · '))).join('');
</script>"""


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 1164, "height": 400}, device_scale_factor=1)
        tab.set_content(page())
        tab.screenshot(path=OUT, full_page=True)
        browser.close()
    print(html.escape(str(OUT.relative_to(ROOT))))


if __name__ == "__main__":
    main()
