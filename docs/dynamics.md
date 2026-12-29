# Module dynamics: simulate and perturb

Every module page with signed connections has a **Dynamics** tab. It runs one of two
engines, chosen by the module's executable models: a Boolean network (below), and for
modules with a `CONSTRAINT_BASED` model a steady-state [flux engine](#flux-engine-constraint-based-models).

The Boolean engine
(`/modules/{id}#dynamics`) reads the module's `connections` as a Boolean network,
animates it, and lets you knock out or force on any step and see what changes. It is the
browser counterpart of ai-gene-review's
[BOOLEAN_MODELS](https://ai4curation.io/ai-gene-review/projects/BOOLEAN_MODELS.html)
project and uses the same translation as `ai-gene-review module-to-bnet`.

API: `GET /api/boolean?module=MODULE:x` returns the variables (rule, regulators, input
flag, named members resolved to loaded genes), the signed edges, and BoolNet `.bnet` text.

## Translation

- **Variables** are the module elements that appear as connection endpoints. A
  container node with internal wiring is flattened: an edge into it activates its entry
  children, and an edge out of it leaves from its exit children. Pure inhibitor tiers
  (a GAP) are neither. A container without internal wiring is one lumped step, unless one
  of its descendants is itself an endpoint.
- **IDs**: an element must not share its ID with one inside it. If the connections reach
  such a pair, the build stops and names the module and the ID.
- **Signs**: `CAUSES`, `PRECEDES`, `PROVIDES_INPUT_FOR`, `HAS_INPUT`, `HAS_OUTPUT` and
  `POSITIVELY_REGULATES` activate; `NEGATIVELY_REGULATES` inhibits; `PART_OF` is ignored.
- **Rules** follow the CaSQ default (PMID:32403123): OR the activators, AND NOT the
  inhibitors, unless the step declares `activation_logic` (an `all_of`/`any_of`/`none_of`
  tree), which then becomes its rule. Regulators listed under `omitted_regulators` stay
  in the graph as dotted edges but play no part in the rule. A declaration that is
  inconsistent with the wiring is reported on the tab, and that step alone uses the
  default rule (ai-gene-review refuses to translate such a module). A step with no
  incoming edge is an **input** that you set.
- **Self-regulation** is not part of the translation: a connection that resolves to one step
  acting on itself has no effect, and the tab lists it.

`src/amigo3/boolean.py` is a port of `ai_gene_review.module_boolean`. It and the browser
engine run ai-gene-review's shared conformance fixtures, vendored in
`tests/fixtures/boolean/conformance/` (`tests/test_boolean_conformance.py`). Each case
pins rules, signed edges, per-scenario rules and variables, and the attractors with inputs
free and under every scenario. Across the whole module set, the port matched
`module-to-bnet` on all 574 translating modules and every scenario network at aigr
`6987a3bd0`.

## Curated scenarios

A module's `executable_models` (Boolean, `DERIVED_FROM_MODULE`) can carry curated
scenarios: elements held on or off, connections removed for a counterfactual, and the
expected outcome (attractor kind and count; elements that stay on, stay off or
oscillate). See ai-gene-review's
[EXECUTABLE_MODELS](https://ai4curation.io/ai-gene-review/projects/EXECUTABLE_MODELS.html).
The tab's **Scenario** picker loads one. Settings on inputs set the inputs, settings on
regulated steps become knockouts or forced-on perturbations, and removed connections
change the rules and are drawn dotted. A step that a removal leaves with no connection
at all is held off and faded, matching ai-gene-review, which drops it from the scenario's
network. A removal that turns a container into one step changes which steps exist; the tab
cannot draw that network yet, so it reports the scenario as unsupported instead of
simulating it. Each expectation is checked in the browser over
every attractor, as ai-gene-review's validator does, and shown as ✓ or ✗. Changing the
settings afterwards is flagged; the checks still describe the curated run. The page
opens on the first scenario whose expected outcome cycles, or on free play when there
are no scenarios. The scenario is kept in the URL (`scenario=`).

## Interaction

- **Play / Step / Reset** run the network from the resting state, in which every
  regulated step is off and inputs and perturbations are at their set values. Updates
  are asynchronous by default: each tick flips one randomly chosen step whose rule
  disagrees with its current value. Synchronous mode flips all of them at once, which
  is deterministic but can create cycles that asynchronous updating does not have.
- **Live state** colouring shows on/off steps. Edges whose source is on are drawn in
  green (activating) or red (inhibiting), and the step that just changed is
  highlighted. The timeline keeps the last 90 updates.
- **Perturb**: click a step (or search for a gene symbol or step name), then choose
  **Knock out** or **Force on**. Double-clicking a node cycles through normal, knocked
  out and forced on. Perturbations made during a run take effect at once, and inputs
  can be switched on and off. A step played by several genes is one role in the model,
  so perturbing it removes or forces all of them together.
- **Long-run behaviour** compares, for each step, the attractors reachable from the
  resting state with and without your perturbations. A step either stays on, stays
  off, cycles, or depends on history (it differs between reachable attractors). For
  up to 18 free steps this is exact: the terminal strongly connected components of the
  asynchronous state graph. Larger networks are estimated from 64 long asynchronous runs.
  Runs that settle into the same steady state or the same cycle count as one attractor, so
  "cycles" means the step alternates within a run and "depends on history" that runs settle
  differently. An outcome that only a few percent of trajectories reach can be missed.
  **Colour by effect** paints the network up, down or changed relative to the
  unperturbed module.
- The settings are kept in the URL (`scenario`, plus `on`, `off`, `ko`, `oe` and
  `normal` relative to it), so a
  perturbation can be bookmarked or shared. The `.bnet` can be downloaded for
  BoolNet, PyBoolNet, biodivine-aeon or GINsim.

## Flux engine (constraint-based models)

A module whose `executable_models` include a `CONSTRAINT_BASED` model
(`derivation: DERIVED_FROM_MODULE`) opens its Dynamics tab on a second engine, **Flux balance
(FBA)**; the Boolean network stays one click away (`engine=boolean`). It is the browser
counterpart of ai-gene-review's `module_fba` (ai4curation/ai-gene-review#6282) and solves the
same model.

API: `GET /api/fba?module=MODULE:x` returns the compiled model (reactions, gene levels,
handoffs), the unperturbed solution, every curated scenario solved and checked at request
time, the solver parameters, and the curated participants of each step and gene level
resolved to loaded genes.

### Translation

- **Reactions** are the elements joined by metabolite handoffs (`PROVIDES_INPUT_FOR`,
  `HAS_INPUT`, `HAS_OUTPUT`), after the same container flattening as the Boolean translation.
  Each reaction passes on what it receives (steady state); a reaction with no incoming handoff
  takes up substrate from one shared uptake budget, one with no outgoing handoff exports.
  `PRECEDES` and `CAUSES` order steps but carry no metabolite, so they carry no flux.
- **Regulators** are elements joined only by `POSITIVELY_REGULATES` or `NEGATIVELY_REGULATES`.
  An inhibitor that is on, or an activator that is off, closes the step it regulates (or its
  declared `activation_logic` decides); a reaction that inhibits another reaction competes
  with it and cuts its capacity to a quarter, however many handoffs lead into it.
- **Capacity** is the step's upper bound (100, or 15 for an `optional` part) times its
  gene–protein–reaction level: complex subunits (`protein_complex.active_units`) take the
  minimum, isozymes and alternative variants add up to at most 1. Separate annotons on a step
  are alternatives; gene products that are needed together are units of one complex. A step
  that is not expanded needs all its parts except the `optional` ones, which do not stand in
  for the others either; a step with nothing but optional parts needs any one of them. A gene
  or step level of 0 is a knockout, 1 wild type and 2 a doubling (E-Flux).
- **Fluxes** are the exact two-stage parsimonious FBA optimum: maximise export, then minimise
  total flux, optional side branches costing three times as much. Each reaction carries one
  pool, so the linear program is a min-cost maximum flow, solved exactly in the browser
  (`web/fba-engine.js`) and at build time (`src/amigo3/fba.py`). Where routes are equally
  cheap the optimum is not unique and the first declared route is filled first.
- **Mass balance**: the tab reports whether flux in equals flux out at every reaction and
  total uptake equals total export. Handoffs have unit stoichiometry, so this checks the
  solver, not carbon or cofactor balance.

`src/amigo3/fba.py` and `web/fba-engine.js` run fixtures generated by ai-gene-review itself
(`tests/fixtures/fba/conformance`, `tests/test_fba_conformance.py`): the compiled model, the
unperturbed solution, the solution under a knockout, half and doubled level of every reaction
and gene level, and every curated scenario. Across the whole module set at aigr `fdbda151d` (972 modules, 488
with a flux network), the port gave the same fluxes for the baseline and every single
knockout.

### Scenarios and interaction

- **Scenario pills** load a curated scenario: its settings (steps or gene levels on, off or
  at a level), removed connections (the scenario's network is recompiled and solved on its
  own), and expectations: elements that carry flux (`expected_active`), carry none
  (`expected_inactive`), or carry more flux than the next (`expected_outcome_order`). Each is
  checked live against what the tab shows, as ai-gene-review's validator does; the ✓ or ✗ on
  a pill is the server's check of the curated settings.
- **Levels**: every reaction step and the gene levels below it (isozymes, complex subunits,
  alternative variants) have a 0–200% slider; regulators have Default / Off / On. Moving a
  slider pins that element (× returns it to its default). The **uptake budget** scales the
  supply. The network colours steps that carry flux, draws handoffs with width proportional to
  flux (several handoffs between the same two steps are one arrow with their total), and can
  instead colour by change against the unperturbed module.
- The state is kept in the URL: `engine=fba`, `fscenario`, `level=id:value,...` (values
  `off`, `on` or a level, relative to the scenario), `unset` (scenario settings cleared),
  `uptake`.
- The research chat's `module_flux` tool solves the same model: a scenario, knockouts or
  levels on top of it, and returns fluxes sorted by change against the reference run, the
  mass balance and any curated expectation the run breaks.

### Search

Modules carry `has_fba_model`, `fba_status` (`no_model`, `no_flow`, `structure_problems`,
`no_steady_flux`, `scenario_failures`, `solves`), `fba_reaction_count`,
`fba_gene_level_count`, `fba_scenario_count` and `fba_scenarios_passing`, computed at build
time from exactly what the tab solves. The **Dynamics** display preset shows them and
**Flux (FBA) models first** sorts by them.

## Caveats

- A cycling attractor means "no sustained steady state", for example a pulse or
  adaptation under negative feedback. It is not a prediction that cells oscillate.
- This is a qualitative reading of the curated wiring, not a kinetic model. Rule
  combination is a convention: the module schema cannot yet say "needs all inputs"
  or "the activator dominates" (see BOOLEAN_MODELS `schema_gaps.md`).
- Inputs that only inhibit (a GAP, a phosphatase pool) default to off, so the default
  scenario is "stimulated, brakes released".
- Modules with more than 64 variables are not simulated; their rules are shown.
