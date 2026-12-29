# Three additional GO-CAM scene samples

These screenshots exercise the existing membrane template on three additional
real GO-CAMs. The examples were chosen for contrasting features, not sampled
randomly; they do not estimate corpus-wide coverage or visual quality.

The preview harness reads its role selectors and display vocabulary from the
[scene configuration](../src/amigo3/web/assets/spatial-scene-template.json). It derives roles from frozen GO `is_a` ancestry and exact recorded
locations: extracellular receptor-ligand activity, plasma-membrane receptor activity,
and plasma-membrane coreceptor activity. Location placement additionally follows
directed `is_a`/`part_of` edges to supported spatial regions. The scene compiler requires a recorded
ligand-to-receptor causal connection. No gene names or activity IDs determine roles,
and no extra maturation, sidedness or complex interpretations are supplied.

These generated bindings exist only in the test/render harness. They are **not added
to the runtime four-model catalog**. The screenshots retain the original controlled harness. The production viewer now
also matches these models on demand, without these bindings; see
[automatic matching](spatial-scenes.md#automatic-matching-and-scope).

| Model | Activities / causal edges | Missing location | Recorded location outside template | Z3 |
| --- | --- | --- | --- | --- |
| Poxvirus inhibition of TNF | 6 / 6 | 0 | 0 | Optimal |
| BMP9 | 5 / 5 | 0 | 1: chromatin | Optimal |
| Wnt, Drosophila | 11 / 12 | 5 | 0 | Optimal |

All three retain every source activity and causal assertion, including parallel
assertions, and pass the independent placement/routing validator. A proven layout
optimum does not establish biological completeness or eliminate edge crossings.

## Poxvirus inhibition of TNF signaling

Source: `gomodel:62b4ffe300000241`, “Poxvirus-CRMB inhibition of TNF signaling pathway
(Human-Poxvirus).” [Frozen source model](../tests/fixtures/spatial-samples/62b4ffe300000241.json).

![Poxvirus inhibition of TNF signaling](images/spatial-samples/62b4ffe300000241.png)

The extracellular viral activity inhibits TNF, which positively regulates the
membrane receptor. TRADD, FADD and TRAF2 are explicitly located on the cytoplasmic
side of the plasma membrane, so this placement needs no added sidedness. The two
TRADD → TRAF2 assertions remain separate routes. Although the viral activity has
a receptor molecular function, its recorded extracellular location keeps it off
the membrane. This example fits the current scene vocabulary well.

## BMP9 signaling

Source: `gomodel:600ced8500002343`, “BMP9 signaling pathway (Human).”
[Frozen source model](../tests/fixtures/spatial-samples/600ced8500002343.json).

![BMP9 signaling with an unresolved chromatin location](images/spatial-samples/600ced8500002343.png)

GDF2 connects to two type-II receptor activities, which converge on ACVRL1. The
membrane row accommodates all three receptors without asserting a particular
complex assembly. SMAD1 remains annotated to chromatin (`GO:0000785`). The ontology
path reaches chromosome, but the configured visualization vocabulary has no
chromosome region or other supported compartment ancestor on that path. SMAD1
therefore stays in the unresolved area with diagnostic `no_supported_compartment`.
The original chromatin annotation and reachable ancestors are retained. This is a
template coverage/underspecification finding, not an assertion that the annotation
is biologically wrong.

The graph does **not** entail `chromatin part_of nucleus`. Chromosome is broader
than nuclear chromosome, and traversing down to that subclass would be invalid.
In contrast, `nuclear chromosome —part_of→ nuclear lumen —part_of→ nucleus`
supports nuclear placement. Tests cover both cases using actual frozen GO edges.
This distinction also appears in the
[GO chromatin record](https://amigo.geneontology.org/amigo/term/GO%3A0000785).

## Canonical Wnt signaling in Drosophila

Source: `gomodel:6086f4f200000223`, “canonical Wnt signaling pathway via wg-fz2
(D.mel).” [Frozen source model](../tests/fixtures/spatial-samples/6086f4f200000223.json).

![Wnt signaling with a nucleus and five unlocated activities](images/spatial-samples/6086f4f200000223.png)

The ligand, receptor and coreceptor occupy their recorded regions. The two `sgg`
cards are distinct activity instances and remain separate. Inhibitory relationships
and branching make this a harder routing example.

Five activities have no recorded location: Apc2, Axn, dsh, CkIalpha and Roc1a.
The `arm` activity has a recorded nuclear location (`GO:0005634`) and now appears
inside a nuclear region nested in the intracellular region. Only the five
unlocated activities remain in the unresolved area. Their source annotations are
not filled from their neighbors. No receptor/coreceptor assembly is inferred from
the two roles alone.

This sample exposes **source underspecification** even after ontology-supported
placements are added. It also shows that a valid constrained layout can still have
crowded connections; some causal edges cross the nuclear scenery without implying
transport through it.

## Reproduce the gallery

The [sample manifest](../tests/fixtures/spatial-samples/manifest.json) records the
selection rationale, source YAML paths/checksums, original build ID, and the subset
of GO ancestry facts used for role assignment, plus a typed ancestor subgraph
for source locations and nuclear-descendant regression examples. Model JSON snapshots retain source
evidence. These differ from the hand-curated IL-1β interpretations in the original
[scene prototype](spatial-scenes.md).

```sh
# Uses frozen examples and a temporary fixture app; no running data service needed.
AMIGO3_BROWSER_CHANNEL=chrome uv run python scripts/spatial_sample_gallery.py
uv run pytest tests/test_spatial_samples.py

# Optional refresh from an existing integration build:
uv run python scripts/spatial_sample_gallery.py --freeze-from /path/to/integration.duckdb
```

The renderer uses the production viewer and layout API with test-only model/catalog
responses. It increases canvas height for tall examples without changing positions.
[Machine-readable results](images/spatial-samples/results.json), including the
structured placement diagnostics, accompany the images.
Regression checks cover source retention, ontology-supported locations, solver feasibility,
and role assignment after replacing activity IDs and removing enabled-by identities.
