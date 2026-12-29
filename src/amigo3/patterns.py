"""Term patterns: GO-plus logical definitions classified by the LinkML classes in biology.yaml.

The pattern classes are the configuration. Each concrete subclass of TermPattern
names its genus (class annotation ``genus``) and the relation that fills each slot
(slot annotation ``relation``, overridable in ``slot_usage``). A logical definition
is assigned the most specific class whose genus subsumes the asserted genus (GO-basic
is_a) and whose required slots its restrictions fill. Restrictions no slot claims
are kept on the record, and definitions no class matches are counted by signature
in ``term_pattern_coverage``: together they show where a class is missing.

Only a term's own axiom is classified. A term without one has no pattern; it does
not inherit a parent's. Entity pages reach subtypes through filler closures
(Cell Ontology is_a; ChEBI is_a and conjugate acid/base forms from GO-plus's
import), never through GO ancestry.

Catalytic activities associated with Rhea reactions become CatalyticActivity
records whose source is the reaction association, not an axiom.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

import pyarrow as pa
import yaml

from amigo3 import BRANCH, REPOSITORY
from amigo3.db import has_table

OBO = "http://purl.obolibrary.org/obo/"
ROOT = "TermPattern"
BOOKKEEPING = {"pattern_type", "defined_term", "genus"}
# ChEBI relations that make two IDs forms of one chemical (Rhea uses the pH 7.3
# major microspecies, GO the parent compound): is conjugate base of / acid of.
CONJUGATE = {"RO:0018033", "RO:0018034"}
# "is tautomer of", ChEBI's only link between most neutral amino acids and their
# zwitterions (the form GO and Rhea name). Followed for those pairs alone: see zwitterion_links.
TAUTOMER = "RO:0018036"
ZWITTERION = "CHEBI:27369"
CHEMICAL_PREFIXES = ("CHEBI:", "GENERIC:", "POLYMER:")
RELATION_LABELS = {
    "RO:0002211": "regulates",
    "RO:0002212": "negatively regulates",
    "RO:0002213": "positively regulates",
    "RO:0002315": "results in acquisition of features of",
    "RO:0002338": "has target start location",
    "RO:0002339": "has target end location",
    "RO:0002342": "results in transport across",
    "RO:0002348": "results in commitment to",
    "RO:0002565": "results in movement of",
    "RO:0004007": "has primary input or output",
    "RO:0004008": "has primary output",
    "RO:0004009": "has primary input",
    "RO:0012003": "acts on population of",
    "BFO:0000050": "part of",
    "BFO:0000066": "occurs in",
}


def curie(identifier: str) -> str:
    return identifier.removeprefix(OBO).replace("_", ":", 1) if identifier.startswith(OBO) else identifier


def schema_path() -> Path:
    packaged = Path(__file__).parent / "biology.yaml"
    return packaged if packaged.exists() else Path(__file__).resolve().parents[2] / "schema" / "biology.yaml"


def _annotations(element: dict) -> dict:
    values = {}
    for key, value in (element or {}).get("annotations", {}).items():
        values[key] = value.get("value") if isinstance(value, dict) else value
    return values


@lru_cache(maxsize=1)
def pattern_classes() -> dict[str, dict]:
    """Resolved pattern classes: genus, lineage and slots after inheritance and slot_usage."""
    schema = yaml.safe_load(schema_path().read_text())
    classes, slots = schema["classes"], schema.get("slots", {})

    def lineage(name):
        chain = []
        while name:
            chain.append(name)
            name = classes[name].get("is_a")
        return chain[::-1]

    result = {}
    for name in classes:
        chain = lineage(name)
        if ROOT not in chain:
            continue
        resolved, genus, source, glyph, wrapper = {}, None, "go_plus", None, None
        for ancestor in chain:
            cls = classes[ancestor]
            for slot in cls.get("slots", []):
                if slot not in resolved:
                    definition = slots.get(slot, {})
                    resolved[slot] = {
                        "range": definition.get("range", "string"),
                        "multivalued": bool(definition.get("multivalued")),
                        "required": bool(definition.get("required")),
                        "minimum_cardinality": definition.get("minimum_cardinality"),
                        "description": definition.get("description", ""),
                        **_annotations(definition),
                    }
            for slot, usage in (cls.get("slot_usage") or {}).items():
                for key in ("required", "multivalued", "minimum_cardinality", "description"):
                    if key in usage:
                        resolved[slot][key] = usage[key]
                resolved[slot].update(_annotations(usage))
            annotations = _annotations(cls)
            genus = annotations.get("genus", genus)
            source = annotations.get("source", source)
            glyph = annotations.get("glyph", glyph)
            wrapper = annotations.get("glyph_wrapper", wrapper)
        for spec in resolved.values():
            spec["filler_prefixes"] = str(spec.get("filler_prefixes", "")).split()
        cls = classes[name]
        result[name] = {
            "name": name,
            "title": cls.get("title", name),
            "description": " ".join(str(cls.get("description", "")).split()),
            "parent": cls.get("is_a") if cls.get("is_a") != ROOT else None,
            "abstract": bool(cls.get("abstract")),
            "genus": genus,
            "source": source,
            "lineage": [c for c in chain if c != ROOT],
            "slots": {k: v for k, v in resolved.items() if k not in BOOKKEEPING},
        }
        result[name]["glyph"] = class_glyph(glyph, wrapper, result[name]["slots"])
    return result


# Glyphs are composed from the schema: a class's `glyph` annotation names its frame and mark,
# the slot that names an entity gives the corner badge, and Regulation classes
# (`glyph_wrapper`) wrap the regulated term's own glyph with an SBGN influence arrow.
RANGE_BADGES = {"Chemical": "chemical", "CellType": "cell", "Reaction": "reaction", "GOTerm": "term"}
PREFIX_BADGES = {
    "CHEBI": "chemical",
    "GENERIC": "chemical",
    "POLYMER": "chemical",
    "CL": "cell",
    "PR": "protein",
}
COMPLEX = "GO:0032991"  # protein-containing complex
TERM_GLYPH = {"frame": "process", "mark": "term", "badge": "none", "wrap": []}


def class_glyph(glyph, wrapper, slots):
    if wrapper:
        return {**TERM_GLYPH, "wrap": [wrapper]}
    if not glyph:
        return None
    frame, mark = glyph.split()
    badge = "none"
    for spec in slots.values():
        found = RANGE_BADGES.get(spec.get("range")) or next(
            (PREFIX_BADGES[p] for p in spec["filler_prefixes"] if p in PREFIX_BADGES), None
        )
        if found:
            badge = found
            break
    return {"frame": frame, "mark": mark, "badge": badge, "wrap": []}


def record_glyph(row, direct, aspects, closure, seen=()):
    """One record's glyph: its class's frame and mark, a badge for what it actually names."""
    cls = pattern_classes()[row["pattern_type"]]
    glyph = dict(cls["glyph"] or TERM_GLYPH)
    if glyph["wrap"]:
        regulated = (row["slots"].get("regulated") or [{}])[0].get("id")
        inner = direct.get(regulated)
        if inner is not None and regulated not in seen:
            base = record_glyph(inner, direct, aspects, closure, (*seen, row["go_term_id"]))
        else:
            base = {
                **TERM_GLYPH,
                "frame": "function" if aspects.get(regulated) == "F" else "process",
            }
        return {**base, "wrap": [*base["wrap"], *glyph["wrap"]]}
    for slot, spec in cls["slots"].items():
        fillers = row["slots"].get(slot) or []
        if not fillers or not spec.get("filler_prefixes") and spec.get("range") not in RANGE_BADGES:
            continue
        filler = fillers[0]["id"]
        prefix = filler.split(":")[0]
        if prefix == "GO":
            # A complex is protein-like; any other GO class (a cell surface, a matrix) is a term.
            glyph["badge"] = "protein" if COMPLEX in closure.get(filler, ()) else "term"
        else:
            glyph["badge"] = PREFIX_BADGES.get(prefix, glyph["badge"])
        break
    return glyph


def classify(genera, restrictions, closure):
    """The best class for one axiom, the slots it fills, and the restrictions left over.

    ``closure`` maps a GO term to its is_a ancestors (including itself).
    """
    best = None
    for cls in pattern_classes().values():
        if cls["abstract"] or not cls["genus"] or cls["source"] != "go_plus":
            continue
        if not any(cls["genus"] in closure.get(genus, {genus}) for genus in genera):
            continue
        filled, used, ok = {}, set(), True
        for slot, spec in cls["slots"].items():
            relation = spec.get("relation")
            if not relation:
                continue
            matches = [
                i
                for i, (r, filler) in enumerate(restrictions)
                if r == relation
                and i not in used
                and (not spec["filler_prefixes"] or filler.split(":")[0] in spec["filler_prefixes"])
            ]
            minimum = spec.get("minimum_cardinality") or (1 if spec["required"] else 0)
            if len(matches) < minimum or (len(matches) > 1 and not spec["multivalued"]):
                ok = False
                break
            if matches:
                filled[slot] = [restrictions[i][1] for i in matches]
                used.update(matches)
        if not ok:
            continue
        score = (len(closure.get(cls["genus"], ())), len(used), len(cls["lineage"]))
        if best is None or score > best[0]:
            leftover = [restrictions[i] for i in range(len(restrictions)) if i not in used]
            best = (score, cls, filled, leftover)
    return best[1:] if best else None


def _schema(strings, lists=()):
    return pa.schema(
        [(k, pa.string()) for k in strings.split()] + [(k, pa.list_(pa.string())) for k in lists]
    )


PATTERN_SCHEMA = _schema(
    "id go_term_id label aspect pattern_type genus_id source_kind slots_json source_id source_sha256 search_text",
    (
        "pattern_lineage",
        "genus_ids",
        "chemical_ids",
        "chemical_form_ids",
        "chemical_closure",
        "cell_type_ids",
        "cell_type_closure",
        "go_filler_ids",
        "reaction_ids",
        "other_filler_ids",
        "nested_term_ids",
        "unmapped_relations",
    ),
)
CHEBI_SCHEMA = _schema("id label definition", ("parent_ids", "form_ids", "is_a_closure"))
COVERAGE_SCHEMA = pa.schema(
    [
        ("signature", pa.string()),
        ("genus_id", pa.string()),
        ("genus_label", pa.string()),
        ("relations", pa.list_(pa.string())),
        ("example_term_id", pa.string()),
        ("count", pa.int64()),
    ]
)


def zwitterion_links(tautomers, labels, zwitterions):
    """The tautomer pairs that are a neutral form and its own zwitterion, as (neutral, zwitterion).

    Most tautomers (keto and enol, imine and enamine) are different compounds to GO and
    Rhea, so they stay apart. One side of a pair must be a zwitterion: by its label or,
    when labels do not tell, by ChEBI's classification (``zwitterions``). A zwitterion
    linked to several neutral forms belongs to the one it is named after; if none has
    its name, the pairs are ambiguous and none is used.

    >>> labels = {"1": "L-alanine", "2": "L-alanine zwitterion", "3": "enamine", "4": "imine",
    ...           "5": "enamine zwitterion", "6": "4-aminobenzoic acid", "7": "4-ammoniobenzoate"}
    >>> pairs = [("1", "2"), ("3", "4"), ("3", "5"), ("4", "5"), ("6", "7")]
    >>> sorted(zwitterion_links(pairs, labels, zwitterions={"2", "5", "7"}))
    [('1', '2'), ('3', '5'), ('6', '7')]
    """
    neutral = defaultdict(set)
    for pair in tautomers:
        for sides in ([i for i in pair if "zwitterion" in labels[i]], [i for i in pair if i in zwitterions]):
            if len(sides) == 1:
                neutral[sides[0]].update(set(pair) - set(sides))
                break
    for zwitterion, forms in neutral.items():
        name = re.sub(r" (di|tri)?zwitterion(ic)?", "", labels[zwitterion]).casefold()
        named = {i for i in forms if labels[i].casefold() == name}
        for form in named or (forms if len(forms) == 1 else ()):
            yield form, zwitterion


def chebi_index(graphs):
    """ChEBI classes GO-plus imports: labels, is_a parents and forms of one chemical."""
    nodes, parents, links, tautomers = {}, defaultdict(set), defaultdict(set), set()
    for graph in graphs:
        for node in graph.get("nodes", []):
            identifier = curie(node["id"])
            if identifier.startswith("CHEBI:") and node.get("type") == "CLASS":
                meta = node.get("meta", {})
                if meta.get("deprecated"):
                    continue
                nodes[identifier] = {
                    "label": node.get("lbl", identifier),
                    "definition": meta.get("definition", {}).get("val", ""),
                }
        for edge in graph.get("edges", []):
            sub, obj = curie(edge["sub"]), curie(edge["obj"])
            if not (sub.startswith("CHEBI:") and obj.startswith("CHEBI:")):
                continue
            predicate = "is_a" if edge["pred"] == "is_a" else curie(edge["pred"])
            if predicate == "is_a":
                parents[sub].add(obj)
            elif predicate in CONJUGATE:
                links[sub].add(obj)
                links[obj].add(sub)
            elif predicate == TAUTOMER:
                tautomers.add((sub, obj))
    zwitterions, children = set(), defaultdict(set)
    for child, targets in parents.items():
        for parent in targets:
            children[parent].add(child)
    stack = [ZWITTERION]
    while stack:
        current = stack.pop()
        if current not in zwitterions:
            zwitterions.add(current)
            stack.extend(children[current])
    known = [pair for pair in sorted(tautomers) if all(i in nodes for i in pair)]
    for neutral, zwitterion in zwitterion_links(
        known, {i: nodes[i]["label"] for pair in known for i in pair}, zwitterions
    ):
        links[neutral].add(zwitterion)
        links[zwitterion].add(neutral)
    forms = {}
    for start in nodes:
        if start in forms:
            continue
        component, stack = set(), [start]
        while stack:
            current = stack.pop()
            if current in component:
                continue
            component.add(current)
            stack.extend(links.get(current, ()))
        frozen = frozenset(component)
        for member in component:
            forms[member] = frozen
    ancestors = {}

    def up(identifier):
        # is_a over form groups: every ancestor brings its conjugate forms, and their
        # parents count too, so switching between forms never changes the closure.
        if identifier in ancestors:
            return ancestors[identifier]
        ancestors[identifier] = frozenset()  # Breaks any accidental cycle.
        group = forms.get(identifier, frozenset({identifier}))
        result = set(group)
        for member in group:
            for parent in parents.get(member, ()):
                result |= up(parent)
        ancestors[identifier] = frozenset(result)
        return ancestors[identifier]

    rows = {}
    for identifier, node in nodes.items():
        family = forms.get(identifier, frozenset({identifier}))
        closure = set(up(identifier))
        rows[identifier] = {
            "id": identifier,
            "label": node["label"],
            "definition": node["definition"],
            "parent_ids": sorted(p for p in parents.get(identifier, ()) if p in nodes),
            "form_ids": sorted(family - {identifier}),
            "is_a_closure": sorted(closure | family),
        }
    return rows


def load_term_patterns(db, data, manifest, go_plus_graphs=None):
    """Classify GO-plus logical definitions and Rhea associations into term_patterns."""
    sources = [s for s in manifest.values() if s["kind"] == "go_plus_json"]
    source = sources[0] if sources else None
    terms = {
        identifier: (label, aspect, set(closure) | {identifier})
        for identifier, label, aspect, closure in db.execute(
            "SELECT id, label, aspect, is_a_closure FROM terms WHERE NOT obsolete"
        ).fetchall()
    }
    closure = {identifier: value[2] for identifier, value in terms.items()}
    labels = {identifier: value[0] for identifier, value in terms.items()}
    graphs = go_plus_graphs if go_plus_graphs is not None else []
    if source and go_plus_graphs is None:
        graphs = json.loads((data / source["path"]).read_text())["graphs"]
    for graph in graphs:
        for node in graph.get("nodes", []):
            identifier = curie(node["id"])
            if node.get("lbl"):
                labels.setdefault(identifier, node["lbl"])
    chebi = chebi_index(graphs)
    cells = {}
    if has_table(db, "cell_types"):
        cells = {
            identifier: set(ancestors)
            for identifier, ancestors in db.execute("SELECT id, is_a_closure FROM cell_types").fetchall()
        }
        labels.update(dict(db.execute("SELECT id, label FROM cell_types").fetchall()))
    if has_table(db, "chemicals"):
        labels.update(dict(db.execute("SELECT id, label FROM chemicals").fetchall()))

    def chemical_forms(identifier):
        row = chebi.get(identifier)
        return [identifier, *row["form_ids"]] if row else [identifier]

    def chemical_closure(identifier):
        row = chebi.get(identifier)
        return row["is_a_closure"] if row else [identifier]

    def labelled(ids):
        return [{"id": i, "label": labels.get(i, i)} for i in ids]

    def typed(row, ids):
        for identifier in ids:
            if identifier.startswith(CHEMICAL_PREFIXES):
                row["chemical_ids"].add(identifier)
            elif identifier.startswith("CL:"):
                row["cell_type_ids"].add(identifier)
            elif identifier.startswith("GO:"):
                row["go_filler_ids"].add(identifier)
            elif identifier.startswith("RHEA:"):
                row["reaction_ids"].add(identifier)
            else:
                row["other_filler_ids"].add(identifier)

    def blank(go, cls, kind, record_source):
        return {
            "go_term_id": go,
            "label": terms[go][0],
            "aspect": terms[go][1],
            "pattern_type": cls["name"],
            "pattern_lineage": cls["lineage"],
            "source_kind": kind,
            "source_id": record_source.get("id", ""),
            "source_sha256": record_source.get("sha256", ""),
            **{
                k: set()
                for k in (
                    "chemical_ids",
                    "cell_type_ids",
                    "go_filler_ids",
                    "reaction_ids",
                    "other_filler_ids",
                )
            },
            "nested_term_ids": [],
            "unmapped_relations": [],
        }

    rows, unmatched, matched = {}, Counter(), Counter()
    examples = {}
    for graph in graphs:
        for axiom in graph.get("logicalDefinitionAxioms", []):
            go = curie(axiom["definedClassId"])
            if go not in terms:
                continue
            genera = [curie(g) for g in axiom.get("genusIds", [])]
            restrictions = [
                (curie(r["propertyId"]), curie(r["fillerId"])) for r in axiom.get("restrictions", [])
            ]
            found = classify(genera, restrictions, closure)
            if not found:
                relations = sorted({r for r, _ in restrictions})
                key = (genera[0] if genera else "", tuple(relations))
                unmatched[key] += 1
                examples.setdefault(key, go)
                continue
            cls, filled, leftover = found
            matched[cls["name"]] += 1
            row = blank(go, cls, "logical_definition", source)
            row["id"] = go + "/pattern"
            row["genus_ids"] = genera or [cls["genus"]]
            row["genus_id"] = row["genus_ids"][0]
            for ids in filled.values():
                typed(row, ids)
            row["unmapped_relations"] = sorted({r for r, _ in leftover})
            row["slots"] = {
                "genus": labelled(row["genus_ids"]),
                **{slot: labelled(ids) for slot, ids in filled.items()},
            }
            row["unmapped"] = [
                {
                    "relation": r,
                    "relation_label": RELATION_LABELS.get(r, labels.get(r, r)),
                    **labelled([f])[0],
                }
                for r, f in leftover
            ]
            rows[row["id"]] = row
    # Regulation nests: the regulated term's own fillers are reachable from here too.
    direct = {row["go_term_id"]: row for row in rows.values()}
    for row in rows.values():
        if "Regulation" not in row["pattern_lineage"]:
            continue
        for regulated in row["slots"].get("regulated", []):
            inner = direct.get(regulated["id"])
            if inner is None:
                continue
            row["nested_term_ids"].append(regulated["id"])
            for key in ("chemical_ids", "cell_type_ids", "reaction_ids", "other_filler_ids"):
                row[key] |= inner[key]
    if has_table(db, "reaction_associations"):
        # Every GO-reaction assertion keeps its own source (Rhea's file or a repository rule).
        # Only is_a descendants of catalytic activity become catalytic activities.
        general, catalytic = pattern_classes()["ReactionActivity"], pattern_classes()["CatalyticActivity"]
        groups = defaultdict(list)
        for go, reaction, rhea, direction, predicate, source_id, checksum, rule in db.execute(
            """SELECT go_term_id, reaction_id, rhea_id, direction, predicate, source_id, source_sha256,
            coalesce(rule_id, '') FROM reaction_associations ORDER BY go_term_id, reaction_id, rhea_id, id"""
        ).fetchall():
            if go in terms:
                groups[(go, reaction)].append(
                    {
                        "rhea_id": rhea,
                        "direction": direction,
                        "predicate": predicate,
                        "source_id": source_id,
                        "source_sha256": checksum or "",
                        "rule_id": rule,
                    }
                )
        equations = dict(db.execute("SELECT id, label FROM reactions").fetchall())
        chemistry = dict(db.execute("SELECT id, chemical_ids FROM reactions").fetchall())
        for (go, reaction), assertions in sorted(groups.items()):
            cls = catalytic if catalytic["genus"] in closure[go] else general
            row = blank(
                go,
                cls,
                "reaction_association",
                {
                    "id": " + ".join(sorted({a["source_id"] for a in assertions})),
                    "sha256": " ".join(
                        sorted({a["source_sha256"] for a in assertions if a["source_sha256"]})
                    ),
                },
            )
            row["id"] = f"{go}/{'catalytic_activity' if cls is catalytic else 'reaction_activity'}/{reaction}"
            row["genus_ids"] = [cls["genus"]]
            row["genus_id"] = cls["genus"]
            row["reaction_ids"].add(reaction)
            typed(row, chemistry.get(reaction, []))
            directions = sorted({a["direction"] for a in assertions})
            row["slots"] = {
                "genus": labelled([cls["genus"]]),
                "reaction": [{"id": reaction, "label": equations.get(reaction, reaction)}],
                "direction": [{"id": d, "label": d.replace("_", " ")} for d in directions],
            }
            row["assertions"] = assertions
            row["unmapped"] = []
            rows[row["id"]] = row
            matched[cls["name"]] += 1
    aspects = {identifier: value[1] for identifier, value in terms.items()}
    glyphs = {row["id"]: record_glyph(row, direct, aspects, closure) for row in rows.values()}
    fillers = set()
    for row in rows.values():
        fillers |= {c for c in row["chemical_ids"] if c.startswith("CHEBI:")}
        row["chemical_form_ids"] = sorted({f for c in row["chemical_ids"] for f in chemical_forms(c)})
        row["chemical_closure"] = sorted(
            {a for c in row["chemical_ids"] for f in chemical_forms(c) for a in chemical_closure(f)}
        )
        row["cell_type_closure"] = sorted({a for c in row["cell_type_ids"] for a in cells.get(c, {c})})
        for key in ("chemical_ids", "cell_type_ids", "go_filler_ids", "reaction_ids", "other_filler_ids"):
            row[key] = sorted(row[key])
        row["slots_json"] = json.dumps(
            {
                "slots": row.pop("slots"),
                "unmapped": row.pop("unmapped"),
                "assertions": row.pop("assertions", []),
                "glyph": glyphs[row["id"]],
            },
            sort_keys=True,
        )
        title = pattern_classes()[row["pattern_type"]]["title"]
        named = [
            *row["chemical_ids"],
            *row["cell_type_ids"],
            *row["go_filler_ids"],
            *row["reaction_ids"],
            *row["other_filler_ids"],
        ]
        row["search_text"] = " ".join(
            [row["go_term_id"], row["label"], title, *named, *(labels.get(i, "") for i in named)]
        )
    added = add_filler_chemicals(db, fillers, chebi, source)
    ordered = sorted(rows.values(), key=lambda r: r["id"])
    coverage = [
        {
            "signature": genus + " " + " ".join(relations),
            "genus_id": genus,
            "genus_label": labels.get(genus, genus),
            "relations": list(relations),
            "example_term_id": examples[(genus, relations)],
            "count": count,
        }
        for (genus, relations), count in unmatched.most_common()
    ]
    for name, table_rows, arrow_schema in (
        ("term_patterns", ordered, PATTERN_SCHEMA),
        ("chebi_classes", list(chebi.values()), CHEBI_SCHEMA),
        ("term_pattern_coverage", coverage, COVERAGE_SCHEMA),
    ):
        db.register("pattern_batch", pa.Table.from_pylist(table_rows, schema=arrow_schema))
        db.execute(f'CREATE TABLE "{name}" AS SELECT * FROM pattern_batch')
        db.unregister("pattern_batch")
    db.execute("ALTER TABLE term_patterns ADD PRIMARY KEY (id)")
    db.execute("ALTER TABLE chebi_classes ADD PRIMARY KEY (id)")
    db.execute("CREATE INDEX term_patterns_term ON term_patterns(go_term_id)")
    add_term_facets(db)
    axioms = sum(n for name, n in matched.items() if pattern_classes()[name]["source"] == "go_plus")
    axioms += sum(unmatched.values())
    return {
        "term_patterns": len(ordered),
        "by_class": dict(sorted(matched.items())),
        "logical_definitions": axioms,
        "unmatched_logical_definitions": sum(unmatched.values()),
        "unmatched_signatures": coverage[:25],
        "chebi_classes": len(chebi),
        "filler_chemicals_added": added,
    }


def pattern_hierarchy():
    """The pattern classes as a tree facet over pattern_lineage (class and its ancestors)."""
    return {
        "field": "pattern_lineage",
        "label": "Pattern class",
        "nodes": {
            name: {"label": cls["title"], "parents": [cls["parent"]] if cls["parent"] else []}
            for name, cls in pattern_classes().items()
            if cls["name"] != ROOT
        },
        "description": "Pattern classes from the biological schema. Selecting a class includes its subclasses.",
        "source": "schema/biology.yaml pattern classes",
        "source_url": f"{REPOSITORY}/blob/{BRANCH}/schema/biology.yaml",
        "predicates": ["is_a"],
    }


TERM_FACETS = {
    # GO term field: the term_patterns list it gathers (exact forms, or with subtypes).
    "pattern_lineage": "pattern_lineage",
    "pattern_chemical_ids": "chemical_form_ids",
    "pattern_chemical_closure": "chemical_closure",
    "pattern_cell_type_ids": "cell_type_ids",
    "pattern_cell_type_closure": "cell_type_closure",
}


def add_term_facets(db):
    """GO term records carry their patterns, so the GO terms search tab can facet by them."""
    # A list DEFAULT on a large table trips a DuckDB internal error (1.4), so add the
    # columns bare, fill them, then set the rest to empty lists.
    for column in TERM_FACETS:
        db.execute(f"ALTER TABLE terms ADD COLUMN {column} VARCHAR[]")
    db.execute("ALTER TABLE terms ADD COLUMN has_reaction_activity BOOLEAN DEFAULT false")
    gathered = ", ".join(
        f"list_sort(list_distinct(flatten(list({source})))) AS {column}"
        for column, source in TERM_FACETS.items()
    )
    assigned = ", ".join(f"{column} = p.{column}" for column in TERM_FACETS)
    db.execute(
        f"""UPDATE terms SET {assigned}, has_reaction_activity = p.has_reaction_activity
        FROM (SELECT go_term_id, {gathered},
              bool_or(source_kind = 'reaction_association') AS has_reaction_activity
              FROM term_patterns GROUP BY go_term_id) p
        WHERE terms.id = p.go_term_id"""
    )
    empty = ", ".join(f"{column} = coalesce({column}, []::VARCHAR[])" for column in TERM_FACETS)
    db.execute(f"UPDATE terms SET {empty}")


def add_filler_chemicals(db, fillers, chebi, source):
    """Chemicals a GO definition names become chemical records, so their pages exist."""
    if not has_table(db, "chemicals") or not source:
        return 0
    present = {row[0] for row in db.execute("SELECT id FROM chemicals").fetchall()}
    columns = db.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name='chemicals' ORDER BY ordinal_position"
    ).fetchall()
    rows = []
    for identifier in sorted(fillers - present):
        node = chebi.get(identifier)
        if node is None:
            continue
        values = {
            "id": identifier,
            "label": node["label"],
            "source_uri": OBO + identifier.replace(":", "_"),
            "source_id": source["id"],
            "source_sha256": source["sha256"],
            "search_text": identifier + " " + node["label"],
        }
        rows.append(
            [
                values.get(name, [] if kind.endswith("[]") else False if kind == "BOOLEAN" else "")
                for name, kind in columns
            ]
        )
    if rows:
        placeholders = ", ".join("?" for _ in columns)
        db.executemany(f"INSERT INTO chemicals VALUES ({placeholders})", rows)
    return len(rows)


# --- Read models --------------------------------------------------------------------------


def _parsed(row):
    document = json.loads(row.pop("slots_json"))
    cls = pattern_classes().get(row["pattern_type"], {})
    row.update(
        slots=document["slots"],
        unmapped=document["unmapped"],
        glyph=document.get("glyph"),
        assertions=document.get("assertions", []),
        title=cls.get("title", row["pattern_type"]),
        lineage_titles=[pattern_classes()[name]["title"] for name in row.get("pattern_lineage", [])],
        description=cls.get("description", ""),
        slot_specs={
            name: {
                "description": " ".join(str(spec.get("description", "")).split()),
                "relation": spec.get("relation", ""),
                "relation_label": RELATION_LABELS.get(spec.get("relation", ""), spec.get("phrase", "")),
            }
            for name, spec in cls.get("slots", {}).items()
        },
    )
    return row


def term_definition(db, go_term_id, nested=True):
    """A term's own patterns, with one level of nesting for regulated terms."""
    if not has_table(db, "term_patterns"):
        return []
    rows = [
        _parsed(row)
        for row in db.execute(
            """SELECT id, go_term_id, label, pattern_type, pattern_lineage, genus_id, genus_ids, source_kind,
            slots_json, unmapped_relations, nested_term_ids, source_id, source_sha256
            FROM term_patterns WHERE go_term_id=? ORDER BY source_kind, id""",
            [go_term_id],
        )
        .to_arrow_table()
        .to_pylist()
    ]
    if nested:
        for row in rows:
            row["nested"] = [
                inner
                for regulated in row["nested_term_ids"]
                for inner in term_definition(db, regulated, nested=False)
                if inner["source_kind"] == "logical_definition"
            ]
    return rows


def pattern_catalog(db):
    """The class hierarchy with this build's counts and unmatched definitions."""
    counts = {}
    coverage, unmatched_total = [], 0
    if has_table(db, "term_patterns"):
        counts = dict(db.execute("SELECT pattern_type, count(*) FROM term_patterns GROUP BY 1").fetchall())
    if has_table(db, "term_pattern_coverage"):
        coverage = (
            db.execute("SELECT * FROM term_pattern_coverage ORDER BY count DESC LIMIT 50")
            .to_arrow_table()
            .to_pylist()
        )
        unmatched_total = db.execute("SELECT coalesce(sum(count), 0) FROM term_pattern_coverage").fetchone()[
            0
        ]
    classes = []
    for cls in pattern_classes().values():
        classes.append(
            {
                **{
                    k: cls[k]
                    for k in (
                        "name",
                        "title",
                        "description",
                        "parent",
                        "abstract",
                        "genus",
                        "source",
                        "lineage",
                    )
                },
                "slots": {
                    name: {
                        k: spec.get(k)
                        for k in (
                            "range",
                            "multivalued",
                            "required",
                            "minimum_cardinality",
                            "relation",
                            "filler_prefixes",
                        )
                    }
                    | {
                        "relation_label": RELATION_LABELS.get(
                            spec.get("relation", ""), spec.get("phrase", "")
                        )
                    }
                    for name, spec in cls["slots"].items()
                },
                "glyph": cls["glyph"],
                "count": counts.get(cls["name"], 0),
            }
        )
    return {
        "classes": classes,
        "total": sum(counts.values()),
        "unmatched": coverage,
        "unmatched_total": unmatched_total,
    }
