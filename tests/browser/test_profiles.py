"""The public view hides AI reviews; the header control switches and customizes views."""

import re

from playwright.sync_api import expect


def open_picker(page):
    page.locator(".profile-picker > summary").click()
    expect(page.locator(".profile-menu")).to_be_visible()


def test_public_view_hides_reviews_and_the_picker_switches_views(page):
    # This test server defaults to GO Central; a link can name another view.
    page.goto("/?profile=public")
    chip, nav = page.locator(".profile-chip"), page.locator(".site-nav")
    expect(chip).to_have_text("Standard")
    expect(nav.get_by_role("link", name="Chat")).to_be_visible()  # Chat is open to all.
    expect(nav.get_by_role("link", name="Predictions")).to_have_count(0)
    expect(page.locator('[data-collection="genes"]')).to_be_visible()
    expect(page.locator('[data-collection="reports"]')).to_have_count(0)
    expect(page.locator('[data-collection="go_rules"]')).to_have_count(0)
    expect(page.locator("#status")).to_contain_text("genes")
    expect(page.locator("#facets")).not_to_contain_text("Gene review available")
    expect(page.locator(".review-badge")).to_have_count(0)
    expect(page).not_to_have_url(re.compile("profile="))

    # The view persists: the gene page reads as if no review exists.
    page.goto("/genes/HGNC:1")
    expect(page.get_by_role("tab")).to_have_text(["Annotations (32)", "Pathways (2)", "Evolution (1)"])
    expect(page.locator("#review-overview")).to_be_hidden()
    expect(page.locator("#review-filter")).to_be_hidden()
    expect(page.locator(".annotation-columns")).to_have_count(0)
    expect(page.locator(".annotation-review")).to_have_count(0)
    expect(page.locator("#facets")).not_to_contain_text("Matching assessment")

    open_picker(page)
    page.locator('input[name="amigo-profile"][value="go_central"]').check()
    expect(chip).to_have_text("GO Central")
    expect(page.get_by_role("tab", name=re.compile(r"^Reports"))).to_be_visible()
    expect(page.locator("#review-overview")).to_be_visible()
    expect(nav.get_by_role("link", name="Chat")).to_be_visible()

    # Individual features can be turned off on top of a preset.
    open_picker(page)
    page.locator('input[name="amigo-feature"][value="chat"]').uncheck()
    expect(chip).to_have_text("GO Central − Research chat")
    expect(nav.get_by_role("link", name="Chat")).to_have_count(0)
    expect(page.get_by_role("tab", name=re.compile(r"^Reports"))).to_be_visible()

    open_picker(page)
    page.get_by_role("button", name="Back to GO Central").click()
    expect(chip).to_have_text("GO Central")
    expect(nav.get_by_role("link", name="Chat")).to_be_visible()


def test_a_shared_link_to_a_hidden_tab_still_opens_it(page):
    page.goto("/genes/HGNC:1?profile=public#reports")
    expect(page.get_by_role("tabpanel", name=re.compile(r"^Reports"))).to_be_visible()
    expect(page.get_by_role("tab", name=re.compile(r"^Predictions"))).to_have_count(0)
    page.goto("/gocams/gomodel:test")
    expect(page.locator(".profile-chip")).to_have_text("Standard")
    expect(page.get_by_role("tab", name="Activities")).to_be_visible()
    expect(page.get_by_role("tab", name=re.compile(r"^Review"))).to_have_count(0)


def test_standard_hides_review_details_on_annotation_cards(page):
    page.goto("/?collection=annotations&profile=go_central")
    expect(page.locator(".card-review").first).to_be_visible()
    page.goto("/?collection=annotations&profile=public")
    expect(page.locator("#rows .row").first).to_be_visible()
    expect(page.locator(".card-review")).to_have_count(0)
