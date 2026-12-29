import hashlib
import json
import shutil
from pathlib import Path

import duckdb
import pytest
import yaml
from fastapi.testclient import TestClient

from amigo3 import go_rules
from amigo3.api import create_app
from amigo3.build import build
from amigo3.catalog import Catalog
from amigo3.sources import write_json
from tests.conftest import gaf

TERMS = """
[Term]
id: GO:0008150
name: biological_process
namespace: biological_process
subset: gocheck_do_not_annotate

[Term]
id: GO:0006950
name: response to stress
namespace: biological_process
is_a: GO:0008150 ! biological_process

[Term]
id: GO:0005575
name: cellular_component
namespace: cellular_component

[Term]
id: GO:0005622
name: intracellular anatomical structure
namespace: cellular_component
subset: gocheck_do_not_manually_annotate
is_a: GO:0005575 ! cellular_component

[Term]
id: GO:0005488
name: binding
namespace: molecular_function
is_a: GO:0003674 ! molecular function

[Term]
id: GO:0005515
name: protein binding
namespace: molecular_function
is_a: GO:0005488 ! binding

[Term]
id: GO:0003824
name: catalytic activity
namespace: molecular_function
is_a: GO:0003674 ! molecular function

[Term]
id: GO:0016740
name: transferase activity
namespace: molecular_function
is_a: GO:0003824 ! catalytic activity

[Term]
id: GO:0009274
name: peptidoglycan-based cell wall
namespace: cellular_component
is_a: GO:0005575 ! cellular_component

[Term]
id: GO:0009275
name: Gram-positive-bacterium-type cell wall
namespace: cellular_component
is_a: GO:0009274 ! peptidoglycan-based cell wall

[Term]
id: GO:0032501
name: multicellular organismal process
namespace: biological_process
is_a: GO:0008150 ! biological_process

[Term]
id: GO:0048731
name: system development
namespace: biological_process
is_a: GO:0032501 ! multicellular organismal process
"""

OBO = "http://purl.obolibrary.org/obo/"
# GO-plus fragment: only in Bacteria (in_taxon edge) and never in fission yeast
# (property value), each inherited by an is_a child; a small NCBITaxon tree, with a
# label only for Bacteria.
GO_PLUS = {
    "graphs": [
        {
            "nodes": [
                {"id": OBO + "NCBITaxon_2", "lbl": "Bacteria"},
                {
                    "id": OBO + "GO_0032501",
                    "meta": {
                        "basicPropertyValues": [{"pred": OBO + "RO_0002161", "val": OBO + "NCBITaxon_4896"}]
                    },
                },
            ],
            "edges": [{"sub": OBO + "GO_0009274", "pred": OBO + "RO_0002162", "obj": OBO + "NCBITaxon_2"}]
            + [
                {"sub": OBO + f"NCBITaxon_{child}", "pred": "is_a", "obj": OBO + f"NCBITaxon_{parent}"}
                for child, parent in (
                    (9606, 33208),
                    (33208, 2759),
                    (4896, 4751),
                    (4751, 2759),
                    (2759, 131567),
                    (2, 131567),
                )
            ],
        }
    ]
}

# Reference -> (source, term, evidence, NOT, expected rule violations)
TAXON_CASES = {
    "PMID:9100001": ("human_gaf", "GO:0009275", "IDA", False, {"GORULE:0000013"}),
    "PMID:9100002": ("human_gaf", "GO:0009275", "IDA", True, set()),
    "PMID:9100003": ("human_gaf", "GO:0048731", "IMP", False, set()),
    "PMID:9100004": ("pombe_gaf", "GO:0048731", "IEA", False, {"GORULE:0000013"}),
    "PMID:9100005": ("pombe_gaf", "GO:0009274", "ISS", False, {"GORULE:0000013"}),
}

# Reference -> (term, evidence, with/from, NOT, assigned_by, expected rule violations)
CASES = {
    "PMID:9000001": ("GO:0005515", "IPI", "UniProtKB:P00001", True, "TestDB", {"GORULE:0000002"}),
    "PMID:9000002": ("GO:0005515", "IEA", "InterPro:IPR000001", False, "TestDB", {"GORULE:0000005"}),
    "PMID:9000003": ("GO:0005515", "IPI", "UniProtKB:P00001", False, "TestDB", set()),
    "PMID:9000004": ("GO:0005515", "IDA", "UniProtKB:P00001", False, "TestDB", {"GORULE:0000017"}),
    "PMID:9000005": ("GO:0006950", "IEP", "", False, "TestDB", set()),
    "PMID:9000006": ("GO:0005488", "IEP", "", False, "TestDB", {"GORULE:0000006"}),
    "PMID:9000007": ("GO:0005488", "IEP", "", False, "GOC", set()),
    "PMID:9000008": ("GO:0016740", "IPI", "UniProtKB:P00001", False, "TestDB", {"GORULE:0000007"}),
    "PMID:9000009": ("GO:0008150", "IDA", "", False, "TestDB", {"GORULE:0000008"}),
    "PMID:9000010": ("GO:0005622", "IEA", "", False, "TestDB", set()),
    "PMID:9000011": ("GO:0005622", "IDA", "", False, "TestDB", {"GORULE:0000008"}),
    "PMID:9000012": ("GO:0006950", "IC", "GO:0006950", False, "TestDB", {"GORULE:0000016"}),
    "PMID:9000013": ("GO:0006950", "IC", "GO:0005488", False, "TestDB", set()),
    "PMID:9000014": ("GO:0006950", "IC", "", False, "TestDB", {"GORULE:0000016"}),
    "PMID:9000015": ("GO:0005515", "IPI", "", False, "TestDB", {"GORULE:0000018"}),
    "PMID:9000016": ("GO:0005515", "ISS", "", True, "TestDB", {"GORULE:0000002", "GORULE:0000005"}),
}


def case_line(reference, term, evidence, with_from, negated, assigned_by):
    fields = gaf(
        "UniProtKB:P00002",
        "GENE2",
        term,
        evidence=evidence,
        relation="NOT|enables" if negated else "enables",
        with_from=with_from,
        reference=reference,
    ).split("\t")
    fields[14] = assigned_by
    return "\t".join(fields)


@pytest.fixture(scope="module")
def rule_data(built_data, tmp_path_factory):
    data = tmp_path_factory.mktemp("go-rules") / "data"
    shutil.copytree(built_data, data)
    manifest = json.loads((data / "sources.json").read_text())
    taxon_lines = {"human_gaf": "", "pombe_gaf": ""}
    for reference, (source, term, evidence, negated, _) in TAXON_CASES.items():
        human = source == "human_gaf"
        taxon_lines[source] += (
            gaf(
                "UniProtKB:P00002" if human else "PomBase:SPTEST.1",
                "GENE2" if human else "test1",
                term,
                evidence=evidence,
                relation="NOT|enables" if negated else "enables",
                species="human" if human else "pombe",
                reference=reference,
            )
            + "\n"
        )
    for source, content in (
        ("go", TERMS),
        (
            "human_gaf",
            "".join(case_line(ref, *case[:5]) + "\n" for ref, case in CASES.items())
            + taxon_lines["human_gaf"],
        ),
        ("pombe_gaf", taxon_lines["pombe_gaf"]),
    ):
        path = data / manifest[source]["path"]
        with path.open("a") as stream:
            stream.write(content)
        manifest[source]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    for identifier, kind, content in (
        ("go_plus", "go_plus_json", json.dumps(GO_PLUS)),
        # Cell-type import needs CL alongside GO-plus; its own tests cover it.
        ("cl", "cl_json", (Path(__file__).parent / "fixtures/cell-types.json").read_text()),
    ):
        path = data / f"{identifier}.json"
        path.write_text(content)
        manifest[identifier] = {
            "id": identifier,
            "kind": kind,
            "path": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "url": f"https://example.org/{identifier}",
        }
    write_json(data / "sources.json", manifest)
    build(data, repository=data / "review_repo")
    return data


def test_each_rule_flags_exactly_its_failing_annotations(rule_data):
    catalog = Catalog(rule_data)
    with duckdb.connect(str(catalog.path / "integration.duckdb"), read_only=True) as db:
        rows = db.execute(
            'SELECT "references"[1], rule_violations, has_rule_violation, rule_violation_groups FROM annotations'
        ).fetchall()
        base = db.execute(
            "SELECT ontology_class_id, evidence_code, rule_violations FROM annotations "
            "WHERE NOT starts_with(\"references\"[1], 'PMID:9') ORDER BY ALL"
        ).fetchall()
    found = {reference: (set(rules), flag, set(groups)) for reference, rules, flag, groups in rows}
    # Overlay, never filter: every source row survives, including failures.
    assert len(rows) == 4 + len(CASES) + len(TAXON_CASES)
    fail_modes = {r["id"]: r["effective_fail_mode"] for r in go_rules.rule_definitions()}
    assert fail_modes["GORULE:0000013"] == "mixed"
    for reference, case in {**CASES, **TAXON_CASES}.items():
        expected = case[-1]
        rules, flag, groups = found[reference]
        assert rules == expected, reference
        assert flag == bool(expected)
        assert groups == rules | {"fail_mode:" + fail_modes[r] for r in rules}, reference
    # Of the shared fixture rows, only the IDA carrying a with/from value fails.
    assert base == [
        ("GO:0003674", "IDA", ["GORULE:0000017"]),
        ("GO:0004672", "IDA", []),
        ("GO:0004672", "IDA", []),
        ("GO:0016301", "IEA", []),
    ]


def test_rule_records_keep_upstream_metadata_and_counts(rule_data):
    with TestClient(create_app(rule_data, "duckdb")) as c:
        result = c.post("/api/query", json={"collection": "go_rules", "page": {"size": 100}}).json()
        upstream = yaml.safe_load(go_rules.UPSTREAM_PATH.read_text())
        assert result["total"] == len(upstream["rules"])
        records = {r["id"]: r for r in result["hits"]}
        checked = {r for r, record in records.items() if record["is_checked"]}
        assert checked == set(yaml.safe_load(go_rules.CHECKS_PATH.read_text())["checks"])
        assert records["GORULE:0000005"]["violation_count"] == 2
        assert records["GORULE:0000008"]["violating_species"] == ["human"]
        # ontobio runs GORULE:0000016 as soft; go-site metadata says hard.
        assert records["GORULE:0000016"]["fail_mode"] == "soft"
        assert records["GORULE:0000016"]["upstream_fail_mode"] == "hard"
        assert records["GORULE:0000016"]["violation_count"] == 2
        # Unchecked rules carry no counts rather than a misleading zero.
        assert records["GORULE:0000015"]["violation_count"] is None
        assert not records["GORULE:0000015"]["is_checked"]

        detail = c.get("/api/resources/go_rules/GORULE:0000005").json()
        assert detail["breakdowns"]["evidence_code"] == [
            {"value": "IEA", "count": 1},
            {"value": "ISS", "count": 1},
        ]
        assert {a["gene_symbol"] for a in detail["sample"]} == {"GENE2"}
        assert c.get("/go_rules/GORULE:0000005").status_code == 200


def test_violations_facet_filter_and_chart(rule_data):
    catalog = Catalog(rule_data)
    annotations = catalog.collections["annotations"]
    hierarchy = annotations["hierarchies"]["rule_violation_groups"]
    assert hierarchy["nodes"]["GORULE:0000005"]["parents"] == ["fail_mode:soft"]
    assert hierarchy["nodes"]["fail_mode:hard"]["parents"] == []
    assert "rule_violation_groups" in annotations["dashboard"]["fields"]
    with TestClient(create_app(rule_data, "duckdb")) as c:

        def query(**extra):
            return c.post("/api/query", json={"collection": "annotations", **extra}).json()

        hard = query(filters=[{"id": "r", "field": "rule_violation_groups", "values": ["fail_mode:hard"]}])
        assert hard["total"] == 3
        chart = query(
            filters=[{"id": "v", "field": "has_rule_violation", "values": [True]}],
            breakdowns={
                "rules": {"field": "rule_violation_groups", "split_by": "evidence_code", "limit": 20}
            },
        )
        buckets = {b["value"]: b for b in chart["breakdowns"]["rules"]["buckets"]}
        assert buckets["GORULE:0000008"]["count"] == 2
        # The shared fixture's IDA-with-with/from row adds one GORULE:0000017 failure.
        assert chart["total"] == 1 + sum(1 for case in {**CASES, **TAXON_CASES}.values() if case[-1])
        assert buckets["GORULE:0000017"]["count"] == 2


def test_taxon_rule_needs_go_plus_and_reports_coverage(rule_data, built_data):
    with TestClient(create_app(rule_data, "duckdb")) as c:
        record = c.get("/api/resources/go_rules/GORULE:0000013").json()["record"]
        assert record["is_checked"] and record["violation_count"] == 3
        assert (record["fail_mode"], record["upstream_fail_mode"]) == ("mixed", "soft")
        assert record["violating_species"] == ["human", "pombe"]
        report = c.get("/api/report").json()["go_rules"]
        assert report["taxon_constraints"]["only_in_taxon"] == 1
        assert report["taxon_constraints"]["never_in_taxon"] == 1
        assert report["taxon_constraints"]["unresolved_annotation_taxa"] == []
    # Without a GO-plus snapshot the rule is not run: no counts, and the reason is shown.
    with TestClient(create_app(built_data, "duckdb")) as c:
        record = c.get("/api/resources/go_rules/GORULE:0000013").json()["record"]
        assert not record["is_checked"] and record["violation_count"] is None
        assert "Not run in this build" in record["check_note"]
        assert "GORULE:0000013" in c.get("/api/report").json()["go_rules"]["skipped_rules"]


@pytest.mark.parametrize(
    ("term", "constraint", "source", "violations"),
    [
        ("GO:0009274", ("only_in", "NCBITaxon:2", "Bacteria"), "GO:0009274", 2),
        ("GO:0009275", ("only_in", "NCBITaxon:2", "Bacteria"), "GO:0009274", 1),
        # No label in the taxon import: the CURIE is all there is.
        ("GO:0032501", ("never_in", "NCBITaxon:4896", None), "GO:0032501", 1),
        ("GO:0048731", ("never_in", "NCBITaxon:4896", None), "GO:0032501", 1),
    ],
)
def test_term_api_lists_own_and_inherited_constraints(rule_data, term, constraint, source, violations):
    with TestClient(create_app(rule_data, "duckdb")) as c:
        found = c.get("/api/terms/" + term).json()["taxon_constraints"]
    assert [
        (x["constraint_type"], x["taxon_id"], x["taxon_label"], x["term_id"], x["inherited"])
        for x in found["constraints"]
    ] == [(*constraint, source, source != term)]
    assert found["violation_count"] == violations


def test_term_api_separates_unconstrained_from_not_loaded(rule_data, built_data):
    with TestClient(create_app(rule_data, "duckdb")) as c:
        assert c.get("/api/terms/GO:0004672").json()["taxon_constraints"] == {
            "constraints": [],
            "violation_count": 0,
        }
    with TestClient(create_app(built_data, "duckdb")) as c:
        assert c.get("/api/terms/GO:0004672").json()["taxon_constraints"] is None


def test_checks_must_name_upstream_rules(tmp_path, monkeypatch):
    path = tmp_path / "checks.yaml"
    path.write_text(yaml.safe_dump({"checks": {"GORULE:9999999": {"sql": "SELECT 1 AS annotation_id"}}}))
    monkeypatch.setattr(go_rules, "CHECKS_PATH", path)
    with pytest.raises(ValueError, match="absent from go-site"):
        go_rules.rule_definitions()
