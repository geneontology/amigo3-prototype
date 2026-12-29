"""The lean local sequence-search backend: PANTHER placement and Pfam domains on our own host.

For one protein it runs:

- **PANTHER** with `TreeGrafter <https://github.com/matthiasblum/treegrafter>`_: pyhmmer's
  hmmsearch against PANTHER's family HMMs, then EPA-ng (in-process, through pyepa-ng) to graft
  the sequence onto the best family's tree; the graft node's PAINT annotations give the
  subfamily and the PTN.
- **Pfam** with pyhmmer's hmmscan at Pfam's gathering thresholds; of overlapping hits in one
  Pfam clan only the best is kept, as Pfam and InterProScan do.

Signatures are mapped to InterPro entries and their InterPro2GO terms. The result has
InterProScan 5's JSON shape, so the job runner reads it with ``parse_interproscan`` like an
EBI result. Other InterPro member databases are not run: a protein gets fewer domains than
from InterProScan, but the same PANTHER placement and PAN-GO terms.

The data (``fetch``; ``just sequence-data``) is about 9 GB on disk: PANTHER's pressed family
HMMs and family trees, per-family PAINT annotations, pressed Pfam-A HMMs, Pfam clans and an
InterPro member table. HMMs are read from their pressed files one at a time, so a search
needs under 200 MB of memory and 3-7 seconds on one core.
"""

from __future__ import annotations

import contextlib
import gzip
import io
import json
import shutil
import tarfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

from amigo3.panther import _Counted

VERSION = "lean-1"  # Part of the job version: bump when the result changes for the same data.
PFAM = "https://ftp.ebi.ac.uk/pub/databases/Pfam/current_release/"
INTERPRO = "https://ftp.ebi.ac.uk/pub/databases/interpro/current_release/"
LIBRARIES = {"PFAM", "PANTHER"}
# Files of PANTHER's TreeGrafter tarball that TreeGrafter reads: the pressed family HMMs (the
# text HMMs are not needed once pressed) and, per family, the reference alignment, the
# bifurcated tree and the PANTHER tree.
PANTHER_KEEP = (".h3m", ".h3i", ".h3f", ".h3p", ".AN.fasta", ".newick")
USER_AGENT = "amigo3-sequence-search-fetch"


def job_version(directory: Path | None) -> str:
    """The job version of results from the data in ``directory``: this backend's version and the
    releases it searches, so that a result is not reused once the data is replaced.

    >>> import tempfile
    >>> with tempfile.TemporaryDirectory() as name:
    ...     _ = (Path(name) / "manifest.json").write_text('{"versions": {"panther": "19.0", "pfam": "39.0"}}')
    ...     job_version(Path(name)), job_version(None)
    ('lean-1 panther=19.0 pfam=39.0', 'lean-1')
    """
    if directory is None or not (directory / "manifest.json").exists():
        return VERSION
    versions = json.loads((directory / "manifest.json").read_text())["versions"]
    return " ".join([VERSION, *(f"{name}={release}" for name, release in sorted(versions.items()))])


class LeanSearch:
    """Searches one protein at a time against the data in ``directory``.

    The TreeGrafter and Pfam data are opened on first use.
    """

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.manifest = json.loads((self.directory / "manifest.json").read_text())
        self.grafter = None
        self.members: dict[str, dict] | None = None
        self.clans: dict[str, str] | None = None

    def open(self) -> None:
        from treegrafter import TreeGrafter

        panther = self.directory / "panther"
        # One thread: the host serves pages too. domZ=1: each sequence is scored as if alone.
        self.grafter = TreeGrafter(
            panther / "binHmm", panther / "Tree_MSF", panther / "PAINT_Annotations", threads=1, domZ=1
        )
        self.members = read_members(self.directory / "interpro" / "members.tsv")
        self.clans = read_clans(self.directory / "pfam" / "Pfam-A.clans.tsv.gz")

    def __call__(self, sequence: str) -> dict:
        """InterProScan-5-shaped JSON for one protein sequence."""
        if self.grafter is None:
            self.open()
        matches = self.pfam(sequence)
        placement = self.grafter.scan(sequence, "query")
        if placement:
            matches.insert(0, self.panther_match(placement))
        versions = self.manifest["versions"]
        return {
            "interproscan-version": (
                f"lean (PANTHER {versions['panther']} with TreeGrafter, Pfam {versions['pfam']}, "
                f"InterPro {versions['interpro']})"
            ),
            "results": [{"matches": matches}],
        }

    def panther_match(self, placement) -> dict:
        return {
            "signature": self.signature(placement.family, "PANTHER", ""),
            "model-ac": placement.subfamily or placement.family,
            "name": "",
            "score": placement.score,
            "evalue": placement.evalue,
            "graftPoint": placement.graft_point,
            "locations": [{"start": placement.env_start, "end": placement.env_end}],
        }

    def pfam(self, sequence: str) -> list[dict]:
        """Pfam domains at the gathering thresholds, best of each clan where hits overlap."""
        import pyhmmer
        from pyhmmer.easel import Alphabet, TextSequence
        from pyhmmer.plan7 import HMMFile

        amino = Alphabet.amino()
        query = TextSequence(name=b"query", sequence=sequence).digitize(amino)
        domains = []
        with HMMFile(self.directory / "pfam" / "Pfam-A.hmm") as handle:
            with handle.optimized_profiles() as profiles:
                (hits,) = pyhmmer.hmmer.hmmscan([query], profiles, cpus=1, bit_cutoffs="gathering")
                for hit in hits.included:
                    accession = hit.accession.decode() if isinstance(hit.accession, bytes) else hit.accession
                    name = hit.name.decode() if isinstance(hit.name, bytes) else hit.name
                    for domain in hit.domains.included:
                        domains.append(
                            {
                                "accession": accession.split(".")[0],
                                "name": name,
                                "evalue": domain.i_evalue,
                                "score": domain.score,
                                "start": domain.env_from,
                                "end": domain.env_to,
                            }
                        )
        return [
            {
                "signature": self.signature(d["accession"], "PFAM", d["name"]),
                "score": d["score"],
                "evalue": d["evalue"],
                "locations": [{"start": d["start"], "end": d["end"]}],
            }
            for d in resolve_clans(domains, self.clans)
        ]

    def signature(self, accession: str, library: str, name: str) -> dict:
        version = self.manifest["versions"]["panther" if library == "PANTHER" else "pfam"]
        member = self.members.get(accession)
        entry = None
        if member and member["entry"]:
            entry = {
                "accession": member["entry"],
                "name": member["entry_name"],
                "description": member["entry_name"],
                "type": member["type"],
                "goXRefs": [{"id": go} for go in member["go_ids"]],
            }
        return {
            "accession": accession,
            "name": name or (member or {}).get("name", ""),
            "signatureLibraryRelease": {"library": library, "version": version},
            "entry": entry,
        }


def resolve_clans(domains: list[dict], clans: dict[str, str]) -> list[dict]:
    """Drop a domain that overlaps a better (lower E-value) one of the same Pfam clan.

    >>> resolve_clans([
    ...     {"accession": "PF1", "evalue": 1e-5, "start": 1, "end": 50},
    ...     {"accession": "PF2", "evalue": 1e-9, "start": 30, "end": 80},
    ...     {"accession": "PF3", "evalue": 1e-3, "start": 40, "end": 60},
    ... ], {"PF1": "CL1", "PF2": "CL1"})  # doctest: +NORMALIZE_WHITESPACE
    [{'accession': 'PF2', 'evalue': 1e-09, 'start': 30, 'end': 80},
     {'accession': 'PF3', 'evalue': 0.001, 'start': 40, 'end': 60}]
    """
    kept: list[dict] = []
    for domain in sorted(domains, key=lambda d: d["evalue"]):
        clan = clans.get(domain["accession"])
        if clan and any(
            clans.get(k["accession"]) == clan and k["start"] <= domain["end"] and domain["start"] <= k["end"]
            for k in kept
        ):
            continue
        kept.append(domain)
    return sorted(kept, key=lambda d: d["start"])


def read_members(path: Path) -> dict[str, dict]:
    """The member table: signature → InterPro entry, its type and name, and its InterPro2GO terms."""
    members = {}
    with path.open() as handle:
        header = handle.readline().rstrip("\n").split("\t")
        for line in handle:
            row = dict(zip(header, line.rstrip("\n").split("\t"), strict=True))
            row["go_ids"] = row["go_ids"].split(",") if row["go_ids"] else []
            members[row["signature"]] = row
    return members


def read_clans(path: Path) -> dict[str, str]:
    """Pfam family → clan, from ``Pfam-A.clans.tsv.gz`` (family, clan, clan name, name, description)."""
    with gzip.open(path, "rt") as handle:
        rows = (line.rstrip("\n").split("\t") for line in handle)
        return {row[0]: row[1] for row in rows if len(row) > 1 and row[1]}


def interpro_members(xml: io.BufferedIOBase, interpro2go: str) -> tuple[list[dict], dict[str, str]]:
    """Pfam and PANTHER signatures with their InterPro entries and terms, and the release versions.

    >>> xml = io.BytesIO(b'''<interprodb><release><dbinfo dbname="PFAM" version="39.0"/>
    ...   <dbinfo dbname="INTERPRO" version="111.0"/></release>
    ...   <interpro id="IPR000001" type="Domain"><name>Kringle</name><member_list>
    ...     <db_xref db="PFAM" dbkey="PF00051" name="Kringle"/><db_xref db="SMART" dbkey="SM00130" name="KR"/>
    ...   </member_list></interpro></interprodb>''')
    >>> go = "InterPro:IPR000001 Kringle > GO:binding ; GO:0005488\\n"
    >>> interpro_members(xml, go)  # doctest: +NORMALIZE_WHITESPACE
    ([{'signature': 'PF00051', 'library': 'PFAM', 'name': 'Kringle', 'entry': 'IPR000001',
       'type': 'DOMAIN', 'entry_name': 'Kringle', 'go_ids': 'GO:0005488'}],
     {'PFAM': '39.0', 'INTERPRO': '111.0'})
    """
    terms: dict[str, list[str]] = {}
    for line in interpro2go.splitlines():
        if line.startswith("InterPro:") and " ; GO:" in line:
            terms.setdefault(line.split()[0].removeprefix("InterPro:"), []).append(line.rsplit(" ; ", 1)[1])
    rows, versions = [], {}
    for _, element in ET.iterparse(xml, events=("end",)):
        if element.tag == "dbinfo":
            versions[element.get("dbname")] = element.get("version")
        elif element.tag == "interpro":
            entry = element.get("id")
            for xref in element.iterfind("member_list/db_xref"):
                if xref.get("db") in LIBRARIES:
                    rows.append(
                        {
                            "signature": xref.get("dbkey"),
                            "library": xref.get("db"),
                            "name": xref.get("name") or "",
                            "entry": entry,
                            "type": element.get("type", "").upper(),
                            "entry_name": element.findtext("name", ""),
                            "go_ids": ",".join(sorted(terms.get(entry, []))),
                        }
                    )
            element.clear()
    return rows, {k: v for k, v in versions.items() if k in {"PFAM", "INTERPRO", "PANTHER"}}


# --------------------------------------------------------------------------- fetch


def panther_source(config: Path) -> dict:
    """The build's PANTHER source, so the HMMs, trees and PAINT release match the build's."""
    sources = yaml.safe_load(config.read_text())["sources"]
    return next(s for s in sources if s["kind"] == "panther_bulk")


def fetch(config: Path, directory: Path, client: httpx.Client | None = None) -> dict:
    """Download and prepare the lean backend's data in ``directory``; returns the manifest.

    Steps that are already done (their output exists) are skipped, so an interrupted fetch
    can be run again. Delete the directory to start over, e.g. for a new PANTHER release.
    """
    from treegrafter import paint

    client = client or httpx.Client(timeout=600, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    source = panther_source(config)
    base, release = source["url"].rstrip("/") + "/", str(source["release"])
    urls = {
        "panther": f"{base}downloads/TreeGrafter/PANTHER{release}_data_trees_hmms_only.tar.gz",
        "paint": f"{base}downloads/paint/{release}/{source['paint_release']}/PAINT_TreeGrafter_Annotations_TOTAL.txt.gz",
        "pfam": PFAM + "Pfam-A.hmm.gz",
        "pfam_clans": PFAM + "Pfam-A.clans.tsv.gz",
        "interpro": INTERPRO + "interpro.xml.gz",
        "interpro2go": INTERPRO + "interpro2go",
    }
    manifest_file = directory / "manifest.json"
    if manifest_file.exists():
        have = json.loads(manifest_file.read_text())["versions"]
        if (have["panther"], have["paint"]) != (release, str(source["paint_release"])):
            raise ValueError(
                f"{directory} has PANTHER {have['panther']} and PAINT {have['paint']}; "
                f"delete it to fetch PANTHER {release} and PAINT {source['paint_release']}"
            )
    panther, pfam, interpro = directory / "panther", directory / "pfam", directory / "interpro"
    for folder in (panther, pfam, interpro):
        folder.mkdir(parents=True, exist_ok=True)

    if not (panther / "binHmm.h3p").exists():
        print(f"PANTHER {release}: HMMs and trees (about 3 GB to download, 4.6 GB kept)", flush=True)
        extract_panther(client, urls["panther"], panther)
    annotations = panther / "PAINT_Annotations"
    if not annotations.exists():
        print(f"PAINT {source['paint_release']}: per-family annotations", flush=True)
        partial = panther / "PAINT_Annotations.partial"
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir()
        with download(client, urls["paint"], panther / "PAINT.txt.gz") as path:
            for family, lines in paint.read(path).items():
                (partial / f"{family}.json").write_text(json.dumps(paint.parse_family(lines)))
        partial.rename(annotations)

    if not (pfam / "Pfam-A.hmm.h3p").exists():
        print("Pfam-A: HMMs (about 0.6 GB to download), pressed", flush=True)
        press_pfam(client, urls["pfam"], pfam)
    if not (pfam / "Pfam-A.clans.tsv.gz").exists():
        with download(client, urls["pfam_clans"], pfam / "Pfam-A.clans.tsv.gz.partial") as path:
            path.rename(pfam / "Pfam-A.clans.tsv.gz")

    members = interpro / "members.tsv"
    versions_file = interpro / "versions.json"
    if not members.exists():
        print("InterPro: Pfam and PANTHER members, InterPro2GO", flush=True)
        go = client.get(urls["interpro2go"])
        go.raise_for_status()
        with download(client, urls["interpro"], interpro / "interpro.xml.gz") as path, gzip.open(path) as xml:
            rows, versions = interpro_members(xml, go.text)
        columns = ["signature", "library", "name", "entry", "type", "entry_name", "go_ids"]
        partial = interpro / "members.tsv.partial"
        partial.write_text(
            "\t".join(columns) + "\n" + "".join("\t".join(row[c] for c in columns) + "\n" for row in rows)
        )
        versions_file.write_text(json.dumps(versions))
        partial.rename(members)
    versions = json.loads(versions_file.read_text())

    manifest = {
        "version": VERSION,
        "versions": {
            "panther": release,
            "paint": str(source["paint_release"]),
            "pfam": versions.get("PFAM", ""),
            "interpro": versions.get("INTERPRO", ""),
        },
        "urls": urls,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    # Renamed into place: a running server reads it at any time.
    partial = directory / "manifest.json.partial"
    partial.write_text(json.dumps(manifest, indent=2) + "\n")
    partial.rename(manifest_file)
    print(f"Sequence-search data ready in {directory}", flush=True)
    return manifest


class download:
    """Download a URL to a temporary path, removed when the block ends."""

    def __init__(self, client: httpx.Client, url: str, path: Path):
        self.client, self.url, self.path = client, url, path

    def __enter__(self) -> Path:
        with self.client.stream("GET", self.url) as response:
            response.raise_for_status()
            with self.path.open("wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    handle.write(chunk)
        return self.path

    def __exit__(self, *exc) -> None:
        self.path.unlink(missing_ok=True)


@contextlib.contextmanager
def staged(directory: Path, last: str):
    """An empty directory to prepare files in; they are moved to ``directory`` once all are there.

    ``last`` is moved last, so its presence says the step is done: an interrupted step leaves
    only the staging directory, which the next fetch clears.
    """
    partial = directory / "partial"
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir()
    yield partial
    if not (partial / last).exists():
        raise ValueError(f"The download for {directory} has no {last}")
    for path in sorted(partial.iterdir(), key=lambda p: p.name == last):
        target = directory / path.name
        if target.is_dir():
            shutil.rmtree(target)
        path.replace(target)
    partial.rmdir()


def extract_panther(client: httpx.Client, url: str, directory: Path) -> None:
    """Stream PANTHER's TreeGrafter tarball, keeping the pressed HMMs and the family trees."""
    with staged(directory, "binHmm.h3p") as panther, client.stream("GET", url) as response:
        response.raise_for_status()
        (panther / "Tree_MSF").mkdir()
        stream = _Counted(response.iter_bytes(1 << 20))
        with tarfile.open(fileobj=io.BufferedReader(stream, 1 << 20), mode="r|gz") as tar:
            for member in tar:
                name = member.name.rsplit("/", 1)[-1]
                if not member.isfile() or not name.endswith(PANTHER_KEEP):
                    continue
                target = panther / ("Tree_MSF" if "/Tree_MSF/" in member.name else "") / name
                with tar.extractfile(member) as source, target.open("wb") as handle:
                    shutil.copyfileobj(source, handle, 1 << 20)


def press_pfam(client: httpx.Client, url: str, pfam: Path) -> None:
    """Download and press Pfam-A; only the pressed files are kept."""
    import pyhmmer
    from pyhmmer.plan7 import HMMFile

    with staged(pfam, "Pfam-A.hmm.h3p") as partial:
        text = partial / "Pfam-A.hmm"
        with download(client, url, partial / "Pfam-A.hmm.gz") as path:
            with gzip.open(path) as source, text.open("wb") as handle:
                shutil.copyfileobj(source, handle, 1 << 20)
        with HMMFile(text) as hmms:
            pyhmmer.hmmer.hmmpress(hmms, text)
        text.unlink()
