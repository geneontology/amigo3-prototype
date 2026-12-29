"""Protein sequence annotation, phase 0: exact matches and PANTHER PAN-GO terms.

A pasted protein is looked up by its MD5 checksum in UniParc. Identical UniProtKB
entries give the protein's identity, its PANTHER family and subfamily, and (from
the InterPro API) its InterPro entries with coordinates and InterPro2GO terms. The
pinned build then resolves these to loaded genes, family pages and GO terms, and
adds the PAN-GO terms PANTHER assigns to sequences in that subfamily
(``panther_pango``, from the PAINT node file). See
docs/sequence-annotation-design.md.

Only identical sequences are matched: nothing here searches for homologs.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import httpx

from amigo3.db import has_table, open_build
from amigo3.errors import RequestError
from amigo3.sequence_jobs import JobRunner

MAX_SEQUENCES = 10
MAX_LENGTH = 40_000  # Titin, the longest UniProtKB protein, is 35,991 residues.
MAX_RESIDUES = 50_000
MAX_LABEL = 200
MAX_ENTRIES = 25  # Identical UniProtKB entries listed per sequence (reviewed first).
CACHE_SECONDS = 7 * 24 * 3600
LOOKUP_VERSION = "exact-1"
AMINO_ACIDS = set("ACDEFGHIKLMNPQRSTVWYBXZUOJ")
NUCLEOTIDES = set("ACGTUN")
UNIPROT = "https://rest.uniprot.org"
INTERPRO = "https://www.ebi.ac.uk/interpro/api"
ENTRY_FIELDS = (
    "accession,id,reviewed,organism_id,organism_name,gene_primary,protein_name,xref_panther,annotation_score"
)


def parse_fasta(text: str) -> list[dict]:
    """Sequences from FASTA (or one bare sequence), validated and normalized.

    Whitespace and residue numbers are dropped, residues are uppercased and a
    trailing stop (``*``) is removed. A record's label is its header line.

    >>> parse_fasta(">sp|P1|ONE first\\nmkv lw\\n10 aal*\\n>two\\nGGHH")
    [{'label': 'sp|P1|ONE first', 'sequence': 'MKVLWAAL'}, {'label': 'two', 'sequence': 'GGHH'}]
    >>> parse_fasta("MKVLW")
    [{'label': 'Sequence 1', 'sequence': 'MKVLW'}]
    >>> parse_fasta(">dna\\nACGTACGTACGTACGTACGT")
    Traceback (most recent call last):
    ...
    amigo3.errors.RequestError: dna looks like nucleotide sequence; paste protein sequences
    >>> parse_fasta(">x\\nMK1@")
    Traceback (most recent call last):
    ...
    amigo3.errors.RequestError: x contains characters that are not amino acids: @
    """
    records, label, lines = [], None, []

    def finish():
        if label is not None or lines:
            records.append({"label": label, "sequence": "".join(lines)})

    for line in text.splitlines():
        line = line.strip()
        if line.startswith(">"):
            finish()
            label, lines = line[1:].strip(), []
        elif line and not line.startswith(";"):
            lines.append(re.sub(r"[\s\d]", "", line))
    finish()
    return normalize_sequences(records)


def normalize_sequences(records: list[dict]) -> list[dict]:
    """Validate labelled sequences against the input limits.

    >>> normalize_sequences([{"label": "", "sequence": "mkv*"}])
    [{'label': 'Sequence 1', 'sequence': 'MKV'}]
    """
    if not records:
        raise RequestError("Paste at least one protein sequence")
    if len(records) > MAX_SEQUENCES:
        raise RequestError(f"At most {MAX_SEQUENCES} sequences per run; {len(records)} were given")
    result = []
    for index, record in enumerate(records, 1):
        label = (record.get("label") or "").strip()[:MAX_LABEL] or f"Sequence {index}"
        sequence = re.sub(r"\s", "", record.get("sequence") or "").upper().removesuffix("*")
        if not sequence:
            raise RequestError(f"{label} has no residues")
        if len(sequence) > MAX_LENGTH:
            raise RequestError(f"{label} is longer than {MAX_LENGTH:,} residues")
        if bad := sorted(set(sequence) - AMINO_ACIDS):
            raise RequestError(f"{label} contains characters that are not amino acids: {''.join(bad)}")
        if len(sequence) >= 20 and set(sequence) <= NUCLEOTIDES:
            raise RequestError(f"{label} looks like nucleotide sequence; paste protein sequences")
        result.append({"label": label, "sequence": sequence})
    if sum(len(r["sequence"]) for r in result) > MAX_RESIDUES:
        raise RequestError(f"At most {MAX_RESIDUES:,} residues per run")
    return result


def checksum(sequence: str) -> str:
    """UniParc's checksum: the uppercase hex MD5 of the sequence.

    >>> checksum("MKV")
    'BC5A0DFBF35EC22AC2C0F8C1E5534D8E'
    """
    return hashlib.md5(sequence.encode()).hexdigest().upper()


class SequenceServices:
    """UniProt and InterPro REST lookups for identical sequences."""

    def __init__(self, client: httpx.Client | None = None, uniprot: str = UNIPROT, interpro: str = INTERPRO):
        self.client = client or httpx.Client(
            timeout=30, headers={"User-Agent": "AmiGO3 sequence annotation"}, follow_redirects=True
        )
        self.uniprot, self.interpro = uniprot.rstrip("/"), interpro.rstrip("/")

    def uniparc(self, checksums: list[str]) -> dict[str, str]:
        """UniParc ID of each checksum that UniParc has."""
        response = self.client.get(
            f"{self.uniprot}/uniparc/search",
            params={
                "query": " OR ".join(f"checksum:{c}" for c in checksums),
                "fields": "upi,sequence",
                "format": "json",
                "size": len(checksums),
            },
        )
        response.raise_for_status()
        # The checksum is recomputed from the returned residues, so a match is an identical sequence.
        found = {checksum(e["sequence"]["value"]): e["uniParcId"] for e in response.json()["results"]}
        return {c: found[c] for c in checksums if c in found}

    def entries(self, upi: str) -> tuple[list[dict], int, str]:
        """Active UniProtKB entries with this exact sequence, reviewed first; their total; the release."""
        found, total, release = [], 0, ""
        for reviewed in ("true", "false"):
            if len(found) >= MAX_ENTRIES:
                break
            response = self.client.get(
                f"{self.uniprot}/uniprotkb/search",
                params={
                    "query": f"uniparc:{upi} AND reviewed:{reviewed}",
                    "fields": ENTRY_FIELDS,
                    "format": "json",
                    "size": MAX_ENTRIES - len(found),
                },
            )
            response.raise_for_status()
            total += int(response.headers.get("x-total-results", 0))
            release = response.headers.get("x-uniprot-release", release)
            found += [entry_summary(e) for e in response.json()["results"]]
        return found, total, release

    def interpro_entries(self, accession: str) -> list[dict]:
        """InterPro entries matching a UniProtKB protein, with locations and InterPro2GO terms."""
        response = self.client.get(
            f"{self.interpro}/entry/interpro/protein/uniprot/{accession}/",
            params={"format": "json", "page_size": 200},
        )
        if response.status_code == 204:  # InterPro answers "no content" for a protein without matches.
            return []
        response.raise_for_status()
        return [domain_summary(r) for r in response.json()["results"]]


def entry_summary(entry: dict) -> dict:
    """The fields of a UniProtKB search result that the result page shows.

    >>> entry_summary({"primaryAccession": "P1", "uniProtkbId": "ONE_HUMAN", "entryType": "UniProtKB reviewed (Swiss-Prot)",
    ...   "organism": {"taxonId": 9606, "scientificName": "Homo sapiens"}, "genes": [{"geneName": {"value": "ONE"}}],
    ...   "proteinDescription": {"recommendedName": {"fullName": {"value": "Protein one"}}},
    ...   "uniProtKBCrossReferences": [{"database": "PANTHER", "id": "PTHR1:SF2", "properties": [{"key": "EntryName", "value": "SUB"}]}]})
    ... # doctest: +NORMALIZE_WHITESPACE
    {'accession': 'P1', 'entry_name': 'ONE_HUMAN', 'reviewed': True, 'taxon_id': 'NCBITaxon:9606',
     'organism': 'Homo sapiens', 'gene': 'ONE', 'protein': 'Protein one', 'annotation_score': None,
     'panther': [{'id': 'PTHR1:SF2', 'name': 'SUB'}]}
    """
    description = entry.get("proteinDescription", {})
    name = (description.get("recommendedName") or (description.get("submissionNames") or [{}])[0]).get(
        "fullName", {}
    )
    genes = entry.get("genes") or [{}]
    return {
        "accession": entry["primaryAccession"],
        "entry_name": entry.get("uniProtkbId", ""),
        "reviewed": "unreviewed" not in entry.get("entryType", "unreviewed"),
        "taxon_id": f"NCBITaxon:{entry['organism']['taxonId']}" if entry.get("organism") else None,
        "organism": entry.get("organism", {}).get("scientificName", ""),
        "gene": genes[0].get("geneName", {}).get("value", ""),
        "protein": name.get("value", ""),
        "annotation_score": entry.get("annotationScore"),
        "panther": [
            {
                "id": x["id"],
                "name": next((p["value"] for p in x.get("properties", []) if p["key"] == "EntryName"), ""),
            }
            for x in entry.get("uniProtKBCrossReferences", [])
            if x.get("database") == "PANTHER"
        ],
    }


def domain_summary(result: dict) -> dict:
    """An InterPro entry's identity, coordinates on the protein and InterPro2GO terms."""
    meta = result["metadata"]
    fragments = [
        {"start": f["start"], "end": f["end"]}
        for protein in result.get("proteins", [])
        for location in protein.get("entry_protein_locations") or []
        for f in location.get("fragments", [])
    ]
    return {
        "accession": meta["accession"],
        "name": meta.get("name", ""),
        "type": meta.get("type", ""),
        "locations": fragments,
        "go_terms": [g["identifier"] for g in meta.get("go_terms") or []],
    }


class LookupCache:
    """Remote lookups per sequence checksum, kept for a week in SQLite beside the query store."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS lookups (checksum TEXT NOT NULL, version TEXT NOT NULL, "
                "payload TEXT NOT NULL, fetched_at REAL NOT NULL, PRIMARY KEY (checksum, version))"
            )

    def get(self, key: str) -> dict | None:
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            row = db.execute(
                "SELECT payload FROM lookups WHERE checksum=? AND version=? AND fetched_at>?",
                (key, LOOKUP_VERSION, time.time() - CACHE_SECONDS),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, payload: dict) -> None:
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO lookups VALUES (?,?,?,?)",
                (key, LOOKUP_VERSION, json.dumps(payload), time.time()),
            )


def lookup(sequences: list[dict], services: SequenceServices, cache: LookupCache) -> dict[str, dict]:
    """Remote exact-match lookups per checksum: cached ones are reused, the rest fetched in parallel.

    A failed service call is reported for its sequence and not cached, so a later visit retries.
    """
    keys = list(dict.fromkeys(checksum(s["sequence"]) for s in sequences))
    found = {k: hit for k in keys if (hit := cache.get(k)) is not None}
    missing = [k for k in keys if k not in found]
    if not missing:
        return found
    try:
        upis = services.uniparc(missing)
    except httpx.HTTPError as error:
        return found | {k: {"error": f"UniParc lookup failed: {error}"} for k in missing}

    def fetch(key: str) -> dict:
        if key not in upis:
            return {"uniparc": None, "entries": [], "entry_total": 0, "domains": [], "release": ""}
        try:
            entries, total, release = services.entries(upis[key])
            domains = services.interpro_entries(entries[0]["accession"]) if entries else []
        except httpx.HTTPError as error:
            return {"error": f"UniProt or InterPro lookup failed: {error}"}
        return {
            "uniparc": upis[key],
            "entries": entries,
            "entry_total": total,
            "domains": domains,
            "release": release,
        }

    with ThreadPoolExecutor(max_workers=4) as pool:
        for key, payload in zip(missing, pool.map(fetch, missing), strict=True):
            if "error" not in payload:
                cache.put(key, payload)
            found[key] = payload
    return found


def annotate(
    path: Path,
    sequences: list[dict],
    services: SequenceServices,
    cache: LookupCache,
    runner: JobRunner | None = None,
    blast: bool = False,
    requester: str = "",
) -> dict:
    """Exact matches, PANTHER placement and predicted GO terms for each sequence, resolved on the build.

    A sequence with no identical UniProtKB protein is searched with InterProScan, and
    with ``blast`` every unmatched sequence is also searched against Swiss-Prot, when
    the runner can run those methods. Their jobs are queued here and advanced by the
    runner; until they finish the sequence is ``pending`` and the result says so. Jobs of
    different ``requester``s take turns.
    """
    remote = lookup(sequences, services, cache)
    available = runner.available() if runner else {"interproscan": "No job runner", "blast": "No job runner"}
    queued = False
    with open_build(path) as db:
        results = []
        for sequence in sequences:
            key = checksum(sequence["sequence"])
            jobs = {}
            if "error" not in remote[key] and not remote[key]["entries"]:
                methods = ["interproscan"] + (["blast"] if blast else [])
                for method in methods:
                    if available[method] is None:
                        jobs[method] = runner.ensure(key, method, sequence["sequence"], requester)
                        queued |= jobs[method]["state"] == "queued"
            results.append(resolve(db, sequence, remote[key], jobs))
        panther_release = (
            db.execute("SELECT any_value(panther_version) FROM panther_families").fetchone()[0]
            if has_table(db, "panther_families")
            else None
        )
        pango = has_table(db, "panther_pango")
        grafting = has_table(db, "panther_graft_nodes")
    if queued:
        runner.nudge()
    releases = sorted({r for r in (p.get("release") for p in remote.values()) if r})
    statuses = [r["status"] for r in results]
    return {
        "sequences": results,
        "complete": "pending" not in statuses,
        "methods": {m: {"available": reason is None, "reason": reason} for m, reason in available.items()},
        "sources": {
            "uniprot_release": releases[-1] if releases else None,
            "panther_release": panther_release,
            "pango": pango,
            "graft_nodes": grafting,
        },
        "counts": {
            "sequences": len(results),
            "matched": statuses.count("matched"),
            "predicted": statuses.count("predicted"),
            "pending": statuses.count("pending"),
            "with_terms": sum(bool(r["terms"]) for r in results),
        },
    }


TSV_COLUMNS = (
    "sequence", "status", "basis", "term_id", "term_label", "aspect", "confidence", "broader",
    "pango_basis", "pango_group", "pango_node", "pango_nodes", "pango_of", "interpro2go",
)  # fmt: skip


def terms_tsv(result: dict) -> str:
    """One row per predicted term per sequence, with its evidence and confidence.

    >>> print(terms_tsv({"sequences": [{"label": "a", "status": "predicted", "basis": "graft", "terms": [
    ...   {"id": "GO:1", "label": "x", "aspect": "F", "confidence": "high", "broader": False,
    ...    "pango": {"basis": "graft", "group": "PTHR1:SF1", "node": "PTN1", "nodes": 1, "of": 1}, "interpro2go": ["IPR1"]}]}]}), end="")
    ... # doctest: +NORMALIZE_WHITESPACE
    sequence	status	basis	term_id	term_label	aspect	confidence	broader	pango_basis	pango_group	pango_node	pango_nodes	pango_of	interpro2go
    a	predicted	graft	GO:1	x	F	high	false	graft	PTHR1:SF1	PTN1	1	1	IPR1
    """
    lines = ["\t".join(TSV_COLUMNS)]
    for sequence in result["sequences"]:
        for term in sequence["terms"]:
            pango = term["pango"] or {}
            values = (
                sequence["label"], sequence["status"], sequence["basis"] or "", term["id"], term["label"],
                term["aspect"], term["confidence"], str(term["broader"]).lower(), pango.get("basis", ""),
                pango.get("group", ""), pango.get("node", ""), pango.get("nodes", ""), pango.get("of", ""),
                ",".join(term["interpro2go"]),
            )  # fmt: skip
            lines.append("\t".join(str(v).replace("\t", " ") for v in values))
    return "\n".join(lines) + "\n"


def job_summary(job: dict) -> dict:
    return {k: job[k] for k in ("state", "external_id", "error", "created_at", "updated_at")}


def resolve(db, sequence: dict, remote: dict, jobs: dict | None = None) -> dict:
    """One sequence's result: an exact match resolved to a loaded gene, or a prediction from
    InterProScan's PANTHER placement and InterPro entries; its family, domains and terms."""
    jobs = jobs or {}
    base = {
        "label": sequence["label"],
        "length": len(sequence["sequence"]),
        "checksum": checksum(sequence["sequence"]),
        "jobs": {method: job_summary(job) for method, job in jobs.items()},
        "homologs": homologs(db, jobs.get("blast")),
    }
    empty = {
        "entries": [],
        "entry_total": 0,
        "gene": None,
        "family": None,
        "domains": [],
        "unintegrated": [],
        "terms": [],
        "basis": None,
        "error": None,
    }
    if "error" in remote:
        return {**base, **empty, "status": "error", "error": remote["error"], "uniparc": None}
    if not remote["entries"]:
        empty["uniparc"] = remote["uniparc"]
        ips = jobs.get("interproscan")
        if ips is None:
            return {**base, **empty, "status": "no_match"}
        if ips["state"] not in ("done", "failed") or (jobs.get("blast") or {}).get("state") in (
            "queued",
            "submitted",
        ):
            return {**base, **empty, "status": "pending"}
        if ips["state"] == "failed":
            return {**base, **empty, "status": "no_match", "error": ips["error"]}
        return {**base, **predicted(db, ips["result"]), "status": "predicted", "uniparc": remote["uniparc"]}
    entries = [dict(e) for e in remote["entries"]]
    genes = loaded_genes(db, [e["accession"] for e in entries])
    for entry in entries:
        entry["gene_id"] = genes.get(entry["accession"], {}).get("id")
    # The protein the page leads with: a loaded gene, else reviewed, else best annotated.
    entries.sort(key=lambda e: (e["gene_id"] is None, not e["reviewed"], -(e["annotation_score"] or 0)))
    lead = entries[0]
    gene = genes.get(lead["accession"])
    family = placement(db, lead, gene)
    return {
        **base,
        **empty,
        "status": "matched",
        "uniparc": remote["uniparc"],
        "entries": entries,
        "entry_total": remote["entry_total"],
        "representative": lead["accession"],
        "gene": gene,
        "family": family,
        "domains": remote["domains"],
        "terms": predicted_terms(db, family, remote["domains"]),
        "basis": "exact",
    }


def search_label(version: str) -> str:
    """What searched a sequence, for its card: InterProScan's release, or the lean backend's.

    >>> search_label("5.78-109.0")
    'InterProScan 5.78-109.0'
    >>> search_label("lean (PANTHER 19.0 with TreeGrafter, Pfam 39.0, InterPro 111.0)")
    'the lean backend (PANTHER 19.0 with TreeGrafter, Pfam 39.0, InterPro 111.0)'
    """
    return (
        f"the {version.replace('lean', 'lean backend', 1)}"
        if version.startswith("lean")
        else f"InterProScan {version}"
    )


def predicted(db, ips: dict) -> dict:
    """Family, graft node, domains and terms from a parsed InterProScan result."""
    family = None
    label = search_label(ips["version"])
    if ips["panther"]:
        panther = ips["panther"]
        node = graft_node(db, panther["graft_point"]) if panther["graft_point"] else None
        record = family_record(db, panther["family_id"])
        subfamily = panther["subfamily_id"] or (node or {}).get("subfamily_id")
        # The lean backend reports no names; the build has PANTHER's.
        names = panther_names(db, panther["family_id"], subfamily)
        family = {
            "family_id": panther["family_id"],
            "family_name": panther["family_name"] or names[0],
            "subfamily_id": subfamily,
            "subfamily_name": panther["subfamily_name"] or names[1],
            "source": f"{label[0].upper()}{label[1:]}: PANTHER {panther['release']} HMM and TreeGrafter",
            "record_id": record,
            "score": panther["score"],
            "evalue": panther["evalue"],
            "graft_point": panther["graft_point"],
            "graft_node": node,
            "basis": "graft" if node else ("subfamily" if panther["subfamily_id"] else "family"),
        }
    terms = predicted_terms(db, family, ips["domains"])
    basis = family["basis"] if family else ("domain" if terms else None)
    return {
        "family": family,
        "domains": ips["domains"],
        "unintegrated": ips["unintegrated"],
        "terms": terms,
        "basis": basis,
        "interproscan_version": ips["version"],
        "search": label,
    }


def graft_node(db, point: str) -> dict | None:
    """The PAINT node a TreeGrafter graft point names: a PTN, or a leaf by its UniProt accession."""
    if not has_table(db, "panther_graft_nodes"):
        return None
    if point.startswith("PTN"):
        row = db.execute(
            "SELECT ptn, an, family_id, subfamily_id, go_ids, uniprot_id FROM panther_graft_nodes WHERE ptn = ?",
            [point],
        ).fetchone()
    elif "UniProtKB=" in point:
        accession = "UniProtKB:" + point.split("UniProtKB=", 1)[1].split("|", 1)[0]
        row = db.execute(
            "SELECT ptn, an, family_id, subfamily_id, go_ids, uniprot_id FROM panther_graft_nodes WHERE uniprot_id = ?",
            [accession],
        ).fetchone()
    else:
        row = None
    if row is None:
        return None
    ptn, an, family, subfamily, go_ids, uniprot = row
    return {
        "ptn": ptn,
        "an": an,
        "family_id": family,
        "subfamily_id": subfamily,
        "go_ids": go_ids,
        "leaf": uniprot,
    }


def panther_names(db, family: str, subfamily: str | None) -> tuple[str, str]:
    """The build's names for a PANTHER family and subfamily ('' when it has none).

    Subfamily names come from the classification of loaded genes, so a subfamily with
    no loaded gene has none.
    """
    family_name = subfamily_name = ""
    if has_table(db, "panther_families"):
        row = db.execute("SELECT family_name FROM panther_families WHERE family_id = ?", [family]).fetchone()
        family_name = (row and row[0]) or ""
    if subfamily and has_table(db, "panther_genes"):
        row = db.execute(
            "SELECT any_value(subfamily_name) FROM panther_genes WHERE subfamily_id = ? AND subfamily_name <> ''",
            [subfamily],
        ).fetchone()
        subfamily_name = (row and row[0]) or ""
    return family_name, subfamily_name


def family_record(db, family: str) -> str | None:
    if not has_table(db, "families"):
        return None
    row = db.execute("SELECT id FROM families WHERE id = ?", ["PANTHER:" + family]).fetchone()
    return row[0] if row else None


def homologs(db, job: dict | None) -> list[dict] | None:
    """Swiss-Prot BLAST hits, linked to loaded genes; None when no search was run."""
    if not job or job["state"] != "done":
        return None
    hits = [dict(h) for h in job["result"]["hits"]]
    genes = loaded_genes(db, [h["accession"] for h in hits])
    for hit in hits:
        hit["gene_id"] = genes.get(hit["accession"], {}).get("id")
    return hits


def loaded_genes(db, accessions: list[str]) -> dict[str, dict]:
    """Loaded genes whose identifiers include these UniProtKB accessions (one gene each, or none if ambiguous)."""
    found: dict[str, list[dict]] = {}
    for accession, gene_id, symbol, name, species, count in db.execute(
        """SELECT DISTINCT split_part(l.identifier, ':', 2), g.id, g.symbol, g.name, g.species, g.annotation_count
           FROM identifier_links l JOIN genes g ON g.id = l.gene_id
           WHERE l.identifier IN (SELECT 'UniProtKB:' || unnest(?::VARCHAR[]))""",
        [accessions],
    ).fetchall():
        found.setdefault(accession, []).append(
            {"id": gene_id, "symbol": symbol, "name": name, "species": species, "annotation_count": count}
        )
    return {a: genes[0] for a, genes in found.items() if len(genes) == 1}


def placement(db, entry: dict, gene: dict | None) -> dict | None:
    """The PANTHER family and subfamily: the build's own classification of a loaded gene, else UniProt's."""
    family = subfamily = None
    names = {x["id"]: x["name"] for x in entry["panther"]}
    source = "UniProtKB cross-reference"
    if gene and has_table(db, "panther_genes"):
        row = db.execute(
            "SELECT family_id, family_name, subfamily_id, subfamily_name FROM panther_genes WHERE gene_id = ? LIMIT 1",
            [gene["id"]],
        ).fetchone()
        if row:
            family, names[row[0]], subfamily = row[0], row[1], row[2] or None
            if subfamily:
                names[subfamily] = row[3]
            source = "PANTHER classification of the loaded gene"
    if family is None:
        family = next((x["id"] for x in entry["panther"] if ":" not in x["id"]), None)
        subfamily = next((x["id"] for x in entry["panther"] if ":" in x["id"]), None)
        family = family or (subfamily.split(":")[0] if subfamily else None)
    if family is None:
        return None
    return {
        "family_id": family,
        "family_name": names.get(family, ""),
        "subfamily_id": subfamily,
        "subfamily_name": names.get(subfamily, "") if subfamily else "",
        "source": source,
        "record_id": family_record(db, family),
        "basis": "exact",
    }


def confidence(pango: dict | None, interpro2go: list[str]) -> str:
    """How far to trust a predicted term, from how it was reached.

    - **high**: PAN-GO at the TreeGrafter graft node, or, for an identical protein, at
      every node of its subfamily.
    - **medium**: PAN-GO at only some nodes of an identical protein's subfamily, or at
      every node of a subfamily assigned by HMM score alone; or InterPro2GO agreeing with
      PAN-GO at fewer nodes.
    - **low**: InterPro2GO alone (domain only), or PAN-GO at some nodes of an HMM-assigned subfamily.

    >>> confidence({"basis": "graft", "nodes": 1, "of": 1}, [])
    'high'
    >>> confidence({"basis": "exact", "nodes": 3, "of": 8}, []), confidence({"basis": "subfamily", "nodes": 8, "of": 8}, [])
    ('medium', 'medium')
    >>> confidence(None, ["IPR000719"]), confidence({"basis": "subfamily", "nodes": 2, "of": 8}, ["IPR1"])
    ('low', 'medium')
    """
    if pango is None:
        return "low"
    everywhere = pango["nodes"] == pango["of"]
    if pango["basis"] == "graft" or (pango["basis"] == "exact" and everywhere):
        return "high"
    if pango["basis"] == "exact" or everywhere or interpro2go:
        return "medium"
    return "low"


def broader_terms(support: dict[str, float], closure: dict[str, list[str]]) -> set[str]:
    """Listed terms that a more specific listed term with at least as much support implies.

    ``support`` is each term's PAN-GO node fraction (0 without PAN-GO); ``closure`` its
    is_a/part_of ancestors. A term at every node is not folded under a more specific
    term found at only a few:

    >>> broader_terms({"small subunit": 1.0, "mito small subunit": 0.1, "binding": 0.0},
    ...               {"mito small subunit": ["small subunit"], "small subunit": ["binding"]})
    {'binding'}
    """
    return {
        broader
        for term, ancestors in closure.items()
        if term in support
        for broader in ancestors
        if broader != term and broader in support and support[term] >= support[broader]
    }


def predicted_terms(db, family: dict | None, domains: list[dict]) -> list[dict]:
    """GO terms from PAN-GO (the subfamily's, else the family's) and from InterPro2GO, one row per term.

    A term's ``pango`` value is how many of the group's tree nodes carry it; a term at
    every node holds wherever the sequence would graft. ``broader`` marks a term that
    another listed term, with at least as much PAN-GO support, already implies (is_a/part_of),
    so pages can fold it away.
    """
    by_term: dict[str, dict] = {}
    node = (family or {}).get("graft_node")
    if node:
        # Grafted: the terms PANTHER assigns at the graft node, as PAN-GO itself would.
        group = family["subfamily_id"] or family["family_id"]
        for term in node["go_ids"]:
            by_term[term] = {
                "pango": {"group": group, "nodes": 1, "of": 1, "basis": "graft", "node": node["ptn"]}
            }
    elif family and has_table(db, "panther_pango"):
        for group in filter(None, (family["subfamily_id"], family["family_id"])):
            rows = db.execute(
                "SELECT ontology_class_id, term_node_count, node_count FROM panther_pango WHERE panther_id = ?",
                [group],
            ).fetchall()
            basis = "exact" if family["basis"] == "exact" else ("subfamily" if ":SF" in group else "family")
            for term, count, nodes in rows:
                by_term.setdefault(term, {})["pango"] = {
                    "group": group,
                    "nodes": count,
                    "of": nodes,
                    "basis": basis,
                }
            if rows:
                break
    for domain in domains:
        for term in domain["go_terms"]:
            by_term.setdefault(term, {}).setdefault("interpro2go", []).append(domain["accession"])
    if not by_term:
        return []
    known = {
        row[0]: row[1:]
        for row in db.execute(
            "SELECT id, label, aspect, obsolete, isa_partof_closure FROM terms WHERE id IN (SELECT unnest(?::VARCHAR[]))",
            [list(by_term)],
        ).fetchall()
    }
    support = {
        term: m["pango"]["nodes"] / m["pango"]["of"] if m.get("pango") else 0.0 for term, m in by_term.items()
    }
    implied = broader_terms(support, {term: known[term][3] or [] for term in known})
    terms = []
    for term, methods in by_term.items():
        label, aspect, obsolete, _ = known.get(term, ("", "", False, None))
        terms.append(
            {
                "id": term,
                "label": label,
                "aspect": aspect,
                "known": term in known,
                "obsolete": bool(obsolete),
                "broader": term in implied,
                "pango": methods.get("pango"),
                "interpro2go": methods.get("interpro2go", []),
                "confidence": confidence(methods.get("pango"), methods.get("interpro2go", [])),
            }
        )
    aspect_order = {"F": 0, "P": 1, "C": 2}
    terms.sort(
        key=lambda t: (
            aspect_order.get(t["aspect"], 3),
            -(t["pango"]["nodes"] / t["pango"]["of"] if t["pango"] else 0),
            -len(t["interpro2go"]),
            t["label"] or t["id"],
        )
    )
    return terms
