"""A view profile's search defaults apply where the URL is silent, and links stay exact."""

import json
import re

import pytest
from playwright.sync_api import expect

from amigo3 import profiles
from amigo3.api import create_app
from amigo3.genesets import GenesetClient


@pytest.fixture
def defaults_url(browser_data, serve_app, monkeypatch):
    config = json.loads(json.dumps(profiles.CONFIG))
    # A feature Standard turns on (so GO Central, which extends it, has it too).
    config["features"]["starter"] = {
        "label": "Starter",
        "description": "Test defaults.",
        "defaults": {
            "genes": {"sort": "annotations", "display": "details", "filters": {"species": ["human"]}}
        },
    }
    config["profiles"]["public"]["features"] = ["chat", "starter"]
    monkeypatch.setattr(profiles, "CONFIG", config)
    monkeypatch.setenv("AMIGO3_PROFILE", "public")
    with serve_app(create_app(browser_data, "duckdb", genesets=GenesetClient(""))) as url:
        yield url


def test_defaults_start_the_search_and_departures_are_written_to_the_url(page, defaults_url):
    page.goto(defaults_url + "/")
    expect(page.locator("#chips .chip")).to_have_count(1)
    expect(page.locator("#chips")).to_contain_text("Species: Human")
    expect(page.locator("#result-sort")).to_have_value("annotations")
    expect(page.locator('[data-display="details"]')).to_have_attribute("aria-pressed", "true")
    # Defaults are implicit: the URL names only the collection.
    expect(page).to_have_url(re.compile(r"/\?collection=genes$"))

    # Removing a default filter is a departure the URL must record, even on reload.
    page.locator("#chips .chip").click()
    expect(page).to_have_url(re.compile(r"filters=%5B%5D"))
    page.reload()
    expect(page.locator("#chips .chip")).to_have_count(0)
    page.locator("#result-sort").select_option("recommended")
    expect(page).to_have_url(re.compile(r"sort=recommended"))

    # Reset returns to the defaults rather than to nothing.
    page.locator("#clear").click()
    expect(page.locator("#chips .chip")).to_have_count(1)
    expect(page).not_to_have_url(re.compile(r"filters="))

    # Another view has its own defaults: GO Central shows gene-review facets.
    page.goto(defaults_url + "/?collection=genes&profile=go_central")
    expect(page.locator(".profile-chip")).to_have_text("GO Central")
    expect(page.locator("#facets")).to_contain_text("Review action")
    expect(page.locator("#chips")).to_contain_text("Species: Human")  # The starter feature is on here too.

    # A link that sets a value wins over the defaults.
    page.goto(defaults_url + "/?collection=genes&sort=id&filters=[]&profile=public")
    expect(page.locator("#result-sort")).to_have_value("id")
    expect(page.locator("#chips .chip")).to_have_count(0)
