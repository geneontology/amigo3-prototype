"""PANTHER families, reconciled gene trees and ortholog calls, from versioned bulk files.

``amigo3 fetch`` downloads PANTHER release files from the bulk mirror (see
docs/panther.md): one sequence-classification file per loaded genome, the PAINT
node file (tree node AN label → PTN ID and subfamily), the reference-genome
ortholog file and the gene trees. The trees come from a large tarball that is
streamed once; only its ``.tree`` files are kept, and reading stops when the
tarball moves past them to the HMMs.

Builds prune each full tree to the loaded species, so the place where every
pruned node collapsed is exact. Orthologs are PANTHER's calls where its
reference-genome file covers both species; otherwise they follow a speciation
node at the last common ancestor, for genes of different species. Paralogs and xenologs follow the event at the
last common ancestor. Nothing here creates GO annotations.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import itertools
import os
import re
import tarfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pyarrow as pa

from amigo3.loading import load_table

USER_AGENT = "amigo3-panther-fetch"
# NHX event codes in PANTHER .tree files.
EVENT_CODES = {"0>1": "speciation", "1>0": "duplication", "0>0": "horizontal_transfer"}
TOKEN = re.compile(r"\(|\)|,|;|AN\d+|:-?[0-9.]+(?:[eE][-+]?[0-9]+)?|\[&&NHX:[^\]]*\]")
# PANTHER leaf names are SPECIES|DB=ID|UniProtKB=ACC; map provider databases to CURIE prefixes.
PROVIDER_PREFIXES = {
    "HGNC": "HGNC",
    "MGI": "MGI",
    "SGD": "SGD",
    "PomBase": "PomBase",
    "WormBase": "WB",
    "FlyBase": "FB",
    "dictyBase": "dictyBase",
    "ZFIN": "ZFIN",
    "RGD": "RGD",
    "TAIR": "TAIR",
    "Xenbase": "Xenbase",
    "Gene": "NCBIGene",
    "GeneID": "NCBIGene",
    "Ensembl": "ENSEMBL",
    "EnsemblGenome": "EnsemblGenomes",
}


class PantherError(RuntimeError):
    pass


# --------------------------------------------------------------------------- sources


def bulk_entries(entry: dict, species: dict) -> list[dict]:
    """Expand one ``panther_bulk`` source into checksummed per-file sources.

    >>> entries = bulk_entries(
    ...     {"id": "panther", "kind": "panther_bulk", "url": "https://p/ftp/", "release": "19.0", "paint_release": "2026-08-28"},
    ...     {"pombe": {"taxon": "NCBITaxon:4896", "panther_genome": "fission_yeast"}, "PSEPK": {"taxon": "NCBITaxon:160488"}},
    ... )
    >>> [(e["id"], e["kind"]) for e in entries]
    [('panther_trees', 'panther_trees'), ('panther_nodes', 'panther_nodes'), ('panther_orthologs', 'panther_orthologs'), ('panther_pombe', 'panther_classification')]
    >>> entries[-1]["url"]
    'https://p/ftp/sequence_classifications/19.0/PANTHER_Sequence_Classification_files/PTHR19.0_fission_yeast'
    """
    base, release = entry["url"].rstrip("/") + "/", str(entry["release"])
    common = {"release": release, "panther_source": entry["id"]}
    entries = [
        {
            "id": f"{entry['id']}_trees",
            "kind": "panther_trees",
            "url": f"{base}downloads/TreeGrafter/PANTHER{release}_data_trees_hmms_only.tar.gz",
            **common,
        },
        {
            "id": f"{entry['id']}_nodes",
            "kind": "panther_nodes",
            "url": f"{base}downloads/paint/{release}/{entry['paint_release']}/PAINT_TreeGrafter_Annotations_TOTAL.txt.gz",
            "paint_release": str(entry["paint_release"]),
            **common,
        },
        {
            "id": f"{entry['id']}_orthologs",
            "kind": "panther_orthologs",
            "url": f"{base}ortholog/{release}/RefGenomeOrthologs.tar.gz",
            **common,
        },
    ]
    for key, config in species.items():
        if config.get("panther_genome"):
            entries.append(
                {
                    "id": f"{entry['id']}_{key}",
                    "kind": "panther_classification",
                    "species": key,
                    "panther_genome": config["panther_genome"],
                    "url": f"{base}sequence_classifications/{release}/PANTHER_Sequence_Classification_files/"
                    f"PTHR{release}_{config['panther_genome']}",
                    **common,
                }
            )
    return entries


class _Counted(io.RawIOBase):
    """A readable byte stream over an iterator of chunks, counting what is read."""

    def __init__(self, chunks):
        self.chunks, self.buffer, self.bytes = iter(chunks), b"", 0

    def readable(self):
        return True

    def readinto(self, target):
        while not self.buffer:
            try:
                self.buffer = next(self.chunks)
            except StopIteration:
                return 0
        size = min(len(target), len(self.buffer))
        target[:size], self.buffer = self.buffer[:size], self.buffer[size:]
        self.bytes += size
        return size


def fetch_trees(entry: dict, data: Path, client: httpx.Client | None = None) -> dict:
    """Stream PANTHER's tree tarball and keep only its ``Tree_MSF/*.tree`` files.

    The tarball (about 2.9 GB) lists all trees first and then the HMMs, so
    reading stops at the first member after the tree directory. The kept trees
    are written, in upstream order and with fixed metadata, to a gzipped tar
    whose checksum identifies them; the upstream URL, headers and the bytes read
    are recorded beside it.
    """
    raw = data / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    temp = raw / f"{entry['id']}.download"
    client = client or httpx.Client(timeout=300, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    trees = 0
    try:
        with client.stream("GET", entry["url"]) as response:
            if response.status_code != 200:
                raise PantherError(f"{entry['url']}: HTTP {response.status_code}")
            chunks = response.iter_bytes(1 << 20)
            first = next(chunks, b"")
            if not first.startswith(b"\x1f\x8b"):
                hint = " (a Cloudflare challenge page)" if b"Just a moment" in first[:4000] else ""
                raise PantherError(f"{entry['url']} did not return a gzipped tarball{hint}")
            stream = _Counted(itertools.chain([first], chunks))
            seen_trees = False
            with (
                temp.open("wb") as handle,
                gzip.GzipFile(fileobj=handle, mode="wb", mtime=0) as gz,
                tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as out,
                tarfile.open(fileobj=io.BufferedReader(stream, 1 << 20), mode="r|gz") as tar,
            ):
                for member in tar:
                    in_trees = "/Tree_MSF/" in member.name
                    if seen_trees and not in_trees:
                        break
                    seen_trees = seen_trees or in_trees
                    if in_trees and member.isfile() and member.name.endswith(".tree"):
                        content = tar.extractfile(member).read()
                        info = tarfile.TarInfo(member.name.rsplit("/", 1)[-1])
                        info.size, info.mtime, info.mode = len(content), 0, 0o644
                        out.addfile(info, io.BytesIO(content))
                        trees += 1
            metadata = {
                k: response.headers[k]
                for k in ("etag", "last-modified", "content-length")
                if k in response.headers
            }
        if not trees:
            raise PantherError(f"{entry['url']}: no Tree_MSF/*.tree files found")
        sha = hashlib.sha256(temp.read_bytes()).hexdigest()
        path = raw / f"{entry['id']}-{sha[:16]}.tar.gz"
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    print(f"Fetched {entry['id']}: {trees:,} trees after reading {stream.bytes:,} upstream bytes", flush=True)
    return {
        **entry,
        "sha256": sha,
        "path": str(path.relative_to(data)),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "tree_count": trees,
        # Approximate: depends on network chunking. The kept trees' checksum is the identity.
        "upstream_bytes_read": stream.bytes,
        **{"upstream_" + k.replace("-", "_"): v for k, v in metadata.items()},
    }


# --------------------------------------------------------------------------- parse


def parse_tree(text: str) -> list[dict]:
    """Nodes of a PANTHER ``.tree`` file (NHX newick, then ``ANn:LEAF NAME;`` lines), in pre-order.

    >>> nodes = parse_tree("((AN2:0.1,AN3:0.2):0.3[&&NHX:Ev=1>0:ID=AN1],AN4:0.5)[&&NHX:Ev=0>1:S=Opisthokonts:ID=AN0];\\nAN2:HUMAN|HGNC=1|UniProtKB=P1;\\nAN3:HUMAN|HGNC=2|UniProtKB=P2;\\nAN4:SCHPO|PomBase=S1|UniProtKB=Q1;\\n")
    >>> [(n["an"], n["parent"], n["event"], n["taxon_range"], n["length"]) for n in nodes]
    [('AN0', None, 'speciation', 'Opisthokonts', None), ('AN1', 0, 'duplication', '', 0.3), ('AN2', 1, '', '', 0.1), ('AN3', 1, '', '', 0.2), ('AN4', 0, '', '', 0.5)]
    >>> nodes[4]["name"]
    'SCHPO|PomBase=S1|UniProtKB=Q1'
    """
    topology, _, rest = text.partition("\n")
    names = {}
    for line in rest.splitlines():
        an, sep, name = line.strip().rstrip(";").partition(":")
        if sep:
            names[an] = name
    nodes: list[dict] = []
    stack: list[int] = []
    last = None

    def add(an, leaf):
        nodes.append(
            {
                "an": an,
                "parent": stack[-1] if stack else None,
                "children": [],
                "is_leaf": leaf,
                "event": "",
                "taxon_range": "",
                "length": None,
                "name": names.get(an, "") if leaf else "",
                # Depth in the full, unpruned tree: orders cited nodes that collapse onto one kept node.
                "full_depth": nodes[stack[-1]]["full_depth"] + 1 if stack else 0,
            }
        )
        if stack:
            nodes[stack[-1]]["children"].append(len(nodes) - 1)
        return len(nodes) - 1

    for match in TOKEN.finditer(topology):
        token = match.group()
        if token == "(":
            stack.append(add(None, False))
            last = None
        elif token == ")":
            last = stack.pop()
        elif token.startswith("AN"):
            last = add(token, True)
        elif token.startswith(":"):
            nodes[last]["length"] = float(token[1:])
        elif token.startswith("[&&NHX:"):
            for field in token[7:-1].split(":"):
                key, _, value = field.partition("=")
                if key == "Ev":
                    nodes[last]["event"] = EVENT_CODES.get(value, value)
                elif key == "S":
                    nodes[last]["taxon_range"] = value
                elif key == "ID":
                    nodes[last]["an"] = value
    return nodes


def prune(nodes: list[dict], keep) -> tuple[list[dict], dict[str, str | None]]:
    """Keep leaves for which ``keep(node)`` is true; drop empty clades and collapse single-child nodes.

    Returns the kept nodes in pre-order, with ``parent_an``, ``depth`` and branch
    lengths summed over collapsed nodes, and a map from every removed node to
    the kept node it collapsed onto (None when no kept leaf is below it).

    >>> nodes = parse_tree("(((AN3:1,AN4:1):1[&&NHX:Ev=0>1:ID=AN2],AN5:1):1[&&NHX:Ev=1>0:ID=AN1],AN6:2)[&&NHX:Ev=0>1:ID=AN0];\\nAN3:A|x;\\nAN4:B|x;\\nAN5:A|y;\\nAN6:A|z;\\n")
    >>> kept, removed = prune(nodes, lambda n: n["name"].startswith("A|"))
    >>> [(n["an"], n["parent_an"], n["length"]) for n in kept]
    [('AN0', None, None), ('AN1', 'AN0', 1.0), ('AN3', 'AN1', 2.0), ('AN5', 'AN1', 1.0), ('AN6', 'AN0', 2.0)]
    >>> removed
    {'AN2': 'AN3', 'AN4': None}
    """
    rep: list[int | None] = [None] * len(nodes)
    kept_children: dict[int, list[int]] = {}
    for index in range(len(nodes) - 1, -1, -1):  # children follow their parent in pre-order
        node = nodes[index]
        if node["is_leaf"]:
            rep[index] = index if keep(node) else None
            continue
        reps = [rep[c] for c in node["children"] if rep[c] is not None]
        if len(reps) > 1:
            rep[index], kept_children[index] = index, reps
        else:
            rep[index] = reps[0] if reps else None
    kept: list[dict] = []
    root = rep[0] if nodes else None
    if root is not None:
        stack = [(root, None, 0)]
        while stack:
            index, parent, depth = stack.pop()
            length = None
            if parent is not None:
                # Sum the branch over nodes collapsed between this node and its kept parent.
                total, current = 0.0, index
                while current != parent:
                    total += nodes[current]["length"] or 0.0
                    current = nodes[current]["parent"]
                length = round(total, 6)
            kept.append(
                {
                    **nodes[index],
                    "parent_an": nodes[parent]["an"] if parent is not None else None,
                    "depth": depth,
                    "length": length,
                }
            )
            stack.extend((child, index, depth + 1) for child in reversed(kept_children.get(index, [])))
    kept_ids = {n["an"] for n in kept}
    removed = {
        node["an"]: (nodes[rep[i]]["an"] if rep[i] is not None else None)
        for i, node in enumerate(nodes)
        if node["an"] not in kept_ids
    }
    return kept, removed


def leaf_identifiers(name: str) -> tuple[str, list[str], str]:
    """Species code, candidate CURIEs (provider first, UniProt last) and the UniProt CURIE.

    >>> leaf_identifiers("MOUSE|MGI=MGI=1353611|UniProtKB=O88822")
    ('MOUSE', ['MGI:1353611', 'UniProtKB:O88822'], 'UniProtKB:O88822')
    >>> leaf_identifiers("ARATH|TAIR=locus=2174368|UniProtKB=Q8H1Z0")
    ('ARATH', ['TAIR:locus:2174368', 'UniProtKB:Q8H1Z0'], 'UniProtKB:Q8H1Z0')
    >>> leaf_identifiers("CAEEL|WormBase=WBGene00009903|UniProtKB=Q20612")[1]
    ['WB:WBGene00009903', 'UniProtKB:Q20612']
    """
    code, *parts = str(name or "").split("|")
    candidates, uniprot = [], ""
    for part in parts:
        database, _, value = part.partition("=")
        if not value:
            continue
        if value.startswith(database + "="):
            value = value[len(database) + 1 :]
        if database == "UniProtKB":
            uniprot = "UniProtKB:" + value
            continue
        prefix = PROVIDER_PREFIXES.get(database, database)
        candidates.append(f"{prefix}:{value.replace('=', ':')}")
    return code, candidates + ([uniprot] if uniprot else []), uniprot


def subfamily_id(family: str, value: str | None) -> str:
    """Full subfamily ID from either 'SF1' or 'PTHR1:SF1'.

    >>> subfamily_id("PTHR28002", "SF1"), subfamily_id("PTHR28002", "PTHR28002:SF1")
    ('PTHR28002:SF1', 'PTHR28002:SF1')
    """
    if not value:
        return ""
    return value if value.startswith("PTHR") else f"{family}:{value}"


def relatives(nodes: list[dict], focus: str) -> list[dict]:
    """Every other leaf with its last common ancestor (LCA) with ``focus`` and that node's event.

    A node's event does not say which child lineage received a horizontal
    transfer, so only the LCA event is used: PANTHER's own calls decide
    orthology, and the LCA event separates paralogs and xenologs.

    >>> nodes = [
    ...     {"ptn": "R", "parent_ptn": "", "is_leaf": False, "event": "speciation", "taxon_range": "X"},
    ...     {"ptn": "D", "parent_ptn": "R", "is_leaf": False, "event": "duplication", "taxon_range": "Y"},
    ...     {"ptn": "a", "parent_ptn": "D", "is_leaf": True, "event": "", "taxon_range": ""},
    ...     {"ptn": "b", "parent_ptn": "D", "is_leaf": True, "event": "", "taxon_range": ""},
    ...     {"ptn": "c", "parent_ptn": "R", "is_leaf": True, "event": "", "taxon_range": ""},
    ... ]
    >>> [(r["ptn"], r["lca_event"], r["lca_ptn"]) for r in relatives(nodes, "a")]
    [('b', 'duplication', 'D'), ('c', 'speciation', 'R')]
    """
    by_id = {n["ptn"]: n for n in nodes}
    children = defaultdict(list)
    for node in nodes:
        if node["parent_ptn"]:
            children[node["parent_ptn"]].append(node["ptn"])
    if focus not in by_id:
        return []
    result = []
    previous, ancestor = focus, by_id[focus]["parent_ptn"]
    while ancestor:
        lca = by_id[ancestor]
        stack = [child for child in children[ancestor] if child != previous]
        while stack:
            current = stack.pop()
            if by_id[current]["is_leaf"]:
                result.append(
                    {
                        "ptn": current,
                        "lca_ptn": ancestor,
                        "lca_event": lca["event"],
                        "lca_taxon_range": lca["taxon_range"],
                    }
                )
            stack.extend(children[current])
        previous, ancestor = ancestor, lca["parent_ptn"]
    order = {n["ptn"]: i for i, n in enumerate(nodes)}
    return sorted(result, key=lambda r: order[r["ptn"]])


def relation(
    lca_event: str, panther_call: str | None, covered: bool = True, same_species: bool = False
) -> str:
    """PANTHER's ortholog call first; otherwise the event at the last common ancestor.

    ``covered`` says whether PANTHER's reference-genome ortholog file covers both
    species. When it does not, a speciation ancestor is the ortholog call, unless
    both genes belong to one species: orthologs diverged with their species, so a
    speciation node above two genes of one species says only that they are homologs.

    >>> relation("speciation", "LDO"), relation("duplication", None), relation("horizontal_transfer", None)
    ('ortholog', 'paralog', 'xenolog')
    >>> relation("speciation", None), relation("speciation", None, covered=False)
    ('homolog', 'ortholog')
    >>> relation("speciation", None, covered=False, same_species=True)
    'homolog'
    """
    if panther_call:
        return "ortholog"
    if lca_event == "speciation" and not covered and not same_species:
        return "ortholog"
    return {"duplication": "paralog", "horizontal_transfer": "xenolog"}.get(lca_event, "homolog")


def lca_event(parents: dict[str, str], depth: dict[str, int], events: dict[str, str], a: str, b: str) -> str:
    while depth.get(a, 0) > depth.get(b, 0):
        a = parents[a]
    while depth.get(b, 0) > depth.get(a, 0):
        b = parents[b]
    while a != b:
        a, b = parents[a], parents[b]
    return events.get(a, "")


def ortholog_check(nodes: list[dict], orthologs: list[dict]) -> dict:
    """Count PANTHER ortholog calls whose leaves do not meet at a speciation node in the tree."""
    by_family = defaultdict(list)
    for node in nodes:
        by_family[node["family_id"]].append(node)
    pairs_by_family = defaultdict(list)
    for pair in orthologs:
        pairs_by_family[pair["family_id"]].append(pair)
    disagreements, checked, examples = Counter(), 0, []
    for family, pairs in pairs_by_family.items():
        members = by_family.get(family, [])
        parents = {n["ptn"]: n["parent_ptn"] for n in members}
        depth = {n["ptn"]: n["depth"] for n in members}
        events = {n["ptn"]: n["event"] for n in members}
        for pair in pairs:
            if pair["ptn_a"] not in parents or pair["ptn_b"] not in parents:
                disagreements["leaf_missing_from_tree"] += 1
                continue
            checked += 1
            event = lca_event(parents, depth, events, pair["ptn_a"], pair["ptn_b"])
            if event != "speciation":
                disagreements[event or "unknown"] += 1
                if len(examples) < 5:
                    examples.append({**pair, "lca_event": event})
    mismatched = sum(v for k, v in disagreements.items() if k != "leaf_missing_from_tree")
    return {
        "checked": checked,
        "agree": checked - mismatched,
        "disagreements": dict(disagreements),
        "examples": examples,
    }


# --------------------------------------------------------------------------- build

GENE_SCHEMA = pa.schema(
    [
        (k, pa.string())
        for k in (
            "species",
            "accession",
            "uniprot_id",
            "provider_id",
            "symbol",
            "family_id",
            "family_name",
            "subfamily_id",
            "subfamily_name",
            "gene_id",
            "mapping_status",
        )
    ]
)
NODE_SCHEMA = pa.schema(
    [
        ("family_id", pa.string()),
        ("ptn", pa.string()),
        ("parent_ptn", pa.string()),
        ("position", pa.int64()),
        ("depth", pa.int64()),
        ("full_depth", pa.int64()),
        ("is_leaf", pa.bool_()),
        ("event", pa.string()),
        ("taxon_range", pa.string()),
        ("subfamily_id", pa.string()),
        ("prop_subfamily_id", pa.string()),
        ("subfamily_name", pa.string()),
        ("branch_length", pa.float64()),
        ("organism", pa.string()),
        ("species_code", pa.string()),
        ("species", pa.string()),
        ("node_name", pa.string()),
        ("symbol", pa.string()),
        ("definition", pa.string()),
        ("uniprot_id", pa.string()),
        ("gene_id", pa.string()),
        ("mapping_status", pa.string()),
    ]
)
KEPT_SCHEMA = pa.schema(
    [
        ("family_id", pa.string()),
        ("an", pa.string()),
        ("parent_an", pa.string()),
        ("position", pa.int64()),
        ("depth", pa.int64()),
        ("full_depth", pa.int64()),
        ("is_leaf", pa.bool_()),
        ("event", pa.string()),
        ("taxon_range", pa.string()),
        ("branch_length", pa.float64()),
        ("species_code", pa.string()),
        ("species", pa.string()),
        ("node_name", pa.string()),
        ("symbol", pa.string()),
        ("uniprot_id", pa.string()),
        ("gene_id", pa.string()),
        ("mapping_status", pa.string()),
    ]
)
REMOVED_SCHEMA = pa.schema(
    [(k, pa.string()) for k in ("family_id", "an", "placed_an")] + [("full_depth", pa.int64())]
)
NODE_MAP_SCHEMA = pa.schema(
    [(k, pa.string()) for k in ("family_id", "ptn", "placed_ptn")] + [("full_depth", pa.int64())]
)
ORTHOLOG_SCHEMA = pa.schema(
    [(k, pa.string()) for k in ("family_id", "ptn_a", "ptn_b", "ortholog_type", "common_ancestor")]
)
COVERAGE_SCHEMA = pa.schema([("species", pa.string())])
FAMILY_SCHEMA = pa.schema(
    [
        ("family_id", pa.string()),
        ("family_name", pa.string()),
        ("panther_version", pa.string()),
        ("node_count", pa.int64()),
        ("leaf_count", pa.int64()),
        ("mapped_leaf_count", pa.int64()),
        ("error", pa.string()),
    ]
)
IBA_SCHEMA = pa.schema(
    [(k, pa.string()) for k in ("annotation_id", "gene_id", "ontology_class_id", "term_label", "aspect")]
    + [("negation", pa.bool_())]
    + [(k, pa.string()) for k in ("ptn", "family_id", "role", "placed_ptn")]
)
LEAF_SCHEMA = pa.schema([(k, pa.string()) for k in ("family_id", "an", "uniprot_id")])
GRAFT_NODE_SCHEMA = pa.schema(
    [(k, pa.string()) for k in ("family_id", "an", "ptn", "subfamily_id", "uniprot_id")]
    + [("go_ids", pa.list_(pa.string()))]
)
PANGO_SCHEMA = pa.schema(
    [(k, pa.string()) for k in ("panther_id", "family_id", "ontology_class_id")]
    + [("term_node_count", pa.int64()), ("node_count", pa.int64())]
)
TABLES = (
    ("panther_genes", GENE_SCHEMA),
    ("panther_nodes", NODE_SCHEMA),
    ("panther_node_map", NODE_MAP_SCHEMA),
    ("panther_orthologs", ORTHOLOG_SCHEMA),
    ("panther_ortholog_species", COVERAGE_SCHEMA),
    ("panther_families", FAMILY_SCHEMA),
    ("panther_iba", IBA_SCHEMA),
    ("panther_pango", PANGO_SCHEMA),
    ("panther_graft_nodes", GRAFT_NODE_SCHEMA),
)


def create(db, name: str, rows: list[dict], schema: pa.Schema, temp: bool = False) -> None:
    table = pa.Table.from_pylist([{k: r.get(k) for k in schema.names} for r in rows], schema=schema)
    load_table(db, name, table, temp)


def empty_tables(db) -> None:
    for name, schema in TABLES:
        create(db, name, [], schema)


def sources_of(manifest: dict, kind: str) -> list[dict]:
    return sorted((s for s in manifest.values() if s.get("kind") == kind), key=lambda s: s["id"])


def read_classifications(sources: list[dict], data: Path) -> list[dict]:
    """Rows of PANTHER sequence classification files: accession, UniProt, symbol, subfamily, names."""
    genes = []
    for source in sources:
        with (data / source["path"]).open(encoding="utf-8") as stream:
            for row in csv.reader(stream, delimiter="\t", quoting=csv.QUOTE_NONE):
                if len(row) < 6 or "|" not in row[0]:
                    continue
                accession, _, symbol, subfamily, family_name, subfamily_name = row[:6]
                code, candidates, uniprot = leaf_identifiers(accession)
                genes.append(
                    {
                        "species": source["species"],
                        "species_code": code,
                        "accession": accession,
                        "uniprot_id": uniprot,
                        "provider_id": candidates[0] if candidates and candidates[0] != uniprot else "",
                        "symbol": symbol,
                        "family_id": subfamily.split(":")[0],
                        "family_name": family_name,
                        "subfamily_id": subfamily if ":" in subfamily else "",
                        "subfamily_name": subfamily_name,
                        "_candidates": candidates,
                    }
                )
    return genes


def read_trees(path: Path, keep_codes: set[str], genes: dict[str, dict], code_species: dict[str, str]):
    """Prune every tree to loaded species: kept nodes, removed-node map, counts, and every
    leaf's UniProt accession (columns), so a graft point named by its leaf resolves."""
    kept_rows, removed_rows, files, families = [], [], 0, 0
    leaves = {"family_id": [], "an": [], "uniprot_id": []}
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            if not member.isfile() or not member.name.endswith(".tree"):
                continue
            files += 1
            family = member.name.rsplit("/", 1)[-1].removesuffix(".tree")
            nodes = parse_tree(tar.extractfile(member).read().decode("utf-8"))
            for node in nodes:
                if node["is_leaf"] and (uniprot := leaf_identifiers(node["name"])[2]):
                    leaves["family_id"].append(family)
                    leaves["an"].append(node["an"])
                    leaves["uniprot_id"].append(uniprot)
            kept, removed = prune(nodes, lambda n: n["name"].split("|", 1)[0] in keep_codes)
            if not kept:
                continue
            families += 1
            depth = {n["an"]: n["full_depth"] for n in nodes}
            for position, node in enumerate(kept):
                code = node["name"].split("|", 1)[0] if node["is_leaf"] else ""
                gene = genes.get(node["name"]) if node["is_leaf"] else None
                kept_rows.append(
                    {
                        "family_id": family,
                        "an": node["an"],
                        "parent_an": node["parent_an"],
                        "position": position,
                        "depth": node["depth"],
                        "full_depth": node["full_depth"],
                        "is_leaf": node["is_leaf"],
                        "event": node["event"],
                        "taxon_range": node["taxon_range"],
                        "branch_length": node["length"],
                        "species_code": code,
                        "species": code_species.get(code, ""),
                        "node_name": node["name"],
                        "symbol": (gene or {}).get("symbol", ""),
                        "uniprot_id": leaf_identifiers(node["name"])[2] if node["is_leaf"] else "",
                        "gene_id": (gene or {}).get("gene_id"),
                        "mapping_status": (gene or {}).get("mapping_status")
                        or ("" if not node["is_leaf"] else None),
                    }
                )
            removed_rows.extend(
                {"family_id": family, "an": an, "placed_an": placed, "full_depth": depth[an]}
                for an, placed in removed.items()
            )
    return kept_rows, removed_rows, files, families, leaves


def read_orthologs(path: Path, leaves: dict[str, tuple[str, str]], keep_codes: set[str]):
    """PANTHER reference-genome ortholog calls between loaded leaves, and the species codes the file covers."""
    rows, covered, skipped = [], set(), Counter()
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            for line in io.TextIOWrapper(tar.extractfile(member), encoding="utf-8"):
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 4:
                    continue
                a, b, kind, ancestor = parts[:4]
                code_a, code_b = a.split("|", 1)[0], b.split("|", 1)[0]
                covered.update((code_a, code_b))
                if code_a not in keep_codes or code_b not in keep_codes:
                    continue
                leaf_a, leaf_b = leaves.get(a), leaves.get(b)
                if not leaf_a or not leaf_b:
                    skipped["leaf_not_in_tree"] += 1
                elif leaf_a[0] != leaf_b[0]:
                    skipped["different_families"] += 1
                else:
                    rows.append(
                        {
                            "family_id": leaf_a[0],
                            "ptn_a": leaf_a[1],
                            "ptn_b": leaf_b[1],
                            "ortholog_type": kind,
                            "common_ancestor": ancestor,
                        }
                    )
    return rows, covered, skipped


def load_panther(db, data: Path, manifest: dict) -> dict:
    """Load PANTHER bulk files: genes, pruned trees, node map, ortholog calls and IBA node roles."""
    trees = sources_of(manifest, "panther_trees")
    if not trees:
        empty_tables(db)
        return {"status": "not configured"}
    trees = trees[0]
    paint = sources_of(manifest, "panther_nodes")[0]
    orthologs_source = sources_of(manifest, "panther_orthologs")[0]
    classifications = sources_of(manifest, "panther_classification")
    loaded = manifest["taxonomy"]["loaded_species"]
    release = str(trees.get("release", ""))

    genes = read_classifications(classifications, data)
    code_species = {g["species_code"]: g["species"] for g in genes}
    keep_codes = set(code_species)
    mapped = map_identifiers(db, [(g["species"], g.pop("_candidates")) for g in genes])
    for index, gene in enumerate(genes):
        gene["gene_id"], gene["mapping_status"] = mapped[index]
    by_accession = {g["accession"]: g for g in genes}
    family_names = {}
    subfamily_names = {}
    for gene in genes:
        family_names.setdefault(gene["family_id"], gene["family_name"])
        if gene["subfamily_id"]:
            subfamily_names.setdefault(gene["subfamily_id"], gene["subfamily_name"])

    # PAINT node file: every tree node's AN label → PTN ID and subfamily.
    paint_path = str((data / paint["path"]).resolve()).replace("'", "''")
    db.execute(f"""CREATE TEMP TABLE panther_paint AS SELECT
          split_part(a, ':', 1) AS family_id, split_part(a, ':', 2) AS an,
          nullif(regexp_extract(b, '(PTHR[0-9]+:SF[0-9]+)', 1), '') AS subfamily_id, trim(c) AS ptn,
          regexp_extract_all(b, 'GO:[0-9]{{7}}') AS go_ids
        FROM read_csv('{paint_path}', delim='\t', header=false, quote='', escape='', compression='gzip',
                      columns={{'a': 'VARCHAR', 'b': 'VARCHAR', 'c': 'VARCHAR'}})""")
    paint_families = db.execute("SELECT count(DISTINCT family_id) FROM panther_paint").fetchone()[0]
    pango = load_pango(db)

    kept, removed, tree_files, tree_families, leaves = read_trees(
        data / trees["path"], keep_codes, by_accession, code_species
    )
    graft_nodes = load_graft_nodes(db, leaves)
    # Leaves whose accession is missing from the classification files still map by identifier.
    unknown = [n for n in kept if n["is_leaf"] and n["mapping_status"] is None]
    for node, (gene_id, status) in zip(
        unknown,
        map_identifiers(db, [(n["species"], leaf_identifiers(n["node_name"])[1]) for n in unknown]).values(),
        strict=True,
    ):
        node["gene_id"], node["mapping_status"] = gene_id, status
    create(db, "panther_kept", kept, KEPT_SCHEMA, temp=True)
    create(db, "panther_removed", removed, REMOVED_SCHEMA, temp=True)
    db.register(
        "panther_subfamily_names",
        pa.table({"subfamily_id": list(subfamily_names), "name": list(subfamily_names.values())}),
    )
    db.execute("""CREATE TABLE panther_nodes AS SELECT k.family_id,
          coalesce(p.ptn, k.family_id || ':' || k.an) AS ptn,
          CASE WHEN k.parent_an IS NULL THEN '' ELSE coalesce(pp.ptn, k.family_id || ':' || k.parent_an) END AS parent_ptn,
          k.position, k.depth, k.full_depth, k.is_leaf, k.event, k.taxon_range,
          -- A subfamily root: a non-root node whose subfamily differs from its parent's.
          CASE WHEN k.parent_an IS NOT NULL AND p.subfamily_id IS DISTINCT FROM pp.subfamily_id
               THEN coalesce(p.subfamily_id, '') ELSE '' END AS subfamily_id,
          coalesce(p.subfamily_id, '') AS prop_subfamily_id, coalesce(s.name, '') AS subfamily_name,
          k.branch_length, '' AS organism, k.species_code, k.species, k.node_name, k.symbol, '' AS definition,
          k.uniprot_id, k.gene_id, k.mapping_status
        FROM panther_kept k
        LEFT JOIN panther_paint p ON p.family_id = k.family_id AND p.an = k.an
        LEFT JOIN panther_paint pp ON pp.family_id = k.family_id AND pp.an = k.parent_an
        LEFT JOIN panther_subfamily_names s ON s.subfamily_id = p.subfamily_id
        ORDER BY k.family_id, k.position""")
    # Removed nodes with a kept node below them; nodes over unloaded species only are just counted.
    db.execute("""CREATE TABLE panther_node_map AS SELECT r.family_id, p.ptn, q.ptn AS placed_ptn, r.full_depth
        FROM panther_removed r JOIN panther_paint p ON p.family_id = r.family_id AND p.an = r.an
        JOIN panther_paint q ON q.family_id = r.family_id AND q.an = r.placed_an""")
    db.unregister("panther_subfamily_names")
    without_ptn = db.execute(
        "SELECT count(*) FROM panther_kept k ANTI JOIN panther_paint p USING (family_id, an)"
    ).fetchone()[0]
    create(db, "panther_genes", genes, GENE_SCHEMA)

    leaves = {
        name: (family, ptn)
        for name, family, ptn in db.execute(
            "SELECT node_name, family_id, ptn FROM panther_nodes WHERE is_leaf"
        ).fetchall()
    }
    orthologs, covered_codes, skipped = read_orthologs(data / orthologs_source["path"], leaves, keep_codes)
    covered = sorted({code_species[c] for c in covered_codes if c in code_species})
    create(db, "panther_orthologs", orthologs, ORTHOLOG_SCHEMA)
    create(db, "panther_ortholog_species", [{"species": s} for s in covered], COVERAGE_SCHEMA)

    families = defaultdict(lambda: {"node_count": 0, "leaf_count": 0, "mapped_leaf_count": 0})
    for node in kept:
        row = families[node["family_id"]]
        row["node_count"] += 1
        row["leaf_count"] += node["is_leaf"]
        row["mapped_leaf_count"] += bool(node["gene_id"])
    create(
        db,
        "panther_families",
        [
            {
                "family_id": f,
                "family_name": family_names.get(f, ""),
                "panther_version": release,
                "error": "",
                **row,
            }
            for f, row in sorted(families.items())
        ],
        FAMILY_SCHEMA,
    )

    # IBA with/from nodes: in the pruned tree, collapsed onto a kept node, or not in this release.
    iba = iba_rows(db)
    cited = sorted({r["ptn"] for r in iba})
    db.register("panther_cited", pa.table({"ptn": cited}))
    direct = {
        ptn: (family, depth)
        for ptn, family, depth in db.execute(
            "SELECT n.ptn, n.family_id, n.full_depth FROM panther_nodes n JOIN panther_cited USING (ptn)"
        ).fetchall()
    }
    collapsed = {
        ptn: (family, placed, depth)
        for ptn, family, placed, depth in db.execute(
            "SELECT m.ptn, m.family_id, m.placed_ptn, m.full_depth FROM panther_node_map m JOIN panther_cited USING (ptn)"
        ).fetchall()
    }
    db.unregister("panther_cited")
    for row in iba:
        if row["ptn"] in direct:
            (row["family_id"], row["full_depth"]), row["placed_ptn"] = direct[row["ptn"]], row["ptn"]
        else:
            row["family_id"], row["placed_ptn"], row["full_depth"] = collapsed.get(
                row["ptn"], (None, None, None)
            )
    parents = dict(db.execute("SELECT ptn, parent_ptn FROM panther_nodes").fetchall())
    assign_roles(iba, parents)
    create(db, "panther_iba", iba, IBA_SCHEMA)

    node_rows = [
        {"family_id": f, "ptn": p, "parent_ptn": q, "depth": d, "event": e}
        for f, p, q, d, e in db.execute(
            "SELECT family_id, ptn, parent_ptn, depth, event FROM panther_nodes"
        ).fetchall()
    ]
    check = ortholog_check(node_rows, orthologs)
    leaf_rows = [n for n in kept if n["is_leaf"]]
    species_report = {}
    for key, config in sorted(loaded.items()):
        if not config.get("panther_genome"):
            species_report[key] = {"panther_genome": None}
            continue
        rows = [g for g in genes if g["species"] == key]
        tree_leaves = [n for n in leaf_rows if n["species"] == key]
        species_report[key] = {
            "panther_genome": config["panther_genome"],
            "classified_genes": len(rows),
            "mapped_to_loaded_gene": sum(g["mapping_status"] == "mapped" for g in rows),
            "tree_leaves": len(tree_leaves),
            "tree_leaves_unmapped": sum(n["mapping_status"] != "mapped" for n in tree_leaves),
            "tree_leaves_ambiguous": sum(n["mapping_status"] == "ambiguous" for n in tree_leaves),
            "reference_orthologs": key in covered,
        }
    placed = {r["ptn"] for r in iba if r["placed_ptn"]}
    return {
        "status": "loaded",
        "panther_release": release,
        "paint_release": paint.get("paint_release", ""),
        "species": species_report,
        "not_panther_genomes": sorted(k for k, v in species_report.items() if not v["panther_genome"]),
        "trees": {
            "files": tree_files,
            "paint_families": paint_families,
            "missing_trees": max(0, paint_families - tree_files),
            "families_with_loaded_species": tree_families,
            "nodes": len(kept),
            "removed_nodes": len(removed),
            "removed_onto_kept_node": sum(r["placed_an"] is not None for r in removed),
            "nodes_without_ptn": without_ptn,
        },
        "pango": {**pango, "graft_nodes": graft_nodes},
        "ortholog_calls": len(orthologs),
        "ortholog_rows_skipped": dict(skipped),
        "reference_ortholog_species": covered,
        "ortholog_tree_check": check,
        "iba_ptn": {
            "rows": len(iba),
            "cited_nodes": len(cited),
            "in_pruned_trees": len(set(cited) & set(direct)),
            "collapsed_onto_kept_node": len({p for p in cited if p not in direct and p in placed}),
            "not_placed": len({p for p in cited if p not in direct and p not in collapsed}),
            "share_placed": round(len(placed) / len(cited), 4) if cited else None,
            "roles": dict(Counter(r["role"] for r in iba)),
        },
        "policy": "Orthologs are PANTHER's reference-genome calls; for species that file does not cover, a speciation node at the last common ancestor of genes from different species. Paralogs and xenologs follow the event at the last common ancestor. Trees are pruned to loaded species. No annotations are created.",
    }


def load_graft_nodes(db, leaves: dict[str, list]) -> dict:
    """Every PAINT node with its PTN, subfamily and GO terms, and, for a leaf, its UniProt accession.

    InterProScan's TreeGrafter step reports where a sequence grafts as a PTN or as a
    leaf name; either resolves here to the GO terms PANTHER assigns at that node.
    """
    db.register("panther_leaf_batch", pa.table(leaves, schema=LEAF_SCHEMA))
    db.execute("""CREATE TABLE panther_graft_nodes AS
        SELECT p.family_id, p.an, p.ptn, p.subfamily_id, l.uniprot_id, p.go_ids
        FROM panther_paint p LEFT JOIN panther_leaf_batch l USING (family_id, an)
        ORDER BY p.ptn""")
    db.unregister("panther_leaf_batch")
    nodes, with_terms, leaf_count = db.execute(
        "SELECT count(*), count(*) FILTER (len(go_ids) > 0), count(uniprot_id) FROM panther_graft_nodes"
    ).fetchone()
    return {"nodes": nodes, "with_terms": with_terms, "leaves": leaf_count}


def load_pango(db) -> dict:
    """PAN-GO terms of every family and subfamily, from the PAINT node file's GO column.

    Each node row lists the GO terms TreeGrafter assigns to a sequence grafted at
    that node. A family's or subfamily's terms are counted over all its nodes, in
    the full (unpruned) tree, so ``term_node_count == node_count`` marks a term that
    holds wherever in the group a sequence lands.
    """
    db.execute("""CREATE TABLE panther_pango AS
        WITH groups AS (
          SELECT family_id AS panther_id, family_id, go_ids FROM panther_paint
          UNION ALL
          SELECT subfamily_id, family_id, go_ids FROM panther_paint WHERE subfamily_id IS NOT NULL),
        sizes AS (SELECT panther_id, count(*) AS node_count FROM groups GROUP BY 1),
        terms AS (SELECT panther_id, family_id, unnest(go_ids) AS ontology_class_id FROM groups)
        SELECT panther_id, family_id, ontology_class_id, count(*) AS term_node_count,
               any_value(node_count) AS node_count
        FROM terms JOIN sizes USING (panther_id) GROUP BY panther_id, family_id, ontology_class_id
        ORDER BY panther_id, term_node_count DESC, ontology_class_id""")
    groups, rows, everywhere = db.execute(
        "SELECT count(DISTINCT panther_id), count(*), count(*) FILTER (term_node_count = node_count) FROM panther_pango"
    ).fetchone()
    return {"groups_with_terms": groups, "terms": rows, "terms_at_every_node": everywhere}


def map_identifiers(db, items: list[tuple[str, list[str]]]) -> dict[int, tuple[str | None, str]]:
    """Map (species, candidates) pairs to one loaded gene each, never across species.

    The first candidate with any same-species match decides; several matches
    are recorded as ambiguous rather than guessed.
    """
    identifiers = sorted({c for _, candidates in items for c in candidates})
    db.register("panther_candidates", pa.table({"identifier": identifiers}))
    hits = defaultdict(set)
    for identifier, gene_id, species in db.execute(
        """SELECT DISTINCT l.identifier, l.gene_id, g.species FROM identifier_links l
           JOIN panther_candidates c ON c.identifier = l.identifier JOIN genes g ON g.id = l.gene_id"""
    ).fetchall():
        hits[identifier, species].add(gene_id)
    db.unregister("panther_candidates")
    result = {}
    for index, (species, candidates) in enumerate(items):
        if not species:
            result[index] = (None, "species_not_loaded")
            continue
        result[index] = (None, "unmapped")
        for candidate in candidates:
            genes = hits.get((candidate, species))
            if genes:
                result[index] = (next(iter(genes)), "mapped") if len(genes) == 1 else (None, "ambiguous")
                break
    return result


def iba_rows(db) -> list[dict]:
    rows = []
    for annotation_id, gene_id, term, label, aspect, negation, with_from in db.execute(
        """SELECT id, gene_id, ontology_class_id, term_label, aspect, negation, with_or_from
           FROM annotations WHERE evidence_code = 'IBA' AND with_or_from LIKE '%PANTHER:PTN%'"""
    ).fetchall():
        for token in (with_from or "").replace("|", ",").split(","):
            token = token.strip()
            if token.startswith("PANTHER:PTN"):
                rows.append(
                    {
                        "annotation_id": annotation_id,
                        "gene_id": gene_id,
                        "ontology_class_id": term,
                        "term_label": label,
                        "aspect": aspect,
                        "negation": bool(negation),
                        "ptn": token.removeprefix("PANTHER:"),
                    }
                )
    return rows


def assign_roles(rows: list[dict], parents: dict[str, str]) -> None:
    """Mark each cited node as a gain, a loss, or the ancestral context of a loss.

    A positive IBA cites the node(s) where PAINT placed the function: gains. A
    NOT IBA usually cites two nodes: the ancestor where the function was gained
    and the descendant where it was lost. Only a cited node with no other cited
    node of the same annotation below it in the full tree is the loss; the
    others are context. Unplaced nodes count as losses.

    Ancestry comes from the full tree. A placed node that is a strict ancestor
    of another's placed node is its ancestor in the full tree too. Nodes placed
    on the same kept node lie on one collapsed chain above it, so their full-tree
    depth orders them; pruning collapses nodes downward, so a cited ancestor can
    land on the retained loss node itself.

    >>> rows = [{"annotation_id": "a", "negation": True, "ptn": p, "placed_ptn": p, "full_depth": d}
    ...         for p, d in (("R", 0), ("L", 2))]
    >>> assign_roles(rows, {"R": "", "D": "R", "L": "D"})
    >>> [(r["ptn"], r["role"]) for r in rows]
    [('R', 'context'), ('L', 'loss')]

    A gain ancestor ``G`` pruned onto the retained loss node ``L`` stays context:

    >>> rows = [{"annotation_id": "a", "negation": True, "ptn": "G", "placed_ptn": "L", "full_depth": 1},
    ...         {"annotation_id": "a", "negation": True, "ptn": "L", "placed_ptn": "L", "full_depth": 3}]
    >>> assign_roles(rows, {"R": "", "L": "R"})
    >>> [(r["ptn"], r["role"]) for r in rows]
    [('G', 'context'), ('L', 'loss')]
    """
    cited = defaultdict(list)
    for row in rows:
        cited[row["annotation_id"]].append(row)

    def ancestors(ptn: str | None) -> set[str]:
        found, current = set(), parents.get(ptn or "", "")
        while current and current not in found:
            found.add(current)
            current = parents.get(current, "")
        return found

    def above(row: dict, other: dict) -> bool:
        node, target = row["placed_ptn"], other["placed_ptn"]
        if node is None or target is None:
            return False
        if node == target:
            depth, other_depth = row.get("full_depth"), other.get("full_depth")
            return depth is not None and other_depth is not None and depth < other_depth
        return node in ancestors(target)

    for row in rows:
        row["role"] = "gain"
        if row["negation"]:
            others = [o for o in cited[row["annotation_id"]] if o["ptn"] != row["ptn"]]
            row["role"] = "context" if any(above(row, o) for o in others) else "loss"


def annotate_families(db, report: dict) -> None:
    """Add tree-only PANTHER family records, then give every family with a tree what the tree knows.

    One update sets genes, taxa and search text for cached and tree-only records alike.
    """
    from amigo3.knowledge import SCHEMA, new_record

    if report.get("status") != "loaded":
        return
    db.execute("""CREATE TEMP TABLE panther_family_summary AS
        SELECT 'PANTHER:' || n.family_id AS id, any_value(f.family_name) AS family_name,
          any_value(f.leaf_count) AS leaf_count,
          coalesce(list_sort(list(DISTINCT n.gene_id) FILTER (WHERE n.gene_id IS NOT NULL)), []) AS gene_ids,
          coalesce(list_sort(list(DISTINCT n.symbol) FILTER (WHERE n.gene_id IS NOT NULL AND n.symbol <> '')), [])
            AS symbols,
          coalesce(list_sort(list(DISTINCT g.taxon_id) FILTER (WHERE g.taxon_id IS NOT NULL)), []) AS taxon_ids,
          string_agg(DISTINCT n.subfamily_name, ' ') AS subfamily_names,
          any_value(i.nodes) AS iba_nodes
        FROM panther_nodes n JOIN panther_families f USING (family_id)
        LEFT JOIN genes g ON g.id = n.gene_id
        LEFT JOIN (SELECT family_id, string_agg(DISTINCT 'PANTHER:' || ptn, ' ') AS nodes
                   FROM panther_iba WHERE family_id IS NOT NULL GROUP BY 1) i USING (family_id)
        GROUP BY 1""")
    version = report["panther_release"]
    rows = []
    for identifier, name in db.execute(
        "SELECT id, family_name FROM panther_family_summary WHERE id NOT IN (SELECT id FROM families) ORDER BY id"
    ).fetchall():
        record = new_record(identifier, name, "PANTHER family")
        record.update(
            status="UNREVIEWED",
            scope=f"PANTHER {version} tree pruned to loaded species; no cached inventory or review",
            search_text=" ".join(x for x in (identifier, name) if x),
        )
        rows.append(record)
    if rows:
        db.register("panther_family_records", pa.Table.from_pylist(rows, schema=SCHEMA))
        db.execute("INSERT INTO families BY NAME SELECT * FROM panther_family_records")
        db.unregister("panther_family_records")
    db.execute("""UPDATE families SET has_tree = true, tree_leaf_count = p.leaf_count,
          gene_ids = list_sort(list_distinct(list_concat(families.gene_ids, p.gene_ids))),
          gene_symbols = list_sort(list_distinct(list_concat(families.gene_symbols, p.symbols))),
          taxon_ids = list_sort(list_distinct(list_concat(families.taxon_ids, p.taxon_ids))),
          search_text = concat_ws(' ', families.search_text, p.subfamily_names,
            array_to_string(p.symbols, ' '), p.iba_nodes)
        FROM panther_family_summary p WHERE families.id = p.id""")
