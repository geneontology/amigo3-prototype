"""The lean local sequence-search backend on a small fixture: two PANTHER families and a few
Pfam models, fetched from a stand-in upstream, then searched through the job runner."""

import functools
import gzip
import io
import json
import sys
import tarfile
from pathlib import Path

import httpx
import pytest

pytest.importorskip("treegrafter")
pyhmmer = pytest.importorskip("pyhmmer")

from amigo3 import sequence_search  # noqa: E402
from amigo3.cli import main  # noqa: E402
from amigo3.sequence_jobs import JobRunner, JobStore, SequenceSettings, parse_interproscan  # noqa: E402

LEAN = Path(__file__).parent / "fixtures/sequences/lean"
PANTHER = "https://data.pantherdb.org/ftp/"
# UniRef50_U1MW06: PTHR42942 (alkyltransferase-like DNA repair); TreeGrafter grafts it at AN26.
ATL = (
    "MDARRELIIERVLRCVELVPPGRVASYGAIAAICGIGPRQVGSIMRHYGSGVPWWRITSH"
    "AGDIGGDHHDAARPIWAEEGIELKPNGLGCRYADYAADMAELERRWREAIADLPDPDAVDLDASA"
)


def tarball(directory: Path) -> bytes:
    """PANTHER's TreeGrafter tarball in miniature: text and pressed HMMs, trees and alignments."""
    with tarfile.open(LEAN / "panther-mini.tar.gz") as tar:
        tar.extractall(directory, filter="data")
    hmm = directory / "binHmm"
    with pyhmmer.plan7.HMMFile(hmm) as hmms:
        pyhmmer.hmmer.hmmpress(hmms, hmm)
    (directory / "Tree_MSF" / "PTHR42942.tree").write_text("not kept")
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path in sorted([*directory.glob("binHmm*"), *(directory / "Tree_MSF").iterdir()]):
            inside = "famhmm" if path.name.startswith("binHmm") else "Tree_MSF"
            tar.add(path, f"PANTHER19.0_data/{inside}/{path.name}")
    return out.getvalue()


@pytest.fixture(scope="module")
def upstream(tmp_path_factory) -> dict[str, bytes]:
    work = tmp_path_factory.mktemp("upstream")
    files = {
        f"{PANTHER}downloads/TreeGrafter/PANTHER19.0_data_trees_hmms_only.tar.gz": tarball(work),
        f"{PANTHER}downloads/paint/19.0/2026-08-28/PAINT_TreeGrafter_Annotations_TOTAL.txt.gz": gzip.compress(
            (work / "PAINT_Annotations.txt").read_bytes()
        ),
        sequence_search.PFAM + "Pfam-A.hmm.gz": gzip.compress((LEAN / "Pfam-A-mini.hmm").read_bytes()),
        sequence_search.PFAM + "Pfam-A.clans.tsv.gz": gzip.compress(
            (LEAN / "Pfam-A.clans-mini.tsv").read_bytes()
        ),
        sequence_search.INTERPRO + "interpro.xml.gz": gzip.compress(
            (LEAN / "interpro-mini.xml").read_bytes()
        ),
        sequence_search.INTERPRO + "interpro2go": (LEAN / "interpro2go-mini").read_bytes(),
    }
    return files


@pytest.fixture(scope="module")
def config(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("config") / "sources.yaml"
    path.write_text(
        "species: {}\nsources:\n"
        f"  - {{id: panther, kind: panther_bulk, url: '{PANTHER}', release: '19.0', paint_release: '2026-08-28'}}\n"
    )
    return path


def client(upstream: dict[str, bytes]) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        body = upstream.get(str(request.url))
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handle))


@pytest.fixture(scope="module")
def lean_data(upstream, config, tmp_path_factory) -> Path:
    directory = tmp_path_factory.mktemp("lean")
    sequence_search.fetch(config, directory, client(upstream))
    return directory


def test_fetch_keeps_what_the_search_reads(lean_data):
    manifest = (lean_data / "manifest.json").read_text()
    assert '"panther": "19.0"' in manifest and '"paint": "2026-08-28"' in manifest
    assert '"pfam": "39.0"' in manifest and '"interpro": "111.0"' in manifest
    panther = lean_data / "panther"
    # Pressed HMMs only: the text HMMs and the .tree files are not kept.
    assert sorted(p.name for p in panther.glob("binHmm*")) == [f"binHmm.h3{x}" for x in "fimp"]
    assert not list((panther / "Tree_MSF").glob("*.tree"))
    assert sorted(p.name for p in (panther / "PAINT_Annotations").iterdir()) == [
        "PTHR36450.json",
        "PTHR42942.json",
    ]
    assert (
        not (lean_data / "pfam" / "Pfam-A.hmm").exists() and (lean_data / "pfam" / "Pfam-A.hmm.h3p").exists()
    )
    # Downloads are removed once used.
    assert (
        not list(lean_data.rglob("*.gz.partial"))
        and not (lean_data / "interpro" / "interpro.xml.gz").exists()
    )


def test_fetch_again_skips_finished_steps(lean_data, config):
    def refuse(request):
        raise AssertionError(f"downloaded {request.url} again")

    sequence_search.fetch(config, lean_data, httpx.Client(transport=httpx.MockTransport(refuse)))


def test_an_interrupted_panther_download_is_done_again(upstream, config, tmp_path, monkeypatch):
    def interrupted(source, handle, length):
        if handle.name.endswith("binHmm.h3p"):
            handle.write(source.read(10))
            raise KeyboardInterrupt
        handle.write(source.read())

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(sequence_search.shutil, "copyfileobj", interrupted)
        sequence_search.fetch(config, tmp_path, client(upstream))
    sequence_search.fetch(config, tmp_path, client(upstream))
    panther = parse_interproscan(sequence_search.LeanSearch(tmp_path)(ATL))["panther"]
    assert panther["graft_point"] == "PTN005138103"
    assert not list(tmp_path.rglob("*partial*"))


def test_a_step_interrupted_between_its_moves_is_done_again(tmp_path):
    # Tree_MSF was moved before the interruption; the file that says the step is done was not.
    (tmp_path / "partial").mkdir()
    (tmp_path / "Tree_MSF").mkdir()
    (tmp_path / "Tree_MSF" / "old").touch()
    with sequence_search.staged(tmp_path, "binHmm.h3p") as partial:
        (partial / "Tree_MSF").mkdir()
        (partial / "Tree_MSF" / "new").touch()
        (partial / "binHmm.h3p").touch()
        assert not (tmp_path / "binHmm.h3p").exists()
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["Tree_MSF", "binHmm.h3p", "new"]
    with pytest.raises(ValueError, match="has no last"), sequence_search.staged(tmp_path, "last"):
        pass


def test_an_interrupted_pfam_press_is_done_again(upstream, config, tmp_path, monkeypatch):
    def interrupted(hmms, output):
        Path(f"{output}.h3p").touch()  # The first file hmmpress opens.
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(pyhmmer.hmmer, "hmmpress", interrupted)
        sequence_search.fetch(config, tmp_path, client(upstream))
    sequence_search.fetch(config, tmp_path, client(upstream))
    domains = parse_interproscan(sequence_search.LeanSearch(tmp_path)(ATL))["domains"]
    assert "IPR014048" in {d["accession"] for d in domains}


def test_fetch_does_not_relabel_the_data_of_another_release(lean_data, config, tmp_path):
    newer = tmp_path / "sources.yaml"
    newer.write_text(config.read_text().replace("'19.0'", "'20.0'"))
    with pytest.raises(ValueError, match="has PANTHER 19.0 .*delete it to fetch PANTHER 20.0"):
        sequence_search.fetch(newer, lean_data, client({}))
    assert '"panther": "19.0"' in (lean_data / "manifest.json").read_text()


def test_search_grafts_and_finds_pfam_domains(lean_data):
    ips = parse_interproscan(sequence_search.LeanSearch(lean_data)(ATL))
    assert ips["version"] == "lean (PANTHER 19.0 with TreeGrafter, Pfam 39.0, InterPro 111.0)"
    panther = ips["panther"]
    assert (panther["family_id"], panther["subfamily_id"], panther["graft_point"]) == (
        "PTHR42942",
        "PTHR42942:SF1",
        "PTN005138103",
    )
    assert panther["release"] == "19.0" and panther["score"] == pytest.approx(66.6, abs=0.1)
    domains = {d["accession"]: d for d in ips["domains"]}
    assert domains["IPR052520"]["signatures"] == ["PTHR42942"]
    assert domains["IPR014048"]["signatures"] == ["PF01035"]
    assert domains["IPR014048"]["go_terms"] == ["GO:0003824", "GO:0006281"]


def test_lean_backend_runs_jobs(lean_data, tmp_path):
    settings = SequenceSettings(backend="lean", data=lean_data)
    assert settings.methods()["interproscan"] is None and settings.where == "on this server"
    runner = JobRunner(JobStore(tmp_path / "jobs.sqlite"), settings)
    job = runner.ensure("C", "interproscan", ATL)
    # The releases of the data are part of the version, so replaced data is searched again.
    assert job["version"] == "lean-1 interpro=111.0 paint=2026-08-28 panther=19.0 pfam=39.0"
    runner.step()
    (done,) = runner.store.in_state("done")
    assert done["result"]["panther"]["graft_point"] == "PTN005138103"


def test_replaced_data_is_searched_again(tmp_path, monkeypatch):
    def prepare(release):
        (tmp_path / "manifest.json").write_text(json.dumps({"versions": {"panther": release}}))

    def searcher(settings):
        opened = json.loads((tmp_path / "manifest.json").read_text())["versions"]["panther"]
        return lambda sequence: {"interproscan-version": f"lean (PANTHER {opened})", "results": []}

    monkeypatch.setattr(SequenceSettings, "searcher", searcher)
    prepare("19.0")
    runner = JobRunner(JobStore(tmp_path / "jobs.sqlite"), SequenceSettings(backend="lean", data=tmp_path))
    old = runner.ensure("C", "interproscan", "MKV")
    # Queued before the job version named the release, or for the earlier data.
    runner.store.ensure("D", "interproscan", "MKV", "lean-1")
    runner.step()
    assert runner.ensure("C", "interproscan", "MKV")["result"]["version"] == "lean (PANTHER 19.0)"
    (superseded,) = runner.store.in_state("failed")
    assert superseded["checksum"] == "D" and "data was replaced" in superseded["error"]

    prepare("20.0")
    new = runner.ensure("C", "interproscan", "MKV")
    assert new["state"] == "queued" and new["version"] != old["version"]
    runner.step()
    assert runner.ensure("C", "interproscan", "MKV")["result"]["version"] == "lean (PANTHER 20.0)"


def test_lean_backend_says_what_is_missing(tmp_path):
    assert "AMIGO3_SEQUENCE_DATA" in SequenceSettings(backend="lean").methods()["interproscan"]
    reason = SequenceSettings(backend="lean", data=tmp_path).methods()["interproscan"]
    assert reason == f"Run amigo3 fetch-sequence-data to prepare {tmp_path}"


def test_cli_fetches_into_the_data_directory(upstream, config, tmp_path, monkeypatch):
    transport = client(upstream)._transport
    monkeypatch.setattr(sequence_search.httpx, "Client", functools.partial(httpx.Client, transport=transport))
    monkeypatch.setattr(
        sys, "argv", ["amigo3", "--data", str(tmp_path), "fetch-sequence-data", "--config", str(config)]
    )
    main()
    assert (tmp_path / "sequence-search" / "manifest.json").exists()
