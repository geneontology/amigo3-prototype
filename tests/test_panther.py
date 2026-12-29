import gzip
import io
import json
import random
import shutil
import tarfile
from collections import Counter
from pathlib import Path

import duckdb
import httpx
import pytest
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.catalog import Catalog
from amigo3.evolution import gene_evolution
from amigo3.panther import (
    PantherError,
    fetch_trees,
    leaf_identifiers,
    ortholog_check,
    parse_tree,
    prune,
    relation,
    relatives,
)
from amigo3.sources import source_entries, stale_sources

FIXTURES = Path(__file__).parent / "fixtures/panther"
# The ten loaded species that are PANTHER genomes.
LOADED_CODES = {"HUMAN", "MOUSE", "CAEEL", "DROME", "YEAST", "SCHPO", "DICDI", "ARATH", "NEUCR", "POPTR"}


@pytest.fixture(scope="module")
def sterol_tree():
    """PANTHER 19.0 PTHR11863 (SC5D/ERG3): full tree, PAINT node IDs and reference orthologs."""
    nodes = parse_tree((FIXTURES / "PTHR11863.tree").read_text())
    ptn = {}
    for line in (FIXTURES / "PTHR11863-paint.tsv").read_text().splitlines():
        an, _, node = line.split("\t")
        ptn[an.split(":")[1]] = node
    return nodes, ptn


def with_ptn(kept, ptn):
    return [
        {**n, "family_id": "PTHR11863", "ptn": ptn[n["an"]], "parent_ptn": ptn.get(n["parent_an"], "")}
        for n in kept
    ]


def test_full_tree_parses_events_leaves_and_names(sterol_tree):
    nodes, ptn = sterol_tree
    assert len(nodes) == len(ptn) == 1873
    assert Counter(n["event"] for n in nodes if not n["is_leaf"])["horizontal_transfer"] >= 1
    assert nodes[0]["an"] == "AN0" and nodes[0]["parent"] is None and nodes[0]["taxon_range"] == "Eubacteria"
    sc5d = next(n for n in nodes if n["name"] == "HUMAN|HGNC=10547|UniProtKB=O75845")
    assert sc5d["is_leaf"] and ptn[sc5d["an"]] == "PTN002484054"


def test_pruning_reproduces_panthers_own_pruned_tree(sterol_tree):
    """Pruning the full tree to the loaded genomes gives the tree PANTHER's API returned for them."""
    nodes, ptn = sterol_tree
    kept, removed = prune(nodes, lambda n: n["name"].split("|", 1)[0] in LOADED_CODES)
    ours = {ptn[n["an"]]: (ptn.get(n["parent_an"], ""), n["event"]) for n in kept}
    api = json.loads((FIXTURES / "PTHR11863-treeinfo.json").read_text())
    events = {
        "SPECIATION": "speciation",
        "DUPLICATION": "duplication",
        "HORIZ_TRANSFER": "horizontal_transfer",
    }
    theirs = {}
    stack = [(api["search"]["tree_topology"]["annotation_node"], "")]
    while stack:
        node, parent = stack.pop()
        theirs[node["persistent_id"]] = (parent, events.get(node.get("event_type"), ""))
        children = (node.get("children") or {}).get("annotation_node") or []
        stack.extend(
            (c, node["persistent_id"]) for c in (children if isinstance(children, list) else [children])
        )
    assert ours == theirs
    assert sum(n["is_leaf"] for n in kept) == 56 and len(kept) == 107
    # Every removed node over a loaded gene collapses onto a kept node; the rest have nothing below.
    assert all(placed in {n["an"] for n in kept} for placed in removed.values() if placed)
    assert ptn[removed["AN0"]] == "PTN004315657"  # the old root collapses onto the transfer node


def test_reference_orthologs_agree_with_the_pruned_tree(sterol_tree):
    nodes, ptn = sterol_tree
    kept, _ = prune(nodes, lambda n: n["name"].split("|", 1)[0] in LOADED_CODES)
    leaves = {n["name"]: ptn[n["an"]] for n in kept if n["is_leaf"]}
    pairs = []
    for line in (FIXTURES / "PTHR11863-orthologs.tsv").read_text().splitlines():
        a, b, kind, _, family = line.split("\t")
        if a in leaves and b in leaves:
            pairs.append({"family_id": family, "ptn_a": leaves[a], "ptn_b": leaves[b], "ortholog_type": kind})
    check = ortholog_check(with_ptn(kept, ptn), pairs)
    assert check["checked"] == len(pairs) > 100 and check["agree"] == check["checked"]


def test_sc5d_relatives_use_calls_coverage_and_ancestor_events(sterol_tree):
    nodes, ptn = sterol_tree
    kept, _ = prune(nodes, lambda n: n["name"].split("|", 1)[0] in LOADED_CODES)
    tree = with_ptn(kept, ptn)
    by_ptn = {n["ptn"]: n for n in tree}
    sc5d = next(n for n in tree if n["name"].startswith("HUMAN|HGNC=10547|"))
    calls = {}
    for line in (FIXTURES / "PTHR11863-orthologs.tsv").read_text().splitlines():
        a, b, kind, _, _ = line.split("\t")
        if sc5d["name"] in (a, b):
            calls[b if a == sc5d["name"] else a] = kind
    covered = {"HUMAN", "MOUSE", "CAEEL", "DROME", "YEAST", "SCHPO", "DICDI", "ARATH"}
    found = {}
    for r in relatives(tree, sc5d["ptn"]):
        node = by_ptn[r["ptn"]]
        code = node["name"].split("|")[0]
        found[node["name"]] = (relation(r["lca_event"], calls.get(node["name"]), code in covered), r)
    by_symbol = {name.split("|")[1]: value for name, value in found.items()}
    assert by_symbol["SGD=S000004046"][0] == "ortholog"  # ERG3, PANTHER LDO
    assert calls["YEAST|SGD=S000004046|UniProtKB=P32353"] == "LDO"
    assert by_symbol["SGD=S000004046"][1]["lca_ptn"] == "PTN000221192"
    # Neurospora is not in the reference file: a speciation ancestor makes an ortholog, from the tree.
    neurospora = [(rel, r) for k, (rel, r) in found.items() if k.startswith("NEUCR|")]
    assert any(r["lca_ptn"] == "PTN000221192" for _, r in neurospora)
    assert all(rel == ("ortholog" if r["lca_event"] == "speciation" else "xenolog") for rel, r in neurospora)
    # The fly genes meet SC5D at a horizontal-transfer node: xenologs.
    fly = [v for k, v in found.items() if k.startswith("DROME|")]
    assert fly and all(rel == "xenolog" for rel, _ in fly)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("HUMAN|HGNC=10547|UniProtKB=O75845", ["HGNC:10547", "UniProtKB:O75845"]),
        ("MOUSE|MGI=MGI=1353611|UniProtKB=O88822", ["MGI:1353611", "UniProtKB:O88822"]),
        ("DROME|FlyBase=FBgn0030509|UniProtKB=Q9VYA2", ["FB:FBgn0030509", "UniProtKB:Q9VYA2"]),
        ("NEUCR|EnsemblGenome=NCU04983|UniProtKB=Q7S102", ["EnsemblGenomes:NCU04983", "UniProtKB:Q7S102"]),
        ("ARATH|TAIR=locus=2174368|UniProtKB=Q8H1Z0", ["TAIR:locus:2174368", "UniProtKB:Q8H1Z0"]),
    ],
)
def test_leaf_identifiers_cover_provider_formats(name, expected):
    assert leaf_identifiers(name)[1] == expected


def test_bulk_source_expands_to_versioned_files_per_genome():
    config = {
        "species": {
            "pombe": {"label": "Fission yeast", "taxon": "NCBITaxon:4896", "panther_genome": "fission_yeast"},
            "PSEPK": {"label": "P. putida", "taxon": "NCBITaxon:160488"},
        },
        "sources": [
            {
                "id": "panther",
                "kind": "panther_bulk",
                "url": "https://p/ftp/",
                "release": "19.0",
                "paint_release": "2026-08-28",
            }
        ],
    }
    entries = {e["id"]: e for e in source_entries(config)}
    assert (
        entries["panther_trees"]["url"]
        == "https://p/ftp/downloads/TreeGrafter/PANTHER19.0_data_trees_hmms_only.tar.gz"
    )
    assert entries["panther_nodes"]["url"].endswith(
        "/paint/19.0/2026-08-28/PAINT_TreeGrafter_Annotations_TOTAL.txt.gz"
    )
    assert entries["panther_orthologs"]["url"].endswith("/ortholog/19.0/RefGenomeOrthologs.tar.gz")
    assert (
        entries["panther_pombe"]["species"] == "pombe"
        and entries["panther_pombe"]["taxon"] == "NCBITaxon:4896"
    )
    assert "panther_PSEPK" not in entries
    fetched = {k: {**v, "sha256": "x"} for k, v in entries.items()}
    assert stale_sources(list(entries.values()), fetched) == []
    config["species"]["fly"] = {
        "label": "Fruit fly",
        "taxon": "NCBITaxon:7227",
        "panther_genome": "fruit_fly",
    }
    assert "panther_fly" in stale_sources(source_entries(config), fetched)


def upstream_tarball() -> bytes:
    """A TreeGrafter-shaped tarball: README, Tree_MSF files, then large HMM data."""
    members = [
        ("PANTHER19.0_data/PAINT_Annotations_README", b"readme"),
        ("PANTHER19.0_data/Tree_MSF/PTHR00001.AN.fasta", b">AN1\nMA\n"),
        ("PANTHER19.0_data/Tree_MSF/PTHR00001.newick", b"(AN1,AN2);"),
        (
            "PANTHER19.0_data/Tree_MSF/PTHR00001.tree",
            b"(AN1:1,AN2:1)[&&NHX:Ev=1>0:ID=AN0];\nAN1:A|x;\nAN2:A|y;\n",
        ),
        (
            "PANTHER19.0_data/Tree_MSF/PTHR00002.tree",
            b"(AN1:1,AN2:1)[&&NHX:Ev=0>1:ID=AN0];\nAN1:A|z;\nAN2:B|w;\n",
        ),
        # Incompressible like real HMMs, and larger than the 1 MB read-ahead, so an early stop shows.
        ("PANTHER19.0_data/famlib/rel/PANTHER19.0_hmmscoring/hmm.h3p", random.Random(0).randbytes(3_000_000)),
    ]
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tar:
        for name, content in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def test_tree_fetch_keeps_only_trees_and_stops_before_the_hmms(tmp_path):
    body = upstream_tarball()
    served = []

    def chunks():
        for start in range(0, len(body), 4096):
            served.append(start)
            yield body[start : start + 4096]

    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=chunks()))
    )
    entry = {
        "id": "panther_trees",
        "kind": "panther_trees",
        "url": "https://p/trees.tar.gz",
        "release": "19.0",
    }
    first = fetch_trees(entry, tmp_path, client=client)
    with tarfile.open(tmp_path / first["path"]) as tar:
        assert tar.getnames() == ["PTHR00001.tree", "PTHR00002.tree"]
    assert first["tree_count"] == 2
    assert len(served) * 4096 < len(body)  # stopped early
    # The same trees give the same archive, whatever the network delivered.
    served.clear()
    again = fetch_trees(entry, tmp_path / "again", client=client)
    assert again["sha256"] == first["sha256"]


def test_tree_fetch_reports_a_challenge_page(tmp_path):
    page = httpx.Response(200, text="<html><title>Just a moment...</title></html>")
    client = httpx.Client(transport=httpx.MockTransport(lambda request: page))
    entry = {"id": "panther_trees", "kind": "panther_trees", "url": "https://p/trees.tar.gz"}
    with pytest.raises(PantherError, match="Cloudflare"):
        fetch_trees(entry, tmp_path, client=client)
    assert not list((tmp_path / "raw").glob("*.tar.gz"))


def test_build_prunes_trees_maps_leaves_and_reports_coverage(panther_data):
    catalog = Catalog(panther_data)
    report = json.loads((catalog.path / "report.json").read_text())["panther"]
    assert report["status"] == "loaded" and report["panther_release"] == "19.0"
    assert report["not_panther_genomes"] == ["PSEPK"]
    assert report["species"]["human"] == {
        "panther_genome": "human",
        "classified_genes": 4,
        "mapped_to_loaded_gene": 3,
        "tree_leaves": 3,
        "tree_leaves_unmapped": 0,
        "tree_leaves_ambiguous": 0,
        "reference_orthologs": True,
    }
    assert report["species"]["worm"]["reference_orthologs"] is False
    assert report["reference_ortholog_species"] == ["human", "pombe"]
    assert report["trees"] == {
        "files": 3,
        "paint_families": 3,
        "missing_trees": 0,
        "families_with_loaded_species": 2,
        "nodes": 10,
        "removed_nodes": 5,
        "removed_onto_kept_node": 1,
        "nodes_without_ptn": 0,
    }
    assert report["iba_ptn"] == {
        "rows": 8,
        "cited_nodes": 4,
        "in_pruned_trees": 3,
        "collapsed_onto_kept_node": 1,
        "not_placed": 0,
        "share_placed": 1.0,
        "roles": {"gain": 2, "context": 3, "loss": 3},
    }
    assert report["ortholog_tree_check"]["agree"] == 2
    with duckdb.connect(str(catalog.path / "integration.duckdb"), read_only=True) as db:
        statuses = dict(db.execute("SELECT ptn, mapping_status FROM panther_nodes WHERE is_leaf").fetchall())
        node_map = db.execute("SELECT ptn, placed_ptn FROM panther_node_map").fetchall()
        families = {
            r[0]: r[1:]
            for r in db.execute(
                "SELECT id, has_tree, tree_leaf_count, gene_ids, status, member_count FROM families"
            ).fetchall()
        }
    # Unloaded species are pruned; unmapped leaves stay visible without a gene link.
    assert "PTN900005" not in statuses and statuses["PTN900004"] == "unmapped"
    assert node_map == [("PTN800003", "PTN900003")]
    assert families["PANTHER:PTHR00001"][:3] == (True, 5, ["HGNC:1", "HGNC:2", "PomBase:SPTEST.1"])
    assert families["PANTHER:PTHR00002"] == (True, 2, ["HGNC:3"], "UNREVIEWED", 0)
    assert "PANTHER:PTHR00003" not in families


def test_family_search_finds_iba_and_paint_nodes(panther_data):
    client = TestClient(create_app(panther_data, "duckdb"))
    for search in ("PTN800000", "PTN123"):
        hits = client.post("/api/query", json={"collection": "families", "search": search}).json()["hits"]
        assert [h["id"] for h in hits] == ["PANTHER:PTHR00001"]


def test_family_search_and_taxa_cover_genes_known_only_from_the_tree(panther_data):
    """PTHR00001 has a cached record; GENE2 and test1 reach it only through its tree."""
    client = TestClient(create_app(panther_data, "duckdb"))

    def found(search):
        hits = client.post("/api/query", json={"collection": "families", "search": search}).json()["hits"]
        return [h["id"] for h in hits]

    assert found("GENE2") == found("test1") == ["PANTHER:PTHR00001"]
    assert found("GENE3") == ["PANTHER:PTHR00002"]
    with duckdb.connect(str(Catalog(panther_data).path / "integration.duckdb"), read_only=True) as db:
        records = db.execute(
            """SELECT f.id, f.gene_symbols, f.taxon_ids, f.search_text, list(g.taxon_id)
               FROM families f JOIN genes g ON list_contains(f.gene_ids, g.id) WHERE f.has_tree GROUP BY ALL"""
        ).fetchall()
    assert len(records) == 2
    for identifier, symbols, taxa, search_text, gene_taxa in records:
        assert set(gene_taxa) <= set(taxa) and taxa == sorted(set(taxa)), identifier
        assert all(symbol in search_text for symbol in symbols), identifier


def test_genes_of_one_species_are_not_tree_orthologs(panther_data, tmp_path):
    """Without PANTHER calls for a species, a speciation node still joins two of its genes as homologs."""
    assert relation("speciation", None, covered=False, same_species=True) == "homolog"
    assert relation("duplication", None, covered=False, same_species=True) == "paralog"
    data = tmp_path / "data"
    shutil.copytree(panther_data, data)
    path = Catalog(data).path
    with duckdb.connect(str(path / "integration.duckdb")) as db:
        # Fission yeast as if PANTHER's ortholog file did not cover it: test1 and test2 meet at the root.
        db.execute("DELETE FROM panther_ortholog_species WHERE species = 'pombe'")
        db.execute("DELETE FROM panther_orthologs")
        db.execute(
            "INSERT INTO genes BY NAME SELECT 'PomBase:SPTEST.2' AS id, 'test2' AS symbol, 'pombe' AS species"
        )
        db.execute("UPDATE panther_nodes SET gene_id = 'PomBase:SPTEST.2' WHERE symbol = 'test2'")
    result = gene_evolution(path, {"id": "PomBase:SPTEST.1", "species": "pombe"})
    relatives = {
        r["symbol"]: (r["relation"], r["ortholog_source"], r["lca_event"]) for r in result["relatives"]
    }
    assert relatives["test2"] == ("homolog", "", "speciation")
    assert relatives["GENE1"] == relatives["GENE2"] == ("ortholog", "tree", "speciation")
    assert result["counts"]["ortholog"] == 3 and result["counts"]["homolog"] == 1
    # The comparison beside orthologs has no column from the gene's own species.
    assert [g["id"] for g in result["comparison"]["genes"]] == ["PomBase:SPTEST.1", "HGNC:1", "HGNC:2"]


def test_gene_evolution_lists_orthologs_paralogs_and_comparison(panther_data):
    client = TestClient(create_app(panther_data, "duckdb"))
    result = client.get("/api/evolution/genes/HGNC:1").json()
    assert result["family"]["family_id"] == "PANTHER:PTHR00001"
    assert result["family"]["subfamily_id"] == "PANTHER:PTHR00001:SF1"
    relatives = {
        (r["symbol"], r["relation"], r["panther_call"], r["ortholog_source"], r["lca_event"])
        for r in result["relatives"]
    }
    assert relatives == {
        ("test1", "ortholog", "LDO", "panther", "speciation"),
        # Worm is not in the reference ortholog file: the tree decides.
        ("aap-1", "ortholog", "", "tree", "speciation"),
        ("GENE2", "paralog", "", "", "duplication"),
        # Both species covered and no PANTHER call: only a homolog.
        ("test2", "homolog", "", "", "speciation"),
    }
    assert [r["symbol"] for r in result["relatives"]][:2] == ["test1", "aap-1"]
    assert result["counts"] == {"ortholog": 2, "paralog": 1, "xenolog": 0, "homolog": 1, "conflicts": 0}
    comparison = result["comparison"]
    assert [(g["id"], g["panther_call"], g["iba_seed"]) for g in comparison["genes"]] == [
        ("HGNC:1", "", False),
        ("PomBase:SPTEST.1", "LDO", True),
    ]
    kinase = next(t for t in comparison["terms"] if t["id"] == "GO:0016301")
    assert kinase["cells"]["PomBase:SPTEST.1"]["seed"] is True
    assert kinase["cells"]["HGNC:1"]["groups"] == ["experimental", "iba"]
    assert result["iba_nodes"][0]["ptn"] == "PTN800000" and result["iba_nodes"][0]["event"] == "speciation"


def test_gene_evolution_explains_missing_data(panther_data, built_data):
    client = TestClient(create_app(panther_data, "duckdb"))
    tree_only = client.get("/api/evolution/genes/HGNC:3").json()
    assert tree_only["available"] and tree_only["counts"]["ortholog"] == 1
    assert tree_only["relatives"][0]["ortholog_source"] == "tree"
    catalog = Catalog(built_data)
    old = gene_evolution(catalog.path, {"id": "HGNC:1", "species": "human"})
    assert old == {
        "available": False,
        "reason": "PANTHER data is not loaded in this build.",
        "version": "",
        "iba_nodes": [],
    }


def test_family_tree_marks_iba_gain_and_loss_nodes(panther_data):
    client = TestClient(create_app(panther_data, "duckdb"))
    tree = client.get("/api/evolution/families/PANTHER:PTHR00001").json()
    assert tree["family"]["leaf_count"] == 5 and tree["family"]["family_record"]
    assert [n["id"] for n in tree["nodes"]][:3] == ["PTN800000", "PTN800001", "PTN900001"]
    assert next(n for n in tree["nodes"] if n["id"] == "PTN900002")["subfamily_root"] == "PTHR00001:SF2"
    columns = {c["id"]: c for c in tree["columns"]}
    assert columns["GO:0016301"]["kind"] == "iba" and columns["GO:0016301"]["gain_nodes"] == ["PTN800000"]
    # The ancestor cited beside a loss is context, not a second loss node.
    assert columns["GO:0004672"]["loss_nodes"] == ["PTN900002"]
    assert columns["GO:0004672"]["gain_nodes"] == []
    # A loss at a pruned node is drawn where it collapsed: test1's leaf.
    assert columns["GO:0005515"]["loss_nodes"] == ["PTN900003"]
    assert tree["cells"]["HGNC:1"]["GO:0016301"] == "EB"
    assert tree["cells"]["HGNC:2"]["GO:0004672"] == "N"
    assert client.get("/api/evolution/families/PTHR99999").status_code == 404


def test_panther_links_resolve_to_local_trees_or_panther(panther_data):
    client = TestClient(create_app(panther_data, "duckdb"))

    def location(path):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 307
        return response.headers["location"]

    assert location("/panther/PTN800000") == "/families/PANTHER:PTHR00001?node=PTN800000#tree"
    assert location("/panther/PANTHER:PTN810000") == "/families/PANTHER:PTHR00002?node=PTN810000#tree"
    assert location("/panther/PTN800003") == "/families/PANTHER:PTHR00001?node=PTN900003#tree"
    assert location("/panther/PTN999") == "/?collection=families&q=PANTHER%3APTN999"
    assert location("/panther/PTHR00001:SF1") == "/families/PANTHER:PTHR00001"
    assert location("/panther/PTHR99999").startswith(
        "https://www.pantherdb.org/panther/family.do?clsAccession="
    )
    assert client.get("/panther/javascript:alert(1)").status_code == 404
    iba = client.get("/api/genes/HGNC:2").json()["iba_core_function"]
    assert iba["panther_nodes"][0]["ptn"] == "PTN800000" and iba["panther_nodes"][0]["event"] == "speciation"


def test_pruned_loss_node_is_listed_on_the_gene_page(panther_data):
    client = TestClient(create_app(panther_data, "duckdb"))
    nodes = {n["ptn"]: n for n in client.get("/api/evolution/genes/PomBase:SPTEST.1").json()["iba_nodes"]}
    assert nodes["PTN800003"]["in_tree"] is False and nodes["PTN800003"]["placed_ptn"] == "PTN900003"
    assert nodes["PTN800003"]["terms"][0]["negated"] is True
    # The ancestor cited beside the loss is where the function was gained, so it is not marked NOT.
    assert nodes["PTN800000"]["terms"][0]["negated"] is False
    # A gain ancestor pruned onto the retained loss node stays the ancestor: the leaf holds the loss.
    terms = {(ptn, t["id"]): t["negated"] for ptn, n in nodes.items() for t in n["terms"]}
    assert terms[("PTN900003", "GO:9999999")] is True
    assert terms[("PTN800003", "GO:9999999")] is False
