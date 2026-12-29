"""Paste protein sequences, get a shareable run with exact matches, family and PAN-GO terms."""

import re

import pytest
from playwright.sync_api import expect

from amigo3.api import create_app
from amigo3.genesets import GenesetClient
from amigo3.sequence_jobs import JobRunner, JobStore, SequenceSettings
from tests.sequence_fixtures import DOMAIN_ONLY, GENE1, UNKNOWN, FakeEbi, FakeServices


@pytest.fixture
def sequences_url(panther_data, serve_app, tmp_path):
    app = create_app(
        panther_data,
        "duckdb",
        genesets=GenesetClient(""),
        state_dir=tmp_path,
        sequence_services=FakeServices().services(),
        sequence_runner=JobRunner(JobStore(tmp_path / "jobs.sqlite"), SequenceSettings()),
    )
    with serve_app(app) as url:
        yield url


@pytest.fixture
def searching_url(panther_data, serve_app, tmp_path):
    """New sequences are searched at a stand-in EBI; the server's runner thread advances the jobs."""
    app = create_app(
        panther_data,
        "duckdb",
        genesets=GenesetClient(""),
        state_dir=tmp_path,
        sequence_services=FakeServices().services(),
        sequence_runner=FakeEbi(polls=2).runner(tmp_path / "jobs.sqlite", poll_seconds=0.3),
    )
    with serve_app(app) as url:
        yield url


def test_annotate_a_pasted_sequence_and_reopen_its_link(page, sequences_url):
    page.goto(sequences_url + "/sequences")
    expect(page.get_by_role("link", name="Sequences")).to_have_attribute("aria-current", "page")
    expect(page.locator("#limits")).to_contain_text("up to 10 sequences")
    page.get_by_role("button", name="Load an example").click()
    expect(page.locator("#fasta")).to_have_value(re.compile("^>sp\\|P04637\\|P53_HUMAN"))
    page.locator("#fasta").fill(f">my kinase\n{GENE1}\n>novel\n{UNKNOWN}\n")
    page.get_by_role("button", name="Annotate").click()
    expect(page).to_have_url(re.compile(r"/sequences/q/[a-z2-7]{20}$"))
    run_url = page.url

    card = page.get_by_role("region", name="my kinase")
    expect(card.get_by_role("link", name="UniProtKB P00001")).to_be_visible()
    expect(card.get_by_role("link", name="GENE1", exact=True)).to_have_attribute("href", "/genes/HGNC%3A1")
    expect(card.locator(".family-link")).to_have_attribute("href", "/families/PANTHER%3APTHR00001#tree")
    expect(card.locator(".family")).to_contain_text("PTHR00001:SF1")
    expect(card.locator(".track-hit")).to_have_attribute(
        "href", "https://www.ebi.ac.uk/interpro/entry/InterPro/IPR000719/"
    )
    # Protein kinase activity is at every SF1 node; kinase activity is broader, so folded.
    kinase = card.locator("tr", has_text="protein kinase activity")
    expect(kinase).to_contain_text("all nodes")
    expect(kinase.get_by_role("link", name="protein kinase activity")).to_have_attribute(
        "href", "/terms/GO%3A0004672"
    )
    broader = card.locator('tr[data-term="GO:0016301"]')
    expect(broader).to_be_hidden()
    page.get_by_label("Show broader terms").check()
    expect(broader).to_be_visible()
    expect(broader).to_contain_text("IPR000719")
    expect(card.locator('tr[data-term="GO:0005829"]')).to_contain_text("2/8 nodes")
    no_match = page.locator('.sequence-card[data-status="no_match"]')
    expect(no_match).to_contain_text("No identical protein")
    expect(no_match).to_contain_text("AMIGO3_EBI_EMAIL")
    expect(page.locator("#search-note")).to_contain_text("not searched on this server")
    expect(page.locator("#blast")).to_be_disabled()
    expect(kinase.locator(".confidence")).to_have_text("high")
    expect(page.locator("#sequence-stats")).to_contain_text("1identical to UniProtKB")

    # The short link reopens the run with its sequences and results.
    other = page.context.new_page()
    other.goto(run_url)
    expect(other.locator("#fasta")).to_have_value(re.compile("^>my kinase\n"))
    expect(other.get_by_role("region", name="my kinase").locator(".family-link")).to_be_visible()
    with other.expect_download() as download:
        other.get_by_role("link", name="Download terms TSV").click()
    assert "\tGO:0004672\tprotein kinase activity\tF\thigh\t" in download.value.path().read_text()


def test_invalid_input_is_reported(page, sequences_url):
    page.goto(sequences_url + "/sequences")
    page.locator("#fasta").fill(">dna\n" + "ACGT" * 10)
    page.get_by_role("button", name="Annotate").click()
    expect(page.get_by_role("alert")).to_contain_text("looks like nucleotide sequence")
    expect(page).to_have_url(re.compile(r"/sequences$"))


def test_new_sequences_are_searched_grafted_and_annotated_by_domains(page, searching_url):
    page.goto(searching_url + "/sequences")
    expect(page.locator("#search-note")).to_contain_text("searched with InterProScan")
    page.locator("#fasta").fill(f">grafted\n{UNKNOWN}\n>domains only\n{DOMAIN_ONLY}\n")
    page.get_by_label("Also find the nearest Swiss-Prot proteins").check()
    page.get_by_role("button", name="Annotate").click()
    expect(page).to_have_url(re.compile(r"/sequences/q/[a-z2-7]{20}$"))
    # While the jobs run, the page shows them and polls; then it fills in.
    expect(page.locator('.sequence-card[data-status="pending"]').first).to_contain_text(
        "Searching at EMBL-EBI"
    )
    expect(page.get_by_role("status")).to_contain_text("Searching 2 new sequences")
    grafted = page.get_by_role("region", name="grafted")
    expect(grafted).to_have_attribute("data-status", "predicted", timeout=15000)
    expect(page.get_by_role("status")).to_have_text("")
    expect(grafted.locator(".basis")).to_have_text("grafted into the PANTHER tree")
    expect(grafted.locator(".graft-link")).to_have_attribute("href", "/panther/PTN800001")
    expect(grafted.locator(".family")).to_contain_text("HMM score 291.6")
    row = grafted.locator('tr[data-term="GO:0004672"]')
    expect(row).to_contain_text("graft node")
    expect(row.locator(".confidence")).to_have_text("high")
    expect(grafted.locator(".homologs")).to_contain_text("P00001")
    expect(grafted.locator(".homologs").get_by_role("link", name="loaded gene")).to_have_attribute(
        "href", "/genes/HGNC%3A1"
    )
    domains = page.get_by_role("region", name="domains only")
    expect(domains.locator(".basis")).to_have_text("InterPro domains only")
    expect(domains.locator(".family")).to_contain_text("No PANTHER family")
    page.get_by_label("Show broader terms").check()
    expect(domains.locator('tr[data-term="GO:0016301"] .confidence')).to_have_text("low")
    expect(domains.get_by_text("Signatures not in InterPro entries (1)")).to_be_visible()
    expect(page.locator("#sequence-stats")).to_contain_text("2predicted")
    # Reopening the link shows the finished run at once, with the BLAST option kept.
    page.reload()
    expect(page.locator("#blast")).to_be_checked()
    expect(page.get_by_role("region", name="grafted")).to_have_attribute("data-status", "predicted")


def test_skip_link_keeps_pasted_sequences_and_history(page, sequences_url):
    page.goto(sequences_url + "/sequences")
    fasta, annotate = page.locator("#fasta"), page.get_by_role("button", name="Annotate")
    runs = []
    for label, sequence in (("first", GENE1), ("second", UNKNOWN)):
        fasta.fill(f">{label}\n{sequence}")
        annotate.click()
        expect(page.get_by_role("region", name=label)).to_be_visible()
        runs.append(page.url)
    fasta.fill(">draft\nMEEPQSDPSV")
    page.evaluate("window.notReloaded = true")
    page.locator(".skip-link").press("Enter")
    page.wait_for_timeout(500)
    assert page.evaluate("window.notReloaded")
    expect(fasta).to_have_value(">draft\nMEEPQSDPSV")
    page.keyboard.press("Tab")
    expect(fasta).to_be_focused()
    # The skip link is not a step in the history, and back and forward still open the runs.
    page.go_back()
    expect(page).to_have_url(runs[0])
    expect(page.get_by_role("region", name="first")).to_be_visible()
    page.go_forward()
    expect(page).to_have_url(runs[1])
    expect(page.get_by_role("region", name="second")).to_be_visible()


def test_a_failed_poll_is_retried(page, searching_url):
    """A transient error while re-reading a pending run keeps the page polling (e.g. a server restart)."""
    reads = []

    def flaky(route):
        reads.append(route.request.url)
        if len(reads) == 2:  # the first re-read of the pending run
            route.abort()
        else:
            route.continue_()

    page.route(re.compile(r"/api/queries/[a-z2-7]{20}/result$"), flaky)
    page.goto(searching_url + "/sequences")
    page.locator("#fasta").fill(f">grafted\n{UNKNOWN}\n")
    page.get_by_role("button", name="Annotate").click()
    expect(page.get_by_role("status")).to_contain_text("Could not reach the server")
    expect(page.get_by_role("alert")).to_be_hidden()
    grafted = page.get_by_role("region", name="grafted")
    expect(grafted).to_have_attribute("data-status", "predicted", timeout=15000)
    expect(page.get_by_role("status")).to_have_text("")
    assert len(reads) >= 3
