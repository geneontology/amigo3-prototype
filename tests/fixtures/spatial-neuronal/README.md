# Neuronal source snapshot

`62900b6400001630.json` is the unchanged `documents.model` value from
`GET /api/resources/gocams/gomodel:62900b6400001630` on the local DuckDB preview,
build `cbc23895b3d898af`, captured 2026-11-13. It retains the source activity,
location, nested cell-type, causal, evidence and provenance associations.

`ontology.json` is the corresponding `POST /api/spatial/ontology` response for
the model's molecular-function and location terms. It records the pinned build
and directed ontology edges. These are real data fixtures, not authored scene
bindings. Display policy lives in the shared scene configuration.

`transcription-context.json` extends the same pinned snapshot query with the
activity's process terms, nested location contexts, and the model taxon's lineage.
It exercises the transcription-associated chromatin display default. The original
`ontology.json` continues to test behavior without taxonomy/default support.
