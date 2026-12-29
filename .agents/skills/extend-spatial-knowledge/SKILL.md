---
name: extend-spatial-knowledge
description: Improve AmiGO GO-CAM spatial scenes when recorded compartments collapse into broad regions, remain unresolved, or need additional membrane, organelle, or transport semantics. Diagnose the gap, ground changes in source assertions and the pinned ontology, and validate declarative display policy. Use for spatial biological interpretation and placement, rather than unrelated graph styling.
---

# Extend spatial knowledge

Improve the reusable spatial model while preserving the distinction between source
assertions, ontology entailments, and drawing conventions. Keep biological knowledge
in versioned configuration and evidence fixtures; this skill describes how to extend it.

Paths below are relative to the repository root. Read
[docs/spatial-scenes.md](../../../docs/spatial-scenes.md) for the current architecture
and semantic limits before choosing an implementation.

## Diagnose the gap

Inspect `GET /api/resources/gocams/{identifier}`: use `documents.model`, its
`activities`, nested `occurs_in` associations, causal assertions and `build_id`.
Compare those assertions with the compiled scene's `glyphs`, `locationResolution`,
`diagnostics`, `variant` and layout. The browser exposes the scene as
`document.getElementById('pathway-canvas')._scene`.

Classify the problem before expanding the vocabulary:

- **Vocabulary:** a specific recorded location resolves only to a broad region, or
  no supported region. Extend configured location roots and regions.
- **Resolution or provenance:** the ontology batch is missing, mismatched, or traversed
  incorrectly. Fix that cause; do not add a display default to hide it.
- **Geometry:** locations are correct but their arrangement is inadequate. Change
  explicit drawing policy and its validators, without recategorizing the biology.
- **Additional semantics:** containment, membrane sidedness, cell identity or cargo
  movement needs representation. Establish supporting assertions or a cited,
  explicitly marked interpretation before extending the scene model.

An absent source location is distinct from an unsupported location. Model titles,
gene names and a plausible pathway narrative are not substitutes for location evidence.

## Ground and implement the extension

Query `POST /api/spatial/ontology` with the model response's `build_id` as `view`.
Use the request bounds in `src/amigo3/spatial_ontology.py` and preserve provenance
when merging batches. Include relevant function, location and process terms; include
the model taxon when a display default needs lineage. Check proposed root IDs,
labels and directed ancestry against that same snapshot.

Use the narrowest appropriate layer:

- `src/amigo3/web/assets/spatial-scene-template.json` owns location roots, region
  labels and geometry, scene variants, role rules and display defaults. Increment
  its version when changing policy. Variant order controls precedence; only occupied
  regions should appear in automatic panel mode.
- `src/amigo3/web/spatial.js` performs generic matching, layout and independent
  validation. Keep region IDs opaque and biological vocabulary in configuration.
- `src/amigo3/spatial.py` validates and solves requests against server-owned policy;
  `src/amigo3/spatial-constraints.json` defines the constraint vocabulary. New
  geometric semantics must agree across baseline layout, browser validation and Z3.
- `spatial-templates.json` holds explicitly labeled curated examples. Do not add
  model-ID bindings there as a substitute for general automatic matching.

Location resolution follows directed `is_a`/`part_of`; function classification
uses `is_a`. Prefer the most specific supported ancestor and preserve ambiguity
between incomparable candidates. Whole-organelle membership does not establish
membrane membership. Panel order does not establish physical adjacency or containment,
and causal arrows remain causal even when they cross membranes.

For assumptions that are useful drawing conventions, use the existing marked
display-default mechanism with appropriate context and provenance. For biological
interpretations beyond the ontology, record the supporting source and rationale
separately from GO-CAM assertions. Never silently promote an assumption to entailment.

## Preserve a reproducible example and verify

Capture the unchanged model and relevant ontology responses under
`tests/fixtures/spatial-<topic>/`, with a short provenance README recording the source,
capture date, build and query/merge procedure. Keep synthetic counterexamples clearly
identified in tests. The organelle and neuronal fixture directories illustrate this.

Reuse `compile_auto` in `tests/test_spatial_matching.py` and `tests/js/spatial.cjs`.
Check the outcomes relevant to the change: specific and inherited placement,
incomparable ancestry, exact-root fallback without ontology, missing locations,
and preservation of activity IDs, causal assertions and location evidence. Changing
model IDs, titles or activity order must not select different biological policy.
Exercise interactions with existing variants and motifs when adding a variant.

Validate baseline geometry and solver requests. For changed constraints, also check
solver results with the independent validator. Browser checks should cover the real
fixture, location inspection, retained nodes/edges, PNG export and causal-view
roundtrip when these behaviors are affected. Distinguish a proven optimum from
the documented bounded-solver fallback; neither is biological evidence.

Run focused tests for the changed layer and the existing spatial regressions that
share it. Useful commands are:

```sh
uv run pytest tests/test_spatial*.py tests/test_web_assets.py -q
AMIGO3_TEST_BROWSER=1 uv run pytest tests/browser/test_spatial.py -k '<relevant cases>' -q
```

Update `docs/spatial-scenes.md` with the behavior and limitations. Existing corpus
coverage reports describe frozen configurations; do not claim new corpus-wide
coverage from a few passing examples.

## Verify the requested preview

When a live preview is requested, check which checkout the server runs and compare
its `/assets/spatial-scene-template.json` with the edited file. A browser refresh
cannot load another checkout's changes. A separate instance can use an unused port
and `amigo3 --data <existing-data-directory> serve --backend solr --solr <existing-url>`
to share the published build without rebuilding or republishing it. Verify the model,
ontology build, selected variant and layout through that instance, then give its URL
and actual solver status. Keep process logs/PIDs in ignored runtime storage.
