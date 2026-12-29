# GO term patterns

Many GO terms are defined by what they are about: a chemical made or broken down, a cell
type that differentiates, a cargo carried across a membrane, another process regulated.
GO writes these definitions as OWL logical definitions (genus plus differentia) in
GO-plus, and generates many of them from DOSDP design patterns. AmiGO 3 reads those
definitions and assigns each one to a **pattern class**. The classes form a LinkML
hierarchy in [the biological schema](../schema/biology.yaml), loosely modelled on GO's
DOSDP patterns.

The classes are what links a GO term's page to pages about other kinds of entity:

* A **term page** shows its own definition as a sentence ("biosynthetic process that
  *has primary output* NAD(+)") rather than a separate tab for each kind of definition.
* A **chemical or cell type page** lists every GO term whose definition names it, grouped
  by pattern class, either exactly or including subtypes.
* **Reaction activities**, functions associated with Rhea reactions, are one more pattern
  class; under catalytic activity (is_a) they are **Catalytic activities**.
  Rhea is the equivalent resource whose reactions get the term-page treatment (see
  [Reactions](reactions.md#term-features-on-reaction-pages)).

## Screenshots

These come from a build with real GO-basic and GO-plus (July 2026), Cell Ontology, Rhea
(November 2026), PANTHER, human, fission yeast and *E. coli* annotations, and the GO-CAMs,
modules and reviews of an ai-gene-review checkout. `just demo /path/to/ai-gene-review`
rebuilds it from [config/demo.yaml](../config/demo.yaml).

A term's own definition leads its Overview, as a sentence in the relations' own words.

![D-glucose transmembrane transport's definition card](images/term-definition.png)

Regulation nests: "positive regulation of CD4-positive, alpha-beta T cell
differentiation" positively regulates a term that has its own pattern, so both
are shown. Nesting is how one Regulation class covers every regulated process; DOSDP
would need a separate pattern for each combination.

![Positive regulation with its nested cell differentiation](images/pattern-regulation.png)

A symporter is a transporter activity with two cargoes in one multivalued slot. Its
Rhea transport reactions are mapped to it too. They appear as *reaction activity* cards,
not catalytic ones, because a symporter is not under catalytic activity in GO.

![Symporter activity with two cargoes, and its Rhea reaction activities](images/pattern-symporter.png)

On D-glucose's page, the **GO terms** tab lists the 86 terms whose definitions name it.
Chips filter by pattern class, with subclasses nested under their parents. *Including
subtypes* adds terms about more specific chemicals (103).

![GO terms about D-glucose](images/chemical-go-terms.png)
![Filtered to transport](images/chemical-go-terms-transport.png)

Cell types work the same way. T cell has 21 terms that name it exactly and 151 including
its subtypes: differentiation, fate commitment, proliferation and migration, plus
regulation of each.

![GO terms about T cell and its subtypes](images/cell-type-go-terms.png)

GO-plus imports most of ChEBI, so chemical pages also show the ChEBI hierarchy. A ChEBI
class that only GO uses still gets a page. "lipid" appears in no Rhea reaction, but 34 GO
terms are about it.

![ChEBI hierarchy of D-glucose](images/chemical-ontology.png)
![A chemical known only from GO definitions](images/chemical-from-go.png)

On the search page, the **GO terms** tab facets by pattern class, drawn as a tree with
the schema's titles (selecting a class includes its subclasses), and by *Associated with a
Rhea reaction*. Each term record carries its patterns and what they name, so a chemical or
cell type page's *Open these GO terms in search* lands on GO terms filtered by
`pattern_chemical_ids`, `pattern_chemical_closure`, `pattern_cell_type_ids` or
`pattern_cell_type_closure`.

![GO terms faceted by pattern class](images/terms-pattern-facets.png)

The pattern records themselves (one per definition or reaction association) are the
`term_patterns` collection. Entity pages query it, and `/?collection=term_patterns` still
opens it with its own tab, but it is not offered as a search tab.

## Glyphs

Each pattern class has a glyph, built from parts rather than drawn per term:

* **Frame** shows the aspect: a circle for a molecular function, a rounded square for a
  process. Transport and transporter activity share a mark and differ only in the frame.
* **Mark**: one per class. A subclass changes its parent's mark: a membrane crossed, two cargoes,
  cargoes moving in opposite directions.
* **Badge**: what the definition names, coloured by kind: chemical (amber hexagon), cell type
  (teal cell), protein or complex (violet), Rhea reaction (blue), GO term (navy).
* **Wrapper**: regulation, in SBGN Activity Flow style. An arrowhead is positive, a bar is
  negative and an open diamond is either. A regulation wraps the regulated term's own glyph,
  and wrappers nest as regulation does.

The schema declares them. A class's `glyph` annotation names its frame and mark
(`glyph: function symport`), and subclasses without one inherit their parent's. The badge
comes from the range or filler prefixes of the slot that names an entity; for a particular
term, it is the kind of entity actually named, so binding a protein shows a protein badge.
Regulation classes carry `glyph_wrapper: positive` (or `negative`, `regulation`). Each
record's glyph is computed at build time and stored with its slots, and `web/glyphs.js`
draws it. They appear on the definition card, its class badge, the pattern chips on entity
pages, and search rows. `scripts/render_glyph_legend.py` redraws this legend from the schema:

![Every pattern class's glyph, and composed examples](images/pattern-glyphs.png)

## Pattern classes

Each concrete class names its genus (the class annotation `genus`) and the relation that
fills each slot (the slot annotation `relation`, which `slot_usage` can override in a
subclass). Slots that are optional, multivalued or inherited take the place of DOSDP's
separate pattern for each combination of slots. Transport with or without start and end
locations is one class, and symporters are transporter activities with at least two
cargoes. Counts are from the build above.

| Class | Genus | Slots (relation) | Terms |
|---|---|---|---|
| Chemical metabolism › Metabolic process | metabolic process | chemical (has primary input or output) | 678 |
| Chemical metabolism › Biosynthesis | biosynthetic process | chemical (has primary output) | 1,083 |
| Chemical metabolism › Catabolism | catabolic process | chemical (has primary input) | 851 |
| Transport | transport | cargo (has primary input), optional start and end location and membrane | 630 |
| Transport › Transmembrane transport | transmembrane transport | as Transport | 219 |
| Transporter activity | transporter activity | as Transport | 56 |
| › Transmembrane transporter activity | transmembrane transporter activity | as Transport | 495 |
| › › Symporter / Antiporter activity | symporter / antiporter activity | cargo, at least two | 114 / 78 |
| Binding | binding | bound entity: chemical, protein or complex (has primary input) | 736 |
| Response to chemical (› Cellular) | response to stimulus | stimulus (has primary input) | 383 / 304 |
| Cell type process › Cell differentiation | cell differentiation | cell type (results in acquisition of features of) | 306 |
| › Cell fate commitment / Proliferation / Migration | the corresponding process | cell type | 59 / 65 / 77 |
| Regulation (› Positive, › Negative) | biological regulation | regulated GO term (regulates, positively or negatively) | 2,899 / 2,570 / 2,549 |
| Reaction activity | molecular function | Rhea reaction, direction; each association keeps its source (Rhea's GO file or a repository rule) | 158 |
| › Catalytic activity | catalytic activity | as Reaction activity, for is_a descendants of catalytic activity | 7,565 |

`GET /api/patterns` returns the classes as resolved here (after inheritance and
`slot_usage`), with this build's counts and its unmatched definitions.

### How a definition is matched

For each logical definition of a current GO term:

1. Candidate classes are those whose genus subsumes the definition's genus under GO-basic
   is_a. A definition whose genus is "metabolic compound salvage" is still a Biosynthesis.
2. Each restriction fills a slot with the same relation, provided the filler's prefix is
   allowed (`filler_prefixes`, so a protein is never the chemical in a biosynthesis). A
   class must fill its required slots, meet any minimum cardinality, and not put two
   fillers into a single-valued slot.
3. The most specific candidate wins: the deepest genus, then the most restrictions used,
   then the deepest class. That is how transmembrane transport beats transport, and how
   *positively regulates* picks Positive regulation over Regulation.
4. Restrictions no slot claims (often an *occurs in* compartment) are kept on the record
   and shown on the card, so nothing in the definition is silently dropped.

**Only a term's own axiom is classified.** A term without a logical definition shows no
pattern, even when its parent has one. Subtypes are reached the other way round, through
the fillers: Cell Ontology is_a for cell types, and ChEBI is_a for chemicals.

**Conjugate and zwitterion forms count as the same chemical.** Rhea names the major
microspecies at pH 7.3 (NAD(1-), L-glutamate(1-)); GO usually names the parent compound
(NAD(+), L-glutamic acid). ChEBI's *is conjugate acid/base of* links them. A pattern's
`chemical_form_ids` include every form of its chemicals, so the Rhea participant's page
and the GO filler's page both list the term.

An uncharged amino acid is a special case. GO and Rhea name its zwitterion, and ChEBI
links the two only by *is tautomer of* (RO:0018036). That relation also joins keto and
enol forms, or imines and enamines, which are different compounds to GO and Rhea. So it
is followed only between a neutral form and its own zwitterion:

* One side of the link must be a zwitterion: its ChEBI label says "zwitterion", or, when
  the labels do not tell, ChEBI classes it under zwitterion (CHEBI:27369), as it does
  5-ammoniolevulinate.
* A zwitterion linked to several neutral forms is joined to the one it is named after. If
  none has its name, it is joined to none.

In the 2026-07-26 GO release this follows 507 of ChEBI's 685 tautomer pairs. It takes
amino acid (CHEBI:33709) from 215 GO terms to 457, and glycine from none to 22.

**Regulation reaches through the regulated term.** A regulation record also carries the
chemicals and cell types of the term it regulates (one level), so "positive regulation of
T cell differentiation" is listed on T cell's page. The Regulation chip separates these
from terms that name the entity directly.

## Coverage

In the build above, 14,152 of GO-plus's 20,284 logical definitions of current terms match a
class, and 7,723 reaction activities come from Rhea and repository mappings, giving 21,875 records. The 6,132
unmatched definitions are counted by signature (genus and relations) in
`term_pattern_coverage`, in the build report and at `/api/patterns`. Most are about
anatomy, which has no pages yet:

| Unmatched genus | Relation | Definitions |
|---|---|---|
| anatomical structure development | results in development of (UBERON) | 674 |
| anatomical structure morphogenesis | results in morphogenesis of | 377 |
| cellular component assembly | results in assembly of | 278 |
| protein-containing complex | capable of | 225 |
| anatomical structure formation involved in morphogenesis | results in formation of | 197 |
| cellular component organization | results in organization of | 172 |
| intracellular protein localization | has target end location | 137 |

Each line is a candidate class. Adding one is a schema change, not a code change:

```yaml
  AnatomicalStructureDevelopment:
    is_a: TermPattern
    title: Anatomical structure development
    annotations:
      genus: GO:0048856
    slots:
      - structure
    slot_usage:
      structure:
        required: true
        annotations:
          relation: RO:0002296
          filler_prefixes: UBERON
```

The schema's bytes are part of the build identity, so the next `amigo3 build` reclassifies.
Fillers without local pages (UBERON, PRO) link to their OBO PURLs.

## Storage and queries

* `term_patterns` (queryable collection, not a search tab): one record per classified definition
  (`{GO}/pattern`) or reaction association (`{GO}/catalytic_activity/{RHEA}`, or
  `{GO}/reaction_activity/{RHEA}` outside catalytic activity). It holds
  `pattern_type` (the most specific class), `pattern_lineage` (that class and its
  ancestors, for faceting), `genus_ids` (every asserted genus; `genus_id` is the first),
  `source_kind`, and the slot values with labels, each association's source and the glyph as
  `slots_json`. Typed filler fields serve the entity pages: `chemical_ids`,
  `chemical_form_ids`, `chemical_closure`, `cell_type_ids`, `cell_type_closure`,
  `go_filler_ids`, `reaction_ids` and `other_filler_ids`. `nested_term_ids` records the
  regulated terms, and `unmapped_relations` the relations no slot claimed.
* `chebi_classes`: every ChEBI class GO-plus imports, with is_a parents, conjugate
  and zwitterion forms and is_a closure. A ChEBI ID with no chemical record falls back to this table for its page.
* `term_pattern_coverage`: unmatched definitions by signature, with an example term.
* Chemicals that a definition names but no Rhea reaction uses are added to `chemicals` with
  source `go_plus`.

`GET /api/terms/{id}` adds `definition`: the term's patterns, each with its slots, its class
title and lineage, and one level of nested patterns for regulated terms.
`GET /api/chemicals/{id}` and `GET /api/cell_types/{id}` add `patterns`, the exact and
subtype counts, with the field to query. To list the terms about glucose or a subtype that
are transports:

```json
{
  "collection": "term_patterns",
  "filters": [
    {"id": "chemical", "field": "chemical_closure", "values": ["CHEBI:4167"]},
    {"id": "class", "field": "pattern_lineage", "values": ["Transport"]}
  ]
}
```

The `differentiations` collection remains queryable as an earlier projection of the Cell
differentiation class, but it is no longer a search tab: the GO terms tab filtered to Cell
differentiation replaces it. Its links (`/?collection=differentiations`, and
`#differentiation-…` on term pages) still work.

## Not yet

* Anatomy patterns (development, morphogenesis, formation) wait for anatomy pages.
* Reactome splits into activity nodes, which behave like Reaction activity, and pathway
  nodes, which are closer to GO-CAMs or modules. It is left out for now.
* A term with no axiom of its own shows nothing; the card does not point to the nearest
  defined ancestor.
