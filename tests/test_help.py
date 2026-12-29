"""In-app help renders the repository docs; docs/exemplars.yaml stays valid and resolvable."""

import re
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from amigo3 import help as help_docs
from amigo3.api import create_app
from amigo3.catalog import PRESENTATION
from amigo3.site_nav import render_nav


def anchors(html):
    return set(re.findall(r' id="([^"]+)"', html))


@pytest.fixture(scope="module")
def rendered():
    return {page["slug"]: help_docs.page(page["slug"]) for page in help_docs.pages()}


def test_every_doc_is_listed_in_the_docs_index():
    index = (help_docs.DOCS / "README.md").read_text()
    linked = {unquote(target.split("#")[0]) for target in re.findall(r"\]\(([^)]+)\)", index)}
    docs = {path.name for path in help_docs.DOCS.glob("*.md")} - {"README.md"}
    assert sorted(docs - linked) == [], "List new docs in docs/README.md"
    assert "exemplars.yaml" in linked


def test_every_help_link_reaches_a_page_heading_or_file(rendered):
    for slug, page in rendered.items():
        assert page["title"] and not page["html"].lstrip().startswith("<h1"), slug
        for target in re.findall(r'(?:href|src)="([^"]+)"', page["html"]):
            path, _, fragment = target.partition("#")
            if path.startswith("/help/assets/"):
                assert help_docs.asset(unquote(path.removeprefix("/help/assets/"))), (slug, target)
            elif path in ("/help/exemplars", "/help/network-enrichment"):
                continue
            elif path == "/help" or path.startswith("/help/"):
                other = path.removeprefix("/help").lstrip("/")
                assert other in rendered, (slug, target)
                assert not fragment or fragment in anchors(rendered[other]["html"]), (slug, target)
            elif path == "" and fragment:
                assert fragment in anchors(page["html"]), (slug, target)
            else:
                # Everything else is absolute: an app path, GitHub or another site.
                assert re.match(r"(/|https?:|mailto:)", target), (slug, target)


def test_rendering_rewrites_links_and_links_identifiers():
    page = help_docs.render(
        "\n".join(
            [
                "# Title",
                "",
                "See [reactions](reactions.md#api-and-queries), ![shot](images/gocam.png),"
                " [code](../src/amigo3/help.py) and [local](http://127.0.0.1:8030/megamodels).",
                "",
                "GO:0006281 and `RHEA:57720` link; `GET /api/terms/GO:0047034` and"
                " /terms/GO:0006281/x do not; nor does [GO:0016301](https://example.org).",
                "",
                "## Taxon constraints (GORULE:0000013)",
                "",
                "```",
                "GO:0005634",
                "```",
                "",
                "<script>alert(1)</script>",
            ]
        ),
        "docs/example.md",
    )
    html = page["html"]
    assert page["title"] == "Title" and "<h1" not in html
    assert page["toc"] == [
        {"id": "taxon-constraints-gorule0000013", "label": "Taxon constraints (GORULE:0000013)", "level": 2}
    ]
    assert 'href="/help/reactions#api-and-queries"' in html
    assert 'src="/help/assets/images/gocam.png"' in html
    assert 'href="https://github.com/geneontology/amigo3-prototype/blob/main/src/amigo3/help.py"' in html
    assert 'href="/megamodels"' in html
    assert '<a href="/terms/GO%3A0006281">GO:0006281</a>' in html
    assert '<a href="/reactions/RHEA%3A57720"><code>RHEA:57720</code></a>' in html
    assert "/terms/GO%3A0047034" not in html
    assert html.count('href="/terms/GO%3A0006281"') == 1
    assert '<a href="https://example.org" rel="noopener noreferrer">GO:0016301</a>' in html
    assert "<h2" in html and "go_rules" not in html  # headings stay plain targets
    assert "<code>GO:0005634\n</code>" in html  # code blocks are left alone
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_assets_stay_inside_docs():
    assert help_docs.asset("images/gocam.png")[1] == "image/png"
    for path in ("../pyproject.toml", "README.md", "exemplars.yaml", "images/missing.png", "/etc/passwd"):
        assert help_docs.asset(path) is None, path


def test_exemplars_are_valid_and_explained(rendered):
    data = help_docs.load_exemplars()
    assert data.exemplars
    seen = set()
    for exemplar in data.exemplars:
        assert exemplar.collection is None or exemplar.collection in PRESENTATION, exemplar.title
        assert exemplar.collection != "annotations" or exemplar.kind == "search", exemplar.title
        key = (exemplar.collection, exemplar.id or exemplar.href())
        assert key not in seen, f"Duplicate exemplar {key}"
        seen.add(key)
        for search_filter in exemplar.filters:
            assert search_filter.field in str(PRESENTATION[exemplar.collection]), search_filter.field
        for reference in exemplar.docs:
            link = help_docs.doc_link(reference, {})
            assert link["slug"] in rendered, reference
            _, _, fragment = reference.partition("#")
            assert not fragment or fragment in anchors(rendered[link["slug"]]["html"]), reference
    for wanted in data.wanted:
        assert wanted.collection in PRESENTATION


@pytest.mark.parametrize(
    "entry",
    [
        {"title": "No target", "collection": "terms"},
        {"title": "Two targets", "collection": "terms", "id": "GO:1", "search": "x"},
        {"title": "No collection", "id": "GO:1"},
        {"title": "Off-site", "url": "https://example.org"},
        {"title": "Unknown field", "collection": "terms", "id": "GO:1", "featured": True},
    ],
)
def test_invalid_exemplars_are_rejected(entry):
    with pytest.raises(ValueError):
        help_docs.ExemplarFile.model_validate({"exemplars": [entry]})


def test_exemplar_links():
    exemplar = help_docs.Exemplar
    assert exemplar(title="t", collection="genes", id="HGNC:11998").href() == "/genes/HGNC%3A11998"
    assert exemplar(title="t", collection="families", id="PTHR11863", anchor="tree").href() == (
        "/families/PANTHER%3APTHR11863#tree"
    )
    search = exemplar(
        title="t",
        collection="annotations",
        filters=[{"field": "rule_violations", "values": ["GORULE:0000013"]}],
    )
    assert search.kind == "search" and search.group == "annotations"
    assert search.href() == (
        "/?collection=annotations&filters=%5B%7B%22id%22%3A%22rule_violations%22%2C%22field%22%3A"
        "%22rule_violations%22%2C%22values%22%3A%5B%22GORULE%3A0000013%22%5D%7D%5D"
    )
    view = exemplar(title="t", url="/megamodels")
    assert (view.kind, view.group, view.href()) == ("view", "analyses", "/megamodels")


def test_help_api_and_pages(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        index = client.get("/api/help").json()
        assert index["title"] == "AmiGO 3 help"
        assert {
            "slug": "reactions",
            "title": "Reactions and GO associations",
            "href": "/help/reactions",
        } in index["pages"]
        page = client.get("/api/help/reactions").json()
        assert page["source"] == "docs/reactions.md"
        assert page["source_url"].endswith("/blob/main/docs/reactions.md")
        assert {"id": "api-and-queries", "label": "API and queries", "level": 2} in page["toc"]
        assert client.get("/api/help/readme").json()["source"] == "README.md"
        for missing in ("missing", "..%2Fpyproject", "README"):
            assert client.get("/api/help/" + missing).status_code == 404
        for path in ("/help", "/help/", "/help/reactions", "/help/readme", "/help/exemplars"):
            response = client.get(path)
            assert response.status_code == 200, path
            assert '<script src="/help.js?v=' in response.text
            assert re.findall(r'<nav class="site-nav".*?</nav>', response.text) == [render_nav("/help")]
        assert "Understanding network enrichment" in client.get("/help/network-enrichment").text
        image = client.get("/help/assets/images/gocam.png")
        assert image.status_code == 200 and image.headers["content-type"] == "image/png"
        assert image.headers["content-security-policy"] == "sandbox"
        for path in (
            "/help/assets/../../pyproject.toml",
            "/help/assets/exemplars.yaml",
            "/help/assets/x.png",
        ):
            assert client.get(path).status_code == 404, path


def test_exemplars_are_checked_against_the_build(reaction_data):
    with TestClient(create_app(reaction_data, "duckdb")) as client:
        data = client.get("/api/exemplars").json()
    by_id = {e["id"]: e for e in data["exemplars"] if e["id"]}
    reaction = by_id["RHEA:23260"]
    assert reaction["available"] and reaction["missing_reason"] is None
    assert reaction["href"] == "/reactions/RHEA%3A23260" and reaction["kind"] == "record"
    assert "RHEA:23261" in reaction["why_html"] and 'href="/reactions/RHEA%3A23261"' in reaction["why_html"]
    assert reaction["docs"] == [
        {
            "ref": "reactions.md#storage-and-identity",
            "slug": "reactions",
            "href": "/help/reactions#storage-and-identity",
            "title": "Reactions and GO associations",
        }
    ]
    assert by_id["CHEBI:57540"]["available"] and by_id["CHEBI:57540"]["label"] == "NAD(+)"
    assert by_id["GO:0047034"]["label"] == "15-hydroxyicosatetraenoate dehydrogenase activity"
    assert by_id["HGNC:11998"]["available"] is False  # The fixture's genes are synthetic.
    absent = by_id["RHEA:57720"]
    assert not absent["available"] and absent["missing_reason"] == "Not found in this build"
    model = by_id["gomodel:568b0f9600000284"]
    assert not model["available"] and model["href"].endswith("#graph")
    groups = [g["name"] for g in data["groups"]]
    assert groups[:2] == ["genes", "terms"] and groups[-1] == "analyses"
    assert {"name": "analyses", "label": "Analyses and views", "loaded": True} in data["groups"]
    views = [e for e in data["exemplars"] if e["kind"] == "view"]
    assert views and all(e["available"] for e in views)
    assert data["wanted"] and data["edit_url"].endswith("/edit/main/docs/exemplars.yaml")
    # None of the featured searches matches the synthetic fixture, so none is offered.
    searches = [e for e in data["exemplars"] if e["kind"] == "search"]
    assert searches and all(e["missing_reason"] == "No matching records in this build" for e in searches)


def test_featured_searches_count_only_when_they_find_records(built_data, tmp_path, monkeypatch):
    exemplars = tmp_path / "exemplars.yaml"
    exemplars.write_text(
        """
exemplars:
  - {title: Finds a gene, collection: genes, search: GENE1}
  - {title: Finds nothing, collection: genes, search: kinase}
  - title: Filtered
    collection: annotations
    filters: [{field: species, values: [human]}]
  - title: Filtered to nothing
    collection: annotations
    filters: [{field: species, values: [nowhere]}]
  - title: Unknown field
    collection: annotations
    filters: [{field: no_such_field, values: [x]}]
"""
    )
    monkeypatch.setattr(help_docs, "EXEMPLARS", exemplars)
    with TestClient(create_app(built_data, "duckdb")) as client:
        found = {e["title"]: e["missing_reason"] for e in client.get("/api/exemplars").json()["exemplars"]}
        assert found == {
            "Finds a gene": None,
            "Finds nothing": "No matching records in this build",
            "Filtered": None,
            "Filtered to nothing": "No matching records in this build",
            "Unknown field": "No matching records in this build",
        }
        # The result is cached per file version; editing the file refreshes it.
        exemplars.write_text("exemplars:\n  - {title: Only, collection: genes, search: GENE1}\n")
        assert [e["title"] for e in client.get("/api/exemplars").json()["exemplars"]] == ["Only"]
