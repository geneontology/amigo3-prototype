import math

import duckdb
import pytest
from fastapi.testclient import TestClient

from amigo3 import enrichment
from amigo3.api import create_app
from amigo3.enrichment import (
    MGSA_SEEDS,
    EnrichmentRequest,
    benjamini_hochberg,
    enrich,
    hypergeometric_sf,
    resolve_genes,
)


def exact_sf(k, population, successes, draws):
    total = math.comb(population, draws)
    return (
        sum(
            math.comb(successes, i) * math.comb(population - successes, draws - i)
            for i in range(k, min(successes, draws) + 1)
        )
        / total
    )


@pytest.mark.parametrize(
    "args", [(0, 10, 3, 4), (1, 10, 3, 4), (3, 10, 3, 4), (4, 10, 3, 4), (5, 50, 8, 12), (20, 20000, 40, 100)]
)
def test_hypergeometric_matches_exact_sum(args):
    assert hypergeometric_sf(*args) == pytest.approx(exact_sf(*args), rel=1e-9, abs=1e-300)


def test_benjamini_hochberg_counts_untested_terms():
    assert benjamini_hochberg([0.01, 0.04, 0.03], 3) == pytest.approx([0.03, 0.04, 0.04])
    # Two more tested terms without study genes (p=1) enlarge the correction.
    assert benjamini_hochberg([0.01], 5) == pytest.approx([0.05])


@pytest.fixture
def snapshot(tmp_path):
    db = duckdb.connect(str(tmp_path / "integration.duckdb"))
    db.execute("CREATE TABLE terms(id VARCHAR, label VARCHAR, aspect VARCHAR)")
    db.execute(
        """INSERT INTO terms VALUES ('GO:0008150','biological_process','P'),
        ('GO:1','parent process','P'), ('GO:2','child process','P'), ('GO:3','other process','P'),
        ('GO:9','function','F')"""
    )
    db.execute(
        """CREATE TABLE genes(id VARCHAR, symbol VARCHAR, synonyms VARCHAR[], identifiers VARCHAR[],
        species VARCHAR)"""
    )
    db.execute(
        """CREATE TABLE annotations(gene_id VARCHAR, species VARCHAR, aspect VARCHAR, negation BOOLEAN,
        evidence_code VARCHAR, isa_partof_closure VARCHAR[])"""
    )
    child = ["GO:0008150", "GO:1", "GO:2"]
    other = ["GO:0008150", "GO:3"]
    for i in range(1, 21):
        db.execute(
            "INSERT INTO genes VALUES (?, ?, ?, ?, 'human')",
            [f"HGNC:{i}", f"G{i}", ["DUP"] if i in (19, 20) else [], [f"HGNC:{i}", f"UniProtKB:P{i:05d}"]],
        )
        if i <= 5:  # Two annotations to the same closure count once per gene.
            db.execute(
                "INSERT INTO annotations VALUES (?, 'human', 'P', false, 'IDA', ?)", [f"HGNC:{i}", child]
            )
            db.execute(
                "INSERT INTO annotations VALUES (?, 'human', 'P', false, 'IEA', ?)", [f"HGNC:{i}", child]
            )
        elif i <= 18:
            db.execute(
                "INSERT INTO annotations VALUES (?, 'human', 'P', false, 'IEA', ?)", [f"HGNC:{i}", other]
            )
    db.execute("INSERT INTO annotations VALUES ('HGNC:6', 'human', 'P', true, 'IDA', ?)", [child])
    for gene, closure in (("HGNC:1", child), ("HGNC:2", child), ("HGNC:7", other)):  # PAINT rows.
        db.execute("INSERT INTO annotations VALUES (?, 'human', 'P', false, 'IBA', ?)", [gene, closure])
    db.execute("INSERT INTO genes VALUES ('PomBase:X', 'G1', [], ['PomBase:X'], 'pombe')")
    db.execute("CREATE TABLE gocams(id VARCHAR, label VARCHAR, status VARCHAR, gene_ids VARCHAR[])")
    db.execute(
        """INSERT INTO gocams VALUES
        ('gomodel:a', 'Pathway A', 'production', ['HGNC:1', 'HGNC:2', 'HGNC:3', 'HGNC:4']),
        ('gomodel:b', 'Pathway B', 'development', ['HGNC:5', 'HGNC:6', 'HGNC:7', 'HGNC:8', 'PomBase:X']),
        ('gomodel:c', '', 'production', ['HGNC:9', 'HGNC:10', 'HGNC:1']),
        ('gomodel:d', 'Pombe only', 'production', ['PomBase:X'])"""
    )
    db.close()
    return tmp_path


def test_enrichment_counts_genes_once_and_uses_annotated_background(snapshot):
    request = EnrichmentRequest(
        genes=["G1", "g2", "UniProtKB:P00003", "P00004", "G6", "G20", "nope", "G1"], species="human"
    )
    result = enrich(snapshot, request, "build")
    study = result["study"]
    assert [g["id"] for g in study["matched"]] == [
        "HGNC:1",
        "HGNC:2",
        "HGNC:3",
        "HGNC:4",
        "HGNC:6",
        "HGNC:20",
    ]
    assert {g["match"] for g in study["matched"][2:4]} == {"identifier"}
    assert study["unresolved"] == ["nope"] and study["duplicates"] == ["G1"]
    assert study["outside_background"] == ["HGNC:20"]  # No annotation; NOT rows never count.
    counts = result["counts"]
    assert counts["population"] == 18 and counts["study"] == 5
    assert counts["tests"] == 3  # Root excluded; GO:1, GO:2, GO:3 tested.
    terms = {t["id"]: t for t in result["terms"]}
    assert terms["GO:1"]["study_count"] == 4 and terms["GO:1"]["term_size"] == 5
    assert terms["GO:1"]["p_value"] == pytest.approx(exact_sf(4, 18, 5, 5))
    assert terms["GO:1"]["fold_enrichment"] == pytest.approx((4 / 5) / (5 / 18))
    assert [g["symbol"] for g in terms["GO:1"]["genes"]] == ["G1", "G2", "G3", "G4"]
    assert terms["GO:3"]["study_count"] == 1
    assert result["terms"][0]["id"] in ("GO:1", "GO:2")
    assert "GO:0008150" not in terms and "GO:9" not in terms


def test_enrichment_filters_evidence_background_and_ambiguity(snapshot):
    result = enrich(
        snapshot, EnrichmentRequest(genes=["G1", "G7", "DUP"], species="human", evidence="experimental"), "b"
    )
    assert result["counts"]["population"] == 5  # Only IDA-annotated genes remain.
    assert result["study"]["outside_background"] == ["HGNC:7"]
    assert result["study"]["ambiguous"][0]["input"] == "DUP"
    assert len(result["study"]["ambiguous"][0]["candidates"]) == 2
    custom = enrich(
        snapshot,
        EnrichmentRequest(genes=["G1", "G2"], species="human", background=["G1", "G2", "G3", "G7", "G20"]),
        "b",
    )
    assert custom["counts"]["population"] == 4
    assert custom["background"]["without_annotations"] == ["HGNC:20"]
    assert custom["parameters"]["background"] == "custom"
    sized = enrich(snapshot, EnrichmentRequest(genes=["G1"], species="human", max_term_size=5), "b")
    assert {t["id"] for t in sized["terms"]} == {"GO:1", "GO:2"} and sized["counts"]["tests"] == 2


def test_enrichment_iba_only_evidence(snapshot):
    result = enrich(
        snapshot, EnrichmentRequest(genes=["G1", "G2", "G3"], species="human", evidence="iba"), "b"
    )
    assert result["counts"]["population"] == 3  # Only IBA-annotated genes remain.
    assert result["study"]["outside_background"] == ["HGNC:3"]
    terms = {t["id"]: t for t in result["terms"]}
    assert (terms["GO:1"]["study_count"], terms["GO:1"]["term_size"]) == (2, 2)
    assert "GO:3" not in terms  # One IBA gene is below the default minimum term size.
    assert result["parameters"]["evidence"] == "iba"
    assert result["parameters"]["evidence_label"].startswith("IBA only")
    with pytest.raises(ValueError):
        enrich(snapshot, EnrichmentRequest(genes=["G1"], species="mouse"), "b")
    with pytest.raises(ValueError):
        enrich(
            snapshot, EnrichmentRequest(genes=["G1"], species="human", min_term_size=5, max_term_size=2), "b"
        )


def test_enrichment_can_exclude_anti_slim_terms(snapshot):
    request = {"genes": ["G1", "G2", "G7"], "species": "human"}
    with pytest.raises(ValueError, match="no term subsets"):
        enrich(snapshot, EnrichmentRequest(**request, exclude_anti_slim=True), "b")
    db = duckdb.connect(str(snapshot / "integration.duckdb"))
    db.execute("ALTER TABLE terms ADD COLUMN subsets VARCHAR[] DEFAULT []")
    db.execute("UPDATE terms SET subsets = ['gocheck_do_not_annotate', 'goslim_generic'] WHERE id = 'GO:1'")
    db.execute("UPDATE terms SET subsets = ['gocheck_do_not_manually_annotate'] WHERE id = 'GO:3'")
    db.close()
    plain = enrich(snapshot, EnrichmentRequest(**request), "b")
    assert plain["counts"]["tests"] == 3 and plain["parameters"]["exclusions"] == []
    result = enrich(snapshot, EnrichmentRequest(**request, exclude_anti_slim=True), "b")
    # Anti-slim terms are neither reported nor counted as tests; the background is unchanged.
    assert [t["id"] for t in result["terms"]] == ["GO:2"] and result["counts"]["tests"] == 1
    assert result["counts"]["population"] == plain["counts"]["population"]
    assert result["terms"][0]["p_value"] == pytest.approx(
        next(t for t in plain["terms"] if t["id"] == "GO:2")["p_value"]
    )
    assert result["parameters"]["exclusions"] == ["Exclude anti-slim terms"]
    # GO-CAM models have no subsets, so the flag does not apply and is rejected.
    with pytest.raises(ValueError, match="exclude_anti_slim does not apply to GO-CAM models"):
        EnrichmentRequest(**request, target="gocam", exclude_anti_slim=True)


def test_enrichment_can_exclude_review_flagged_annotations(snapshot):
    request = {"genes": ["G1", "G2", "G3"], "species": "human", "evidence": "experimental"}
    with pytest.raises(ValueError, match="no annotation reviews"):
        enrich(snapshot, EnrichmentRequest(**request, exclude_review_flagged=True), "b")
    db = duckdb.connect(str(snapshot / "integration.duckdb"))
    db.execute("ALTER TABLE annotations ADD COLUMN review_actions VARCHAR[] DEFAULT []")
    # G1's only experimental annotation is flagged REMOVE. G2's is marked over-annotated by one
    # assessment and accepted by another; any flag excludes it. G3's MODIFY is not a flag.
    for gene, actions in (("HGNC:1", ["REMOVE"]), ("HGNC:2", ["ACCEPT", "MARK_AS_OVER_ANNOTATED"])):
        db.execute(
            "UPDATE annotations SET review_actions = ? WHERE gene_id = ? AND evidence_code = 'IDA'",
            [actions, gene],
        )
    db.execute("UPDATE annotations SET review_actions = ['MODIFY'] WHERE gene_id = 'HGNC:3'")
    db.close()
    plain = enrich(snapshot, EnrichmentRequest(**request), "b")
    assert plain["counts"]["population"] == 5 and plain["counts"]["study"] == 3
    result = enrich(snapshot, EnrichmentRequest(**request, exclude_review_flagged=True), "b")
    assert result["counts"]["population"] == 3
    assert result["study"]["outside_background"] == ["HGNC:1", "HGNC:2"]
    assert result["parameters"]["exclusions"] == ["Exclude annotations flagged by AI gene review"]
    # With all evidence, unflagged IEA annotations still place G1 and G2 on their terms.
    kept = enrich(
        snapshot, EnrichmentRequest(**request | {"evidence": "all"}, exclude_review_flagged=True), "b"
    )
    assert kept["counts"]["population"] == 18 and kept["study"]["outside_background"] == []


def test_gocam_enrichment_uses_model_genes_and_model_background(snapshot):
    result = enrich(
        snapshot, EnrichmentRequest(genes=["G1", "G2", "G3", "G12"], species="human", target="gocam"), "b"
    )
    assert result["counts"]["population"] == 10  # Human genes in any model; pombe member ignored.
    assert result["counts"]["study"] == 3 and result["study"]["outside_background"] == ["HGNC:12"]
    assert result["counts"]["tests"] == 3  # The pombe-only model has no human members.
    models = {m["id"]: m for m in result["terms"]}
    assert set(models) == {"gomodel:a", "gomodel:c"}
    a = models["gomodel:a"]
    assert (a["label"], a["status"], a["study_count"], a["term_size"]) == ("Pathway A", "production", 3, 4)
    assert a["p_value"] == pytest.approx(exact_sf(3, 10, 4, 3))
    assert models["gomodel:c"]["label"] == "gomodel:c"  # Untitled models fall back to their ID.
    assert result["terms"][0]["id"] == "gomodel:a"
    assert result["parameters"]["background"] == "genes in any GO-CAM model in species"
    # Aspect and evidence presets do not change GO-CAM membership, so they are neither
    # accepted nor reported.
    assert not {"aspect", "evidence", "aspect_label", "evidence_label", "exclusions"} & set(
        result["parameters"]
    )
    with pytest.raises(ValueError, match="aspect, evidence do not apply"):
        EnrichmentRequest(genes=["G1"], species="human", target="gocam", aspect="C", evidence="experimental")


def test_tests_are_counted_even_when_no_tested_set_holds_a_study_gene(snapshot):
    # G6 is only in GO:3 (13 genes), which is over the bound; GO:1 and GO:2 are still tested.
    result = enrich(snapshot, EnrichmentRequest(genes=["G6"], species="human", max_term_size=10), "b")
    assert result["terms"] == [] and result["counts"]["study"] == 1
    assert result["counts"]["tests"] == 2 and result["counts"]["terms_with_study_genes"] == 0


def test_aliases_of_one_gene_are_one_study_member_and_reported_as_duplicates(snapshot):
    request = EnrichmentRequest(
        genes=["G1", "HGNC:1", "P00001", "G2"], species="human", background=["G1", "HGNC:1", "G2", "G6"]
    )
    result = enrich(snapshot, request, "b")
    assert [(g["input"], g["id"]) for g in result["study"]["matched"]] == [("G1", "HGNC:1"), ("G2", "HGNC:2")]
    assert result["study"]["duplicates"] == ["HGNC:1", "P00001"]
    assert result["counts"]["study"] == 2
    assert [g["id"] for g in result["background"]["matched"]] == ["HGNC:1", "HGNC:2", "HGNC:6"]
    assert result["background"]["duplicates"] == ["HGNC:1"]


def test_identifiers_match_case_insensitively_only_when_nothing_else_does(snapshot):
    db = duckdb.connect(str(snapshot / "integration.duckdb"))
    # Two records whose identifiers differ only in case, and a symbol spelled like an accession.
    db.execute("INSERT INTO genes VALUES ('X:Ab', 'CASE1', [], ['X:Ab'], 'human')")
    db.execute("INSERT INTO genes VALUES ('X:aB', 'CASE2', [], ['X:aB'], 'human')")
    db.execute("INSERT INTO genes VALUES ('HGNC:99', 'p00005', [], ['HGNC:99'], 'human')")
    study = resolve_genes(
        db, "human", ["p00003", "uniprotkb:p00002", "hgnc:4", "X:Ab", "x:ab", "P00005", "nope"]
    )
    db.close()
    assert [(g["input"], g["id"], g["match"]) for g in study["matched"]] == [
        ("p00003", "HGNC:3", "identifier"),
        ("uniprotkb:p00002", "HGNC:2", "identifier"),
        ("hgnc:4", "HGNC:4", "identifier"),
        ("X:Ab", "X:Ab", "identifier"),  # An exact identifier is never ambiguous with a case variant.
        ("P00005", "HGNC:5", "identifier"),  # Nor does it lose to a symbol.
    ]
    assert study["unresolved"] == ["nope"] and study["duplicates"] == ["x:ab"]
    db = duckdb.connect(str(snapshot / "integration.duckdb"), read_only=True)
    folded = resolve_genes(db, "human", ["x:AB", "p00005"])
    db.close()
    assert folded["matched"] == [{"input": "p00005", "id": "HGNC:99", "symbol": "p00005", "match": "symbol"}]
    assert [c["id"] for c in folded["ambiguous"][0]["candidates"]] == ["X:Ab", "X:aB"]
    assert folded["ambiguous"][0]["match"] == "identifier"


def test_genes_with_only_no_data_annotations_leave_the_default_background(snapshot):
    before = enrich(snapshot, EnrichmentRequest(genes=["G1", "G2"], species="human"), "b")
    with duckdb.connect(str(snapshot / "integration.duckdb")) as db:
        for gene, aspect in (("HGNC:19", "P"), ("HGNC:20", "P"), ("HGNC:1", "P"), ("HGNC:2", "F")):
            db.execute(
                "INSERT INTO annotations VALUES (?, 'human', ?, false, 'ND', ['GO:0008150'])", [gene, aspect]
            )
        # A NOT annotation is not data for the gene either.
        db.execute("INSERT INTO annotations VALUES ('HGNC:20', 'human', 'P', true, 'IDA', ['GO:1'])")
    request = {"genes": ["G1", "G2", "HGNC:19"], "species": "human"}
    result = enrich(snapshot, EnrichmentRequest(**request), "b")
    # G19 and G20 have nothing else; G1 has other annotations, and G2's ND is in another aspect.
    assert result["counts"]["population"] == before["counts"]["population"] == 18
    assert result["counts"]["no_data_genes"] == 2 and before["counts"]["no_data_genes"] == 0
    assert result["study"]["outside_background"] == ["HGNC:19"]
    assert result["terms"] == before["terms"]
    assert "without 2 known only as having no data (ND)" in result["parameters"]["background"]
    # Filters that leave ND out anyway have nothing to remove.
    experimental = enrich(snapshot, EnrichmentRequest(**request, evidence="experimental"), "b")
    assert experimental["counts"]["no_data_genes"] == 0
    # In a list of measured genes they count: the user says they could have been in the study.
    custom = enrich(snapshot, EnrichmentRequest(**request, background=["G1", "G2", "G7", "HGNC:19"]), "b")
    assert custom["counts"]["population"] == 4 and custom["study"]["outside_background"] == []
    assert custom["counts"]["no_data_genes"] == 0 and custom["background"]["without_annotations"] == []


def test_an_empty_custom_background_is_not_the_default_background(snapshot):
    default = enrich(snapshot, EnrichmentRequest(genes=["G1", "G2"], species="human"), "b")
    assert default["background"] is None and default["counts"]["population"] == 18
    empty = enrich(snapshot, EnrichmentRequest(genes=["G1", "G2"], species="human", background=[]), "b")
    assert empty["parameters"]["background"] == "custom" and empty["background"]["matched"] == []
    assert empty["counts"]["population"] == 0 and empty["counts"]["study"] == 0 and empty["terms"] == []
    assert empty["study"]["outside_background"] == ["HGNC:1", "HGNC:2"]


def test_mgsa_merges_identical_sets_onto_the_most_specific_term(snapshot):
    request = EnrichmentRequest(genes=["G1", "G2", "G3", "G4", "G7"], species="human", method="mgsa")
    # The fixture has no term closures, so ties fall back to the lowest ID.
    plain = enrich(snapshot, request, "b")
    assert {t["id"] for t in plain["terms"]} == {"GO:1", "GO:3"}
    db = duckdb.connect(str(snapshot / "integration.duckdb"))
    db.execute("ALTER TABLE terms ADD COLUMN isa_partof_closure VARCHAR[]")
    db.execute("UPDATE terms SET isa_partof_closure = ['GO:2', 'GO:1', 'GO:0008150'] WHERE id = 'GO:2'")
    db.execute("UPDATE terms SET isa_partof_closure = [id, 'GO:0008150'] WHERE id <> 'GO:2'")
    db.close()
    result = enrich(snapshot, request, "b")
    terms = {t["id"]: t for t in result["terms"]}
    # GO:1 and GO:2 hold the same genes, so they are one variable shown on the child.
    assert set(terms) == {"GO:2", "GO:3"}
    assert terms["GO:2"]["equivalents"] == [{"id": "GO:1", "label": "parent process"}]
    assert terms["GO:2"]["study_count"] == 4 and "fdr" in terms["GO:2"]
    assert all(0 <= t["posterior"] <= 1 for t in result["terms"])
    posteriors = [t["posterior"] for t in result["terms"]]
    assert posteriors == sorted(posteriors, reverse=True)
    assert result["mgsa"]["modeled_terms"] == 2
    # Three sets hold study genes, as the hypergeometric test reports; the merge leaves two rows.
    assert result["counts"]["terms_with_study_genes"] == 3
    assert (
        enrich(snapshot, request.model_copy(update={"method": "hypergeometric"}), "b")["counts"]
        == (result["counts"])
    )
    assert result["parameters"]["method_label"].startswith("Model-based")
    assert enrich(snapshot, request, "b") == result  # Seeded, so reproducible.


def test_mgsa_averages_chains_and_reports_their_spread(snapshot, monkeypatch):
    # GO:1 and GO:2 hold the same genes; each chain scores the merged row and GO:3 differently.
    def fit(pairs, study, *, seed, **options):
        high = seed % 2
        rows = [
            {"id": "GO:3", "posterior": 0.6 if high else 0.4, "equivalent_ids": []},
            {"id": "GO:1", "posterior": 1.0 if high else 0.2, "equivalent_ids": ["GO:2"]},
        ]
        stats = {"modeled_terms": 2, "samples": 200, "burn": 20, "acceptance_rate": 0.1 + 0.2 * high}
        return {"terms": sorted(rows, key=lambda r: -r["posterior"]), "stats": stats}

    monkeypatch.setattr(enrichment.genesets, "mgsa", fit)
    monkeypatch.setattr(enrichment, "MGSA_SEEDS", (1, 2, 3, 4))
    result = enrich(snapshot, EnrichmentRequest(genes=["G1", "G7"], species="human", method="mgsa"), "b")
    first, second = result["terms"]
    assert first["id"] == "GO:1" and [e["id"] for e in first["equivalents"]] == ["GO:2"]
    assert first["posterior"] == pytest.approx(0.6) and second["posterior"] == pytest.approx(0.5)
    assert first["posterior_sd"] == pytest.approx(0.8 / math.sqrt(3))  # Sample SD of 1, .2, 1, .2.
    assert (first["posterior_min"], first["posterior_max"]) == (0.2, 1.0)
    assert result["mgsa"] == {
        "modeled_terms": 2, "samples": 800, "burn": 80, "acceptance_rate": pytest.approx(0.2),
        "chains": 4, "seeds": [1, 2, 3, 4],
    }  # fmt: skip


@pytest.fixture
def rival_explanations(tmp_path):
    """Study genes that one broad term, or two specific ones, explain about equally well (twice over)."""
    sets, genes, unrelated = {}, [], 0
    for module in ("a", "b"):
        half = [[f"{module}{half}{i}" for i in range(6)] for half in ("x", "y")]
        genes += [*half[0], *half[1]]
        for name, members, others in (("broad", sum(half, []), 6), ("x", half[0], 2), ("y", half[1], 2)):
            sets[f"GO:{name}-{module}"] = members + [f"other{unrelated + i}" for i in range(others)]
            unrelated += others
    universe = {g for members in sets.values() for g in members} | {f"background{i}" for i in range(400)}
    db = duckdb.connect(str(tmp_path / "integration.duckdb"))
    db.execute("CREATE TABLE terms(id VARCHAR, label VARCHAR, aspect VARCHAR)")
    db.execute(
        "CREATE TABLE genes(id VARCHAR, symbol VARCHAR, synonyms VARCHAR[], identifiers VARCHAR[], species VARCHAR)"
    )
    db.execute(
        """CREATE TABLE annotations(gene_id VARCHAR, species VARCHAR, aspect VARCHAR, negation BOOLEAN,
        evidence_code VARCHAR, isa_partof_closure VARCHAR[])"""
    )
    db.executemany("INSERT INTO terms VALUES (?, ?, 'P')", [(t, t) for t in ["GO:0008150", *sets]])
    db.executemany("INSERT INTO genes VALUES (?, ?, [], [], 'human')", [(g, g) for g in sorted(universe)])
    db.executemany(
        "INSERT INTO annotations VALUES (?, 'human', 'P', false, 'IDA', ?)",
        [(g, ["GO:0008150", *(t for t in sets if g in sets[t])]) for g in sorted(universe)],
    )
    db.close()
    return tmp_path, EnrichmentRequest(genes=genes, species="human", method="mgsa")


def test_mgsa_terms_do_not_depend_on_the_seeds_when_chains_disagree(rival_explanations, monkeypatch):
    path, request = rival_explanations
    runs = []
    # The seeds in use, and five disjoint groups. Alone, seeds 3 and 4, which lead two groups, pass other terms.
    for seeds in [MGSA_SEEDS, *(tuple(range(first, 41, 5)) for first in range(1, 6))]:
        assert len(seeds) == len(MGSA_SEEDS)
        monkeypatch.setattr(enrichment, "MGSA_SEEDS", seeds)
        runs.append({t["id"]: t for t in enrich(path, request, "b")["terms"]})
    # A single chain can settle on the broad term or on the specific ones, so one seed is not enough...
    for module in ("a", "b"):
        assert min(r[f"GO:broad-{module}"]["posterior_min"] for r in runs) < 0.1
        assert max(r[f"GO:broad-{module}"]["posterior_max"] for r in runs) > 0.9
    # ...but the average prefers the specific terms whichever seeds are used.
    for run in runs:
        passing = {term for term, t in run.items() if t["posterior"] >= 0.5}
        assert passing == {"GO:x-a", "GO:y-a", "GO:x-b", "GO:y-b"}


def test_mgsa_scores_gocam_models(snapshot):
    result = enrich(
        snapshot,
        EnrichmentRequest(genes=["G1", "G2", "G3"], species="human", target="gocam", method="mgsa"),
        "b",
    )
    assert result["terms"][0]["id"] == "gomodel:a"
    assert all(0 <= t["posterior"] <= 1 for t in result["terms"])


def test_gocam_enrichment_requires_models(tmp_path):
    db = duckdb.connect(str(tmp_path / "integration.duckdb"))
    db.execute(
        "CREATE TABLE genes(id VARCHAR, symbol VARCHAR, synonyms VARCHAR[], identifiers VARCHAR[], species VARCHAR)"
    )
    db.execute("INSERT INTO genes VALUES ('HGNC:1', 'G1', [], [], 'human')")
    db.close()
    with pytest.raises(ValueError, match="no GO-CAM models"):
        enrich(tmp_path, EnrichmentRequest(genes=["G1"], species="human", target="gocam"))


def test_enrichment_api_and_page(built_data):
    with TestClient(create_app(built_data, "duckdb")) as client:
        options = client.get("/api/enrichment").json()
        assert {s["value"] for s in options["species"]} == {"human", "pombe"}
        assert set(options["aspects"]) == {"P", "F", "C"}
        assert set(options["targets"]) == {"go", "gocam", "neighborhood"}
        assert set(options["methods"]) == {"hypergeometric", "mgsa", "network", "neighborhood"}
        assert set(options["evidence"]) == {"all", "no_iea", "experimental", "iba"}
        assert {s["value"]: s["gocam_genes"] for s in options["species"]} == {"human": 2, "pombe": 0}
        assert set(options["exclusions"]) == {"exclude_anti_slim", "exclude_review_flagged"}
        assert all(e["label"] and e["description"] for e in options["exclusions"].values())
        models = client.post(
            "/api/enrichment",
            json={"genes": ["GENE1", "GENE3"], "species": "human", "target": "gocam", "min_term_size": 1},
        ).json()
        # GENE2 is a model participant (input), so it is in the GO-CAM background.
        assert models["counts"]["population"] == 2 and models["counts"]["study"] == 1
        assert models["terms"][0]["id"] == "gomodel:test"
        assert models["terms"][0]["label"] == "Test causal model"
        assert models["study"]["outside_background"] == ["HGNC:3"]
        response = client.post(
            "/api/enrichment",
            json={
                "genes": ["GENE1", "GENE2", "GENE3"],
                "species": "human",
                "aspect": "F",
                "min_term_size": 1,
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["build_id"] == options["build_id"]
        # GENE2 has only a NOT annotation and GENE3 none: neither is in the background.
        assert data["counts"]["population"] == data["counts"]["study"] == 1
        assert sorted(data["study"]["outside_background"]) == ["HGNC:2", "HGNC:3"]
        assert all(t["p_value"] == 1 for t in data["terms"])
        iba = client.post("/api/enrichment", json={"genes": ["GENE1"], "species": "human", "evidence": "iba"})
        assert iba.status_code == 200 and iba.json()["parameters"]["evidence"] == "iba"
        bogus = client.post("/api/enrichment", json={"genes": ["GENE1"], "species": "human", "evidence": "x"})
        assert bogus.status_code == 422
        both = {"exclude_anti_slim": True, "exclude_review_flagged": True}
        flagged = client.post(
            "/api/enrichment",
            json={"genes": ["GENE1"], "species": "human", "aspect": "F", "min_term_size": 1, **both},
        )
        assert flagged.status_code == 200
        assert len(flagged.json()["parameters"]["exclusions"]) == 2
        bad = client.post("/api/enrichment", json={"genes": ["GENE1"], "species": "human", "view": "other"})
        assert bad.status_code == 422
        assert client.post("/api/enrichment", json={"genes": [], "species": "human"}).status_code == 422
        page = client.get("/enrichment")
        assert page.status_code == 200 and "/enrichment.js?v=" in page.text
