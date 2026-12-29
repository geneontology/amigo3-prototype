"""View profiles: resolution order, composition, and what each view hides."""

import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from amigo3 import profiles as profiles_module
from amigo3.api import create_app
from amigo3.auth import AuthConfig
from amigo3.profiles import CONFIG, COOKIE, Profiles
from amigo3.site_nav import NAV_ITEMS, render_nav
from tests.test_auth import ORIGIN, client_for, github, sign_in


@pytest.fixture
def default_view(monkeypatch):
    """The real deployment default: no AMIGO3_PROFILE."""
    monkeypatch.delenv("AMIGO3_PROFILE", raising=False)


def test_public_is_the_default_and_go_central_shows_everything(default_view):
    profiles = Profiles.from_env()
    public = profiles.view(profiles.default)
    assert public.id == "public" and public.label == "Standard"
    assert public.features == {"chat"}  # Chat is open to all.
    assert {"reports", "projects", "rules", "go_rules"} <= public.hidden["collections"]
    assert {"has_review", "review_actions", "assessments", "rule_violations"} <= public.hidden["fields"]
    assert {"gene.questions", "gene.reports", "gene.predictions"} <= public.hidden["tabs"]
    assert public.hidden["nav"] == {"/predictions"}
    # Unowned things are never hidden: genes, annotations, GO terms...
    assert not {"genes", "annotations", "terms", "gocams"} & public.hidden["collections"]
    full = profiles.view("go_central")
    assert all(not names for names in full.hidden.values())


@pytest.mark.parametrize(
    ("expression", "canonical", "features"),
    [
        ("public", "public", {"chat"}),
        ("GO_Central", "go_central", {"reviews", "curation", "predictions", "chat"}),
        ("public+reviews", "public+reviews", {"reviews", "chat"}),
        ("public reviews", "public+reviews", {"reviews", "chat"}),  # "+" decoded from a query string
        ("public+predictions+reviews", "public+reviews+predictions", {"reviews", "predictions", "chat"}),
        ("public-chat", "public-chat", set()),
        ("go_central-chat", "go_central-chat", {"reviews", "curation", "predictions"}),
        (
            "public+reviews+curation+predictions+chat",
            "go_central",
            {"reviews", "curation", "predictions", "chat"},
        ),
        ("go_central-reviews-curation-predictions", "public", {"chat"}),
        ("reviews+curation+predictions+chat", "go_central", {"reviews", "curation", "predictions", "chat"}),
        ("reviews", "reviews", {"reviews"}),
    ],
)
def test_expressions_compose_and_normalize(expression, canonical, features):
    identifier, _, on = Profiles().parse(expression)
    assert (identifier, on) == (canonical, frozenset(features))


@pytest.mark.parametrize("expression", ["", "nope", "public+", "public++reviews", "public;x", "a" * 201])
def test_invalid_expressions_are_rejected(expression):
    with pytest.raises(ValueError):
        Profiles().parse(expression)


@pytest.mark.parametrize("expression", ["-chat", "chat-chat", "-chat-reviews"])
def test_expression_that_turns_nothing_on_needs_a_profile_to_name_it(built_data, monkeypatch, expression):
    with pytest.raises(ValueError, match="name the profile it starts from, e.g. public-chat"):
        Profiles(default=expression)
    # As a starting view it stops the server; in a link it is ignored like an unknown name.
    monkeypatch.setenv("AMIGO3_PROFILE", expression)
    with pytest.raises(ValueError, match="turns nothing on"):
        create_app(built_data, "duckdb")
    monkeypatch.delenv("AMIGO3_PROFILE")
    with TestClient(create_app(built_data, "duckdb")) as client:
        view = client.get("/api/profile", params={"profile": expression}).json()
        assert (view["id"], view["source"]) == ("public", "default")
        empty = client.get("/api/profile", params={"profile": "public-chat"}).json()
        assert (empty["id"], empty["features"]) == ("public-chat", [])


def test_configuration_is_validated():
    base = json.loads(json.dumps(CONFIG))
    with pytest.raises(ValueError, match="unknown feature"):
        Profiles({**base, "profiles": {"x": {"label": "X", "features": ["missing"]}}}, default="x")
    with pytest.raises(ValueError, match="extends itself"):
        Profiles(
            {**base, "profiles": {"a": {"label": "A", "extends": "b"}, "b": {"label": "B", "extends": "a"}}}
        )
    with pytest.raises(ValueError, match="must differ"):
        Profiles({**base, "profiles": {**base["profiles"], "chat": {"label": "Chat"}}})
    with pytest.raises(ValueError, match="Unknown profile"):
        Profiles(default="nope")


def test_page_nav_and_script_follow_the_view(built_data, default_view):
    with TestClient(create_app(built_data, "duckdb")) as client:
        page = client.get("/")
        public_nav = [item for item in NAV_ITEMS if item.href != "/predictions"]
        assert re.findall(r'<nav class="site-nav".*?</nav>', page.text) == [render_nav(None, public_nav)]
        assert '<script src="/profile.js?v=' in page.text
        script = client.get("/profile.js")
        assert script.headers["cache-control"] == "no-store"
        view = json.loads(re.match(r"const AMIGO_PROFILE = (.*);\n", script.text)[1])
        assert view["id"] == "public" and view["source"] == "default"
        assert [p["id"] for p in view["choices"]["profiles"]] == ["public", "go_central"]
        assert "window.AmigoProfile" in script.text

        # A link's view applies to that page and persists, so later requests agree.
        linked = client.get("/genes/HGNC:1?profile=go_central")
        assert linked.cookies.get(COOKIE) == "go_central"
        assert re.findall(r'<nav class="site-nav".*?</nav>', linked.text) == [render_nav(None)]
        assert client.get("/api/profile").json()["source"] == "cookie"
        assert client.get("/api/profile?profile=public").json()["id"] == "public"
        # Bad or stale cookies fall back to the default instead of failing.
        client.cookies.set(COOKIE, "retired_profile")
        view = client.get("/api/profile").json()
        assert (view["id"], view["source"]) == ("public", "default")


def test_collections_hide_review_presentation_but_keep_fields_and_routes(built_data, default_view):
    with TestClient(create_app(built_data, "duckdb")) as client:
        public = client.get("/api/collections").json()
        full = client.get("/api/collections?profile=go_central").json()
        assert public["profile"] == {"id": "public", "label": "Standard"}
        genes, annotations = public["collections"]["genes"], public["collections"]["annotations"]
        assert "has_review" in full["collections"]["genes"]["facets"]
        assert "has_review" not in genes["facets"] and "has_review" not in genes["columns"]
        assert genes["fields"]["has_review"]["hidden"] is True  # Shared URLs still filter on it.
        assert "reviewed" not in genes["sort_options"] and "recommended" in genes["sort_options"]
        assert (
            genes["sort_options"]["recommended"]
            == full["collections"]["genes"]["sort_options"]["recommended"]
        )
        assert "review" not in annotations["display_presets"] and "compact" in annotations["display_presets"]
        assert "assessments" not in annotations["display_fields"]
        assert {g["id"] for g in annotations["facet_groups"]}.isdisjoint({"coverage", "review", "go_rules"})
        assert "has_review" not in annotations["dashboard"]["fields"]
        assert public["collections"]["reports"]["hidden"] is True
        assert full["collections"]["reports"]["hidden"] is False
        assert genes["hidden"] is False
        # Results do not depend on the view.
        query = {"collection": "genes", "filters": [{"id": "r", "field": "has_review", "values": [True]}]}
        assert client.post("/api/query", json=query).json()["total"] >= 1
        assert client.get("/reports/anything").status_code == 200


def test_gene_and_model_pages_read_as_unreviewed_without_reviews(built_data, default_view):
    with TestClient(create_app(built_data, "duckdb")) as client:
        full = client.get("/api/genes/HGNC:1?profile=go_central").json()
        public = client.get("/api/genes/HGNC:1").json()
        assert full["reviews"] and full["review_entries"] and full["record"]["has_review"]
        assert public["reviews"] == [] and public["review_entries"] == []
        assert public["record"]["has_review"] is False and public["record"]["review_actions"] == []
        assert len(public["annotations"]) == len(full["annotations"])
        for annotation in public["annotations"]:
            assert annotation["review_entry_ids"] == [] and annotation["review_actions"] == []
            assert not annotation["has_annotation_review"] and annotation["core_agreement"] is None
            assert not set(annotation.get("reference_status") or []) & {"MISCITED", "DISPUTED"}
        assert "has_annotation_review" not in public["annotation_collection"]["facets"]
        # A link into Questions or References asks for the documents alone, unmatched.
        linked = client.get("/api/genes/HGNC:1?include=review_documents").json()
        assert linked["reviews"] == full["reviews"]
        assert linked["review_entries"] == [] and linked["annotations"] == public["annotations"]

        model = client.get("/api/resources/gocams/gomodel:test").json()
        assert "review" not in model["documents"] and "model" in model["documents"]
        assert all(source["role"] != "review" for source in model["sources"])
        assert (
            "review"
            in client.get("/api/resources/gocams/gomodel:test?profile=go_central").json()["documents"]
        )


def test_accounts_can_be_assigned_a_default_view(built_data, tmp_path, monkeypatch, default_view):
    assignments = tmp_path / "profiles.json"
    assignments.write_text(json.dumps({"github_ids": {"1": "go_central"}}))
    monkeypatch.setenv("AMIGO3_PROFILE_ASSIGNMENTS_FILE", str(assignments))
    app = create_app(built_data, "duckdb", auth_config=AuthConfig("client", "secret", ORIGIN))
    app.state.auth.transport = httpx.MockTransport(github)
    with client_for(app) as client:
        assert client.get("/api/profile").json()["id"] == "public"
        sign_in(client, "alice", "/")  # GitHub ID 1
        view = client.get("/api/profile").json()
        assert (view["id"], view["source"], view["default"]) == ("go_central", "account", "go_central")
        # An explicit choice still wins, and remembers the account's default.
        client.cookies.set(COOKIE, "public")
        view = client.get("/api/profile").json()
        assert (view["id"], view["source"], view["default"]) == ("public", "cookie", "go_central")
        assert view["default_source"] == "account" and view["default_label"] == "GO Central"
        client.cookies.delete(COOKIE)
        # Edits apply without a restart; a malformed edit falls back to the site default.
        assignments.write_text(json.dumps({"github_ids": {"1": "public+reviews"}}))
        assert client.get("/api/profile").json()["id"] == "public+reviews"
        assignments.write_text("{not json")
        assert client.get("/api/profile").json()["id"] == "public"
    with client_for(app) as client:
        sign_in(client, "bob", "/")  # GitHub ID 2, unassigned
        assert client.get("/api/profile").json()["source"] == "default"


def test_invalid_assignments_refuse_startup(built_data, tmp_path, monkeypatch):
    assignments = tmp_path / "profiles.json"
    for content in ({"github_ids": {"alice": "public"}}, {"github_ids": {"1": "nope"}}, {"ids": {}}):
        assignments.write_text(json.dumps(content))
        monkeypatch.setenv("AMIGO3_PROFILE_ASSIGNMENTS_FILE", str(assignments))
        with pytest.raises(ValueError):
            create_app(built_data, "duckdb")


def test_presentation_never_modifies_the_catalog(built_data):
    import copy

    from amigo3.catalog import Catalog
    from amigo3.profiles import present_collections

    collections = Catalog(built_data).collections
    before = copy.deepcopy(collections)
    present_collections(collections, Profiles().view("public"))
    assert collections == before


def test_defaults_follow_the_features_that_are_on_in_any_combination():
    profiles = Profiles()
    assert profiles.view("public").defaults == {}
    central = profiles.view("go_central").defaults
    assert central["genes"] == {"facet_groups": ["review"]}
    # A view is its features: every combination with reviews on gets the same defaults.
    assert profiles.view("public+reviews").defaults == central
    assert profiles.view("go_central-chat").defaults == central
    assert profiles.view("go_central-reviews").defaults == {}
    config = json.loads(json.dumps(CONFIG))
    config["features"]["curation"]["defaults"] = {
        "genes": {"facet_groups": ["review", "coverage"], "sort": "annotations"},
        "terms": {"display": "details", "filters": {"obsolete": [False]}},
    }
    merged = Profiles(config).view("go_central").defaults
    assert merged["genes"] == {"facet_groups": ["review", "coverage"], "sort": "annotations"}
    assert merged["terms"] == {"display": "details", "filters": {"obsolete": [False]}}
    assert Profiles(config).view("public+curation").defaults["genes"]["sort"] == "annotations"


@pytest.mark.parametrize(
    "defaults",
    [{"genes": {"sort": ["x"]}}, {"genes": {"colour": "red"}}, {"genes": {"filters": {"species": "human"}}}],
)
def test_invalid_defaults_are_rejected(defaults):
    config = json.loads(json.dumps(CONFIG))
    config["features"]["reviews"]["defaults"] = defaults
    with pytest.raises(ValueError):
        Profiles(config)


def test_profiles_cannot_carry_defaults_of_their_own():
    config = json.loads(json.dumps(CONFIG))
    config["profiles"]["go_central"]["defaults"] = {"genes": {"sort": "annotations"}}
    with pytest.raises(ValueError, match="belong to features"):
        Profiles(config)


def test_shipped_defaults_name_real_options(built_data):
    """No typos: every shipped default survives presentation in a view with its feature on."""
    from amigo3.catalog import Catalog
    from amigo3.profiles import present_collection

    collections = Catalog(built_data).collections
    profiles = Profiles()
    for name in profiles.features:
        view = profiles.view(name)
        for collection, wanted in view.defaults.items():
            assert present_collection(collection, collections[collection], view)["defaults"] == wanted


def test_collections_serve_only_defaults_the_view_can_honor(built_data, monkeypatch, default_view):
    config = json.loads(json.dumps(CONFIG))
    # A starter feature that Standard (and so GO Central) turns on.
    config["features"]["starter"] = {"label": "Starter", "description": "Test defaults."}
    config["profiles"]["public"]["features"] = ["chat", "starter"]
    config["features"]["starter"]["defaults"] = {
        "genes": {
            "sort": "reviewed",
            "display": "details",
            "filters": {"species": ["human"], "has_review": [True]},
        },
        "annotations": {"display": "review", "facet_groups": ["review", "annotation"]},
    }
    monkeypatch.setattr(profiles_module, "CONFIG", config)
    with TestClient(create_app(built_data, "duckdb")) as client:
        public = client.get("/api/collections").json()["collections"]
        # Review sorts, displays, groups and fields are hidden in public, so their defaults drop.
        assert public["genes"]["defaults"] == {"display": "details", "filters": {"species": ["human"]}}
        assert public["annotations"]["defaults"] == {"facet_groups": ["annotation"]}
        central = client.get("/api/collections?profile=go_central").json()["collections"]
        # GO Central keeps the starter feature, can honor all of it, and adds the reviews groups.
        assert central["genes"]["defaults"] == {
            "sort": "reviewed",
            "display": "details",
            "filters": {"species": ["human"], "has_review": [True]},
            "facet_groups": ["review"],
        }
        assert central["terms"]["defaults"] == {}
        assert client.get("/api/profile").json()["defaults"]["genes"]["sort"] == "reviewed"


def test_every_page_route_renders_the_view(built_data, default_view):
    """A page route must pass its request to page(), or it loses the view (nav, profile.js)."""
    expected = [item.href for item in NAV_ITEMS if item.href != "/predictions"]
    paths = [
        "/",
        "/help",
        "/help/profiles",
        "/help/network-enrichment",
        "/genes/HGNC:1",
        "/terms/GO:0003674",
        "/gocams/gomodel:test",
        "/reports/x",
        "/projects/x",
        "/references/x",
        "/chat",
        "/enrichment",
        "/megamodels",
        "/predictions",
    ]
    with TestClient(create_app(built_data, "duckdb")) as client:
        for path in paths:
            text = client.get(path).text
            assert '<script src="/profile.js?v=' in text, path
            nav = re.search(r'<nav class="site-nav".*?</nav>', text)[0]
            assert re.findall(r'href="([^"]+)"', nav) == expected, path
