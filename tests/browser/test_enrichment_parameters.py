"""The form sends only controls that apply, and old shared links with extra ones still run."""

from playwright.sync_api import expect

GO_FILTERS = {"aspect", "evidence", "exclude_anti_slim", "exclude_review_flagged"}


def submitted(page, url):
    with page.expect_request(lambda r: r.url.endswith("/api/enrichment") and r.method == "POST") as sent:
        page.goto(url)
    expect(page.locator("#enrichment-results")).to_be_visible(timeout=20000)
    expect(page.locator("#enrichment-error")).to_be_hidden()
    return sent.value.post_data_json


def test_legacy_gocam_link_drops_go_filters(page):
    body = submitted(
        page,
        "/enrichment?genes=GENE1,GENE3&species=human&target=gocam&aspect=F&evidence=iba"
        "&exclude_anti_slim=1&exclude_review_flagged=1&network_seed=3&min=1",
    )
    assert body["target"] == "gocam" and not GO_FILTERS & set(body) and "network_seed" not in body
    expect(page.locator("#method")).not_to_contain_text("molecular function")


def test_legacy_neighborhood_link_drops_go_filters(page):
    body = submitted(
        page,
        "/enrichment?genes=GENE1&species=human&target=neighborhood&method=neighborhood&aspect=F&evidence=iba",
    )
    assert body["target"] == "neighborhood" and not GO_FILTERS & set(body)


def test_network_methods_offer_only_species_with_a_network(page):
    page.goto("/enrichment?genes=GENE1&species=pombe&method=network&run=0")
    expect(page.locator("#species")).to_have_value("human")
    expect(page.locator("#network-options-status")).to_contain_text("has no GO-CAM network")
    pombe = page.locator("#species option[value=pombe]")
    expect(pombe).to_have_attribute("disabled", "")
    expect(pombe).to_contain_text("no GO-CAM network")
    page.locator("#analysis-method").select_option("hypergeometric")
    expect(pombe).not_to_have_attribute("disabled", "")
