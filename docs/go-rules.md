# GO rule checks

AmiGO checks every loaded annotation against a subset of the
[GO annotation rules](https://github.com/geneontology/go-site/tree/master/metadata/rules)
at build time. The results are an **overlay**: failing annotations are labelled,
never hidden, repaired or removed. Ported from go-db's `go_rules.sql`, with
each check re-derived from the go-site description and the GO pipeline's
[ontobio implementation](https://github.com/biolink/ontobio/blob/master/ontobio/io/qc.py).

## Where to see them

- **GO rules collection** (`/?collection=go_rules`) lists all go-site rules,
  checked or not, with fail mode, type, go-site status and violation counts.
  Each rule has a page (`/go_rules/GORULE:0000005`) with violations by species,
  contributor and evidence, the first failing annotations, the check's SQL, and
  links to the matching annotations and their dashboard.
- **Annotations** gain a *GO rule checks* facet group: *Fails a GO rule*, and a
  *GO rule violations* tree grouped by fail mode. Selecting a fail mode includes
  its rules. Both are available as Dashboard groupings, so
  `/?collection=annotations&view=dashboard&group=rule_violation_groups&split=species`
  shows all failures by rule and species. Click a bar to filter, then return to List.
- **Annotation rows** (search results and gene pages) show a *Fails GORULE:…*
  badge linking to the rule. Gene pages can filter by the same facets.

## Checked rules

| Rule | Fail mode | Checks |
| --- | --- | --- |
| GORULE:0000002 | hard | NOT annotations directly to binding or protein binding |
| GORULE:0000005 | soft | IEA, ISS, ISO, ISM, ISA, IBA or RCA directly to binding or protein binding |
| GORULE:0000006 | hard | IEP or HEP to a term outside biological process (GOC exempt, as in ontobio) |
| GORULE:0000007 | soft | IPI to catalytic activity or an is_a descendant |
| GORULE:0000008 | soft | Terms in `gocheck_do_not_annotate`; non-IEA to `gocheck_do_not_manually_annotate` |
| GORULE:0000013 | mixed | Positive annotations violating a term's only_in_taxon or never_in_taxon constraint |
| GORULE:0000016 | soft | IC without a with/from GO ID different from the annotated term |
| GORULE:0000017 | soft | IDA with a with/from value |
| GORULE:0000018 | soft | IPI without a with/from value |

Checks live in `src/amigo3/go_rules.yaml`, one SQL query per rule returning
failing annotation IDs from the integrated `annotations` and `terms` tables.
Adding a rule is adding an entry. Its ID must exist in the go-site metadata.

The fail mode is the one the GO pipeline applies. GORULE:0000013 is `mixed`:
ontobio filters failing non-experimental annotations and only reports
experimental ones, so the rule page's evidence breakdown separates the two. GORULE:0000016 is `hard` in
go-site metadata but `soft` in ontobio, so it is treated as soft, and both
values are shown. Likewise ontobio, not the current go-site text, still exempts
GOC from GORULE:0000006.

## Taxon constraints (GORULE:0000013)

Constraints come from the `go_plus_json` source (`go-plus.json`), which is
already fetched for cell-type data. A build without it does not run the rule:
the rule shows no counts and says why, and the build report lists it under
`go_rules.skipped_rules`.

- **only_in_taxon** is read from `in_taxon` (RO:0002162) edges on GO terms, which
  is how GO-plus renders GO's `onlyin:` constraint classes. Union taxa such as
  "Viridiplantae or Fungi" work through the NCBITaxon is_a edges into them.
- **never_in_taxon** is read from RO:0002161 property values.
- A term inherits the constraints of its is_a and part_of ancestors in
  `go-basic.obo`. The GO pipeline reasons over all of GO-plus, so constraints
  reachable only through other relations are missed.
- The annotated taxon is the first GAF column 13 value, placed in GO-plus's
  NCBITaxon import. Loaded taxa missing from that import are attached by the
  `taxon_parents` map in `go_rules.yaml` (P. putida KT2440 to *Pseudomonas*,
  checked against NCBI Taxonomy). Annotations whose taxon still cannot be placed
  are not evaluated, and the build report lists those taxa under
  `go_rules.taxon_constraints.unresolved_annotation_taxa`.
- NOT annotations are exempt.

A term page's Overview lists the constraints that apply to it, its own and those
inherited from an is_a/part_of ancestor, with each taxon's label from the
NCBITaxon import (the CURIE when it has none), and links the term's GORULE:0000013
violations. `/api/terms/{id}` returns them as `taxon_constraints`
(`{"constraints": [...], "violation_count": N}`), or `null` when the build has no
GO-plus snapshot.

## Reading the counts

GO's release pipeline **filters** hard failures and **reports** soft ones. A
released GAF should therefore contain few hard failures. Those that appear point
to a difference between AmiGO's check and the pipeline (such as ontology version
skew between the GAF and the loaded `go-basic.obo`) or to a source loaded from
outside the pipeline, such as the P. putida GOA proteome file. Soft failures are
the substantive part of the overlay.

Unchecked rules show no counts rather than zero.

## Rule metadata

`src/amigo3/go_rules_upstream.yaml` is vendored from go-site at a pinned commit
by `scripts/vendor_go_rules.py`. To advance it:

```bash
uv run python scripts/vendor_go_rules.py <go-site commit>
```

The vendored metadata and checks are part of the build identity, so either
change produces a new build.

## Not yet checked

Rules ported from go-db that need more than a single-row test:

- **GORULE:0000015** (dual-species taxon check) needs real descendant closure.
  go-db matched ID string prefixes.
- **GORULE:0000022** (retracted publications) needs a retraction source.
- **GORULE:0000029** is deprecated upstream. go-db compared it with `NOW()`,
  which cannot reproduce a frozen build.
