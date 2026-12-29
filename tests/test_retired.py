"""GAF subjects that UniProt has retired, or that no GPI lists, keep their annotations."""

import hashlib
import json
import shutil

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.build import build
from amigo3.sources import fetch, write_json
from tests.conftest import gaf, gpi

# UniProt REST shapes for a deletion (as for P. falciparum AMA1) and a merge.
INACTIVE = {
    "Q7KQK5": {
        "entryType": "Inactive",
        "primaryAccession": "Q7KQK5",
        "inactiveReason": {
            "inactiveReasonType": "DELETED",
            "deletedReason": "Deleted from sequence source (ENSEMBL)",
        },
    },
    "P0RTD1": {
        "entryType": "Inactive",
        "primaryAccession": "P0RTD1",
        "inactiveReason": {"inactiveReasonType": "MERGED", "mergeDemergeTo": ["Q88RL4"]},
    },
}


def uniprot(state):
    """A UniProt search endpoint answering ``(accession:… OR …) AND active:false``."""

    def respond(request):
        state.append(request)
        query = request.url.params["query"]
        assert query.endswith(" AND active:false") and query.count(" OR ") < 100
        asked = {term.removeprefix("accession:") for term in query[1:].split(")")[0].split(" OR ")}
        results = [INACTIVE[a] for a in sorted(asked & INACTIVE.keys())]
        return httpx.Response(200, json={"results": results}, headers={"x-uniprot-release": "2026_04"})

    return respond


def putida_gaf():
    rows = [
        gaf("UniProtKB:Q88RL4", "katE", "GO:0004672"),
        gaf("UniProtKB:Q7KQK5", "AMA1", "GO:0004672"),
        gaf("UniProtKB:Q7KQK5", "AMA1", "GO:0016301", reference="PMID:456"),
        gaf("UniProtKB:P0RTD1", "oldK", "GO:0016301"),
    ]
    return "!gaf-version: 2.2\n" + "\n".join(r.replace("taxon:9606", "taxon:160488") for r in rows) + "\n"


def test_fetch_checks_gaf_subjects_in_batches_and_reuses_unchanged(tmp_path, monkeypatch):
    accessions = [f"A{i:05d}" for i in range(150)] + ["Q7KQK5"]
    body = "!gaf-version: 2.2\n" + "".join(f"UniProtKB\t{a}\tx\n" for a in accessions)
    requests = []

    def respond(request):
        if request.url.path == "/uniprotkb/search":
            return uniprot(requests)(request)
        if request.url.host == "rest.uniprot.org":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, text=body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        monkeypatch.setattr(httpx, "stream", client.stream)
        config = tmp_path / "sources.yaml"
        config.write_text(
            yaml.safe_dump(
                {
                    "species": {"PSEPK": {"taxon": "NCBITaxon:160488"}},
                    "sources": [
                        {"id": "p_gaf", "kind": "gaf", "species": "PSEPK", "url": "https://go.test/p.gaf"}
                    ],
                }
            )
        )
        manifest = fetch(config, tmp_path / "data")
        status = json.loads((tmp_path / "data" / manifest["uniprot_status"]["path"]).read_text())
        assert len(requests) == 2  # 151 accessions, at most 100 per query
        assert status["p_gaf"]["checked"] == 151
        assert status["p_gaf"]["uniprot_release"] == "2026_04"
        assert status["p_gaf"]["inactive"] == {
            "Q7KQK5": {
                "reason": "deleted",
                "detail": "Deleted from sequence source (ENSEMBL)",
                "replaced_by": [],
            }
        }
        assert fetch(config, tmp_path / "data") == manifest
        assert len(requests) == 2  # Same GAF bytes: the earlier check is reused.
        fetch(config, tmp_path / "data", refresh=True)
        assert len(requests) == 4


@pytest.fixture(scope="module")
def retired_data(built_data, tmp_path_factory):
    """A UniProt-keyed species whose GPI lists one of three annotated subjects."""
    data = tmp_path_factory.mktemp("retired")
    manifest = json.loads((built_data / "sources.json").read_text())
    for source in manifest.values():
        shutil.copyfile(built_data / source["path"], data / source["path"])
    contents = {
        "putida_gaf": ("gaf", putida_gaf()),
        # A newer GPI, as GO will publish once its UniProt snapshot catches up.
        "putida_gpi": (
            "gpi",
            "!gpi-version: 2.0\n" + gpi("UniProtKB:Q88RL4", "katE", taxon="NCBITaxon:160488") + "\n",
        ),
    }
    for source_id, (kind, content) in contents.items():
        (data / f"{source_id}.txt").write_text(content)
        manifest[source_id] = {
            "id": source_id,
            "kind": kind,
            "species": "PSEPK",
            "taxon": "NCBITaxon:160488",
            "path": f"{source_id}.txt",
            "sha256": hashlib.sha256(content.encode()).hexdigest(),
        }
    requests = []
    with httpx.Client(transport=httpx.MockTransport(uniprot(requests))) as client:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(httpx, "get", client.get)
            from amigo3.uniprot_status import fetch_status

            manifest["uniprot_status"] = fetch_status(
                {"id": "uniprot_status", "kind": "uniprot_status"}, manifest, None, data, False
            )
    write_json(data / "sources.json", manifest)
    build(data)
    return data


def test_retired_and_gpi_missing_subjects_keep_annotations(retired_data):
    with TestClient(create_app(retired_data, "duckdb")) as client:
        deleted = client.get("/api/genes/UniProtKB:Q7KQK5").json()
        record = deleted["record"]
        # A minimal record from the GAF rows: symbol, name and taxon.
        assert (record["symbol"], record["name"], record["taxon_id"]) == (
            "AMA1",
            "AMA1 protein",
            "NCBITaxon:160488",
        )
        assert record["retired"] and record["retired_reason"] == "deleted"
        assert record["retired_detail"] == "Deleted from sequence source (ENSEMBL)"
        assert record["replaced_by"] == []
        assert deleted["annotation_count"] == 2

        merged = client.get("/api/genes/UniProtKB:P0RTD1").json()["record"]
        assert merged["retired"] and merged["replaced_by"] == ["UniProtKB:Q88RL4"]

        current = client.get("/api/genes/UniProtKB:Q88RL4").json()["record"]
        assert not current["retired"] and current["replaced_by"] == []

        facet = client.post(
            "/api/query",
            json={
                "collection": "genes",
                "filters": [{"id": "s", "field": "species", "values": ["PSEPK"]}],
                "facets": {"retired": {"field": "retired"}},
            },
        ).json()
        assert {b["value"]: b["count"] for b in facet["facets"]["retired"]["buckets"]} == {True: 2, False: 1}


def test_subject_coverage_is_reported(retired_data):
    build_id = json.loads((retired_data / "current.json").read_text())["build_id"]
    report = json.loads((retired_data / "builds" / build_id / "report.json").read_text())
    assert report["subject_coverage"]["PSEPK"] == {
        "subjects": 3,
        "gaf_only_subjects": 2,
        "gaf_only_annotations": 3,
        "retired_subjects": 2,
        "retired_annotations": 3,
        "retired_gaf_only_subjects": 2,
    }
    assert report["mapping_status"]["gaf_only"] == 3


def test_status_check_waits_out_rate_limits(monkeypatch):
    from amigo3 import uniprot_status

    calls, waits = [], []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "3"})
        return uniprot([])(request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        monkeypatch.setattr(uniprot_status.time, "sleep", waits.append)
        found, release = uniprot_status.inactive(["Q7KQK5"])
    assert waits == [3] and len(calls) == 2
    assert found["Q7KQK5"]["reason"] == "deleted" and release == "2026_04"
