# Reactions and GO associations

Reactions are shared entities with their own identity. GO terms are *associated* with
reactions; they do not own them (association, not composition, in UML terms). Every
approved Rhea reaction is loaded, including the many with no GO equivalent, so
`has_go_term` doubles as a gap list for GO editors. [The biological LinkML model](../schema/biology.yaml)
references `Reaction` from `GOTerm` through `ReactionAssociation`. A term's own logical
definition is a term-owned [pattern](patterns.md) (`GOTerm.definition`), one of a LinkML
hierarchy of pattern classes that replaces the earlier per-kind extension points
(differentiation, transport, biosynthesis). A molecular function associated with a Rhea
reaction is one such class (Reaction activity), and a Catalytic activity when its term is
an is_a descendant of catalytic activity.

Rhea is an equivalent resource to GO's catalytic activities, so a reaction page offers
what a term page does, reached through its associated terms: annotations, classification,
taxon constraints and pathways. It also lists [neighboring reactions](#neighboring-reactions),
computed on request by hopping over shared chemicals other than currency chemicals.

## Screenshots

These come from a build of the test fixtures with the real GO-basic ontology and Rhea.

On the search page, reactions share a tab with chemicals and cell types (**Reactions,
chemicals & cell types**); the switcher under the tab picks one, and each keeps its own
facets. Reactions holds every approved Rhea reaction. Filtering on *Associated with a GO
term: No* lists the reactions without a GO term (10,891 in the demo build). Participant rows
(`reaction_participants`) stay queryable through the API and links for correlated
constraints, but are not a search tab.

![Reactions in the shared search tab](images/search-entities.png)
![Reactions without a GO term](images/reactions-without-go.png)

A reaction page shows the undirected equation and structures. Its GO terms tab lists each
association with the Rhea ID it asserts and that ID's direction. Here ATP synthase
(right to left) and ATPase (left to right) share `RHEA:57720`.

![Reaction page](images/reaction.png)
![Associated GO terms](images/reaction-go-terms.png)

On a term page, the card's arrow follows that term's association. Chemical pages list
reactions with their associated GO terms.

![Reaction card on GO:0046933](images/term-reaction-card.png)
![Reactions using NAD(+)](images/chemical-reactions.png)

## Neighboring reactions

The **Neighbors** tab lists the reactions that share a chemical with this one, computed on
request from `reaction_participants`. Currency chemicals are not hopped over by default:
the curated list in `amigo3/currency.py` (water, H+, O2, CO2, phosphate, ATP/ADP/AMP,
NAD(P)(H), CoA, FAD, SAM/SAH and so on, as Rhea's pH 7.3 species), plus any chemical
in at least 400 reactions. The rule is crude on purpose, and its false positives
(2-oxoglutarate, the generic thioredoxins) are shown as chips. **Hop via …** switches a
currency chemical back on, and the chip's number says how many reactions it would add. The
same curated list excludes currency from [megamodel](megamodels.md) chemical links.

Neighbors are ranked by how many chemicals they share, then by whether a GO term is
associated, and are also grouped by shared chemical. Each shared chemical says which sides
it sits on. Left and right are equation sides, not flux, so a chemical on the *opposite
side* links consecutive steps in one direction or the other, and one on the *same side*
links reactions that compete for it or co-produce it. *Only reactions with a GO term*
narrows the list. Neighbors without a GO term are often the useful ones for curators,
since they are next to mapped chemistry but have no term of their own.

![Neighbors of glutamate dehydrogenase (NADP+)](images/reaction-neighbors.png)
![After switching NADP(+) back on](images/reaction-neighbors-currency.png)

`GET /api/reaction-neighbors/RHEA:11612?include=CHEBI:58349&only_go=true&limit=12` returns
the currency chemicals (with why: `curated`, `connectivity` or both), the ranked neighbors
and the groups. The reaction's own read model includes the default neighbors.

## Term features on reaction pages

A reaction has no hierarchy or annotations of its own. Its page borrows them from its
associated GO terms, and says so:

* **Annotations**: genes and products annotated to an associated term *or an is_a
  descendant*. A more specific activity is still an instance of the reaction; an activity
  that is only part of it (part_of) is not counted. Nothing propagates from
  ancestor terms, which map to many reactions. NOT annotations are left out, and each
  term's association direction is shown.
* **Classification**: each associated term's is_a ancestors, most general first, with any
  GO taxon constraints.
* **Pathways**: GO-CAMs and modules that use an associated term.

![Annotations through L-glutamate dehydrogenase (NADP+) activity](images/reaction-annotations.png)
![Where the reaction sits in GO](images/reaction-classification.png)
![GO-CAMs and modules using phosphoglucomutase activity](images/reaction-pathways.png)

These tabs are absent for a reaction with no GO term.

## Storage and identity

* `reactions`: one record per undirected Rhea **master** reaction, identified by its
  accession (`RHEA:23260`). Rhea's directional and bidirectional accessions for the same
  reaction (`RHEA:23261`, `RHEA:23262`, `RHEA:23263`) are kept as `alt_ids`. Left and
  right are equation sides in Rhea's curated order, not a direction of flux. Derived
  fields: `go_term_ids`, `go_term_closure` (those terms and their is_a ancestors),
  `has_go_term`, `is_transport`, and chemical-ID arrays.
* `reaction_associations`: one row per GO–Rhea assertion. It references the master
  reaction and keeps the Rhea ID actually asserted. The **direction belongs to the
  association**: a GO term mapped to `RHEA:23261` gets `left_to_right` there, while the
  shared reaction stays undirected. Rhea's GO cross-references use `rdfs:seeAlso` in
  this adapter; they are not promoted to exact equivalence. Repository `skos:exactMatch`
  assertions are preserved separately by rule ID. Negative and broad/close/related
  mappings do not associate a term with a reaction.
* `chemicals`: shared ID, label, formula, charge, and source provenance. ChEBI labels
  live here, supplied by the pinned Rhea snapshot. These are Rhea's participant names,
  not an independently refreshed ChEBI release.
* `reaction_participants`: reaction reference, side, position, chemical reference,
  stoichiometry, and source-relative compartment. There is no authoritative chemical
  label on a participant. Details resolve labels by joining `chemicals`.

The three public collections (`reactions`, `chemicals`, `reaction_participants`)
also carry derived search fields. Reaction chemical-ID arrays and search text are
projections, not the source of participant structure. Search fields may duplicate
labels; chemical detail labels always resolve from the chemical table. Chemical records
also cover identifiers explicitly referenced in GO-CAMs and modules, even when no
imported reaction uses them. Rhea labels take precedence; otherwise a label and its
provenance come from the first source record in stable import order. An ID is
displayed when the source supplies no label. Unused model vocabulary entries do
not establish chemical participation.

Small molecules retain ChEBI identities. Rhea `GENERIC` and `POLYMER` accessions
retain their own identities, with reactive-part references, underlying ChEBI
classes, and polymerization indexes where available. An underlying class does not
replace a polymer's identity. Numeric coefficients are positive integers as supplied
by Rhea; symbolic coefficients have a null numeric value and an explicit expression
such as `n` or `n+1`. No missing coefficient is defaulted to 1.

## Import and reproducibility

`amigo3 fetch` now caches the [Rhea RDF export](https://ftp.expasy.org/databases/rhea/rdf/rhea.rdf.gz)
and [GO cross-references](https://ftp.expasy.org/databases/rhea/tsv/rhea2go.tsv), using
the existing checksum-addressed source mechanism. Run `fetch --refresh` only to
advance cached inputs. Historical release URLs can be pinned in `config/sources.yaml`.
`amigo3 build` uses local bytes only and includes those checksums and importer code
in its build identity. Rebuild and republish/restart the server to use the new snapshot.

The adapter merges repeated RDF descriptions, reads coefficients from the
`containsN` predicates, and uses side `curatedOrder` and structured direction
relationships. It never parses equations or GO definitions for chemistry.
Source `In`/`Out` locations are retained without inventing GO compartments.
Unspecified direction uses `=`, not a bidirectional arrow. See
[Rhea's direction semantics](https://www.rhea-db.org/help/reaction-side-direction).

Absent/obsolete GO terms and missing/unapproved Rhea links are listed under
`reactions.issues` in the build report. Incomplete structured chemistry in an
approved reaction that a GO term refers to fails the build; an incomplete reaction
with no GO association is reported there and skipped. A GO mapping whose Rhea ID,
declared master, and declared direction disagree with the RDF also fails the build.
A full Rhea snapshot (October 2026) yields about 18,000 reactions, 7,600 of them
associated with GO terms, and 15,000 chemicals. A missing source pair fails with an actionable
error; omitting both sources produces empty reaction collections. Existing older
snapshots remain readable. Nothing is fetched during page requests.

## API and queries

`GET /api/terms/GO:0047034` adds a `reactions` array containing left/right participant
objects with resolved chemicals and that term's `associations`, and `reaction_sources`
containing source metadata. `GET /api/reactions/RHEA:23260` returns the shared
reaction with every association and its GO term label; `/reactions/RHEA:23260` is its
page. Directional accessions and the earlier term-scoped IDs
(`GO:0047034/reaction/RHEA:23260`) resolve to the same reaction, and old term-page
anchors still scroll to the card. The API is a resolved read model; the LinkML domain
model uses references. Term cards link to the reaction page, Rhea, ChEBI, the
association provenance, and filtered reaction browsing. Search hits open the reaction
page. Chemical links and search hits open `/chemicals/{id}`. Its
`GET /api/chemicals/{id}` read model includes metadata, reactions with their associated
GO terms, and reverse links to GO-CAMs/modules.
Related lists show at most 12 records and link to the complete, paginated search.
`chemical_ids` on model/module search records supports exact chemical filtering.
Links derive from structured references, never from labels, prose, or inference
through a model's molecular-function term. No ChEBI hierarchy expansion is implied.
External ChEBI links remain available on chemical pages.

Find reactions for a GO term or any of its descendants, or reactions with no GO term:

```json
{"collection": "reactions", "filters": [{"id": "go", "field": "go_term_closure", "values": ["GO:0016491"]}]}
{"collection": "reactions", "filters": [{"id": "orphan", "field": "has_go_term", "values": [false]}]}
```

Search for reactions containing a chemical on the left:

```json
{
  "collection": "reactions",
  "filters": [{"id": "chemical", "field": "left_chemical_ids", "values": ["CHEBI:57540"]}]
}
```

For correlated constraints, query participant rows so all filters apply to the
same chemical participation:

```json
{
  "collection": "reaction_participants",
  "filters": [
    {"id": "chemical", "field": "chemical_id", "values": ["CHEBI:15377"]},
    {"id": "side", "field": "side", "values": ["left"]},
    {"id": "coefficient", "field": "stoichiometry", "values": [2]}
  ]
}
```

The existing agent SQL interface also exposes these tables. For example:

```sql
SELECT DISTINCT a.go_term_id, a.rhea_id, a.direction, r.id AS reaction_id
FROM reactions r
JOIN reaction_participants p ON p.reaction_id = r.id
JOIN reaction_associations a ON a.reaction_id = r.id
WHERE p.chemical_id = 'CHEBI:15377'
  AND p.side = 'left' AND p.stoichiometry = 2;
```

## Validation

Tests cover Rhea's four directions, master/quartet resolution, one shared reaction
with several GO associations and directions, reactions without GO terms,
RDF descriptions split across records, coefficients and symbolic expressions, mapping
consistency, missing sources, old snapshots, correlated participant queries, and
Solr/DuckDB filter parity. Browser tests exercise desktop/mobile overview cards,
chemical links, provenance, filtered search, history, and equation deep links.
`tests/fixtures/rhea.rdf` is a small extract of Rhea's published RDF (CC BY 4.0),
including reaction 23260 and its directional variants. Synthetic GO associations
used in tests are not biological assertions.

## Chemical structures

The `rhea_structures` input caches Rhea's [SDF export](https://ftp.expasy.org/databases/rhea/ctfiles/rhea.sdf.gz),
including curated 2D coordinates. During a build, RDKit produces one SVG per loaded
chemical with a usable structure. `chemical_structures` stores the source molfile,
its checksum, depiction checksum/path, renderer version, and SDF source checksum.
The chemical label and formula remain in `chemicals`; participants still reference
that shared chemical. `chemicals.has_structure` is queryable.

Both chemical pages and reaction cards use these local depictions. Because every Rhea
reaction is loaded, a full build draws about 13,000 structures (about 30 seconds,
roughly 250 MB of SVG). Clicking a
figure opens an enlarged SVG; missing or unrenderable structures have a text
fallback. Generic entities are never replaced with an arbitrary representative
molecule. Depiction failures are reported under `chemical_structures.issues` in
the build report. The renderer version participates in the build identity.
`GET /api/chemical-structures/{id}?sha256={svg_sha256}` serves an immutable depiction;
requests for a checksum from another build return 404 rather than different bytes.
Neither drawing nor upstream fetching happens during page requests.

## Cell differentiation

Differentiation is now one [pattern class](patterns.md) among several: the term page's
definition card shows it, and the cell type page's **GO terms** tab lists it alongside
fate commitment, proliferation, migration and regulation. The `differentiations`
collection described here remains as an earlier projection with its own links.

GO terms own `DifferentiationDescription` objects, unlike reactions, which they reference.
The normalized `differentiations` table references a shared `cell_types` table;
Cell Ontology labels, synonyms, definitions, and is-a ancestry live there once.
The optional precursor slot is reserved in the domain schema, but this importer
never infers precursor identity from CL `develops_from` edges.

Two checksum-pinned inputs supply these descriptions:

- `go_plus` uses GO's [fully axiomatized release](https://www.geneontology.org/docs/download-ontology/).
  Only `RO:0002315` (results in acquisition of features of) restrictions targeting
  CL on active descendants of GO:0030154 are imported. Logical-definition and
  edge representations are deduplicated, retaining their representation kinds.
- `cl` uses [CL-basic OBOGraphs JSON](https://purl.obolibrary.org/obo/cl/cl-basic.json)
  for cell identities and the separate is-a hierarchy.

GO-basic remains the sole source of the GO graph and annotation closures. GO-plus
is an enrichment source only. Unsupported/missing or obsolete CL targets are
reported; source inputs must be configured together. Older snapshots without
these collections still render term pages normally.

`/terms/GO:0030217` displays its T-cell target and links to
`/cell_types/CL:0000084`. `GET /api/cell_types/{id}` exposes cell metadata, parents,
children, and bounded reverse-link examples. Browse links use the ordinary query
API for complete, paginated results. The `differentiations` collection distinguishes
`target_cell_type_id` (exact target) from `target_cell_type_closure` (target or a
subtype). Neither query asserts expression in that cell type or precursor lineage.
