# GO-CAM spatial scenes

The Pathway explorer offers **Causal graph** and **Spatial scene** views. The first
spatial template renders membrane signaling with extracellular and intracellular
regions, a plasma membrane band, and a separate area for unresolved locations.
Activity cards, causal predicates, selection, evidence, zoom and PNG export are
shared between views. `?layout=spatial#graph` opens a spatial scene directly.

![Human EGF signaling with membrane and compartment context](images/gocam-spatial.png)

## Automatic matching and scope

Spatial scenes are compiled on demand for any model within the current drawing
budget (24 activities and 96 connections). No model or activity IDs participate in
normal matching, and the example catalog is not fetched in this mode.

1. The viewer requests function, location and activity-process ancestor subgraphs
   plus the model taxon's lineage from its pinned build, in bounded batches.
2. Configured role rules require both a function ancestor (strictly `is_a`) and a
   location ancestor (directed `is_a`/`part_of`). A strictly more specific rule takes
   precedence; incomparable roles remain generic with an `ambiguous_role` diagnostic.
3. Configured graph patterns match distinct role-bearing activities and directed,
   explicitly allowed causal predicates. Every match retains its role bindings and
   exact supporting assertions, including parallel assertions. Multiple matches
   can share activities without duplicating the cards.
4. A ligand–receptor causal motif selects the membrane scaffold. A receptor–coreceptor
   causal motif is also reported, but does **not** assert a physical complex or
   introduce an assembly decoration. Matching does not infer additional sidedness,
   maturation, cargo movement, or cell identity.
5. A configured location-based scene variant can select a more specific display
   policy before the generic signaling scaffold. The neuronal variant selects
   independent panels when any of its regions is occupied; matched causal motifs
   remain available in the inspector. Otherwise, without a signaling-scaffold match,
   occupied locations appear as independent
   compartment panels. These panels do not assert inter-panel containment or
   adjacency. Unsupported locations may use an explicitly marked display default
   described below; otherwise missing/unsupported locations remain unresolved. If every
   location is missing, all activities remain visible in one unresolved panel.

The inspector exposes the matched role rules, function/location paths, source
assertions and ontology snapshot. “Matched causal motifs” lists the supporting
connections. No ontology response means only exact configured roots can match,
with a visible notice; it does not silently substitute a different ontology.
Each ontology/taxonomy request carries the build ID from the model response. The
server rejects a different build, and the browser checks every batch before
combining them. Missing or mismatched provenance discards the entire batch set
and uses the exact-root fallback. If the optional spatial library fails to load,
only the spatial option is disabled; causal layout, inspection and export remain
available.

Matching is deterministic for a fixed model, ontology and configuration. It can be
precomputed with the same compiler, but no precomputation is required. The current
matcher recognizes two small configured causal patterns; it is not a complete
biological motif library. Pattern results are capped at 128, with an explicit
truncation notice. Larger drawings retain the causal view with the exact size limit.

Run the production matcher over a frozen build with:

```bash
uv run python scripts/spatial_match_coverage.py \
  --database data/builds/BUILD/integration.duckdb --output coverage.json
```

This measures match eligibility, **not** successful routing, solver performance,
or biological completeness.

## Corpus coverage and live samples

[Matcher-only coverage](spatial-matching-coverage.json) on build `cbc23895b3d898af`
(2,036 models): 264 select the signaling scaffold, 1,733 select compartment panels,
and 39 exceed the drawing budget. Of the 1,997 eligible models, 186 have no resolved
placement; their panels explicitly retain all activities as unresolved. These counts
measure compilation, not visual quality or successful routing/optimization for every model.
The neuronal display policy selects 61 of those panel scenes, including two that
previously selected the generic signaling scaffold. This policy preserves their
causal motif evidence while choosing the more specific compartment display.
The transcription-associated chromatin default places 136 activities in 72 models.
These placements are counted separately as display assumptions, not ontology entailments.

BMP9 (`gomodel:600ced8500002343`) matches two ligand–receptor causal motifs without
an example binding. Its transcription-associated chromatin can now use the marked
nuclear display default when taxonomy/context are available. TBK1–IRF3
(`gomodel:5f46c3b700001570`) demonstrates the independent compartment-panel fallback.
Both were checked through the real local app with Z3 and independent validation.

![Automatic TBK1–IRF3 compartment panels](images/spatial-automatic-panels.png)

## Neuronal compartments

The neuronal display policy recognizes configured roots for axon, dendrite,
dendritic spine, presynapse, synaptic vesicle, presynaptic membrane, synaptic cleft,
postsynaptic membrane, postsynaptic density, its intracellular component,
postsynapse, and synapse. Directed ontology ancestry selects the most specific
supported region. Only occupied regions are drawn. These are reusable vocabulary
and display choices in the shared configuration, with no model-ID bindings or
biological terms embedded in the renderer or solver.

For **PTEN in excitatory hippocampal synapse long-term depression (Human)**,
`gomodel:62900b6400001630`, the source records three activities in
`GO:0099092` (postsynaptic density, intracellular component), one in `GO:0045211`
(postsynaptic membrane), and one at chromatin. The first four now resolve to their
specific neuronal regions. Generic chromatin does not entail nuclear placement;
the transcription-associated chromatin default below now places this activity in
the nucleus with an amber dashed border. The nested location
context explicitly records `CL:0002608` (hippocampal neuron); the viewer displays
this term without treating it as a unique physical cell instance.

![PTEN postsynaptic scene with source locations](images/spatial-neuronal-postsynapse.png)

The solid membrane band and dashed density band are configured decorations.
This is a compartment view, not a reconstructed anatomical neuron: the ordering
does not assert adjacency or protein topology. In particular, the NMDA receptor
activity stays in the recorded density component; its name does not move it to
the membrane. No presynaptic cell, cleft, spine, or transport event is invented for
this example. All five activities and four causal assertions remain intact.

The neuronal policy also declares relative drawing constraints: the postsynaptic
membrane precedes either density region and the nucleus, and each density region
precedes the nucleus. With all three present, the view therefore reads **membrane
→ intracellular density → nucleus**. Both intracellular regions appear on the same
side of the membrane, with the density closer. These are schematic conventions;
they do not establish that all activities belong to one physical cell.

The baseline uses stable topological ordering of the configured relationships and
their minimum gaps. Rules apply only when both regions are present; a direct
membrane-to-nucleus rule still applies when density is absent. Unrelated regions
retain their configuration order. Cyclic requirements fail visibly rather than
silently choosing an inconsistent order. The browser validator and Z3 independently
check these relationships. Z3 checks the supplied compartment geometry and then
optimizes activity placement within it; it does not optimize compartment positions
or infer anatomical relationships. Violations produce named constraint conflicts.

Open `/gocams/gomodel%3A62900b6400001630?layout=spatial&solver=z3#graph` to try it.
The frozen source and ontology fixtures are in
[`tests/fixtures/spatial-neuronal`](../tests/fixtures/spatial-neuronal).
Tests check specific-root precedence, actual `part_of` ancestry, opaque vocabulary
and model IDs, source preservation, and bounded layout requests. The live app was
also checked with Z3, route validation, and a browser screenshot.

## Organelles and membranes

The organelle display policy adds 26 explicit location roots: endosome and its
membrane; early, late and recycling endosomes and their respective membranes;
Golgi apparatus, Golgi membrane, trans-Golgi network and its membrane; endoplasmic
reticulum, its membrane and lumen; lysosome and lysosomal membrane; vacuole and
vacuolar membrane; mitochondrion, inner and outer mitochondrial membranes, matrix
and intermembrane space; and peroxisome and its membrane.

Directed ontology ancestry selects the most specific supported location. Thus an
early endosome membrane stays distinct from an endosome or the broad intracellular
region. A whole-organelle location does not imply a membrane location. Incomparable
supported ancestors remain unresolved. Exact configured roots also work when the
ontology service is unavailable.

For **retrograde transport endosome to Golgi (GO:0042147) (partial)**,
`gomodel:693b3c0900002174`, the previous vocabulary collapsed all 12 located
activities into the broad intracellular region. The expanded vocabulary separates
two early-endosome-membrane activities, two endosome activities, six Golgi-membrane
activities and two Golgi-apparatus activities. The two activities without recorded
locations remain unresolved. All 14 activities and 23 causal assertions are retained.
The frozen model and ontology are in
[`tests/fixtures/spatial-organelles`](../tests/fixtures/spatial-organelles).

Only occupied regions appear. Membrane panels have decorative membrane bands;
whole-organelles and internal compartments have ordinary panels. This policy
selects independent compartment panels even when a signaling motif matches,
while retaining that motif's evidence. The neuronal policy still takes precedence
when neuronal regions are occupied. Vocabulary and geometry remain configuration
data shared by the browser and solver.

These panels preserve compartment distinctions; their order does not reconstruct
organelle adjacency or containment. In particular, a causal arrow crossing from
endosome to Golgi is still a causal assertion, not a cargo trajectory. Nested
organelle geometry, membrane sidedness and vesicular transport require additional
explicit modeling beyond this vocabulary extension.

Open `/gocams/gomodel%3A693b3c0900002174?layout=spatial#graph` to try it.

## A simple display default for transcription-associated chromatin

One declarative default assigns **chromatin-related location + transcription-related
function or process + eukaryotic taxon → nucleus**. It is a drawing convention,
not a new ontology assertion. It does not require transcription coactivator activity
or recognize any gene/model ID.

The rule in `display_defaults` uses the chromatin root (`GO:0000785`) and the
Eukaryota taxon root (`NCBITaxon:2759`). Its transcription context can match any of:

- DNA-templated transcription (`GO:0006351`) or its regulation (`GO:0006355`),
  through the activity's recorded process chain and directed `is_a`/`part_of` ancestry.
- Transcription regulator activity (`GO:0140110`) or DNA-directed RNA polymerase
  activity (`GO:0003899`), through molecular-function `is_a` ancestry.

Strict placement runs first. Defaults apply only to unsupported compartments,
not missing locations or ambiguous strict assignments. Explicit nested cellular
location context takes precedence; an unsupported explicit context stays unresolved.
The eukaryotic condition requires the pinned build's taxonomy lineage for the
model's own taxon. Missing taxonomy or a non-eukaryotic taxon does not match.

The original source location remains on the card and in the model. An amber dashed
border and a short notice mark default placements; the inspector names the rule,
supporting function/process terms, taxon and snapshot. No gene-level annotations
are consulted, no model assertions are changed, and the solver simply lays out the
resulting assignments. A more explicit curated location can supersede the default.

## Curated regression comparisons

Four original hand-bound examples remain available only with
`?layout=spatial&scene=example#graph`. The viewer labels these “Example scene.”
They test additional interpretations that automatic matching must not import.
For example, “Maturation; release not represented,” the separate maturation panel,
and cytoplasmic-side interpretations in IL-1β are authored in the example catalog
with rationale and citations. They are not GO-CAM assertions or Z3 deductions.
Normal spatial viewing of the same model uses automatic matching without them.

## Explicit template configuration

Biological vocabulary and scaffold policy live in
[`spatial-scene-template.json`](../src/amigo3/web/assets/spatial-scene-template.json).
The renderer and Python validator do not contain GO-ID mappings, biological
region enumerations, region labels, or special cases for named module types.
Both consume this server-owned configuration; client requests cannot supply
replacement solver formulas or change the server's allowed vocabulary.

| Configuration | Purpose |
| --- | --- |
| `location_roots` | Ontology roots that may map to a display region |
| `regions` | Region identity, ontology label term/fallback label, color, geometry and optional decorative bands |
| `scene_variants` | Ordered display policies triggered by occupied ontology-resolved regions; first match wins |
| `scene_variants[].constraints` | Relative panel ordering (`before`, `after`, minimum `gap`), compiled to baseline ordering and Z3 checks |
| `display_defaults` | Reviewed location/context/taxon selectors for marked fallback placements |
| `anchors`, `roles`, `role_rules` | Required role connections and ontology selectors |
| `module_types` | Member/parent requirements and generic grouping operations |
| `patterns`, `matching` | Role/edge patterns, allowed predicates and bounded match/drawing limits |
| `fallback` | Independent panel geometry and server-owned panel constraints |
| `geometry` | Shared spacing and column policy |

Geometry uses `box`, `boundary`, `lane`, `container`, `inset`, `stack` and `detached`
primitives. Definitions are evaluated in order, with dependencies declared before
use. Optional regions render only when occupied. A lane shares its container;
an inset extends its parent's box; a detached context shifts the existing scaffold.
Module layout operations are `context`, `adjacent_pair` and `group_below`.

For example, the configured `GO:0005634` root maps to the region named `nucleus`,
whose geometry is an inset of the configured intracellular container. The renderer
treats those region IDs as opaque. Ontology labels are used when present; fallback
labels are explicit configuration values. There is **no chromosome root or
“chromosomal material” region** in the shipped template.

This configuration is a deliberate visualization vocabulary, not an ontology-derived
universal renderer. Adding a new supported compartment requires an explicit template
edit rather than a code exception. Tests add a new root/region and rename every
region, role, module type and template ID without changing either engine; both the lane
layout and Z3 remain valid. Solver results record hashes of both the scene template
and the constraint template.

The separate `spatial-templates.json` catalog contains the four curated example
bindings and their additional interpretations. Those remain explicitly labeled
examples, not general model-ID matching rules for arbitrary GO-CAMs.

## Bound examples

These are real GO-CAMs with hand-bound activity roles, not generated examples:

| Model | ID | What it exercises |
| --- | --- | --- |
| EGF signaling, human | `gomodel:67c10cc400009089` | Ligand, membrane receptor, intracellular cascade; parallel assertions |
| IL-1β signaling, human | `gomodel:59cc772c00000000` | Maturation context, receptor/coreceptor pair, cited intracellular signaling group |
| GPCR–adenylate cyclase, human | `gomodel:59dc728000000351` | A specifically recorded cytoplasmic membrane side |
| Insulin receptor signaling 1, mouse | `gomodel:62b4ffe300004795` | Nine activities lacking location assertions |

Bindings and original source paths/checksums are in
[`spatial-templates.json`](../src/amigo3/web/assets/spatial-templates.json).
Complete model snapshots are in [`tests/fixtures/spatial`](../tests/fixtures/spatial).
Those JSON fixtures preserve the source model data; the catalog checksum identifies
the original repository YAML, not the reformatted JSON fixture.

## Scene representation

[`spatial.js`](../src/amigo3/web/spatial.js) compiles source assertions and automatic or explicit example
bindings into a scene before computing coordinates. It does not depend on Cytoscape.

* Each glyph identifies an **activity instance**, its bound role, its region, the
  original `occurs_in` association (including evidence), and a placement reason.
* Each edge retains its exact causal assertion and source/target activity IDs.
  Parallel assertions remain separate edges.
* The template supplies the spatial convention and references its source binding.
* Layout adds region rectangles, activity positions, and edge routes. Scenery is
  decorative; it cannot be selected as if it were a biological assertion.

The compiler checks the bound molecular function and location of each activity.
The ligand/receptor anchors and a connecting causal assertion must still exist.
If an anchor changes, the spatial option is unavailable. New or changed non-anchor
activities remain visible in the unresolved area. A failed template request or
failed layout leaves the causal graph usable.

Location placement uses supported display roots plus the build's directed ontology
graph. `POST /api/spatial/ontology` accepts up to 24 GO location IDs and returns
ancestor nodes and typed `is_a`/`part_of` edges from the pinned build. Traversal
never follows descendants or regulation relationships. The most specific supported
ancestor determines the region; incomparable compartment candidates remain unresolved.
Without the graph, only exact configured roots can be placed.

Generic chromatin reaches chromosome, but neither chromosome nor its ancestors
are configured compartment roots in this template. It remains unresolved with
`no_supported_compartment`, preserving the location, reachable ancestors and
ontology snapshot ID. Nuclear chromosome reaches the configured nucleus root
through nuclear lumen and can be placed there. There is no special-case preference
between chromosomes and organelles in the resolver.

Cards retain their exact `occurs_in` association and evidence. The inspector shows
any ontology placement path and snapshot ID separately. Cytoplasm and cytosol share
a broad intracellular display region; extrinsic membrane association alone still
supplies no sidedness. Curated module interpretations remain separately cited.

The shared membrane is a schematic composition convention. It does not establish
that all activities occur in one particular cell, or depict a protein's topology.
All arrows remain causal, including arrows crossing the membrane; none imply cargo
movement. Missing locations stay unresolved even when a likely placement is obvious.

## Composed IL-1β modules

The IL-1β example binds three modules, each with required source activities,
causal assertions and supporting publications:

* **Maturation context:** cytosolic CASP1 is displayed in its own context panel.
  Its original positive causal edge to extracellular IL1B is retained and labeled
  “Maturation; release not represented.” This is consistent with processing of
  precursor IL-1β into a receptor-binding form ([PMID:2787508](https://pubmed.ncbi.nlm.nih.gov/2787508/)).
  No secretion event, transport edge, or separate producing cell is invented.
  The model does not establish whether the two contexts belong to the same cell.
* **Receptor/coreceptor assembly:** IL1R1 and IL1RAP remain separate activity cards,
  placed adjacently on the boundary. Their source relationship and the cited
  receptor-complex evidence support this motif ([PMID:7775431](https://pubmed.ncbi.nlm.nih.gov/7775431/),
  [PMID:22426547](https://pmc.ncbi.nlm.nih.gov/articles/PMC4006550/)).
  The ligand is preferentially centered over the pair. Left/right order is schematic.
* **Membrane-associated signaling:** MYD88, IRAK4 and TOLLIP form a display group
  beneath the receptors. Their recorded `GO:0019897` locations remain unchanged.
  Cytoplasmic sidedness is a template interpretation, cited separately in the
  inspector ([PMID:9430229](https://pubmed.ncbi.nlm.nih.gov/9430229/),
  [PMID:20485341](https://pubmed.ncbi.nlm.nih.gov/20485341/),
  [PMID:10854325](https://pubmed.ncbi.nlm.nih.gov/10854325/)).
  The group does not assert a stoichiometric complex or simultaneous occupancy.

The scene compiler verifies required function/location bindings, causal predicates,
parent modules and supporting reference identifiers before applying a module.
A missing connection, changed binding or missing citation disables the affected
module and any dependent module. Without the supported signaling module, extrinsic
membrane components return to the side-unspecified panel. Citation presence is a
structural check; interpretation of the publications remains curated work.

**Scene modules & evidence** explains the composition, and selecting a participating
activity shows its source location alongside any template-supplied interpretation.
These extra module interpretations are confined to curated comparison mode; the
automatic matcher only reports the supported causal motifs.

## Layout constraints

The first implementation uses deterministic lanes and a rectilinear router:

* Activity cards do not overlap; placed activities stay within their display region.
* Membrane activity centers lie on the membrane band. Their cards straddle the band
  as an attachment convention, not as a transmembrane protein assertion.
* Cytoplasmic-side activities sit inside and near the boundary.
* Edge routes avoid activity boxes and compartment labels. Routing prefers shorter
  paths, fewer bends and less reuse of occupied channels.
* Dagre supplies a preferred order within regions. The spatial layout uses the same
  order on desktop and mobile. Spatial cards are locked; the background still pans.

The independent validator checks containment, anchoring, node separation and edge
avoidance. Invalid arrangements fall back to the causal graph. Crossings between
edges are permitted; zero crossings is not guaranteed. Self-loops retain Cytoscape's
loop renderer and are outside the orthogonal routing guarantee. The router is aimed
at small scenes, with explicit activity/connection limits before matching and routing.

## Declarative placement with Z3

In Spatial scene, **Placement → Constraints (Z3)** compares solver placement with
the existing **Template lanes** baseline. `?layout=spatial&solver=z3#graph` opens the
solver view directly. **Why this layout?** lists the hard requirements and the
baseline/solver preference scores. This is an experiment in declarative placement;
role assignments and pattern matching occur before placement; compartment geometry,
candidate slot coordinates and orthogonal routing remain procedural. Panel mode
uses three configured hard rules (slots, containment and separation), with no
membrane attachment or inferred module geometry.

The editable DSL is
[`spatial-constraints.json`](../src/amigo3/spatial-constraints.json), compiled by
[`spatial.py`](../src/amigo3/spatial.py). For example:

```json
{
  "id": "membrane_attachment",
  "op": "attached_to",
  "where_region": "membrane",
  "boundary": "membrane",
  "description": "Center membrane activity cards on the membrane boundary."
}
```

The eight hard rules select slots in the assigned region, enforce containment,
attach membrane activities, constrain cytoplasmic-side activities near the boundary,
separate cards, keep receptor/coreceptor members adjacent, and place signaling
assemblies below their receptor parent, and contain nested regions within their
declared display parent. Glyph region and role are fixed inputs, not solver variables.
Unresolved activities can only exchange slots in the unresolved area. Z3 does not
choose biological locations, infer cell identity, or turn causal edges into transport.

Preferences are minimized **lexicographically in JSON array order**:

1. Align a ligand to the center of its receptor/coreceptor pair, when present.
2. Center a signaling assembly below its receptor parent.
3. Align other causally connected ligand and receptor roles horizontally.
4. Prefer forward causal flow within each region (left to right, then next row).
5. Shorten center-to-center Manhattan connection lengths.
6. Minimize displacement from supplied previous positions, defaulting to the baseline.

Reordering the preference array changes the priority policy. Connection length is
a placement proxy, not the length of the final routed edge. Parallel assertions
remain separate in the diagram but identical source/target pairs count once in
the placement objectives. Crossings and bends are not Z3 objectives yet.
This uses [Z3's lexicographic optimization](https://microsoft.github.io/z3guide/docs/optimization/combiningobjectives/),
so improving a later preference cannot worsen an earlier optimum.

The final objective minimizes the slot-index vector in sorted activity-ID order,
giving a unique placement when preferences tie. Identical inputs include the same
scaffold and previous-position preferences. The response records the template hash
and solver version for reproducibility. When time runs out before the optimum is
proven, the best arrangement found so far is used only if it meets every hard rule
and scores better than the baseline, and the page says that it is not proven optimal.
Such an arrangement can differ between runs.

`POST /api/spatial/layout` accepts a fixed scene, baseline positions and optional
`previous` positions or `pins`. It uses the server-owned template; it accepts no
client formulas or template code. Inputs are limited to 24 glyphs and 256 edges.
Feasibility checking and optimization each have a three-second solver budget. That is
wall-clock time, so the server solves at most one layout per two CPUs at once; a
request that waits more than eight seconds for its turn gets `unknown`. Proven results
(`optimal`, `unsat`) of the last 256 different requests are kept and reused.
Requests use independent Z3 contexts. With about ten or more cards in one region the
proof usually does not finish in time. The response is one of:

* `optimal`: positions, ranked objective values, baseline values, and rule descriptions.
* `feasible`: the same fields plus a `reason`, for an arrangement that is not proven optimal.
* `unsat`: named conflicting hard rules/pins from an unsatisfiable core. This core
  explains a conflict but is not promised to be minimal.
* `unknown`: an explicit reason; no coordinates. Nothing better than the baseline was found.

The viewer routes and independently validates the result. Service failures,
conflicts, timeouts or invalid results retain the lane baseline and explain the
fallback. Switching views cancels the request and ignores late responses. Server
work is still bounded by its solver budgets.

### Four-model comparison

The reproducible experiment uses the frozen models and vendored Dagre ordering:

```sh
uv run python scripts/compare_spatial_layouts.py --output docs/spatial-layout-comparison.json
```

[Recorded curated-comparison results](spatial-layout-comparison.json) show all four models solved to
proven optima and passed the independent routing/placement validator. On the recorded
local run, solving took 17–477 ms per model. The IL-1β scene retains the three
module contexts and satisfies receptor/coreceptor adjacency and intracellular
assembly placement. The objectives are geometric proxies; an optimum is not a
claim of universally best readability.
The insulin model retains all nine unresolved activities. Times depend on hardware;
this four-model experiment is not a scaling benchmark or a human readability study.

![Curated IL-1β comparison with Z3 placement](images/gocam-spatial-z3.png)

The next declarative step is to generalize these curated modules and describe
compartment geometry, then compare candidate orientations/attachments. A broader solver need not own the
router; routing could also be replaced independently after evaluating ELK.

## Failure reports as QA/QC

Match and constraint failures could provide useful QA/QC candidates, but their
meaning must be distinguished:

| Finding | Interpretation |
| --- | --- |
| Location, membrane side or cell context absent | Underspecification; retain uncertainty, not necessarily an error |
| Expected pattern cannot match | Candidate for review, or an unsupported pattern; do not force a scene |
| Source assertions contradict explicit biological constraints | Potential model inconsistency, with the exact assertions and constraints attached |
| Bound example no longer matches | Fixture drift or changed model; not evidence by itself that the model is wrong |
| Layout constraints unsatisfiable, routing fails, or solver times out | Drawing/template/solver limitation; not a biological contradiction |

A causal edge between compartments is not itself evidence of transport, a missing
transport annotation, or an error. Likewise, edge crossings measure the drawing,
not biological correctness. Z3 unsat cores become biological QA evidence only
when their constraints encode justified biological semantics; the current solver
primarily constrains drawing positions.

A future diagnostic should identify the rule, affected activity/assertion IDs,
supporting evidence, severity, and whether it concerns source completeness,
biological consistency, template coverage or layout. The current prototype reports structured `missing_location`,
`no_supported_compartment` and `ambiguous_region` diagnostics, plus changed module
support and solver/layout failures;
it does not implement general biological QA/QC.

## Additional model gallery

[Three additional samples](spatial-samples.md) exercise extracellular inhibition,
multiple receptors, unsupported chromatin and ontology-supported nuclear regions and missing locations. Their
preview bindings are generated from frozen GO ancestry in a test-only harness;
they do not extend the runtime catalog.

## Next extensions

1. Extend beyond causal motifs to supported complex/transport module patterns,
   retaining explicit biological evidence and handling competing module compositions.
2. Give spatial regions explicit cell/compartment instance identity and boundary
   adjacency. Add nested organelles without treating ontology ancestry as geometry.
3. Add transport templates with cargo and source/destination roles and distinct
   transport edges. Vesicular movement must preserve cargo topology.
4. Compose two-cell scenes using explicit sending/receiving contexts. A cell type
   alone cannot identify a cell instance.

## Verification

For future extensions, the repo-local
[`extend-spatial-knowledge` skill](../.agents/skills/extend-spatial-knowledge/SKILL.md)
describes how to diagnose gaps, ground display policy, capture fixtures and verify
the running preview.

`tests/test_spatial_scene.py` runs the independent compiler and validator against all
four snapshots and changed-source cases using Node. Browser tests cover selection,
location evidence, exact activity/edge retention, spatial PNG export, view switching,
mobile reload, and template loading failure. Existing causal graph tests continue
to check layout, inhibition arrows, large models, self-loops, and fallback tables.
`tests/test_spatial_constraints.py` checks real-model optima, independent validation,
canonical solutions under reordered/concurrent requests, conflicting pins, edited
rules, module roles/parent validation, unsupported module fallbacks, unproven and unknown
solver results, the limit on simultaneous solves, reuse of proven results, and API input
validation. `tests/test_spatial_organelles.py` solves the largest fixture at the production
budget. Browser tests also cover solver switching/reset,
unproven/unavailable/conflicting/unknown responses and late results.

```sh
uv run pytest tests/test_spatial_scene.py tests/test_spatial_constraints.py tests/test_web_assets.py
AMIGO3_TEST_BROWSER=1 uv run pytest tests/browser/test_graph.py tests/browser/test_spatial.py
```

`tests/test_spatial_ontology.py` checks the actual chromatin/nuclear-chromosome
distinction, directed traversal, ambiguous regions, graph extraction, API bounds
and nested-region constraints. The sample renderer also checks ontology path
provenance in the browser inspector.

`tests/test_spatial_configuration.py` checks configuration-only extension and
renaming across the JavaScript and Python engines. The browser also checks that
a missing scene configuration retains the causal view.

`tests/test_spatial_matching.py` exercises automatic matching on seven real model
snapshots, renamed IDs, unsupported/reversed edges, invalid function traversal,
ambiguous roles, missing ontology and compartment panels. Browser regressions
exercise automatic mode independently of the example catalog, its provenance
inspector, Z3, PNG export and the no-pattern fallback.
