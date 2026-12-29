"""Proposed taxon constraints and obligate-component signatures on GO term pages."""

import itertools
import json
import shutil

import duckdb
import pytest
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.taxon_proposals import (
    blocked_annotations,
    compare_constraint,
    conflicting_annotations,
    go_constraints,
)


@pytest.fixture(scope="module")
def client(taxon_data):
    return TestClient(create_app(taxon_data, "duckdb"))


def proposals(client, term):
    response = client.get("/api/terms/" + term)
    assert response.status_code == 200
    return response.json()["taxon_proposals"]


def test_build_reports_both_sources(taxon_data):
    catalog = Catalog(taxon_data)
    report = json.loads((catalog.path / "report.json").read_text())["taxon_proposals"]
    # GO:0046425 is proposed but absent from the fixture ontology; it is kept and reported.
    assert report == {
        "sources": 2,
        "constraints": 3,
        "signatures": 4,
        "terms_not_in_ontology": ["GO:0035589", "GO:0035590", "GO:0046425"],
    }
    assert set(catalog.manifest["signature"]["taxon_proposals"]) == {
        "projects/TAXON_PATHWAY_VARIANCE/proposed_taxon_constraints.yaml",
        "projects/PATHWAY_SATISFIABILITY/taxon_absent_component/signatures.yaml",
    }


def test_builds_without_proposals_have_none(built_data):
    client = TestClient(create_app(built_data, "duckdb"))
    assert client.get("/api/terms/GO:0004672").json()["taxon_proposals"] == {
        "constraints": [],
        "signatures": [],
    }


def test_term_lists_its_proposals_with_evidence(client):
    found = proposals(client, "GO:0007259")
    assert [c["id"] for c in found["constraints"]] == ["TPV-001", "TPV-003"]
    never = found["constraints"][0]
    assert not never["inherited"]
    assert never["proposal"]["constraint"] == "never_in_taxon"
    assert never["proposal"]["taxon"] == {"id": "NCBITaxon:6231", "label": "Nematoda"}
    assert never["proposal"]["status"] == "PROPOSED"
    assert never["proposal"]["evidence"][0]["reference_id"] == "PMID:28874466"
    assert never["source_path"] == "projects/TAXON_PATHWAY_VARIANCE/proposed_taxon_constraints.yaml"
    assert client.get("/api/snapshots/" + never["source_sha256"]).text.startswith("# Proposed GO taxon")
    assert found["constraints"][1]["proposal"]["would_wrongly_block"][0]["term"].startswith("GO:0007260")


def test_listed_blocks_link_to_loaded_annotation_rows(client):
    blocks = proposals(client, "GO:0007259")["constraints"][0]["blocks"]
    loaded = {b["protein"]: b["loaded_annotations"] for b in blocks if b.get("protein")}
    # Only the IBA row for sta-1 is the block; sta-2's loaded row is IDA, not the listed IBA.
    assert [(r["gene_id"], r["evidence_code"]) for r in loaded["UniProtKB:Q9NAD6"]] == [
        ("UniProtKB:Q9NAD6", "IBA")
    ]
    assert loaded["UniProtKB:Q20977"] == []
    assert all(b["loaded_annotations"] == [] for b in blocks if not b.get("protein"))


@pytest.mark.parametrize(
    ("term", "proposal", "inherited", "genes"),
    [
        # never_in Nematoda: both worm rows, including the unlisted IDA.
        ("GO:0007259", "TPV-001", False, ["UniProtKB:Q20977", "UniProtKB:Q9NAD6"]),
        # only_in Metazoa: the yeast row reaches GO:0007259 through part_of; human and worm pass.
        ("GO:0007259", "TPV-003", False, ["PomBase:SPTEST.1"]),
        # The would-wrongly-block case: inherited from the part_of parent.
        ("GO:0007260", "TPV-003", True, ["PomBase:SPTEST.1"]),
    ],
)
def test_conflicting_loaded_annotations(client, term, proposal, inherited, genes):
    found = {c["id"]: c for c in proposals(client, term)["constraints"]}
    assert found[proposal]["inherited"] is inherited
    conflicts = found[proposal]["conflicts"]
    assert sorted(r["gene_id"] for r in conflicts["sample"]) == genes
    assert conflicts["total"] == conflicts["gene_count"] == len(genes)


@pytest.mark.parametrize(
    ("term", "proposal", "expected"),
    [
        # AIGR records no existing constraint for either; GO's own constraints say otherwise.
        (
            "GO:0007259",
            "TPV-001",
            [
                ("only_in", "NCBITaxon:2759", "GO:0007259", "tightens"),
                ("never_in", "NCBITaxon:4751", "GO:0007259", "tightens"),
                ("never_in", "NCBITaxon:6231", "GO:0007259", "duplicate"),
                ("only_in", "NCBITaxon:2759", "GO:0097696", "tightens"),
            ],
        ),
        # Compared on the proposal's own term, also when shown on a descendant.
        (
            "GO:0007260",
            "TPV-003",
            [
                ("only_in", "NCBITaxon:2759", "GO:0007259", "tightens"),
                ("never_in", "NCBITaxon:4751", "GO:0007259", "tightens"),
                ("never_in", "NCBITaxon:6231", "GO:0007259", "tightens"),
                ("only_in", "NCBITaxon:2759", "GO:0097696", "tightens"),
            ],
        ),
    ],
)
def test_proposals_are_compared_with_go_constraints(client, term, proposal, expected):
    found = {c["id"]: c for c in proposals(client, term)["constraints"]}[proposal]
    assert found["proposal"]["existing_go_constraint"] is None
    assert [
        (c["constraint_type"], c["taxon_id"], c["term_id"], c["relation"]) for c in found["go_constraints"]
    ] == expected


@pytest.mark.parametrize(
    ("constraint", "taxon", "flagged"),
    [
        # GO's "Fungi or Dictyostelium"; fission yeast is a member through its lineage.
        ("only_in_taxon", "NCBITaxon:Union_0000022", ["human"]),
        ("never_in_taxon", "NCBITaxon:Union_0000022", ["dicty", "pombe"]),
        ("only_in_taxon", "NCBITaxon:4751", ["dicty", "human"]),
        ("never_in_taxon", "NCBITaxon:44689", ["dicty"]),
        ("only_in_taxon", "NCBITaxon:Union_0000099", None),  # Its members are not loaded.
        ("never_in_taxon", "NCBITaxon:Union_0000099", None),
    ],
)
def test_conflicts_with_a_union_taxon_use_its_members(constraint, taxon, flagged):
    with duckdb.connect() as db:
        db.execute("CREATE TABLE taxa(taxon_id VARCHAR, lineage VARCHAR[])")
        db.executemany(
            "INSERT INTO taxa VALUES (?, ?)",
            [
                ("NCBITaxon:9606", ["NCBITaxon:2759", "NCBITaxon:33208"]),
                ("NCBITaxon:4896", ["NCBITaxon:2759", "NCBITaxon:4751"]),
                ("NCBITaxon:44689", ["NCBITaxon:2759"]),
            ],
        )
        db.execute("""CREATE TABLE annotations AS SELECT species AS id, species AS gene_id,
            species AS gene_symbol, species, taxon_id, 'GO:1' AS ontology_class_id, 'one' AS term_label,
            'IDA' AS evidence_code, 'X' AS assigned_by, ['GO:1'] AS isa_partof_closure, false AS negation
            FROM (VALUES ('human', 'NCBITaxon:9606'), ('pombe', 'NCBITaxon:4896'),
                         ('dicty', 'NCBITaxon:44689')) v(species, taxon_id)""")
        db.execute("""CREATE TABLE taxon_ancestors AS SELECT * FROM (VALUES
            ('NCBITaxon:4751', 'NCBITaxon:4751'), ('NCBITaxon:4751', 'NCBITaxon:Union_0000022'),
            ('NCBITaxon:44689', 'NCBITaxon:44689'), ('NCBITaxon:44689', 'NCBITaxon:Union_0000022'),
            ('NCBITaxon:Union_0000022', 'NCBITaxon:Union_0000022'),
            ('NCBITaxon:Union_0000099', 'NCBITaxon:Union_0000099')) v(taxon_id, ancestor_id)""")
        found = conflicting_annotations(db, {"constraint": constraint, "taxon": {"id": taxon}}, "GO:1")
    if flagged is None:
        assert found["total"] is None and not found["sample"]
    else:
        assert found["total"] == len(flagged) and [r["species"] for r in found["sample"]] == flagged


def test_proposals_without_go_plus_have_no_comparison():
    with duckdb.connect() as db:
        db.execute("CREATE TABLE terms(id VARCHAR, isa_partof_closure VARCHAR[])")
        proposal = {
            "go_term": {"id": "GO:0007259"},
            "constraint": "only_in_taxon",
            "taxon": {"id": "NCBITaxon:1"},
        }
        assert go_constraints(db, proposal) is None


# GO-plus's own is_a edges around some of its union taxa.
FUNGI_OR_BACTERIA = "NCBITaxon:Union_0000020"
PROKARYOTA = "NCBITaxon:Union_0000004"
TAXON_PARENTS = {
    "NCBITaxon:131567": ["NCBITaxon:1"],  # cellular organisms
    "NCBITaxon:2759": ["NCBITaxon:131567"],  # Eukaryota
    "NCBITaxon:33154": ["NCBITaxon:2759"],  # Opisthokonta
    "NCBITaxon:4751": ["NCBITaxon:33154", FUNGI_OR_BACTERIA],  # Fungi
    "NCBITaxon:33208": ["NCBITaxon:33154"],  # Metazoa
    "NCBITaxon:2": ["NCBITaxon:131567", FUNGI_OR_BACTERIA, PROKARYOTA],  # Bacteria
    "NCBITaxon:2157": ["NCBITaxon:131567", PROKARYOTA],  # Archaea
    FUNGI_OR_BACTERIA: ["NCBITaxon:Union_0000023"],  # Fungi or Bacteria or Archaea
    PROKARYOTA: ["NCBITaxon:Union_0000023"],
    "NCBITaxon:Union_0000023": ["NCBITaxon:131567"],
}


def taxon_ancestors():
    def above(taxon):
        return {taxon}.union(*(above(parent) for parent in TAXON_PARENTS.get(taxon, ())))

    return {taxon: above(taxon) for taxon in TAXON_PARENTS}


def test_comparison_matches_the_allowed_taxa_for_every_pair():
    """Nested, disjoint and partly overlapping taxa, against the sets of taxa each constraint allows."""
    ancestors = taxon_ancestors()
    # Species stand for the taxa: one in each NCBI taxon but none of its subtaxa here, and a virus.
    species = {t: above for t, above in ancestors.items() if "Union" not in t} | {"virus": {"NCBITaxon:1"}}

    def allowed(kind, taxon):
        return {s for s, above in species.items() if (taxon in above) == (kind == "only_in")}

    seen = {}
    for proposed, existing in itertools.product(("only_in", "never_in"), repeat=2):
        for taxon, other in itertools.product(ancestors, repeat=2):
            before = allowed(existing, other)
            after = before & allowed(proposed, taxon)
            expected = "implied" if after == before else "tightens" if after else "conflicts"
            if (proposed, taxon) == (existing, other):
                expected = "duplicate"
            seen[proposed, taxon, existing, other] = expected
            assert compare_constraint(proposed, taxon, existing, other, ancestors) == expected, (
                proposed,
                taxon,
                existing,
                other,
            )
    # Partly overlapping pairs always narrow what is allowed, whichever side is the union.
    eukaryota = "NCBITaxon:2759"
    for proposed, existing in itertools.product(("only_in", "never_in"), repeat=2):
        for taxon, other in (
            (eukaryota, FUNGI_OR_BACTERIA),
            (FUNGI_OR_BACTERIA, eukaryota),
            (FUNGI_OR_BACTERIA, PROKARYOTA),
        ):
            assert seen[proposed, taxon, existing, other] == "tightens"


def test_union_loaded_without_its_members_is_not_compared():
    ancestors = {"NCBITaxon:2759": {"NCBITaxon:2759"}, FUNGI_OR_BACTERIA: {FUNGI_OR_BACTERIA}}
    pair = ("NCBITaxon:2759", FUNGI_OR_BACTERIA)
    assert compare_constraint("only_in", pair[0], "only_in", pair[1], ancestors) is None
    assert compare_constraint("only_in", pair[1], "only_in", pair[0], ancestors) is None
    assert compare_constraint("only_in", pair[1], "only_in", pair[1], ancestors) == "duplicate"


def test_proposal_is_compared_with_a_partly_overlapping_go_constraint():
    with duckdb.connect() as db:
        db.execute("CREATE TABLE terms(id VARCHAR, label VARCHAR, isa_partof_closure VARCHAR[])")
        db.execute("INSERT INTO terms VALUES ('GO:1', 'a process', ['GO:1'])")
        db.execute(
            "CREATE TABLE go_taxon_constraints(term_id VARCHAR, constraint_type VARCHAR, taxon_id VARCHAR, taxon_label VARCHAR)"
        )
        db.executemany(
            "INSERT INTO go_taxon_constraints VALUES ('GO:1', ?, ?, NULL)",
            [("only_in", FUNGI_OR_BACTERIA), ("never_in", "NCBITaxon:33208")],
        )
        db.execute("CREATE TABLE taxon_ancestors(taxon_id VARCHAR, ancestor_id VARCHAR)")
        db.executemany(
            "INSERT INTO taxon_ancestors VALUES (?, ?)",
            [(taxon, ancestor) for taxon, above in taxon_ancestors().items() for ancestor in above],
        )
        proposal = {
            "go_term": {"id": "GO:1"},
            "constraint": "never_in_taxon",
            "taxon": {"id": "NCBITaxon:2759"},
        }
        assert {c["taxon_id"]: c["relation"] for c in go_constraints(db, proposal)} == {
            FUNGI_OR_BACTERIA: "tightens",
            "NCBITaxon:33208": "tightens",
        }


def test_proposals_do_not_reach_parents_or_change_annotations(client, taxon_data):
    assert proposals(client, "GO:0008150") == {"constraints": [], "signatures": []}
    parent = proposals(client, "GO:0097696")
    assert parent["constraints"] == []
    assert [s["id"] for s in parent["signatures"]] == ["stat_divergence_control"]
    rows = client.post(
        "/api/query",
        json={
            "collection": "annotations",
            "filters": [{"id": "t", "field": "ontology_class_id", "values": ["GO:0007259"]}],
        },
    ).json()
    assert rows["total"] == 3


def test_signatures_carry_genomes_and_family_oracles(client):
    signatures = proposals(client, "GO:0007259")["signatures"]
    # The JAK-STAT signature and the inherited STAT control from GO:0097696.
    assert [(s["id"], s["inherited"]) for s in signatures] == [
        ("jak_stat", False),
        ("stat_divergence_control", True),
    ]
    jak = signatures[0]
    assert jak["proposal"]["obligate_component"] == "Janus kinase (JAK)"
    assert jak["proposal"]["target_taxon"] == "NCBITaxon:44689"
    assert jak["proposal"]["control_taxon"] == "NCBITaxon:9606"
    assert jak["taxon_labels"] == {"NCBITaxon:9606": "Human"}
    assert jak["loaded_families"] == ["PANTHER:PTHR45807"]
    assert signatures[1]["loaded_families"] == []


def test_snapshot_built_before_proposals_still_serves_terms(client, taxon_data, tmp_path):
    checksum = proposals(client, "GO:0007259")["constraints"][0]["source_sha256"]
    data = tmp_path / "data"
    shutil.copytree(taxon_data, data)
    with duckdb.connect(str(Catalog(data).path / "integration.duckdb")) as db:
        db.execute("DROP TABLE taxon_proposals")
        db.execute("DROP TABLE taxon_proposal_sources")
    with TestClient(create_app(data, "duckdb")) as older:
        assert proposals(older, "GO:0007259") == {"constraints": [], "signatures": []}
        assert older.get("/api/snapshots/" + checksum).status_code == 404


def test_block_without_evidence_matches_no_rows(taxon_data):
    proposal = {"go_term": {"id": "GO:0007259"}, "blocks": [{"protein": "UniProtKB:Q9NAD6"}]}
    with duckdb.connect(str(Catalog(taxon_data).path / "integration.duckdb"), read_only=True) as db:
        assert blocked_annotations(db, proposal) == [
            {"protein": "UniProtKB:Q9NAD6", "loaded_annotations": []}
        ]
