/* Steady-state flux (pFBA / E-Flux) on a module's compiled constraint-based model.
   A port of ai-gene-review's templates/fba_solver.js, step for step the same as
   amigo3.fba.simulate: GPR capacities, regulator gating, reaction and handoff bounds,
   then the exact two-stage pFBA optimum as a min-cost maximum flow.
   Pure functions, no DOM; tests/test_fba_conformance.py runs them under node. */
const AmigoFbaEngine = (() => {
  const EPS = 1e-6;
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const round = (v, digits) => { const f = 10 ** digits; return Math.round(v * f) / f; };
  const level = v => typeof v === 'boolean' ? (v ? 1 : 0) : Math.max(0, Number(v));

  // GPR tree capacity: complex subunits (all_of) take the minimum, isozymes (any_of) add up to at most 1.
  function gpr(expr, levels, resolved) {
    if (!expr || typeof expr !== 'object') return 1;
    if (expr.element !== undefined && expr.element !== null) {
      const id = String(expr.element);
      const sub = expr.sub_logic && typeof expr.sub_logic === 'object' ? gpr(expr.sub_logic, levels, resolved) : 1;
      return (resolved[id] = Math.max(0, (has(levels, id) ? levels[id] : 1) * sub));
    }
    if (has(expr, 'all_of')) { const s = (expr.all_of || []).map(x => gpr(x, levels, resolved)); return s.length ? Math.min(...s) : 1; }
    if (has(expr, 'any_of')) { const s = (expr.any_of || []).map(x => gpr(x, levels, resolved)); return s.length ? Math.min(1, s.reduce((a, b) => a + b, 0)) : 1; }
    return 1;
  }

  // activation_logic: a flow input counts as present, a competing inhibitor as absent.
  function logic(expr, active, flowInputs, competing) {
    if (expr.element !== undefined && expr.element !== null) {
      const v = String(expr.element);
      if (competing.includes(v)) return false;
      return flowInputs.includes(v) || Boolean(active[v]);
    }
    const op = ['all_of', 'any_of', 'none_of'].find(k => expr[k] && expr[k].length);
    if (op === undefined) return true;
    const subs = expr[op].filter(s => s && typeof s === 'object').map(s => logic(s, active, flowInputs, competing));
    return op === 'none_of' ? !subs.some(Boolean) : op === 'all_of' ? subs.every(Boolean) : subs.some(Boolean);
  }

  function gated(item, active) {
    if (item.activation_logic) return !logic(item.activation_logic, active, item.flow_inputs, item.competing_inhibitors);
    return item.gate_activators.some(g => has(active, g) && !active[g]) || item.gate_inhibitors.some(g => Boolean(active[g]));
  }

  function resolveActive(model, settings, caps) {
    const blocked = r => r.is_flow_stage && (has(caps, r.id) ? caps[r.id] : 1) <= EPS;
    const active = {};
    for (const r of model.reactions) {
      if (has(settings, r.id)) { const v = settings[r.id]; active[r.id] = typeof v === 'boolean' ? v : Number(v) > EPS; }
      else active[r.id] = blocked(r) ? false : Boolean(r.default_active);
    }
    for (let i = 0; i < model.reactions.length + 1; i++) {
      let changed = false;
      for (const r of model.reactions) {
        if (has(settings, r.id)) continue;
        const next = blocked(r) ? false : gated(r, active) ? false : Boolean(r.default_active);
        if (active[r.id] !== next) { active[r.id] = next; changed = true; }
      }
      if (!changed) return {active, converged: true};
    }
    return {active, converged: false};
  }

  function minCostMaxFlow(n, arcs, source, sink) {
    const head = [], residual = [], cost = [], adjacency = Array.from({length: n}, () => []);
    for (const [tail, hd, cap, c] of arcs) {
      adjacency[tail].push(head.length); head.push(hd); residual.push(cap); cost.push(c);
      adjacency[hd].push(head.length); head.push(tail); residual.push(0); cost.push(-c);
    }
    for (;;) {
      const dist = new Array(n).fill(Infinity), via = new Array(n).fill(-1);
      dist[source] = 0;
      for (let it = 0; it < n - 1; it++) {
        let changed = false;
        for (let u = 0; u < n; u++) {
          if (dist[u] === Infinity) continue;
          for (const a of adjacency[u]) {
            if (residual[a] > EPS && dist[u] + cost[a] < dist[head[a]]) { dist[head[a]] = dist[u] + cost[a]; via[head[a]] = a; changed = true; }
          }
        }
        if (!changed) break;
      }
      if (dist[sink] === Infinity) break;
      let push = Infinity;
      for (let v = sink; v !== source; v = head[via[v] ^ 1]) push = Math.min(push, residual[via[v]]);
      for (let v = sink; v !== source; v = head[via[v] ^ 1]) { residual[via[v]] -= push; residual[via[v] ^ 1] += push; }
    }
    return arcs.map((_, i) => residual[2 * i + 1]);
  }

  function solvePfba(model, bounds, edgeBounds, uptake, params) {
    const flow = model.reactions.filter(r => r.is_flow_stage), index = {};
    flow.forEach((r, k) => { index[r.id] = k; });
    const inNode = id => 2 * index[id] + 1, outNode = id => 2 * index[id] + 2;
    const source = 0, sink = 2 * flow.length + 1, supply = sink + 1;
    const arcs = [[supply, source, Math.max(0, uptake), 0]];
    for (const e of model.entry_reactions) if (has(index, e)) arcs.push([source, inNode(e), Infinity, 0]);
    const rxnArc = {}, edgeArc = {};
    for (const r of flow) {
      rxnArc[r.id] = arcs.length;
      arcs.push([inNode(r.id), outNode(r.id), bounds[r.id], r.is_optional_branch ? params.optional_branch_flux_cost : params.core_flux_cost]);
    }
    model.transitions.forEach((t, i) => {
      if (edgeBounds[i] > EPS && has(index, t.source) && has(index, t.target)) { edgeArc[i] = arcs.length; arcs.push([outNode(t.source), inNode(t.target), edgeBounds[i], 0]); }
    });
    for (const t of model.effective_terminals) if (has(index, t)) arcs.push([outNode(t), sink, Infinity, 0]);
    const flows = minCostMaxFlow(sink + 2, arcs, supply, sink);
    const fluxes = {};
    for (const id of Object.keys(rxnArc)) fluxes[id] = flows[rxnArc[id]];
    return {fluxes, edgeFlux: model.transitions.map((_, i) => has(edgeArc, i) ? flows[edgeArc[i]] : 0)};
  }

  // settings: element id -> true/false or a level (1 = wild type, 0 = knockout, 2 = doubled).
  function simulate(model, params, settings = {}, uptake = params.uptake_rate) {
    const levels = {}, caps = {};
    for (const g of model.gpr_elements) levels[g.id] = has(settings, g.id) ? level(settings[g.id]) : (g.default_active ? 1 : 0);
    for (const r of model.reactions) {
      if (!r.is_flow_stage) continue;
      let cap = r.gpr_logic ? gpr(r.gpr_logic, levels, caps) : 1;
      if (has(settings, r.id)) cap *= level(settings[r.id]);
      caps[r.id] = round(cap, 6);
    }
    for (const g of model.gpr_elements) if (!has(caps, g.id)) caps[g.id] = round(levels[g.id], 6);
    const {active, converged} = resolveActive(model, settings, caps);
    const capacity = r => {
      let ub = r.upper_bound * (has(caps, r.id) ? caps[r.id] : 1);
      for (const i of r.competing_inhibitors) if (active[i]) ub *= params.competing_inhibitor_factor;
      for (const m of r.positive_modulators) { if (active[m]) ub *= params.positive_regulator_boost; else if (!r.activation_logic) ub = 0; }
      return Math.max(0, ub);
    };
    const bounds = {};
    for (const r of model.reactions) bounds[r.id] = r.is_flow_stage && active[r.id] ? capacity(r) : 0;
    // The target's bound already carries its inhibitors and modulators.
    const edgeBounds = model.transitions.map(t => (!active[t.source] || !active[t.target] || gated(t, active)) ? 0 : Math.min(bounds[t.source], bounds[t.target]));
    const {fluxes, edgeFlux} = solvePfba(model, bounds, edgeBounds, uptake, params);
    for (const r of model.reactions) if (!has(fluxes, r.id)) fluxes[r.id] = 0;
    const entries = new Set(model.entry_reactions), terminals = new Set(model.effective_terminals), residuals = {};
    for (const r of model.reactions.filter(x => x.is_flow_stage)) {
      let into = 0, out = 0;
      model.transitions.forEach((t, i) => { if (edgeBounds[i] > EPS) { if (t.target === r.id) into += edgeFlux[i]; if (t.source === r.id) out += edgeFlux[i]; } });
      residuals[r.id] = round((entries.has(r.id) ? fluxes[r.id] : into) - (terminals.has(r.id) ? fluxes[r.id] : out), 6);
    }
    const sum = ids => round(ids.reduce((a, id) => a + (fluxes[id] || 0), 0), 4);
    const rounded = o => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, round(v, 4)]));
    return {
      element_active: active, gpr_capacities: caps, reaction_bounds: rounded(bounds), reaction_fluxes: rounded(fluxes),
      transition_fluxes: model.transitions.map((t, i) => ({source: t.source, target: t.target, upper_bound: round(edgeBounds[i], 4), flux: round(edgeFlux[i], 4)})),
      mass_balance_residuals: residuals, max_residual: Math.max(0, ...Object.values(residuals).map(Math.abs)),
      total_uptake_flux: sum(model.entry_reactions), total_export_flux: sum(model.effective_terminals), converged,
    };
  }

  // A reaction carries flux; a regulator is on; a gene level has capacity in a reaction that carries flux.
  function carries(model, sim, id) {
    const r = model.reactions.find(x => x.id === id);
    if (r) return r.is_flow_stage ? (sim.reaction_fluxes[id] || 0) > EPS : Boolean(sim.element_active[id]);
    const g = model.gpr_elements.find(x => x.id === id);
    return Boolean(g) && (sim.gpr_capacities[id] || 0) > EPS && (sim.reaction_fluxes[g.reaction_id] || 0) > EPS;
  }

  // Curated expectations, checked as ai-gene-review's validator does: [{ok, element, text}].
  function check(model, sim, scenario) {
    const out = [], flux = id => sim.reaction_fluxes[id] || 0;
    for (const id of scenario.expected_active || []) out.push({ok: carries(model, sim, id), element: id, text: 'carries flux'});
    for (const id of scenario.expected_inactive || []) out.push({ok: !carries(model, sim, id), element: id, text: 'carries no flux'});
    const order = scenario.expected_outcome_order || [];
    for (let i = 0; i + 1 < order.length; i++) out.push({ok: flux(order[i]) > flux(order[i + 1]) + EPS, element: order[i], other: order[i + 1], text: 'carries more flux than'});
    return out;
  }

  return {simulate, carries, check, EPS};
})();
if (typeof module !== 'undefined') module.exports = AmigoFbaEngine;
