"""PANTHER bulk files aligned with the shared test catalog (GENE1, GENE2, GENE3, test1).

PTHR00001 before pruning to the loaded species (human, fission yeast, worm)::

    AN0 speciation Opisthokonts                    PTN800000
    ├── AN1 duplication                            PTN800001
    │   ├── AN2 HUMAN GENE1 (SF1)                  PTN900001
    │   └── AN3 HUMAN GENE2 (SF2)                  PTN900002
    ├── AN4 speciation Schizosaccharomyces         PTN800003  pruned: collapses onto test1
    │   ├── AN5 SCHPO test1                        PTN900003
    │   └── AN6 SCHJY (not loaded)                 PTN900007
    ├── AN7 CAEEL aap-1 (no worm genes loaded)     PTN900004
    ├── AN8 SCHPO test2 (not in the catalog)       PTN900008
    └── AN9 horizontal transfer                    PTN800002  pruned: no loaded species below
        ├── AN10 ECOLI                             PTN900005
        └── AN11 ECOLI                             PTN900006

PTHR00002 has GENE3 and a worm gene and no repository files. PTHR00003 has
only E. coli, so no loaded species. The reference ortholog file covers human,
fission yeast and rat but not worm, so worm orthologs come from the tree.
"""

from __future__ import annotations

import gzip
import io
import tarfile
from pathlib import Path

TREES = {
    "PTHR00001": (
        "((AN2:0.1,AN3:0.2):0.2[&&NHX:Ev=1>0:ID=AN1],(AN5:0.3,AN6:0.3):0.2[&&NHX:Ev=0>1:S=Schizosaccharomyces:ID=AN4],"
        "AN7:0.5,AN8:0.5,(AN10:0.1,AN11:0.1):0.3[&&NHX:Ev=0>0:ID=AN9])[&&NHX:Ev=0>1:S=Opisthokonts:ID=AN0];\n"
        "AN2:HUMAN|HGNC=1|UniProtKB=P00001;\n"
        "AN3:HUMAN|HGNC=2|UniProtKB=P00002;\n"
        "AN5:SCHPO|PomBase=SPTEST.1|UniProtKB=Q00001;\n"
        "AN6:SCHJY|EnsemblGenome=SJAG_00001|UniProtKB=Q11111;\n"
        "AN7:CAEEL|WormBase=WBGene00000001|UniProtKB=G5EDP9;\n"
        "AN8:SCHPO|PomBase=SPTEST.2|UniProtKB=Q00002;\n"
        "AN10:ECOLI|EcoGene=EG1|UniProtKB=P99999;\n"
        "AN11:ECOLI|EcoGene=EG2|UniProtKB=P99998;\n"
    ),
    "PTHR00002": (
        "(AN1:0.4,AN2:0.4)[&&NHX:Ev=0>1:S=Opisthokonts:ID=AN0];\n"
        "AN1:HUMAN|HGNC=3|UniProtKB=P00003;\n"
        "AN2:CAEEL|WormBase=WBGene00000009|UniProtKB=QWORM9;\n"
    ),
    "PTHR00003": (
        "(AN1:0.1,AN2:0.1)[&&NHX:Ev=1>0:ID=AN0];\n"
        "AN1:ECOLI|EcoGene=EG3|UniProtKB=P99997;\n"
        "AN2:ECOLI|EcoGene=EG4|UniProtKB=P99996;\n"
    ),
}
PTN = {
    "PTHR00001": {
        "AN0": ("SF1", "PTN800000"),
        "AN1": ("SF1", "PTN800001"),
        "AN2": ("SF1", "PTN900001"),
        "AN3": ("SF2", "PTN900002"),
        "AN4": ("SF1", "PTN800003"),
        "AN5": ("SF1", "PTN900003"),
        "AN6": ("SF1", "PTN900007"),
        "AN7": ("SF1", "PTN900004"),
        "AN8": ("SF1", "PTN900008"),
        "AN9": ("SF3", "PTN800002"),
        "AN10": ("SF3", "PTN900005"),
        "AN11": ("SF3", "PTN900006"),
    },
    "PTHR00002": {"AN0": ("SF1", "PTN810000"), "AN1": ("SF1", "PTN910001"), "AN2": ("SF1", "PTN910002")},
    "PTHR00003": {"AN0": ("SF1", "PTN820000"), "AN1": ("SF1", "PTN920001"), "AN2": ("SF1", "PTN920002")},
}
CLASSIFICATIONS = {
    "human": [
        ("HUMAN|HGNC=1|UniProtKB=P00001", "GENE1", "PTHR00001:SF1"),
        ("HUMAN|HGNC=2|UniProtKB=P00002", "GENE2", "PTHR00001:SF2"),
        ("HUMAN|HGNC=3|UniProtKB=P00003", "GENE3", "PTHR00002:SF1"),
        ("HUMAN|HGNC=4|UniProtKB=P00004", "GENE4", "PTHR00004:SF1"),
    ],
    "pombe": [
        ("SCHPO|PomBase=SPTEST.1|UniProtKB=Q00001", "test1", "PTHR00001:SF1"),
        ("SCHPO|PomBase=SPTEST.2|UniProtKB=Q00002", "test2", "PTHR00001:SF1"),
    ],
    "worm": [
        ("CAEEL|WormBase=WBGene00000001|UniProtKB=G5EDP9", "aap-1", "PTHR00001:SF1"),
        ("CAEEL|WormBase=WBGene00000009|UniProtKB=QWORM9", "wrm-9", "PTHR00002:SF1"),
    ],
}
GENOMES = {"human": "human", "pombe": "fission_yeast", "worm": "nematode_worm"}
ORTHOLOGS = [
    (
        "HUMAN|HGNC=1|UniProtKB=P00001",
        "SCHPO|PomBase=SPTEST.1|UniProtKB=Q00001",
        "LDO",
        "Opisthokonts",
        "PTHR00001",
    ),
    (
        "HUMAN|HGNC=2|UniProtKB=P00002",
        "SCHPO|PomBase=SPTEST.1|UniProtKB=Q00001",
        "O",
        "Opisthokonts",
        "PTHR00001",
    ),
    # Rat is not loaded: the row only tells which species the file covers.
    ("HUMAN|HGNC=1|UniProtKB=P00001", "RAT|RGD=1|UniProtKB=Q99990", "LDO", "Euarchontoglires", "PTHR00001"),
]
# IBA rows cite PAINT's nodes in with/from: (subject, symbol, term, relation, with/from, aspect).
IBA_ROWS = [
    ("UniProtKB:P00001", "GENE1", "GO:0016301", "enables", "PANTHER:PTN800000|PomBase:SPTEST.1", "F"),
    ("UniProtKB:P00002", "GENE2", "GO:0016301", "enables", "PANTHER:PTN800000|PomBase:SPTEST.1", "F"),
    # Real NOT IBA rows cite the ancestor where the function was gained and the node where it was lost.
    ("UniProtKB:P00002", "GENE2", "GO:0004672", "NOT|enables", "PANTHER:PTN800000|PANTHER:PTN900002", "F"),
]
# A loss at a node pruned from the tree (AN4, PTN800003): it collapses onto test1's leaf.
POMBE_IBA_ROW = (
    "PomBase:SPTEST.1",
    "test1",
    "GO:0005515",
    "NOT|enables",
    "PANTHER:PTN800000|PANTHER:PTN800003",
)
# The gain ancestor (AN4) is pruned onto the retained loss node (test1's leaf, AN5): AN4 stays context.
POMBE_COLLAPSED_GAIN_ROW = (
    "PomBase:SPTEST.1",
    "test1",
    "GO:9999999",
    "NOT|enables",
    "PANTHER:PTN800003|PANTHER:PTN900003",
)


def tar_gz(path: Path, members: dict[str, bytes]) -> None:
    with path.open("wb") as handle, gzip.GzipFile(fileobj=handle, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            for name, content in members.items():
                info = tarfile.TarInfo(name)
                info.size, info.mtime = len(content), 0
                tar.addfile(info, io.BytesIO(content))


def paint_go(family: str, an: str, subfamily: str) -> str:
    """The PAINT node file's GO column: every PTHR00001:SF1 node has protein kinase
    activity; two of its eight also have cytosol; SF3 nodes have no terms."""
    if family != "PTHR00001" or subfamily == "SF3":
        return ";"
    return "GO:0004672;" + ("GO:0005829;" if an in ("AN2", "AN5") else "")


def write_bulk(directory: Path) -> dict[str, dict]:
    """Write the PANTHER bulk files; return manifest entries keyed by source ID (without checksums)."""
    directory.mkdir(parents=True, exist_ok=True)
    tar_gz(directory / "panther_trees.tar.gz", {f"{f}.tree": text.encode() for f, text in TREES.items()})
    rows = [
        f"{family}:{an}\t{family}:{sf}  {paint_go(family, an, sf)}  PC00000;\t{ptn}"
        for family, nodes in PTN.items()
        for an, (sf, ptn) in nodes.items()
    ]
    with gzip.open(directory / "panther_nodes.txt.gz", "wt") as stream:
        stream.write("\n".join(rows) + "\n")
    tar_gz(
        directory / "panther_orthologs.tar.gz",
        {"RefGenomeOrthologs": "".join("\t".join(r) + "\n" for r in ORTHOLOGS).encode()},
    )
    entries = {
        "panther_trees": {"kind": "panther_trees", "path": "panther_trees.tar.gz"},
        "panther_nodes": {
            "kind": "panther_nodes",
            "path": "panther_nodes.txt.gz",
            "paint_release": "2026-08-28",
        },
        "panther_orthologs": {"kind": "panther_orthologs", "path": "panther_orthologs.tar.gz"},
    }
    for species, genes in CLASSIFICATIONS.items():
        name = f"panther_{species}.txt"
        lines = [
            "\t".join(
                [
                    accession,
                    accession.rsplit("=", 1)[-1],
                    symbol,
                    subfamily,
                    "OFFICIAL FAMILY NAME",
                    f"SUBFAMILY {subfamily.split(':')[1]}",
                    *[""] * 5,
                ]
            )
            for accession, symbol, subfamily in genes
        ]
        (directory / name).write_text("\n".join(lines) + "\n")
        entries[f"panther_{species}"] = {
            "kind": "panther_classification",
            "species": species,
            "path": name,
            "panther_genome": GENOMES[species],
        }
    for source_id, entry in entries.items():
        entry.update(
            id=source_id, url=f"https://example.org/{source_id}", release="19.0", panther_source="panther"
        )
    return entries
