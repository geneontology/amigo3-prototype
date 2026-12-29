import shutil

import pytest
from playwright.sync_api import expect

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.landscape import compute
from tests.test_landscape import HashEmbedder


@pytest.fixture
def landscape_url(built_data, tmp_path_factory, serve_app):
    data = tmp_path_factory.mktemp("landscape-browser") / "data"
    shutil.copytree(built_data, data)
    compute(Catalog(data).path, data / "cache", HashEmbedder())
    with serve_app(create_app(data, "duckdb")) as url:
        yield url


def test_focus_overlay_and_box_selection(page, landscape_url):
    page.goto(landscape_url + "/terms/GO:0004672")
    page.get_by_role("link", name="Show in landscape →").click()
    expect(page).to_have_url(landscape_url + "/landscape?term=GO%3A0004672")
    inspector = page.locator("#ls-inspector")
    expect(inspector.get_by_role("heading", level=2)).to_have_text("protein kinase activity")
    expect(inspector.locator("ol li")).to_have_count(3)  # Nearby terms: every other term of the fixture.
    expect(page.locator("#ls-status")).to_contain_text("4 terms · test/hash")
    expect(page.locator("#ls-error")).to_be_hidden()

    page.get_by_role("button", name="Show GO-CAM gaps").click()
    expect(page.locator("#ls-legend")).to_contain_text("no GO-CAM uses the term or a descendant")
    assert "overlay=gaps" in page.url

    page.get_by_role("button", name="Fit").click()  # The link centered the view on the term.
    page.get_by_role("button", name="Box select").click()
    box = page.locator("#ls-overlay-layer").bounding_box()
    page.mouse.move(box["x"] + 3, box["y"] + 3)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 3, box["y"] + box["height"] - 3, steps=5)
    page.mouse.up()
    expect(inspector.get_by_role("heading", level=2)).to_have_text("4 selected terms")
    search = inspector.get_by_role("link", name="Search these terms →")
    assert "GO%3A0004672" in search.get_attribute("href")

    page.get_by_role("button", name="Clear selection").click()
    expect(inspector.get_by_role("heading", level=2)).to_have_text("Coverage of all of GO")
    page.locator("#ls-projection").select_option("F")
    expect(page).to_have_url(landscape_url + "/landscape?projection=F&overlay=gaps")
