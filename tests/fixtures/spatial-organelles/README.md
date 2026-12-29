# Organelle source snapshots

Captured 2026-11-18 from a deployed AmiGO 3 preview, build `463da048df759249`.

`693b3c0900002174.json` is the unchanged `documents.model` value from
`GET /api/resources/gocams/gomodel:693b3c0900002174`: **retrograde transport
endosome to Golgi (GO:0042147) (partial)**, in *Schizosaccharomyces pombe*.
It preserves all 14 activities, 23 causal assertions, evidence and provenance.
Two activities have no recorded location.

`ontology.json` contains the merged `POST /api/spatial/ontology` responses for
the model's molecular-function, location, nested context and process GO terms.
`vocabulary.json` contains the equivalent responses for the 26 newly configured
organelle roots, including their labels and directed ancestry. Requests use at
most 24 terms, the model's taxon and the pinned `view` build ID above. Merging
deduplicates nodes by ID and edges by (subject, predicate, object); neither graph
contains authored biological edges.

The display vocabulary lives in `spatial-scene-template.json`. These fixtures do
not bind activity IDs to regions, infer transport paths or select organelle
membranes from gene names.
