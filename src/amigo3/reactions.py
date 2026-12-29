"""Undirected Rhea reactions, GO associations, and chemicals from checksum-pinned sources.

RDF descriptions of the same subject are merged. Stoichiometry is carried by
Rhea's containsN predicates, not by participant names or equation text.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import xml.etree.ElementTree as ET
from collections import defaultdict

import pyarrow as pa

from amigo3.db import has_table
from amigo3.knowledge import grounding, parse_document, walk
from amigo3.loading import load_table
from amigo3.structures import structure_details

RH = "http://rdf.rhea-db.org/"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
DIRECTIONS = {"UN": "unspecified", "LR": "left_to_right", "RL": "right_to_left", "BI": "bidirectional"}
SYMBOLS = {"N": "n", "Nplus1": "n+1", "Nminus1": "n-1", "2n": "2n"}


def read_rdf(path):
    """Index only the structured predicates used by this adapter, in bounded XML memory."""
    graph = defaultdict(lambda: defaultdict(list))
    fields = {
        "accession",
        "name",
        "formula",
        "charge",
        "chebi",
        "underlyingChebi",
        "polymerizationIndex",
        "reactivePart",
        "equation",
        "status",
        "side",
        "curatedOrder",
        "directionalReaction",
        "bidirectionalReaction",
        "substrates",
        "products",
        "substratesOrProducts",
        "compound",
        "location",
        "coefficient",
        "isTransport",
    }
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as stream:
        events = ET.iterparse(stream, events=("start", "end"))
        _, root = next(events)
        for event, element in events:
            if event != "end" or element.tag != RDF + "Description":
                continue
            subject = element.get(RDF + "about", "")
            for child in element:
                key = child.tag.removeprefix("{" + RH + "}")
                if key not in fields and not key.startswith("contains"):
                    continue
                value = child.get(RDF + "resource") or child.text or ""
                if value not in graph[subject][key]:
                    graph[subject][key].append(value)
            root.clear()
    return graph


def one(graph, subject, key, default=""):
    values = graph.get(subject, {}).get(key, [])
    if len(values) > 1:
        raise ValueError(f"Ambiguous Rhea {key} on {subject}")
    return values[0] if values else default


def reaction_structure(graph, rhea_id):
    uri = RH + rhea_id.split(":")[1]
    node = graph.get(uri, {})
    if not node or one(graph, uri, "status") != RH + "Approved":
        raise ValueError(f"Missing or unapproved reaction {rhea_id}")
    sides = (
        node.get("side")
        or node.get("substratesOrProducts")
        or (node.get("substrates", []) + node.get("products", []))
    )
    ordered = sorted(sides, key=lambda side: int(one(graph, side, "curatedOrder", "0")))
    if len(set(ordered)) != 2 or [one(graph, s, "curatedOrder") for s in ordered] != ["1", "2"]:
        raise ValueError(f"Expected two ordered sides for {rhea_id}")
    direction = "unspecified" if node.get("side") else "bidirectional"
    if node.get("substrates"):
        direction = "left_to_right" if node["substrates"] == ordered[:1] else "right_to_left"
    participants = []
    for side, side_uri in zip(("left", "right"), ordered, strict=True):
        coefficients = {}
        for predicate, targets in graph[side_uri].items():
            if not predicate.startswith("contains") or predicate == "contains":
                continue
            coefficient = one(graph, RH + predicate, "coefficient")
            if not coefficient:
                raise ValueError(f"Missing coefficient for {predicate}")
            for target in targets:
                if target in coefficients and coefficients[target] != coefficient:
                    raise ValueError(f"Conflicting coefficients on {side_uri}: {target}")
                coefficients[target] = coefficient
        if not coefficients or set(coefficients) != set(graph[side_uri].get("contains", [])):
            raise ValueError(f"Incomplete participants on {side_uri}")
        for position, participant in enumerate(sorted(coefficients), 1):
            coefficient = coefficients[participant]
            numeric = int(coefficient) if coefficient.isdigit() else None
            if numeric is not None and numeric <= 0:
                raise ValueError(f"Nonpositive stoichiometry: {coefficient}")
            compound = one(graph, participant, "compound")
            chemical_id = one(graph, compound, "accession")
            if not chemical_id or not one(graph, compound, "name"):
                raise ValueError(f"Unresolved chemical on {participant}")
            participants.append(
                {
                    "side": side,
                    "position": position,
                    "chemical_id": chemical_id,
                    "stoichiometry": numeric,
                    "stoichiometry_expression": ""
                    if numeric is not None
                    else SYMBOLS.get(coefficient, coefficient),
                    "compartment": one(graph, participant, "location"),
                    "source_participant": participant,
                    "compound": compound,
                }
            )
    return direction, participants


REACTION_SCHEMA = pa.schema(
    [(k, pa.string()) for k in ("id", "label", "source_id", "source_sha256", "search_text")]
    + [(k, pa.bool_()) for k in ("is_transport", "has_go_term")]
    + [
        (k, pa.list_(pa.string()))
        for k in (
            "alt_ids",
            "go_term_ids",
            "go_term_closure",
            "chemical_ids",
            "left_chemical_ids",
            "right_chemical_ids",
        )
    ]
)
CHEMICAL_SCHEMA = pa.schema(
    [
        (k, pa.string())
        for k in (
            "id",
            "label",
            "formula",
            "charge",
            "underlying_chebi_id",
            "polymerization_index",
            "source_uri",
            "source_id",
            "source_sha256",
            "search_text",
        )
    ]
    + [("reactive_part_ids", pa.list_(pa.string()))]
)
PARTICIPANT_SCHEMA = pa.schema(
    [
        (k, pa.string())
        for k in (
            "id",
            "reaction_id",
            "side",
            "chemical_id",
            "stoichiometry_expression",
            "compartment",
            "source_participant",
            "search_text",
        )
    ]
    + [(k, pa.int64()) for k in ("position", "stoichiometry")]
)
ASSOCIATION_SCHEMA = pa.schema(
    [
        (k, pa.string())
        for k in (
            "id",
            "reaction_id",
            "go_term_id",
            "rhea_id",
            "direction",
            "predicate",
            "source_id",
            "source_sha256",
            "rule_id",
        )
    ]
)


def rhea_id(uri):
    return "RHEA:" + uri.removeprefix(RH)


def reaction_index(graph):
    """Approved undirected (master) reactions, and the master of every quartet member."""
    masters, aliases = [], {}
    for subject, node in graph.items():
        if not node.get("side") or not one(graph, subject, "accession").startswith("RHEA:"):
            continue
        master = rhea_id(subject)
        aliases[master] = (master, "unspecified")
        for variant in node.get("directionalReaction", []):
            aliases[rhea_id(variant)] = (master, None)
        for variant in node.get("bidirectionalReaction", []):
            aliases[rhea_id(variant)] = (master, "bidirectional")
        if one(graph, subject, "status") == RH + "Approved":
            masters.append(master)
    return sorted(masters, key=lambda r: int(r.split(":")[1])), aliases


def load_reactions(db, data, manifest):
    """Undirected Rhea reactions, associated (not owned) with GO terms.

    Every approved Rhea master reaction is a record whether or not a GO term refers to
    it. A GO–Rhea association names the Rhea ID actually asserted, so the direction of a
    directional mapping is a property of the association, not of the reaction.
    """
    sources = {kind: [s for s in manifest.values() if s["kind"] == kind] for kind in ("rhea_rdf", "rhea_go")}
    if any(len(entries) > 1 for entries in sources.values()):
        raise ValueError("Use one Rhea RDF snapshot and one GO mapping snapshot")
    if bool(sources["rhea_rdf"]) != bool(sources["rhea_go"]):
        raise ValueError("Rhea import requires both rhea_rdf and rhea_go sources; fetch again")
    reactions, chemicals, participants, associations, issues = {}, {}, [], [], []
    if sources["rhea_rdf"]:
        source, mapping_source = sources["rhea_rdf"][0], sources["rhea_go"][0]
        graph = read_rdf(data / source["path"])
        masters, aliases = reaction_index(graph)
        approved = set(masters)
        terms = {
            identifier: (label, closure)
            for identifier, label, closure in db.execute(
                "SELECT id, label, is_a_closure FROM terms WHERE NOT obsolete"
            ).fetchall()
        }
        assertions = []
        with (data / mapping_source["path"]).open() as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            if not {"RHEA_ID", "DIRECTION", "MASTER_ID", "ID"} <= set(reader.fieldnames or []):
                raise ValueError("Invalid Rhea GO mapping header")
            for row in reader:
                assertions.append(
                    (
                        row["ID"],
                        "RHEA:" + row["RHEA_ID"],
                        "rdfs:seeAlso",
                        mapping_source["id"],
                        mapping_source["sha256"],
                        "",
                        row["DIRECTION"],
                        "RHEA:" + row["MASTER_ID"],
                    )
                )
        # Retain repository exact-match assertions as additional provenance. A
        # broad/negative mapping is not sufficient to associate a term with chemistry.
        tables = {row[0] for row in db.execute("SHOW TABLES").fetchall()}
        if "rules" in tables:
            for (
                identifier,
                subject,
                obj,
                predicate,
            ) in db.execute("""SELECT id, subject_id, object_id, predicate_id
                FROM rules WHERE predicate_id='skos:exactMatch' AND coalesce(predicate_modifier, '')=''""").fetchall():
                go, rhea = (obj, subject) if subject.startswith("RHEA:") else (subject, obj)
                if go.startswith("GO:") and rhea.startswith("RHEA:"):
                    assertions.append((go, rhea, predicate, "repository_rules", "", identifier, "", ""))
        go_terms = defaultdict(set)
        for go, rhea, predicate, mapping_id, checksum, rule, declared, declared_master in sorted(
            set(assertions)
        ):
            if go not in terms:
                issues.append({"go_term_id": go, "rhea_id": rhea, "reason": "GO term absent or obsolete"})
                continue
            master, direction = aliases.get(rhea, (None, None))
            if master not in approved:
                issues.append(
                    {
                        "go_term_id": go,
                        "rhea_id": rhea,
                        "reason": f"Missing or unapproved reaction {rhea}",
                        "source_id": mapping_id,
                        "rule_id": rule,
                    }
                )
                continue
            if declared_master and declared_master != master:
                raise ValueError(f"Rhea master mismatch for {rhea}: {declared_master} != {master}")
            if direction is None:
                # An approved but malformed record is an import failure, not missing data.
                direction, _ = reaction_structure(graph, rhea)
            if declared and DIRECTIONS.get(declared) != direction:
                raise ValueError(f"Rhea direction mismatch for {rhea}")
            go_terms[master].add(go)
            key = "|".join([go, rhea, predicate, mapping_id, rule])
            associations.append(
                {
                    "id": "REACTION_ASSOCIATION:" + hashlib.sha256(key.encode()).hexdigest()[:24],
                    "reaction_id": master,
                    "go_term_id": go,
                    "rhea_id": rhea,
                    "direction": direction,
                    "predicate": predicate,
                    "source_id": mapping_id,
                    "source_sha256": checksum,
                    "rule_id": rule,
                }
            )
        variants = defaultdict(list)
        for variant, (master, _) in aliases.items():
            if variant != master:
                variants[master].append(variant)
        for master in masters:
            uri = RH + master.split(":")[1]
            try:
                _, members = reaction_structure(graph, master)
            except ValueError as error:
                # Chemistry a GO term refers to must be complete; elsewhere, report and skip.
                if master in go_terms:
                    raise
                issues.append({"rhea_id": master, "reason": str(error)})
                continue
            associated = sorted(go_terms.get(master, ()))
            reaction = {
                "id": master,
                "label": one(graph, uri, "equation"),
                "alt_ids": sorted(variants[master], key=lambda r: int(r.split(":")[1])),
                "source_id": source["id"],
                "source_sha256": source["sha256"],
                "is_transport": one(graph, uri, "isTransport") == "true",
                "has_go_term": bool(associated),
                "go_term_ids": associated,
                "go_term_closure": sorted({a for go in associated for a in terms[go][1]}),
                "chemical_ids": sorted({p["chemical_id"] for p in members}),
                **{
                    side + "_chemical_ids": sorted({p["chemical_id"] for p in members if p["side"] == side})
                    for side in ("left", "right")
                },
            }
            reaction["search_text"] = " ".join(
                [
                    master,
                    *reaction["alt_ids"],
                    reaction["label"],
                    *reaction["chemical_ids"],
                    *(part for go in associated for part in (go, terms[go][0])),
                ]
            )
            reactions[master] = reaction
            for member in members:
                compound = member.pop("compound")
                chemical = {
                    "id": member["chemical_id"],
                    "label": one(graph, compound, "name"),
                    "formula": one(graph, compound, "formula"),
                    "charge": one(graph, compound, "charge"),
                    "underlying_chebi_id": one(graph, compound, "underlyingChebi").replace(
                        "http://purl.obolibrary.org/obo/CHEBI_", "CHEBI:"
                    ),
                    "polymerization_index": one(graph, compound, "polymerizationIndex"),
                    "reactive_part_ids": [
                        one(graph, part, "accession") or part
                        for part in graph[compound].get("reactivePart", [])
                    ],
                    "source_uri": compound,
                    "source_id": source["id"],
                    "source_sha256": source["sha256"],
                }
                chemical["search_text"] = " ".join(
                    [chemical["id"], chemical["label"], chemical["underlying_chebi_id"]]
                )
                if chemical["id"] in chemicals and chemicals[chemical["id"]] != chemical:
                    raise ValueError(f"Conflicting chemical identity: {chemical['id']}")
                chemicals[chemical["id"]] = chemical
                participants.append(
                    {
                        **member,
                        "id": f"{master}/{member['side']}/{member['position']}",
                        "reaction_id": master,
                        "search_text": " ".join([master, chemical["id"], chemical["label"]]),
                    }
                )
    # Chemicals explicitly used by models/modules are entities even when no
    # imported Rhea reaction mentions them. Labels retain source provenance.
    if "knowledge_sources" in {row[0] for row in db.execute("SHOW TABLES").fetchall()}:
        for collection, path, checksum, raw in db.execute("""SELECT collection, path, sha256, raw_text
            FROM knowledge_sources WHERE role IN ('model', 'module') ORDER BY collection, path""").fetchall():
            document = parse_document(path, raw)
            refs = sorted(identifier for identifier in grounding(document) if identifier.startswith("CHEBI:"))
            labels = {
                node["id"]: node["label"]
                for node in walk(document)
                if isinstance(node.get("id"), str) and node.get("label")
            }
            for identifier in refs:
                if identifier in chemicals:
                    continue
                chemical = {
                    field.name: [] if pa.types.is_list(field.type) else "" for field in CHEMICAL_SCHEMA
                }
                chemical.update(
                    id=identifier,
                    label=labels.get(identifier, identifier),
                    source_id="knowledge:" + collection,
                    source_uri=path,
                    source_sha256=checksum,
                )
                chemical["search_text"] = identifier + " " + chemical["label"]
                chemicals[identifier] = chemical
    for name, rows, schema in (
        ("reactions", list(reactions.values()), REACTION_SCHEMA),
        ("chemicals", list(chemicals.values()), CHEMICAL_SCHEMA),
        ("reaction_participants", participants, PARTICIPANT_SCHEMA),
        ("reaction_associations", associations, ASSOCIATION_SCHEMA),
    ):
        load_table(db, name, pa.Table.from_pylist(rows, schema=schema))
        db.execute(f'ALTER TABLE "{name}" ADD PRIMARY KEY (id)')
    db.execute("CREATE INDEX associations_term ON reaction_associations(go_term_id)")
    db.execute("CREATE INDEX associations_reaction ON reaction_associations(reaction_id)")
    db.execute("CREATE INDEX participants_reaction ON reaction_participants(reaction_id)")
    db.execute("CREATE INDEX participants_chemical ON reaction_participants(chemical_id)")
    return {
        "reactions": len(reactions),
        "go_associated_reactions": sum(r["has_go_term"] for r in reactions.values()),
        "associations": len(associations),
        "chemicals": len(chemicals),
        "participants": len(participants),
        "issues": issues,
    }


def resolve_reaction_id(db, identifier):
    """Map a master, quartet-member, or legacy term-scoped ID to the master reaction ID."""
    identifier = identifier.rsplit("/reaction/", 1)[-1]
    found = db.execute(
        "SELECT id FROM reactions WHERE id=? OR list_contains(alt_ids, ?)", [identifier, identifier]
    ).fetchone()
    return found[0] if found else None


def reaction_details(db, *, go_term_id=None, reaction_id=None):
    """Resolve shared chemical labels at read time; older snapshots remain usable.

    With ``go_term_id``, only that term's associations are attached to each reaction.
    """
    if not has_table(db, "reaction_associations"):
        return []
    if go_term_id is not None:
        ids = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT reaction_id FROM reaction_associations WHERE go_term_id=? ORDER BY 1",
                [go_term_id],
            ).fetchall()
        ]
    else:
        resolved = resolve_reaction_id(db, reaction_id)
        ids = [resolved] if resolved else []
    if not ids:
        return []
    rows = (
        db.execute(
            "SELECT * EXCLUDE(search_text) FROM reactions WHERE list_contains(?, id) ORDER BY id", [ids]
        )
        .to_arrow_table()
        .to_pylist()
    )
    structures = structure_details(db, {c for row in rows for c in row["chemical_ids"]})
    for row in rows:
        row["left"], row["right"] = [], []
        members = (
            db.execute(
                """SELECT p.* EXCLUDE(search_text), c.label, c.formula, c.charge
            FROM reaction_participants p JOIN chemicals c ON c.id=p.chemical_id
            WHERE p.reaction_id=? ORDER BY side, position""",
                [row["id"]],
            )
            .to_arrow_table()
            .to_pylist()
        )
        for member in members:
            chemical = {
                "id": member.pop("chemical_id"),
                **{key: member.pop(key) for key in ("label", "formula", "charge")},
            }
            chemical["structure"] = structures.get(chemical["id"])
            side = member.pop("side")
            row[side].append({**member, "chemical": chemical})
        scope, params = ("AND a.go_term_id=?", [row["id"], go_term_id]) if go_term_id else ("", [row["id"]])
        row["associations"] = (
            db.execute(
                f"""SELECT a.*, t.label AS go_term_label FROM reaction_associations a
            LEFT JOIN terms t ON t.id=a.go_term_id WHERE a.reaction_id=? {scope}
            ORDER BY a.go_term_id, a.rhea_id, a.id""",
                params,
            )
            .to_arrow_table()
            .to_pylist()
        )
    return rows


def _side_relation(here, there):
    """How a shared chemical sits in two equations: opposite sides chain, same sides compete."""
    if len(here) == 1 and len(there) == 1:
        return "opposite" if here != there else "same"
    return "both"


def reaction_neighbors(db, reaction_id, include=(), only_go=False, limit=12):
    """Reactions sharing a non-currency chemical with this one, computed on request.

    Currency chemicals (amigo3.currency) are not hopped over unless named in
    ``include``. Left and right are equation sides, not flux: a neighbor with the
    shared chemical on the opposite side can follow or precede this reaction.
    """
    from amigo3.currency import CONNECTIVITY_THRESHOLD, currency_chemicals

    master = resolve_reaction_id(db, reaction_id)
    if master is None:
        return None
    currency = currency_chemicals(db)
    sides, labels = defaultdict(set), {}
    for chemical, side, label in db.execute(
        """SELECT p.chemical_id, p.side, c.label FROM reaction_participants p
        JOIN chemicals c ON c.id=p.chemical_id WHERE p.reaction_id=? ORDER BY p.side, p.position""",
        [master],
    ).fetchall():
        sides[chemical].add(side)
        labels[chemical] = label
    include = set(include)
    hidden = [c for c in sides if c in currency and c not in include]
    hops = [c for c in sides if c not in hidden]
    shared = defaultdict(list)
    for chemical, other, there in db.execute(
        """SELECT chemical_id, reaction_id, list(DISTINCT side ORDER BY side) FROM reaction_participants
        WHERE list_contains(?, chemical_id) AND reaction_id<>? GROUP BY 1, 2""",
        [hops, master],
    ).fetchall():
        shared[other].append(
            {
                "chemical_id": chemical,
                "label": labels[chemical],
                "relation": _side_relation(sides[chemical], set(there)),
                "sides_here": sorted(sides[chemical]),
                "sides_there": list(there),
            }
        )
    details = {
        row["id"]: row
        for row in db.execute(
            """SELECT id, label, go_term_ids, has_go_term, is_transport FROM reactions
            WHERE list_contains(?, id)""",
            [sorted(shared)],
        )
        .to_arrow_table()
        .to_pylist()
    }
    terms = sorted({t for row in details.values() for t in row["go_term_ids"]})
    term_labels = dict(
        db.execute("SELECT id, label FROM terms WHERE list_contains(?, id)", [terms]).fetchall()
    )
    neighbors = []
    for other, links in shared.items():
        row = details.get(other)
        if row is None or (only_go and not row["has_go_term"]):
            continue
        links.sort(key=lambda link: link["chemical_id"])
        neighbors.append(
            {
                **{k: row[k] for k in ("id", "label", "has_go_term", "is_transport")},
                "go_terms": [{"id": t, "label": term_labels.get(t, t)} for t in row["go_term_ids"]],
                "shared": links,
            }
        )
    neighbors.sort(key=lambda n: (-len(n["shared"]), not n["has_go_term"], int(n["id"].split(":")[1])))
    groups = []
    for chemical in hops:
        members = [n for n in neighbors if any(s["chemical_id"] == chemical for s in n["shared"])]
        groups.append(
            {
                "chemical": {"id": chemical, "label": labels[chemical], "sides": sorted(sides[chemical])},
                "total": len(members),
                "with_go_term": sum(n["has_go_term"] for n in members),
                "items": members[:limit],
            }
        )
    groups.sort(key=lambda g: (g["total"] == 0, g["chemical"]["label"].lower()))
    return {
        "reaction_id": master,
        "connectivity_threshold": CONNECTIVITY_THRESHOLD,
        "total": len(neighbors),
        "with_go_term": sum(n["has_go_term"] for n in neighbors),
        "only_go": only_go,
        "ranked": neighbors[: limit * 2],
        "groups": groups,
        "currency": [
            {
                "id": c,
                "label": labels[c],
                "sides": sorted(sides[c]),
                "included": c in include,
                **currency[c],
            }
            for c in sides
            if c in currency
        ],
    }


def reaction_context(db, record):
    """Term-page features reached through a reaction's associated GO terms.

    Annotations propagate from an associated term and its descendants: a more
    specific activity is still an instance of the reaction. Nothing propagates
    from ancestors, which map to many reactions.
    """
    from amigo3.go_rules import term_taxon_constraints

    terms = record.get("go_term_ids") or []
    if not terms:
        return {"annotations": [], "classification": [], "pathways": {}}
    info = {
        row["id"]: row
        for row in db.execute(
            "SELECT id, label, aspect, is_a_closure FROM terms WHERE list_contains(?, id)", [terms]
        )
        .to_arrow_table()
        .to_pylist()
    }
    ancestors = sorted({a for row in info.values() for a in row["is_a_closure"]})
    depth = dict(
        db.execute(
            "SELECT id, len(is_a_closure) FROM terms WHERE list_contains(?, id)", [ancestors]
        ).fetchall()
    )
    labels = dict(
        db.execute("SELECT id, label FROM terms WHERE list_contains(?, id)", [ancestors]).fetchall()
    )
    directions = defaultdict(set)
    for association in record.get("associations", []):
        directions[association["go_term_id"]].add(association["direction"])
    annotations, classification = [], []
    for term in terms:
        if term not in info:
            continue
        total, genes, species = db.execute(
            """SELECT count(*), count(DISTINCT gene_id), list(DISTINCT species ORDER BY species)
            FROM annotations WHERE list_contains(is_a_closure, ?) AND NOT negation""",
            [term],
        ).fetchone()
        sample = (
            db.execute(
                """SELECT gene_id, any_value(gene_symbol) AS symbol, any_value(species) AS species,
                list(DISTINCT evidence_code ORDER BY evidence_code) AS evidence,
                list(DISTINCT {'id': ontology_class_id, 'label': term_label}) AS terms
                FROM annotations WHERE list_contains(is_a_closure, ?) AND NOT negation
                GROUP BY gene_id ORDER BY symbol, gene_id LIMIT 25""",
                [term],
            )
            .to_arrow_table()
            .to_pylist()
        )
        annotations.append(
            {
                "go_term": {"id": term, "label": info[term]["label"]},
                "directions": sorted(directions[term]),
                "annotation_count": total,
                "gene_count": genes,
                "species": species or [],
                "genes": sample,
            }
        )
        chain = sorted(
            (a for a in info[term]["is_a_closure"] if a != term),
            key=lambda a: (depth.get(a, 0), labels.get(a, a)),
        )
        classification.append(
            {
                "go_term": {"id": term, "label": info[term]["label"], "aspect": info[term]["aspect"]},
                "ancestors": [{"id": a, "label": labels.get(a, a)} for a in chain],
                "taxon_constraints": term_taxon_constraints(db, term),
            }
        )
    pathways = {}
    tables = {row[0] for row in db.execute("SHOW TABLES").fetchall()}
    for collection in ("gocams", "modules"):
        if collection not in tables:
            continue
        where = "list_has_any(term_ids, ?)"
        total = db.execute(f"SELECT count(*) FROM {collection} WHERE {where}", [terms]).fetchone()[0]
        if total:
            items = (
                db.execute(
                    f"SELECT id, label, kind FROM {collection} WHERE {where} ORDER BY label, id LIMIT 12",
                    [terms],
                )
                .to_arrow_table()
                .to_pylist()
            )
            pathways[collection] = {"total": total, "items": items, "field": "term_ids", "values": terms}
    return {"annotations": annotations, "classification": classification, "pathways": pathways}
