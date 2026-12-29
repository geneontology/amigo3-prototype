"""Term patterns: LinkML classes drive classification of GO-plus logical definitions."""

import duckdb
from fastapi.testclient import TestClient

from amigo3.api import create_app
from amigo3.patterns import chebi_index, classify, pattern_classes
from amigo3.reactions import reaction_neighbors

OBO = "http://purl.obolibrary.org/obo/"
# A GO is_a closure (each term includes itself), enough for the genera used below.
CLOSURE = {
    "GO:0008150": {"GO:0008150"},
    "GO:0009058": {"GO:0009058", "GO:0008152", "GO:0008150"},
    "GO:0043094": {"GO:0043094", "GO:0009058", "GO:0008152", "GO:0008150"},
    "GO:0008152": {"GO:0008152", "GO:0008150"},
    "GO:0006810": {"GO:0006810", "GO:0008150"},
    "GO:0055085": {"GO:0055085", "GO:0006810", "GO:0008150"},
    "GO:0003674": {"GO:0003674"},
    "GO:0005215": {"GO:0005215", "GO:0003674"},
    "GO:0022857": {"GO:0022857", "GO:0005215", "GO:0003674"},
    "GO:0015293": {"GO:0015293", "GO:0022857", "GO:0005215", "GO:0003674"},
    "GO:0065007": {"GO:0065007", "GO:0008150"},
    "GO:0048856": {"GO:0048856", "GO:0008150"},
}


def test_classes_resolve_inheritance_and_slot_usage():
    classes = pattern_classes()
    assert classes["Biosynthesis"]["genus"] == "GO:0009058"
    assert classes["Biosynthesis"]["lineage"] == ["ChemicalTransformation", "Biosynthesis"]
    chemical = classes["Biosynthesis"]["slots"]["chemical"]
    assert chemical["relation"] == "RO:0004008" and chemical["required"]
    assert classes["Catabolism"]["slots"]["chemical"]["relation"] == "RO:0004009"
    # Symporters inherit transporter slots; slot_usage tightens cardinality.
    symporter = classes["SymporterActivity"]
    assert symporter["lineage"][0] == "TransporterActivity"
    assert (
        symporter["slots"]["cargo"]["multivalued"] and symporter["slots"]["cargo"]["minimum_cardinality"] == 2
    )
    assert not symporter["slots"]["start_location"]["required"]
    assert classes["PositiveRegulation"]["slots"]["regulated"]["relation"] == "RO:0002213"
    assert classes["Regulation"]["slots"]["regulated"]["relation"] == "RO:0002211"
    assert classes["CatalyticActivity"]["source"] == "rhea_go"
    assert classes["ChemicalTransformation"]["abstract"]
    assert "genus" not in classes["Transport"]["slots"]


def test_every_concrete_class_has_a_glyph_from_the_schema():
    classes = pattern_classes()
    for cls in classes.values():
        if cls["name"] == "TermPattern":
            continue
        assert cls["glyph"], cls["name"]
    assert classes["SymporterActivity"]["glyph"] == {
        "frame": "function",
        "mark": "symport",
        "badge": "chemical",
        "wrap": [],
    }
    assert classes["CellularResponseToChemical"]["glyph"]["mark"] == "response"  # Inherited.
    assert classes["CatalyticActivity"]["glyph"]["badge"] == "reaction"  # From the slot's range.
    assert classes["NegativeRegulation"]["glyph"]["wrap"] == ["negative"]


def name(result):
    return result[0]["name"] if result else None


def test_most_specific_class_and_leftover_restrictions():
    biosynthesis = classify(["GO:0009058"], [("RO:0004008", "CHEBI:15846")], CLOSURE)
    assert name(biosynthesis) == "Biosynthesis" and biosynthesis[1] == {"chemical": ["CHEBI:15846"]}
    # A descendant genus (salvage is_a biosynthesis) still matches the class.
    assert name(classify(["GO:0043094"], [("RO:0004008", "CHEBI:1")], CLOSURE)) == "Biosynthesis"
    # The deeper genus wins: transmembrane transport over transport.
    restrictions = [
        ("RO:0004009", "CHEBI:17234"),
        ("RO:0002342", "GO:0005886"),
        ("BFO:0000066", "GO:0005737"),
    ]
    cls, filled, leftover = classify(["GO:0055085"], restrictions, CLOSURE)
    assert cls["name"] == "TransmembraneTransport"
    assert filled == {"cargo": ["CHEBI:17234"], "membrane": ["GO:0005886"]}
    assert leftover == [("BFO:0000066", "GO:0005737")]
    # Optional slots: transport with no locations is the same class.
    assert name(classify(["GO:0006810"], [("RO:0004009", "CHEBI:1")], CLOSURE)) == "Transport"
    # Two cargoes fill a multivalued slot; a symporter needs both.
    two = [("RO:0004009", "CHEBI:29101"), ("RO:0004009", "CHEBI:4167")]
    assert name(classify(["GO:0015293"], two, CLOSURE)) == "SymporterActivity"
    assert name(classify(["GO:0015293"], two[:1], CLOSURE)) == "TransmembraneTransporterActivity"
    # A single-valued slot rejects two fillers rather than dropping one.
    assert classify(["GO:0009058"], [("RO:0004008", "CHEBI:1"), ("RO:0004008", "CHEBI:2")], CLOSURE) is None
    # Same genus, different relation: the relation picks the subclass.
    assert name(classify(["GO:0065007"], [("RO:0002213", "GO:0030217")], CLOSURE)) == "PositiveRegulation"
    assert name(classify(["GO:0065007"], [("RO:0002211", "GO:0030217")], CLOSURE)) == "Regulation"
    # Filler prefixes are part of the slot: a protein is not a chemical product.
    assert classify(["GO:0009058"], [("RO:0004008", "PR:000000001")], CLOSURE) is None
    assert classify(["GO:0048856"], [("RO:0002296", "UBERON:0001434")], CLOSURE) is None


def test_chebi_forms_join_conjugates_and_close_over_is_a():
    graphs = [
        {
            "nodes": [
                {"id": OBO + i, "lbl": label, "type": "CLASS"}
                for i, label in (("CHEBI_1", "parent"), ("CHEBI_2", "acid"), ("CHEBI_3", "base"))
            ],
            "edges": [
                {"sub": OBO + "CHEBI_2", "pred": "is_a", "obj": OBO + "CHEBI_1"},
                {"sub": OBO + "CHEBI_3", "pred": OBO + "RO_0018033", "obj": OBO + "CHEBI_2"},
            ],
        }
    ]
    # The parent class has its own conjugate (CHEBI:4); closures must reach it from either form.
    graphs[0]["nodes"].append({"id": OBO + "CHEBI_4", "lbl": "parent cation", "type": "CLASS"})
    graphs[0]["edges"].append({"sub": OBO + "CHEBI_1", "pred": OBO + "RO_0018033", "obj": OBO + "CHEBI_4"})
    rows = chebi_index(graphs)
    assert rows["CHEBI:3"]["form_ids"] == ["CHEBI:2"] and rows["CHEBI:2"]["form_ids"] == ["CHEBI:3"]
    assert set(rows["CHEBI:2"]["is_a_closure"]) == set(rows["CHEBI:3"]["is_a_closure"])
    assert "CHEBI:4" in rows["CHEBI:3"]["is_a_closure"]
    # The base is not itself is_a parent, but its acid form is.
    assert rows["CHEBI:3"]["parent_ids"] == []
    assert set(rows["CHEBI:3"]["is_a_closure"]) == {"CHEBI:1", "CHEBI:2", "CHEBI:3", "CHEBI:4"}


def test_chebi_tautomers_join_a_neutral_form_and_its_own_zwitterion_only():
    """Labels and links as in ChEBI: most neutral amino acids reach their zwitterion only by RO:0018036."""
    labels = {
        "33709": "amino acid",
        "15428": "glycine",
        "57305": "glycine zwitterion",
        "32508": "glycinate",
        # Classified, but not labelled, as a zwitterion.
        "17549": "5-aminolevulinic acid",
        "356416": "5-ammoniolevulinate",
        "27369": "zwitterion",
        # An enamine and an imine, each linked to both zwitterions.
        "48305": "2-aminobut-2-enoic acid",
        "48306": "2-aminobut-2-enoic acid zwitterion",
        "76872": "2-iminobutanoic acid",
        "76545": "2-iminobutanoic acid zwitterion",
        # The same with no zwitterion named after a neutral form.
        "17123": "2-aminoacrylic acid",
        "76608": "2-iminopropionic acid",
        "44400": "2-iminiopropionate",
        # Lactam and lactim.
        "17568": "uracil",
        "43254": "(4S)-4-hydroxy-3,4-dihydropyrimidin-2(1H)-one",
    }
    is_a = [("15428", "33709"), ("356416", "27369"), ("44400", "27369")]
    tautomers = [
        ("15428", "57305"),
        ("57305", "15428"),
        ("356416", "17549"),
        ("48305", "48306"),
        ("48305", "76545"),
        ("76872", "48306"),
        ("76872", "76545"),
        ("17123", "44400"),
        ("76608", "44400"),
        ("17568", "43254"),
    ]
    edges = [(a, "is_a", b) for a, b in is_a] + [(a, OBO + "RO_0018036", b) for a, b in tautomers]
    edges.append(("32508", OBO + "RO_0018033", "15428"))
    rows = chebi_index(
        [
            {
                "nodes": [
                    {"id": OBO + "CHEBI_" + i, "lbl": label, "type": "CLASS"} for i, label in labels.items()
                ],
                "edges": [
                    {"sub": OBO + "CHEBI_" + a, "pred": pred, "obj": OBO + "CHEBI_" + b}
                    for a, pred, b in edges
                ],
            }
        ]
    )
    forms = {i: {f.removeprefix("CHEBI:") for f in rows["CHEBI:" + i]["form_ids"]} for i in labels}
    # Conjugates and the zwitterion are one group, so the zwitterion reaches "amino acid".
    assert forms["57305"] == {"15428", "32508"} and forms["32508"] == {"15428", "57305"}
    assert "CHEBI:33709" in rows["CHEBI:57305"]["is_a_closure"]
    assert forms["17549"] == {"356416"}
    assert forms["48305"] == {"48306"} and forms["76872"] == {"76545"}
    assert not any(forms[i] for i in ("17123", "76608", "44400", "17568", "43254"))


def test_term_definitions_and_entity_pages(pattern_data):
    with TestClient(create_app(pattern_data, "duckdb")) as client:
        definition = client.get("/api/terms/GO:0030217").json()["definition"]
        assert [d["pattern_type"] for d in definition] == ["CellDifferentiation"]
        assert definition[0]["slots"]["cell_type"] == [{"id": "CL:0000084", "label": "T cell"}]
        assert definition[0]["slot_specs"]["cell_type"]["relation_label"].startswith("results in acquisition")
        nested = client.get("/api/terms/GO:0045582").json()["definition"][0]
        assert nested["pattern_type"] == "PositiveRegulation"
        assert nested["nested"][0]["pattern_type"] == "CellDifferentiation"
        assert nested["lineage_titles"] == ["Regulation", "Positive regulation"]
        assert definition[0]["glyph"] == {
            "frame": "process",
            "mark": "differentiation",
            "badge": "cell",
            "wrap": [],
        }
        # A regulation wraps the regulated term's own glyph.
        assert nested["glyph"] == {**definition[0]["glyph"], "wrap": ["positive"]}
        # A term without its own axiom shows no pattern, even under a defined parent.
        assert client.get("/api/terms/GO:0030154").json()["definition"] == []
        # A reaction association is a catalytic activity only under catalytic activity (is_a);
        # this fixture's kinase is not, so it is a general reaction activity.
        kinase = client.get("/api/terms/GO:0016301").json()["definition"]
        assert {d["pattern_type"] for d in kinase} == {"ReactionActivity"}
        assert kinase[0]["slots"]["reaction"][0]["id"] == "RHEA:23260"
        assert kinase[0]["slots"]["genus"][0]["id"] == "GO:0003674"
        assert kinase[0]["slot_specs"]["reaction"]["relation_label"] == "is associated with"
        assert kinase[0]["glyph"]["mark"] == "reaction"
        # Each assertion keeps its own Rhea ID, direction and source.
        assert {(a["rhea_id"], a["direction"], a["source_id"]) for a in kinase[0]["assertions"]} == {
            ("RHEA:23260", "unspecified", "rhea_go"),
            ("RHEA:23261", "left_to_right", "rhea_go"),
        }
        assert all(a["source_sha256"] for a in kinase[0]["assertions"])
        catalytic = client.get("/api/terms/GO:0099001").json()["definition"]
        assert [d["pattern_type"] for d in catalytic] == ["CatalyticActivity"]
        assert catalytic[0]["id"] == "GO:0099001/catalytic_activity/RHEA:23260"
        assert catalytic[0]["slot_specs"]["reaction"]["relation_label"] == "catalyzes"
        # Every asserted genus is kept and shown.
        channel = client.get("/api/terms/GO:0008519").json()["definition"][0]
        assert channel["pattern_type"] == "TransmembraneTransporterActivity"
        assert [g["id"] for g in channel["slots"]["genus"]] == ["GO:0015267", "GO:0022857"]
        assert channel["genus_ids"] == ["GO:0015267", "GO:0022857"]
        # Binding a GO class that is not a complex gets the GO-term badge, not a protein badge.
        surface = client.get("/api/terms/GO:0046812").json()["definition"][0]
        assert surface["pattern_type"] == "Binding" and surface["glyph"]["badge"] == "term"

        # GO names NAD(+); Rhea's participant is its conjugate base NAD(1-). Both pages see it.
        rhea_nad = client.get("/api/chemicals/CHEBI:57540").json()
        assert rhea_nad["patterns"]["exact"]["total"] == 4  # Biosynthesis + three reaction activities.
        assert rhea_nad["chebi"]["forms"] == [{"id": "CHEBI:15846", "label": "NAD(+)"}]
        go_nad = client.get("/api/chemicals/CHEBI:15846").json()
        assert go_nad["record"]["source_id"] == "go_plus"  # Added as a filler chemical.
        assert go_nad["chebi"]["parents"] == [{"id": "CHEBI:13389", "label": "NAD"}]
        # A ChEBI class only GO-plus knows has a page; subtypes reach the NAD biosynthesis term.
        parent = client.get("/api/chemicals/CHEBI:13389").json()
        assert parent["record"]["label"] == "NAD" and parent["reactions"]["total"] == 0
        # NAD's subtypes reach NAD(+) biosynthesis, the reaction activities and the channel.
        assert parent["patterns"]["exact"]["total"] == 1  # The channel names NAD itself.
        assert parent["patterns"]["subtypes"]["total"] == 5
        assert client.get("/api/chemicals/CHEBI:0000000").status_code == 404
        # GO names the zwitterion of L-alanine. The neutral form and its parent reach the term too.
        for identifier, exact, subtypes in (
            ("CHEBI:57972", 1, 1),
            ("CHEBI:16977", 1, 1),
            ("CHEBI:16449", 0, 1),
        ):
            found = client.get("/api/chemicals/" + identifier).json()["patterns"]
            assert (found["exact"]["total"], found["subtypes"]["total"]) == (exact, subtypes), identifier

        cell = client.get("/api/cell_types/CL:0000084").json()["patterns"]
        assert cell["exact"]["total"] == 2  # The differentiation and its positive regulation.
        assert cell["subtypes"]["total"] == 3
        for group in cell.values():
            query = client.post(
                "/api/query",
                json={
                    "collection": "term_patterns",
                    "filters": [{"id": "entity", "field": group["field"], "values": [group["value"]]}],
                    "facets": {"lineage": {"field": "pattern_lineage"}},
                },
            ).json()
            assert query["total"] == group["total"]
        assert {b["value"] for b in query["facets"]["lineage"]["buckets"]} >= {
            "Regulation",
            "CellTypeProcess",
        }

        catalog = client.get("/api/patterns").json()
        classes = {c["name"]: c for c in catalog["classes"]}
        assert classes["Biosynthesis"]["count"] == 2
        assert classes["Biosynthesis"]["glyph"]["mark"] == "biosynthesis"
        assert classes["Biosynthesis"]["slots"]["chemical"]["relation_label"] == "has primary output"
        assert catalog["unmatched"][0]["genus_id"] == "GO:0048856"
        assert classes["CatalyticActivity"]["parent"] == "ReactionActivity"
        assert catalog["unmatched_total"] == 1


def neighbor_db():
    db = duckdb.connect()
    db.execute("CREATE TABLE terms (id VARCHAR, label VARCHAR)")
    db.execute("INSERT INTO terms VALUES ('GO:1', 'first activity'), ('GO:2', 'second activity')")
    db.execute(
        """CREATE TABLE reactions (id VARCHAR, label VARCHAR, alt_ids VARCHAR[], go_term_ids VARCHAR[],
        has_go_term BOOLEAN, is_transport BOOLEAN)"""
    )
    db.execute("CREATE TABLE chemicals (id VARCHAR, label VARCHAR)")
    db.execute(
        "CREATE TABLE reaction_participants (reaction_id VARCHAR, side VARCHAR, position INT, chemical_id VARCHAR)"
    )
    chemicals = {"CHEBI:A": "glutamate", "CHEBI:B": "oxoglutarate", "CHEBI:30616": "ATP", "CHEBI:C": "other"}
    db.executemany("INSERT INTO chemicals VALUES (?, ?)", list(chemicals.items()))
    reactions = {
        # The reaction of interest: glutamate + ATP = oxoglutarate.
        "RHEA:1": ([("left", "CHEBI:A"), ("left", "CHEBI:30616"), ("right", "CHEBI:B")], ["GO:1"]),
        # Produces glutamate (opposite side) and uses oxoglutarate: two shared chemicals.
        "RHEA:2": ([("left", "CHEBI:B"), ("right", "CHEBI:A")], ["GO:2"]),
        # Also consumes glutamate (same side), no GO term.
        "RHEA:3": ([("left", "CHEBI:A"), ("right", "CHEBI:C")], []),
        # Shares only ATP, a curated currency chemical.
        "RHEA:4": ([("left", "CHEBI:30616"), ("right", "CHEBI:C")], []),
    }
    for identifier, (members, terms) in reactions.items():
        db.execute(
            "INSERT INTO reactions VALUES (?, ?, [], ?, ?, false)",
            [identifier, identifier, terms, bool(terms)],
        )
        for position, (side, chemical) in enumerate(members, 1):
            db.execute(
                "INSERT INTO reaction_participants VALUES (?, ?, ?, ?)",
                [identifier, side, position, chemical],
            )
    return db


def test_neighbors_hop_over_non_currency_chemicals():
    db = neighbor_db()
    result = reaction_neighbors(db, "RHEA:1")
    assert [n["id"] for n in result["ranked"]] == ["RHEA:2", "RHEA:3"]  # Two shared chemicals rank first.
    assert result["total"] == 2 and result["with_go_term"] == 1
    relations = {s["chemical_id"]: s["relation"] for s in result["ranked"][0]["shared"]}
    assert relations == {"CHEBI:A": "opposite", "CHEBI:B": "opposite"}
    assert result["ranked"][1]["shared"][0]["relation"] == "same"
    assert result["ranked"][0]["go_terms"] == [{"id": "GO:2", "label": "second activity"}]
    [atp] = result["currency"]
    assert atp["id"] == "CHEBI:30616" and atp["reasons"] == ["curated"] and not atp["included"]
    glutamate = next(g for g in result["groups"] if g["chemical"]["id"] == "CHEBI:A")
    assert glutamate["total"] == 2
    # Switching currency on adds the reactions it links.
    included = reaction_neighbors(db, "RHEA:1", include=["CHEBI:30616"])
    assert "RHEA:4" in {n["id"] for n in included["ranked"]} and included["currency"][0]["included"]
    assert [n["id"] for n in reaction_neighbors(db, "RHEA:1", only_go=True)["ranked"]] == ["RHEA:2"]
    assert reaction_neighbors(db, "RHEA:999") is None


def test_reaction_page_reaches_term_features(pattern_data):
    with TestClient(create_app(pattern_data, "duckdb")) as client:
        reaction = client.get("/api/reactions/RHEA:23260").json()
        assert reaction["neighbors"]["reaction_id"] == "RHEA:23260"
        terms = [a["go_term"]["id"] for a in reaction["annotations"]]
        assert terms == sorted(reaction["record"]["go_term_ids"])
        kinase = next(a for a in reaction["annotations"] if a["go_term"]["id"] == "GO:0016301")
        assert kinase["annotation_count"] >= 1 and kinase["genes"]
        assert kinase["directions"] == ["left_to_right", "unspecified"]
        classification = next(c for c in reaction["classification"] if c["go_term"]["id"] == "GO:0016301")
        assert classification["ancestors"][0]["id"] == "GO:0003674"
        neighbors = client.get("/api/reaction-neighbors/RHEA:23261?only_go=true").json()
        assert neighbors["reaction_id"] == "RHEA:23260" and neighbors["only_go"]
        assert client.get("/api/reaction-neighbors/RHEA:1").status_code == 404


def test_search_tabs_group_entities_and_go_terms_carry_patterns(pattern_data):
    with TestClient(create_app(pattern_data, "duckdb")) as client:
        collections = client.get("/api/collections").json()["collections"]
        for name in ("term_patterns", "differentiations", "reaction_participants"):
            assert collections[name]["hidden"], name  # Queryable, but not a tab.
        for name in ("reactions", "chemicals", "cell_types"):
            assert collections[name]["tab_group"] == "Reactions, chemicals & cell types"
            assert not collections[name]["hidden"]
        terms = collections["terms"]
        assert "pattern_lineage" in terms["facets"] and "has_reaction_activity" in terms["facets"]
        tree = terms["hierarchies"]["pattern_lineage"]["nodes"]
        assert tree["CatalyticActivity"] == {"label": "Catalytic activity", "parents": ["ReactionActivity"]}

        def terms_where(field, value):
            query = {"collection": "terms", "filters": [{"id": "f", "field": field, "values": [value]}]}
            return sorted(hit["id"] for hit in client.post("/api/query", json=query).json()["hits"])

        # The same terms the cell type page lists, one row per term.
        assert terms_where("pattern_cell_type_ids", "CL:0000084") == ["GO:0030217", "GO:0045582"]
        assert terms_where("pattern_cell_type_closure", "CL:0000084") == [
            "GO:0030217",
            "GO:0043367",
            "GO:0045582",
        ]
        assert "GO:0009435" in terms_where("pattern_chemical_ids", "CHEBI:57540")  # Via the conjugate form.
        assert terms_where("pattern_lineage", "Regulation") == ["GO:0045582"]
        assert "GO:0016301" in terms_where("has_reaction_activity", True)
