"""Annotation rows flag retracted papers everywhere and reviewer miscitations only for the reviewed gene."""

import json
import shutil

import pytest
from playwright.sync_api import expect

from amigo3.api import create_app
from amigo3.build import build


@pytest.fixture(scope="module")
def status_data(browser_data, tmp_path_factory):
    data = tmp_path_factory.mktemp("reference-status") / "data"
    shutil.copytree(browser_data, data)
    repo = data / "review_repo"
    (repo / "projects/RETRACTIONS").mkdir(parents=True)
    (repo / "projects/RETRACTIONS/retraction-check.tsv").write_text(
        "pmid\tseverity\tnotice_pmids\nPMID:123\tRETRACTED\t40963457\n"
    )
    path = repo / "genes/human/GENE1/GENE1-ai-review.yaml"
    doc = json.loads(path.read_text())
    doc["references"] = [
        {
            "id": "PMID:123",
            "title": "Experimental kinase evidence",
            "reference_review": {
                "correctness": "MISCITED",
                "review_notes": "Reports the paralog GENE2, not GENE1.",
            },
        }
    ]
    path.write_text(json.dumps(doc))
    build(data, repository=repo)
    return data


@pytest.fixture
def status_url(status_data, serve_app):
    with serve_app(create_app(status_data, "duckdb")) as url:
        yield url


def test_gene_page_badges_retraction_and_gene_specific_miscitation(page, status_url):
    page.goto(status_url + "/genes/HGNC:1#annotations")
    row = page.locator("#annotation-list .gene-annotation").first
    retracted = row.locator(".reference-status-retracted", has_text="Retracted · PMID:123")
    expect(retracted).to_have_attribute("href", "/references/PMID%3A123")
    expect(retracted).to_have_attribute("title", "PMID:123: retracted (PubMed notice PMID:40963457)")
    expect(row.locator(".reference-status-concern")).to_have_text("Miscited for this gene · PMID:123")
    expect(row.locator(".reference-flag-note")).to_contain_text("Reports the paralog GENE2, not GENE1.")
    expect(page.locator("#facets")).to_contain_text("Cited reference status")
    page.get_by_role("tab", name="References (").click()
    card = page.locator(".reference-card").first
    expect(card).to_have_class("reference-card is-flagged")
    expect(card.locator(".card-badges")).to_contain_text("Retracted · PMID:123")

    # The miscitation belongs to GENE1's review; GENE2 cites the same retracted paper.
    page.goto(status_url + "/genes/HGNC:2#annotations")
    row = page.locator("#annotation-list .gene-annotation").first
    expect(row.locator(".reference-status-retracted")).to_have_text("Retracted · PMID:123")
    expect(row.locator(".reference-status-concern")).to_have_count(0)
    expect(row.locator(".reference-flag-note")).to_have_count(0)


def test_annotation_search_and_reference_page_show_status(page, status_url):
    filters = '[{"id":"status","field":"reference_status","values":["MISCITED"]}]'
    page.goto(status_url + "/?collection=annotations&filters=" + filters)
    rows = page.locator("#rows .row")
    expect(rows.first.locator(".reference-status-concern")).to_have_text("Miscited for this gene · PMID:123")
    expect(rows.filter(has_text="GENE2")).to_have_count(0)
    page.goto(status_url + "/references/PMID:123")
    overview = page.locator("#reference-overview")
    expect(overview.locator(".reference-status-retracted")).to_have_text("retracted")
    expect(overview.get_by_role("link", name="PMID:40963457 ↗")).to_have_attribute(
        "href", "https://pubmed.ncbi.nlm.nih.gov/40963457/"
    )
