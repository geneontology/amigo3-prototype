"""Sequence annotation: exact matches, InterProScan placement (TreeGrafter graft nodes),
PAN-GO / InterPro2GO terms with confidence, BLAST context, jobs, twins and the CLI."""

import json
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.cli import main
from amigo3.genesets import GenesetClient
from amigo3.queries import query_id
from amigo3.sequence_jobs import JobRunner, JobStore, SequenceSettings, parse_blast, parse_interproscan
from amigo3.sequences import MAX_SEQUENCES, checksum, parse_fasta
from tests.sequence_fixtures import DOMAIN_ONLY, GENE1, UNKNOWN, UPI, FakeEbi, FakeServices

FIXTURES = Path(__file__).parent / "fixtures/sequences"

JSON = {"accept": "application/json"}
FASTA = f">sp|P00001|GENE1 first\n{GENE1}\n>novel\n{UNKNOWN}\n"


@pytest.fixture
def fake():
    return FakeServices()


@pytest.fixture
def client(panther_data, fake, tmp_path):
    app = create_app(
        panther_data,
        "duckdb",
        genesets=GenesetClient(""),
        state_dir=tmp_path,
        sequence_services=fake.services(),
        # No EBI email and no local InterProScan: new sequences are not searched.
        sequence_runner=JobRunner(JobStore(tmp_path / "jobs.sqlite"), SequenceSettings()),
    )
    return TestClient(app)


@pytest.fixture
def ebi():
    return FakeEbi()


@pytest.fixture
def searching(panther_data, fake, ebi, tmp_path):
    """An app whose runner searches new sequences at the stand-in EBI; tests step it by hand."""
    runner = ebi.runner(tmp_path / "jobs.sqlite")
    app = create_app(
        panther_data,
        "duckdb",
        genesets=GenesetClient(""),
        state_dir=tmp_path,
        sequence_services=fake.services(),
        sequence_runner=runner,
    )
    return TestClient(app), runner


def run(client, fasta=FASTA, **options):
    record = client.post("/api/queries", json={"kind": "sequences", "params": {"fasta": fasta, **options}})
    assert record.status_code == 200, record.text
    record = record.json()
    return record, client.get(f"/api/queries/{record['id']}/result").json()


def test_build_derives_pango_terms_per_family_and_subfamily(panther_data):
    build = Catalog(panther_data).path
    report = json.loads((build / "report.json").read_text())["panther"]["pango"]
    assert report == {
        "groups_with_terms": 3,
        "terms": 5,
        "terms_at_every_node": 2,
        "graft_nodes": {"nodes": 18, "with_terms": 9, "leaves": 12},
    }
    with duckdb.connect(str(build / "integration.duckdb"), read_only=True) as db:
        rows = db.execute("SELECT * FROM panther_pango ORDER BY panther_id, ontology_class_id").fetchall()
        # Every PAINT node, with its GO terms and, for a leaf, its UniProt accession.
        grafts = db.execute(
            "SELECT * FROM panther_graft_nodes WHERE ptn IN ('PTN800001', 'PTN900001') ORDER BY ptn"
        ).fetchall()
    assert grafts == [
        ("PTHR00001", "AN1", "PTN800001", "PTHR00001:SF1", None, ["GO:0004672"]),
        ("PTHR00001", "AN2", "PTN900001", "PTHR00001:SF1", "UniProtKB:P00001", ["GO:0004672", "GO:0005829"]),
    ]
    # PTHR00001 has 12 nodes: SF1 has eight, SF2 one, SF3 three (without terms).
    assert rows == [
        ("PTHR00001", "PTHR00001", "GO:0004672", 9, 12),
        ("PTHR00001", "PTHR00001", "GO:0005829", 2, 12),
        ("PTHR00001:SF1", "PTHR00001", "GO:0004672", 8, 8),
        ("PTHR00001:SF1", "PTHR00001", "GO:0005829", 2, 8),
        ("PTHR00001:SF2", "PTHR00001", "GO:0004672", 1, 1),
    ]


def test_exact_match_resolves_gene_family_domains_and_terms(client):
    record, result = run(client)
    assert record["url"] == f"/sequences/q/{record['id']}" and record["kind"] == "sequences"
    assert result["counts"] == {"sequences": 2, "matched": 1, "predicted": 0, "pending": 0, "with_terms": 1}
    assert result["complete"] and not result["methods"]["interproscan"]["available"]
    assert "AMIGO3_EBI_EMAIL" in result["methods"]["interproscan"]["reason"]
    assert result["sources"]["uniprot_release"] == "2026_04" and result["sources"]["pango"]
    matched, novel = result["sequences"]
    assert matched["label"] == "sp|P00001|GENE1 first" and matched["checksum"] == checksum(GENE1)
    assert matched["status"] == "matched" and matched["uniparc"] == UPI
    # The loaded gene's entry leads; the unreviewed chimp entry follows.
    assert [e["accession"] for e in matched["entries"]] == ["P00001", "A0A001"]
    assert matched["entries"][0]["gene_id"] == "HGNC:1" and matched["entries"][1]["gene_id"] is None
    assert matched["entry_total"] == 2
    assert matched["gene"]["id"] == "HGNC:1" and matched["gene"]["symbol"] == "GENE1"
    assert matched["family"] == {
        "family_id": "PTHR00001",
        "family_name": "OFFICIAL FAMILY NAME",
        "subfamily_id": "PTHR00001:SF1",
        "subfamily_name": "SUBFAMILY SF1",
        "source": "PANTHER classification of the loaded gene",
        "record_id": "PANTHER:PTHR00001",
        "basis": "exact",
    }
    assert matched["basis"] == "exact" and matched["jobs"] == {} and matched["homologs"] is None
    assert matched["domains"][0]["locations"] == [{"start": 10, "end": 120}]
    terms = {t["id"]: t for t in matched["terms"]}
    assert list(terms) == ["GO:0004672", "GO:0016301", "GO:0005829"]
    kinase = terms["GO:0004672"]
    assert kinase["pango"] == {"group": "PTHR00001:SF1", "nodes": 8, "of": 8, "basis": "exact"}
    assert kinase["label"] == "protein kinase activity" and not kinase["broader"]
    assert kinase["confidence"] == "high" and terms["GO:0016301"]["confidence"] == "low"
    # InterPro2GO's kinase activity is implied by PAN-GO's protein kinase activity.
    assert terms["GO:0016301"]["interpro2go"] == ["IPR000719"] and terms["GO:0016301"]["broader"]
    assert terms["GO:0016301"]["pango"] is None
    # A term absent from this build's ontology is kept and flagged.
    assert terms["GO:0005829"]["pango"]["nodes"] == 2 and not terms["GO:0005829"]["known"]
    assert novel["status"] == "no_match" and novel["entries"] == [] and novel["terms"] == []


def test_lookups_are_cached_and_failures_are_retried(client, fake):
    _, first = run(client)
    calls = len(fake.calls)
    _, again = run(client)
    assert len(fake.calls) == calls and again["sequences"] == first["sequences"]
    # A new sequence is looked up; a failing service is reported per sequence, not cached.
    fake.fail = True
    _, failed = run(client, f">x\n{GENE1}K\n")
    assert (
        failed["sequences"][0]["status"] == "error"
        and "UniParc lookup failed" in failed["sequences"][0]["error"]
    )
    fake.fail = False
    _, retried = run(client, f">x\n{GENE1}K\n")
    assert retried["sequences"][0]["status"] == "no_match"


def test_run_ids_twins_and_pages(client):
    record, result = run(client)
    # Same sequences and labels, same ID; a different label is a different run.
    assert record["id"] == query_id("sequences", {"sequences": parse_fasta(FASTA)})
    assert run(client, FASTA.replace("first", "renamed"))[0]["id"] != record["id"]
    page = client.get(record["url"])
    assert page.status_code == 200 and "Sequence annotation" in page.text
    assert client.get(record["url"], headers=JSON).json()["sequences"] == result["sequences"]
    form = client.get("/sequences", headers=JSON).json()
    assert form["limits"]["sequences"] == MAX_SEQUENCES and [m["id"] for m in form["methods"]] == [
        "exact",
        "pango",
        "interpro2go",
        "interproscan",
        "blast",
    ]
    assert form["available"]["blast"] == {"available": False, "reason": result["methods"]["blast"]["reason"]}
    assert client.get(f"/api/queries/{record['id']}/themes").status_code == 422
    assert '<a href="/sequences" aria-current="page">Sequences</a>' in client.get("/sequences").text


@pytest.mark.parametrize(
    "fasta,message",
    [
        ("", "at least one"),
        (">a\nMK@V\n", "not amino acids: @"),
        (">dna\n" + "ACGT" * 10, "nucleotide"),
        ("".join(f">s{i}\nMKV\n" for i in range(MAX_SEQUENCES + 1)), "At most 10 sequences"),
        (">long\n" + "M" * 40_001, "longer than"),
    ],
)
def test_invalid_input_is_rejected(client, fasta, message):
    response = client.post("/api/queries", json={"kind": "sequences", "params": {"fasta": fasta}})
    assert response.status_code == 422 and message in response.json()["detail"]


def test_cli_annotates_a_fasta_file(panther_data, fake, tmp_path, monkeypatch, capsys):
    path = tmp_path / "query.fasta"
    path.write_text(FASTA)
    monkeypatch.setenv("AMIGO3_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr("amigo3.sequences.SequenceServices", fake.services)
    ebi = FakeEbi()
    monkeypatch.setattr(
        "amigo3.sequence_jobs.default_runner", lambda state: ebi.runner(state / "jobs.sqlite", 0)
    )
    argv = ["amigo3", "--data", str(panther_data), "annotate-sequences", str(path)]
    monkeypatch.setattr("sys.argv", [*argv, "--wait", "0"])
    main()
    result = json.loads(capsys.readouterr().out)
    assert [s["status"] for s in result["sequences"]] == ["matched", "pending"] and not result["complete"]
    assert result["sequences"][0]["gene"]["id"] == "HGNC:1"
    # Waiting runs the jobs in the CLI process and reports progress on stderr.
    monkeypatch.setattr("sys.argv", [*argv, "--blast"])
    main()
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert [s["status"] for s in result["sequences"]] == ["matched", "predicted"] and result["complete"]
    assert "search job(s) running" in output.err
    assert result["sequences"][1]["homologs"][0]["gene_id"] == "HGNC:1"
    monkeypatch.setattr("sys.argv", [*argv, "--format", "tsv"])
    main()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("sequence\tstatus\tbasis") and any(
        "\tpredicted\tgraft\tGO:0004672" in x for x in lines
    )


def test_new_sequences_are_grafted_or_annotated_by_domains(searching, ebi):
    client, runner = searching
    fasta = f">grafted\n{UNKNOWN}\n>domains\n{DOMAIN_ONLY}\n>known\n{GENE1}\n"
    record, pending = run(client, fasta, blast=True)
    assert record["params"]["blast"] is True
    assert [s["status"] for s in pending["sequences"]] == ["pending", "pending", "matched"]
    assert not pending["complete"] and pending["counts"]["pending"] == 2
    jobs = pending["sequences"][0]["jobs"]
    assert set(jobs) == {"interproscan", "blast"} and jobs["interproscan"]["state"] == "queued"
    # Queued jobs are known by the client's address, so that clients take turns.
    assert list(runner.requesters.values()) == ["testclient"] * 4
    # An identical protein needs no search.
    assert pending["sequences"][2]["jobs"] == {}
    runner.step()  # Submits four jobs.
    assert sum(c.startswith("POST") for c in ebi.calls) == 4
    runner.step()  # Still running.
    assert run(client, fasta, blast=True)[1]["sequences"][0]["jobs"]["interproscan"]["state"] == "submitted"
    runner.step()  # Finished: results fetched and parsed.
    _, result = run(client, fasta, blast=True)
    assert result["complete"] and result["counts"]["predicted"] == 2
    grafted, domains, known = result["sequences"]

    assert grafted["status"] == "predicted" and grafted["basis"] == "graft"
    family = grafted["family"]
    assert family["subfamily_id"] == "PTHR00001:SF1" and family["record_id"] == "PANTHER:PTHR00001"
    assert family["graft_point"] == "PTN800001" and family["graft_node"]["an"] == "AN1"
    assert family["score"] == 291.6 and "TreeGrafter" in family["source"]
    terms = {t["id"]: t for t in grafted["terms"]}
    # PAN-GO at the graft node (as PAN-GO assigns it); cytosol is only at two leaves, so not inherited.
    assert terms["GO:0004672"]["pango"] == {
        "group": "PTHR00001:SF1",
        "nodes": 1,
        "of": 1,
        "basis": "graft",
        "node": "PTN800001",
    }
    assert terms["GO:0004672"]["confidence"] == "high" and "GO:0005829" not in terms
    assert terms["GO:0016301"]["interpro2go"] == ["IPR000719"] and terms["GO:0016301"]["broader"]
    assert grafted["domains"][0]["accession"] == "IPR000719" and grafted["domains"][0]["type"] == "domain"
    assert grafted["homologs"][0]["accession"] == "P00001" and grafted["homologs"][0]["gene_id"] == "HGNC:1"

    assert domains["status"] == "predicted" and domains["basis"] == "domain" and domains["family"] is None
    assert [(t["id"], t["confidence"]) for t in domains["terms"]] == [("GO:0016301", "low")]
    assert domains["unintegrated"][0]["accession"] == "PF99999" and domains["homologs"] == []
    assert known["status"] == "matched"
    tsv = client.get(f"/api/queries/{record['id']}/terms.tsv")
    assert tsv.headers["content-type"].startswith("text/tab-separated-values")
    rows = [line.split("\t") for line in tsv.text.splitlines()]
    header = rows[0]
    graft_row = next(
        dict(zip(header, r, strict=True)) for r in rows if r[0] == "grafted" and r[3] == "GO:0004672"
    )
    assert graft_row["confidence"] == "high" and graft_row["pango_node"] == "PTN800001"
    assert any(r[0] == "domains" and r[header.index("basis")] == "domain" for r in rows[1:])
    # Jobs are per sequence: another run with the same protein reuses the finished search.
    calls = len(ebi.calls)
    _, again = run(client, f">same protein\n{UNKNOWN}\n")
    assert again["sequences"][0]["status"] == "predicted" and len(ebi.calls) == calls


def test_leaf_graft_points_and_ebi_refusals(searching, ebi):
    client, runner = searching
    from tests import sequence_fixtures

    leaf = json.loads(json.dumps(sequence_fixtures.INTERPROSCAN[UNKNOWN]))
    leaf[0]["graftPoint"] = "HUMAN|HGNC=1|UniProtKB=P00001"
    variant = UNKNOWN + "W"
    sequence_fixtures.INTERPROSCAN[variant] = leaf
    try:
        run(client, f">leaf\n{variant}\n")
        for _ in range(3):
            runner.step()
        _, result = run(client, f">leaf\n{variant}\n")
    finally:
        del sequence_fixtures.INTERPROSCAN[variant]
    node = result["sequences"][0]["family"]["graft_node"]
    assert node["ptn"] == "PTN900001" and node["leaf"] == "UniProtKB:P00001"
    assert {t["id"] for t in result["sequences"][0]["terms"]} >= {"GO:0004672", "GO:0005829"}
    # EBI's fair-use refusal is shown on the sequence, not retried at once.
    ebi.block = True
    run(client, f">blocked\n{variant}K\n")
    runner.step()
    _, blocked = run(client, f">blocked\n{variant}K\n")
    sequence = blocked["sequences"][0]
    assert sequence["status"] == "no_match" and "temporarily blocked" in sequence["error"]
    assert sequence["jobs"]["interproscan"]["state"] == "failed"


def test_runner_keeps_ebi_jobs_under_the_limit(tmp_path, monkeypatch):
    from amigo3 import sequence_jobs

    monkeypatch.setattr(sequence_jobs, "MAX_ACTIVE", 2)
    ebi = FakeEbi(polls=5)
    runner = ebi.runner(tmp_path / "jobs.sqlite")
    for i in range(3):
        runner.store.ensure(f"C{i}", "interproscan", UNKNOWN + "A" * i)
    runner.step()
    assert [j["checksum"] for j in runner.store.in_state("submitted")] == ["C0", "C1"]
    assert [j["checksum"] for j in runner.store.in_state("queued")] == ["C2"]


def test_local_interproscan_runs_without_ebi(tmp_path):
    raw = json.loads((FIXTURES / "interproscan-5.77-barley.json").read_text())
    seen = []

    def local(sequence):
        seen.append(sequence)
        return raw

    settings = SequenceSettings(backend="interproscan", interproscan=["/opt/ips/interproscan.sh"])
    runner = JobRunner(JobStore(tmp_path / "jobs.sqlite"), settings, local=local)
    assert settings.methods()["interproscan"] is None and settings.methods()["blast"] is not None
    runner.store.ensure("C", "interproscan", "MKV")
    runner.step()
    (job,) = runner.store.in_state("done")
    assert seen == ["MKV"]
    assert job["result"]["panther"]["graft_point"] == "PTN005099599"


def test_backend_comes_from_the_environment(monkeypatch):
    for name in ("AMIGO3_SEQUENCE_BACKEND", "AMIGO3_EBI_EMAIL", "AMIGO3_INTERPROSCAN"):
        monkeypatch.delenv(name, raising=False)
    settings = SequenceSettings.from_env()
    assert settings.backend == "ebi" and settings.ebi_email is None
    assert "AMIGO3_EBI_EMAIL" in settings.methods()["interproscan"]
    monkeypatch.setenv("AMIGO3_SEQUENCE_BACKEND", "interproscan")
    monkeypatch.setenv("AMIGO3_INTERPROSCAN", "/opt/ips/interproscan.sh -cpu 2")
    settings = SequenceSettings.from_env()
    assert settings.local and settings.interproscan == ["/opt/ips/interproscan.sh", "-cpu", "2"]
    monkeypatch.setenv("AMIGO3_SEQUENCE_BACKEND", "nonsense")
    with pytest.raises(ValueError, match="Unknown sequence backend"):
        SequenceSettings.from_env()


def test_ebi_jobs_wait_without_an_email(tmp_path):
    """A job submitted while the email was set is left alone, not polled, once it is unset."""
    runner = JobRunner(JobStore(tmp_path / "jobs.sqlite"), SequenceSettings())
    job = runner.ensure("C", "interproscan", "MKV")
    runner.store.update(job, state="submitted", external_id="iprscan5-R1")
    runner.step()
    assert runner.store.in_state("submitted")[0]["external_id"] == "iprscan5-R1"


def test_interrupted_local_job_starts_again(tmp_path):
    settings = SequenceSettings(backend="interproscan", interproscan=["ips"])
    runner = JobRunner(JobStore(tmp_path / "jobs.sqlite"), settings, local=lambda s: {"results": []})
    job = runner.ensure("C", "interproscan", "MKV")
    runner.store.update(job, state="submitted", external_id="local")
    runner.step()
    assert [j["state"] for j in runner.store.in_state("submitted")] == ["submitted"]
    runner.requeue_interrupted()
    runner.step()
    assert [j["state"] for j in runner.store.in_state("queued", "submitted", "done")] == ["done"]


def test_parsers_read_real_ebi_outputs():
    """Recorded InterProScan 5 and NCBI BLAST JSON from public runs."""
    barley = parse_interproscan(json.loads((FIXTURES / "interproscan-5.77-barley.json").read_text()))
    assert barley["panther"] == {
        "family_id": "PTHR36409",
        "family_name": "EXPRESSED PROTEIN",
        "subfamily_id": "PTHR36409:SF1",
        "subfamily_name": "BLOC-1-RELATED COMPLEX SUBUNIT 5",
        "graft_point": "PTN005099599",
        "score": 291.6,
        "evalue": 8.8e-84,
        "release": "19.0",
    }
    phor = parse_interproscan(json.loads((FIXTURES / "interproscan-5.69-phoR.json").read_text()))
    assert phor["panther"]["graft_point"] == "MYCTU|Gene_OrderedLocusName=Rv0758|UniProtKB=P71815"
    hamp = next(d for d in phor["domains"] if d["accession"] == "IPR003660")
    assert hamp["type"] == "domain" and hamp["go_terms"] == ["GO:0007165", "GO:0016020"]
    assert {"PF00672", "SM00304", "PS50885"} <= set(hamp["signatures"])
    assert any(u["library"] == "PHOBIUS" for u in phor["unintegrated"])
    blast = parse_blast(json.loads((FIXTURES / "ncbiblast-uniprotkb.json").read_text()))
    top = blast["hits"][0]
    assert top["accession"] == "A0A2Y9P5K9" and top["gene"] == "MAPK14" and top["identity"] == 99.7
    assert top["organism"] == "Delphinapterus leucas"


def test_unnamed_placement_takes_the_builds_panther_names(panther_data):
    """The lean backend reports PANTHER IDs without names; the build supplies them."""
    from amigo3.db import open_build
    from amigo3.sequences import predicted

    ips = {
        "version": "lean",
        "domains": [],
        "unintegrated": [],
        "panther": {
            "family_id": "PTHR00001",
            "family_name": "",
            "subfamily_id": "PTHR00001:SF1",
            "subfamily_name": "",
            "graft_point": "PTN800001",
            "score": 100.0,
            "evalue": 1e-30,
            "release": "19.0",
        },
    }
    with open_build(Catalog(panther_data).path) as db:
        family = predicted(db, ips)["family"]
    assert (family["family_name"], family["subfamily_name"]) == ("OFFICIAL FAMILY NAME", "SUBFAMILY SF1")
    assert family["basis"] == "graft"
    assert family["source"] == "The lean backend: PANTHER 19.0 HMM and TreeGrafter"
