/* Module dynamics, flux engine: solve a module's constraint-based (FBA / pFBA / E-Flux) model
   in the browser, run curated scenarios, and set gene and step levels from knockout to doubled. */
const AmigoFba = (() => {
  const E = AmigoFbaEngine;
  const {esc, download} = AmigoCommon;
  const fmt = v => (Math.abs(v) < 1e-9 ? 0 : v).toFixed(Math.abs(v) >= 100 ? 0 : 1);
  const short = (text, n) => text.length > n ? text.slice(0, n - 1) + '…' : text;
  let S = null;

  const shell = () => `<p class="section-note">The module's metabolite handoffs (<code>PROVIDES_INPUT_FOR</code>, <code>HAS_INPUT</code>, <code>HAS_OUTPUT</code>) read as a steady-state flux network: every step passes on what it receives, so knocking out a step stops its whole unbranched route and reroutes flux at upstream branch points. A step's capacity follows its gene–protein–reaction tree: complex subunits limit together, isozymes and alternatives add up. Fluxes are the parsimonious FBA optimum (maximum export, then least total flux), solved exactly here as ai-gene-review does. Handoffs have unit stoichiometry, so fluxes are relative to the uptake budget and carbon and cofactors are not balanced.</p>
  <div id="fba-body"><p id="fba-status" role="status" aria-live="polite">Loading the flux model…</p></div>`;

  const layout = () => `
    <div id="fba-model-box" class="fba-model"></div>
    <div class="fba-pills" role="group" aria-label="Scenario" id="fba-pills"></div>
    <div id="fba-scenario" class="bool-scenario fba-scenario"></div>
    <div class="bool-toolbar" role="toolbar" aria-label="Flux controls">
      <label>Uptake budget <input id="fba-uptake" type="range" min="0" max="200" step="5" aria-label="Uptake budget"> <output id="fba-uptake-value"></output></label>
      <label>Colour by <select id="fba-view"><option value="flux">flux</option><option value="change">change vs unperturbed</option></select></label>
      <button type="button" id="fba-reset">Reset to scenario</button>
      <span id="fba-balance" class="fba-balance" role="status" aria-live="polite"></span>
    </div>
    <div class="bool-main">
      <div class="bool-canvas-wrap"><div id="fba-canvas" class="bool-canvas" role="img" aria-label="Reaction network of the module with steady-state fluxes. The table below lists the same fluxes."></div>
        <div class="bool-legend"><span><i class="fl-on"></i>carries flux</span><span><i class="fl-off"></i>no flux</span><span><i class="fl-entry"></i>uptake step</span><span><i class="fl-terminal"></i>export step</span><span><i class="fl-reg"></i>regulator</span><span>edge width ∝ flux</span><span><i class="lg-ko"></i>knocked out</span></div>
      </div>
      <aside class="bool-side">
        <section><h3>Gene and step levels</h3><input id="fba-find" type="search" placeholder="Filter by gene or step…" aria-label="Filter levels by gene or step">
          <p class="muted fba-hint">0% knocks out, 100% is wild type, 200% doubles (E-Flux). A step's level scales its capacity; a gene's level scales its share of the step.</p>
          <div id="fba-levels" class="fba-levels"></div></section>
      </aside>
    </div>
    <h3 class="bool-h">Steady-state fluxes</h3>
    <div class="table-scroll"><table class="bool-effects fba-table"><thead><tr><th>Step</th><th>Genes</th><th>Capacity</th><th>Flux</th><th>Unperturbed</th><th>Change</th></tr></thead><tbody id="fba-fluxes"></tbody></table></div>
    <details class="bool-bnet"><summary>Gene–protein–reaction rules and model JSON</summary><div id="fba-gpr"></div><button type="button" id="fba-download">Download model JSON</button></details>`;

  // ---------- state ----------
  const model = () => S.scenario?.model || S.data.model;
  const reaction = id => model().reactions.find(r => r.id === id);
  const label = id => esc(reaction(id)?.label || model().gpr_elements.find(g => g.id === id)?.label || id);
  const genesOf = id => {
    const linked = (S.data.members?.[id] || []).flatMap(m => m.genes.map(g => ({...g, member: m.id})));
    if (linked.length) return linked;
    const curated = reaction(id)?.representative_genes || model().gpr_elements.find(g => g.id === id)?.representative_genes || [];
    return curated.map(symbol => ({symbol}));
  };
  const geneHtml = id => {
    const seen = new Set();
    return genesOf(id).filter(g => !seen.has(g.gene_id || g.symbol) && seen.add(g.gene_id || g.symbol)).slice(0, 6)
      .map(g => g.gene_id ? `<a href="/genes/${encodeURIComponent(g.gene_id)}">${esc(g.symbol || g.gene_id)}</a>` : esc(g.symbol)).join(', ');
  };
  const scenarios = () => S.modelEntry?.scenarios || [];
  const sameValue = (a, b) => a === b || (typeof a !== 'boolean' && typeof b !== 'boolean' && Math.abs(a - b) < 1e-9);

  function useScenario(id) {
    S.scenario = scenarios().find(s => s.id === id) || null;
    S.settings = {...(S.scenario?.settings || {})};
    S.uptake = S.data.parameters.uptake_rate;
  }

  const encode = v => v === true ? 'on' : v === false ? 'off' : String(Math.round(v * 100) / 100);
  const decode = v => v === 'on' ? true : v === 'off' ? false : Math.max(0, Math.min(2, Number(v)));

  function readUrl() {
    const p = new URLSearchParams(location.search);
    if (p.get('fmodel')) S.modelEntry = S.data.models.find(m => m.id === p.get('fmodel')) || S.modelEntry;
    useScenario(p.has('fscenario') ? p.get('fscenario') : '');
    const known = new Set([...model().reactions.map(r => r.id), ...model().gpr_elements.map(g => g.id)]);
    for (const item of (p.get('level') || '').split(',').filter(Boolean)) {
      const [id, v] = item.split(':');
      if (known.has(id) && v !== undefined && !Number.isNaN(Number(decode(v)))) S.settings[id] = decode(v);
    }
    for (const id of (p.get('unset') || '').split(',')) delete S.settings[id];
    if (p.has('uptake')) S.uptake = Math.max(0, Math.min(1000, Number(p.get('uptake')) || 0));
  }

  function writeUrl() {
    const p = new URLSearchParams(location.search), base = S.scenario?.settings || {};
    p.set('engine', 'fba');
    if (S.data.models.length > 1) p.set('fmodel', S.modelEntry.id); else p.delete('fmodel');
    if (S.scenario) p.set('fscenario', S.scenario.id); else p.delete('fscenario');
    const changed = Object.entries(S.settings).filter(([id, v]) => !(id in base) || !sameValue(base[id], v)).map(([id, v]) => `${id}:${encode(v)}`);
    const unset = Object.keys(base).filter(id => !(id in S.settings));
    changed.length ? p.set('level', changed.join(',')) : p.delete('level');
    unset.length ? p.set('unset', unset.join(',')) : p.delete('unset');
    S.uptake !== S.data.parameters.uptake_rate ? p.set('uptake', String(S.uptake)) : p.delete('uptake');
    const query = p.toString();
    history.replaceState(null, '', location.pathname + (query ? '?' + query : '') + location.hash);
  }

  // ---------- solving ----------
  function solve({keepLevels = false} = {}) {
    S.sim = E.simulate(model(), S.data.parameters, S.settings, S.uptake);
    S.reference = E.simulate(S.data.model, S.data.parameters, {}, S.uptake);
    S.checks = S.scenario ? E.check(model(), S.sim, S.scenario) : [];
    pills(); scenarioPanel(); balance(); table(); network(); gprPanel();
    if (!keepLevels) levels();
    writeUrl();
  }

  // ---------- rendering ----------
  function pills() {
    const box = S.el.querySelector('#fba-pills');
    const pill = (id, text, extra = '') => `<button type="button" class="fba-pill" data-scenario="${esc(id)}" aria-pressed="${(S.scenario?.id || '') === id}">${text}${extra}</button>`;
    box.innerHTML = pill('', 'Unperturbed') + scenarios().map(s => pill(s.id, esc(short(s.label, 70)), s.passed ? ' <span class="chk-ok" title="Passes its curated checks in ai-gene-review\'s validator">✓</span>' : ' <span class="chk-fail" title="Fails its curated checks">✗</span>')).join('');
    box.querySelectorAll('[data-scenario]').forEach(b => b.onclick = () => { useScenario(b.dataset.scenario); render(); });
  }

  function modelBox() {
    const m = S.modelEntry, box = S.el.querySelector('#fba-model-box');
    const picker = S.data.models.length > 1 ? `<label>Model <select id="fba-model">${S.data.models.map(x => `<option value="${esc(x.id)}"${x.id === m.id ? ' selected' : ''}>${esc(x.title || x.id)}</option>`).join('')}</select></label>` : `<strong>${esc(m.title || m.id)}</strong>`;
    const flow = S.data.model.reactions.filter(r => r.is_flow_stage).length;
    const problems = [...S.data.model.structure_problems, ...S.data.model.skipped_connections.map(([s, p, t]) => `unsupported connection ${p} on ${s} → ${t}`)];
    box.innerHTML = `<p>${picker} <span class="muted">· ${flow} reaction steps · ${S.data.model.gpr_elements.length} gene levels · ${scenarios().length} curated scenarios</span></p>${m.description ? `<p class="section-note">${esc(m.description)}</p>` : ''}${problems.length ? `<p class="bool-warning" role="alert">${problems.map(esc).join('<br>')}</p>` : ''}`;
    const select = box.querySelector('#fba-model');
    if (select) select.onchange = () => { S.modelEntry = S.data.models.find(x => x.id === select.value); useScenario(''); render(); };
  }

  function scenarioPanel() {
    const box = S.el.querySelector('#fba-scenario'), sc = S.scenario;
    if (!sc) { box.innerHTML = '<p class="muted">Unperturbed: every step and gene at wild-type level, no curated expectations. Pick a scenario above, or set levels beside the network.</p>'; return; }
    const setting = ([id, v]) => `<li>${label(id)} <span class="pert-tag ${v === false || v === 0 ? 'pert-ko' : 'pert-oe'}">${v === true ? 'on' : v === false ? 'off' : Math.round(v * 100) + '%'}</span></li>`;
    const check = c => `<li class="chk chk-${c.ok ? 'ok' : 'fail'}">${c.ok ? '✓' : '✗'} ${label(c.element)} ${esc(c.text)}${c.other ? ' ' + label(c.other) : ''}</li>`;
    const changed = JSON.stringify(Object.entries(S.settings).sort()) !== JSON.stringify(Object.entries(sc.settings).sort()) || S.uptake !== S.data.parameters.uptake_rate;
    const evidence = sc.evidence.map(e => `<li>${e.source_id ? `<a href="/references/${encodeURIComponent(e.source_id)}">${esc(e.source_id)}</a> ` : ''}${esc(e.statement)}</li>`).join('');
    box.innerHTML = `${sc.description ? `<p>${esc(sc.description)}</p>` : ''}
      <div class="scn-cols"><div><h4>Settings</h4><ul>${Object.entries(sc.settings).map(setting).join('') || '<li class="muted">none</li>'}</ul>${sc.removed_connections.length ? `<h4>Connections removed</h4><ul>${sc.removed_connections.map(([a, b]) => `<li>${label(a)} → ${label(b)}</li>`).join('')}</ul>` : ''}</div>
      <div><h4>Curated expectations</h4><ul class="chk-list">${S.checks.map(check).join('') || '<li class="muted">none stated</li>'}</ul>${sc.failures.length ? `<p class="chk-fail">${sc.failures.map(esc).join('<br>')}</p>` : ''}</div></div>
      ${evidence ? `<details><summary>Evidence (${sc.evidence.length})</summary><ul>${evidence}</ul></details>` : ''}
      ${changed ? '<p class="section-note">You have changed this scenario\'s settings; the expectations are checked against what you see now.</p>' : ''}`;
  }

  function balance() {
    const s = S.sim, ok = s.max_residual <= E.EPS && s.converged;
    S.el.querySelector('#fba-balance').innerHTML = `<span class="${ok ? 'chk-ok' : 'chk-fail'}">${ok ? '✓ mass balanced' : s.converged ? '✗ not balanced' : '✗ regulator gating did not settle'}</span> · uptake ${fmt(s.total_uptake_flux)} = export ${fmt(s.total_export_flux)}${s.max_residual > E.EPS ? ` · max residual ${s.max_residual}` : ''}`;
    S.el.querySelector('#fba-uptake').value = Math.min(200, S.uptake);
    S.el.querySelector('#fba-uptake-value').textContent = fmt(S.uptake);
  }

  // A slider per reaction step, its gene levels beneath it; regulators are switches.
  function levels() {
    const box = S.el.querySelector('#fba-levels'), filter = S.el.querySelector('#fba-find').value.trim().toLowerCase();
    const matches = id => !filter || [reaction(id)?.label, model().gpr_elements.find(g => g.id === id)?.label, id, ...genesOf(id).map(g => g.symbol)].some(x => String(x || '').toLowerCase().includes(filter));
    const slider = (id, text, genes, kind) => {
      const v = S.settings[id], pinned = id in S.settings, pct = v === undefined || v === true ? 100 : v === false ? 0 : Math.round(v * 100);
      return `<div class="fba-level ${kind}${pinned ? ' pinned' : ''}${pct === 0 && pinned ? ' ko' : ''}"><label><span class="fba-level-name">${text}</span>${genes ? `<span class="muted fba-level-genes">${genes}</span>` : ''}
        <input type="range" min="0" max="200" step="5" value="${pct}" data-level="${esc(id)}" aria-label="Level of ${text}"></label>
        <span class="fba-level-value">${pct}%</span><button type="button" class="link-button" data-unpin="${esc(id)}" aria-label="Return ${text} to its default" title="Return to default"${pinned ? '' : ' hidden'}>×</button></div>`;
    };
    const html = [];
    for (const r of model().reactions.filter(x => x.is_flow_stage)) {
      const subs = model().gpr_elements.filter(g => g.reaction_id === r.id);
      if (![r.id, ...subs.map(g => g.id)].some(matches)) continue;
      html.push(`<div class="fba-group">${slider(r.id, esc(r.label), subs.length ? '' : geneHtml(r.id), 'step')}${subs.map(g => slider(g.id, esc(g.label), geneHtml(g.id), 'gene ' + g.kind)).join('')}</div>`);
    }
    const regulators = model().reactions.filter(x => !x.is_flow_stage && matches(x.id));
    if (regulators.length) {
      html.push(`<div class="fba-group"><p class="fba-reg-title">Regulators</p>${regulators.map(r => {
        const v = S.settings[r.id], on = S.sim.element_active[r.id];
        const b = (value, text) => `<button type="button" data-reg="${esc(r.id)}" data-value="${value}" aria-pressed="${value === '' ? v === undefined : String(v) === value}">${text}</button>`;
        return `<div class="fba-level reg"><span class="fba-level-name">${esc(r.label)} <span class="${on ? 'txt-on' : 'txt-off'}">${on ? 'on' : 'off'}</span></span><div class="seg" role="group" aria-label="${esc(r.label)}">${b('', 'Default')}${b('false', 'Off')}${b('true', 'On')}</div></div>`;
      }).join('')}</div>`);
    }
    box.innerHTML = html.join('') || '<p class="muted">Nothing matches.</p>';
    // Moving a slider pins that level; the controls stay in place so focus and dragging are kept.
    box.querySelectorAll('[data-level]').forEach(input => {
      const set = () => {
        const row = input.closest('.fba-level');
        S.settings[input.dataset.level] = Number(input.value) / 100;
        row.querySelector('.fba-level-value').textContent = input.value + '%';
        row.classList.add('pinned'); row.classList.toggle('ko', input.value === '0');
        row.querySelector('[data-unpin]').hidden = false;
      };
      input.oninput = () => { set(); solveSoon(); };
      input.onchange = () => { set(); solve({keepLevels: true}); };
    });
    box.querySelectorAll('[data-unpin]').forEach(b => b.onclick = () => { delete S.settings[b.dataset.unpin]; solve(); });
    box.querySelectorAll('[data-reg]').forEach(b => b.onclick = () => { if (b.dataset.value === '') delete S.settings[b.dataset.reg]; else S.settings[b.dataset.reg] = b.dataset.value === 'true'; solve(); });
  }

  // While a slider is dragged, repaint the network and numbers but keep the slider elements.
  let pending = null;
  function solveSoon() {
    if (pending) return;
    pending = requestAnimationFrame(() => {
      pending = null;
      S.sim = E.simulate(model(), S.data.parameters, S.settings, S.uptake);
      S.reference = E.simulate(S.data.model, S.data.parameters, {}, S.uptake);
      S.checks = S.scenario ? E.check(model(), S.sim, S.scenario) : [];
      network(); table(); balance(); scenarioPanel();
    });
  }

  function table() {
    const flux = S.sim.reaction_fluxes, ref = S.reference.reaction_fluxes;
    S.el.querySelector('#fba-fluxes').innerHTML = model().reactions.filter(r => r.is_flow_stage).map(r => {
      const d = flux[r.id] - (ref[r.id] || 0), cls = Math.abs(d) <= 1e-6 ? 'same' : d > 0 ? 'up' : 'down';
      return `<tr class="eff-${cls}"><td><button type="button" class="link-button" data-select="${esc(r.id)}">${esc(r.label)}</button>${r.is_entry ? ' <span class="muted">uptake</span>' : ''}${model().effective_terminals.includes(r.id) ? ' <span class="muted">export</span>' : ''}${r.is_optional_branch ? ' <span class="muted">optional</span>' : ''}</td>
        <td>${geneHtml(r.id) || '<span class="muted">—</span>'}</td><td>${fmt(S.sim.reaction_bounds[r.id])}</td><td><strong>${fmt(flux[r.id])}</strong></td><td>${fmt(ref[r.id] || 0)}</td><td class="eff">${cls === 'same' ? '·' : (d > 0 ? '▲ +' : '▼ ') + fmt(d)}</td></tr>`;
    }).join('');
    S.el.querySelectorAll('[data-select]').forEach(b => b.onclick = () => { S.el.querySelector('#fba-find').value = reaction(b.dataset.select).label; levels(); S.cy.getElementById(b.dataset.select).select(); });
  }

  function gprPanel() {
    S.el.querySelector('#fba-gpr').innerHTML = `<ul>${model().reactions.filter(r => r.is_flow_stage).map(r => `<li><strong>${esc(r.label)}</strong> <code>${esc(r.gpr_rule_text)}</code>${r.substrates.length ? ` <span class="muted">${esc(r.substrates.join(' + '))} → ${esc(r.products.join(' + '))}</span>` : ''}</li>`).join('')}</ul>`;
  }

  function network() {
    const flux = S.sim.reaction_fluxes, ref = S.reference.reaction_fluxes, top = Math.max(1, S.uptake);
    const change = S.view === 'change';
    S.cy.batch(() => {
      S.cy.nodes().forEach(n => {
        const id = n.id(), r = reaction(id);
        n.removeClass('on off up down same ko orphan');
        if (!r) { n.addClass('orphan'); return; }
        const v = S.settings[id];
        if (v === false || v === 0) n.addClass('ko');
        if (!r.is_flow_stage) { n.addClass(S.sim.element_active[id] ? 'on' : 'off'); n.data('label', short(r.label, 50)); return; }
        const d = flux[id] - (ref[id] || 0);
        n.addClass(change ? (Math.abs(d) <= 1e-6 ? 'same' : d > 0 ? 'up' : 'down') : flux[id] > E.EPS ? 'on' : 'off');
        n.data('label', `${short(r.label, 48)}\n${fmt(flux[id])}`);
      });
      const fluxOf = {};
      S.sim.transition_fluxes.forEach(t => { const key = t.source + '\u0000' + t.target; fluxOf[key] = (fluxOf[key] || 0) + t.flux; });
      S.cy.edges('.flow').forEach(e => {
        const f = fluxOf[e.data('source') + '\u0000' + e.data('target')];
        e.toggleClass('removed', f === undefined);
        e.toggleClass('live', (f || 0) > E.EPS);
        e.data('w', 1.5 + 9 * Math.min(1, (f || 0) / top));
        e.data('label', (f || 0) > E.EPS ? fmt(f) : '');
      });
      S.cy.edges('.reg').forEach(e => e.toggleClass('live', Boolean(S.sim.element_active[e.data('source')])));
    });
  }

  const render = () => solve();

  async function graph(container) {
    await AmigoGraph.load();
    const m = S.data.model, nodes = m.reactions.map(r => ({data: {id: r.id, label: short(r.label, 48)}, classes: [r.is_flow_stage ? 'rxn' : 'regulator', r.is_entry ? 'entry' : '', r.is_terminal ? 'terminal' : '', r.is_optional_branch ? 'optional' : ''].join(' ')}));
    // Parallel handoffs between two steps are one arrow with their total flux: how the solver splits it between them is arbitrary.
    const handoffs = [...new Map(m.transitions.map(t => [t.source + '\u0000' + t.target, t])).values()];
    const edges = handoffs.map((t, i) => ({data: {id: 'f' + i, source: t.source, target: t.target, w: 2, label: ''}, classes: 'flow'}));
    const seen = new Set();
    for (const r of m.reactions) {
      const add = (source, sign) => { const key = source + '\u0000' + r.id; if (seen.has(key) || source === r.id) return; seen.add(key); edges.push({data: {id: 'r' + edges.length, source, target: r.id}, classes: 'reg ' + sign}); };
      r.gate_activators.forEach(g => add(g, 'pos')); r.positive_modulators.forEach(g => add(g, 'pos'));
      r.gate_inhibitors.forEach(g => add(g, 'neg')); r.competing_inhibitors.forEach(g => add(g, 'neg'));
    }
    S.cy = cytoscape({container, elements: [...nodes, ...edges], minZoom: 0.2, maxZoom: 2.5, boxSelectionEnabled: false, selectionType: 'single',
      style: [
        {selector: 'node', style: {shape: 'round-rectangle', width: 170, height: 62, label: 'data(label)', 'text-wrap': 'wrap', 'text-max-width': 158, 'text-valign': 'center', 'font-size': 12.5, 'font-family': 'Lato, Arial, sans-serif', color: '#1d2a44', 'background-color': '#fff', 'border-width': 1.5, 'border-color': '#9fb0cf', 'overlay-opacity': 0, 'transition-property': 'background-color, border-color, color', 'transition-duration': '200ms'}},
        {selector: 'node.entry', style: {'border-width': 4, 'border-style': 'double'}},
        {selector: 'node.terminal', style: {shape: 'cut-rectangle'}},
        {selector: 'node.regulator', style: {shape: 'diamond', width: 120, height: 70, 'font-size': 11, 'text-max-width': 90}},
        {selector: 'node.on', style: {'background-color': '#2f8f5b', 'border-color': '#1f6b42', color: '#fff'}},
        {selector: 'node.off', style: {'background-color': '#f3f5f9', color: '#4b5871'}},
        {selector: 'node.up', style: {'background-color': '#2f8f5b', color: '#fff'}},
        {selector: 'node.down', style: {'background-color': '#c0392b', color: '#fff'}},
        {selector: 'node.same', style: {'background-color': '#eef1f6', color: '#4b5871'}},
        {selector: 'node.ko', style: {'border-color': '#b3261e', 'border-width': 3.5, 'border-style': 'dashed'}},
        {selector: 'node.orphan', style: {opacity: 0.35}},
        {selector: 'node:selected', style: {'underlay-color': '#4252af', 'underlay-opacity': 0.35, 'underlay-padding': 8}},
        {selector: 'edge', style: {'curve-style': 'bezier', 'line-color': '#c7cfdd', 'target-arrow-color': '#c7cfdd', 'target-arrow-shape': 'triangle', 'overlay-opacity': 0}},
        {selector: 'edge.flow', style: {width: 'data(w)', label: 'data(label)', 'font-size': 11, 'text-background-color': '#fff', 'text-background-opacity': 0.85, 'text-background-padding': 2, color: '#1f6b42', 'transition-property': 'line-color, width', 'transition-duration': '200ms'}},
        {selector: 'edge.flow.live', style: {'line-color': '#2f8f5b', 'target-arrow-color': '#2f8f5b'}},
        {selector: 'edge.reg', style: {width: 1.5, 'line-style': 'dashed'}},
        {selector: 'edge.reg.neg', style: {'target-arrow-shape': 'tee'}},
        {selector: 'edge.reg.pos.live', style: {'line-color': '#2f8f5b', 'target-arrow-color': '#2f8f5b'}},
        {selector: 'edge.reg.neg.live', style: {'line-color': '#c0392b', 'target-arrow-color': '#c0392b'}},
        {selector: 'edge.removed', style: {'line-style': 'dotted', opacity: 0.2}},
      ],
      layout: {name: 'dagre', rankDir: 'LR', nodeSep: 22, rankSep: 70, fit: true, padding: 16, animate: false}});
    // Selecting a step filters the level controls to it, so its genes can be set at once.
    S.cy.on('tap', 'node', e => { S.el.querySelector('#fba-find').value = reaction(e.target.id())?.label || ''; levels(); });
    new ResizeObserver(() => { if (container.clientWidth) { S.cy.resize(); if (!S.fitted) { S.cy.fit(undefined, 16); S.fitted = true; } } }).observe(container);
  }

  let mounting = null;
  function mount(args) {
    if (mounting?.el === args.el) { S?.cy?.resize(); return mounting.done; }
    const done = load(args).catch(e => { mounting = null; throw e; });
    mounting = {el: args.el, done};
    return done;
  }

  async function load({el, record, api}) {
    const data = await api('/api/fba?' + new URLSearchParams({module: record.id}));
    const body = el.querySelector('#fba-body');
    if (!data.model) { body.innerHTML = '<p class="section-note">This module declares no constraint-based model.</p>'; return; }
    if (!data.model.reactions.some(r => r.is_flow_stage)) { body.innerHTML = '<p class="section-note">This module has no metabolite handoffs, so there is no flux network to solve.</p>'; return; }
    body.innerHTML = '<p id="fba-status" role="status" aria-live="polite"></p>' + layout();
    S = {el, record, data, modelEntry: data.models[0], view: 'flux', settings: {}};
    readUrl();
    await graph(el.querySelector('#fba-canvas'));
    modelBox();
    el.querySelector('#fba-uptake').oninput = e => { S.uptake = Number(e.target.value); solveSoon(); };
    el.querySelector('#fba-uptake').onchange = e => { S.uptake = Number(e.target.value); solve({keepLevels: true}); };
    el.querySelector('#fba-view').onchange = e => { S.view = e.target.value; network(); };
    el.querySelector('#fba-reset').onclick = () => { useScenario(S.scenario?.id || ''); solve(); };
    el.querySelector('#fba-find').oninput = levels;
    el.querySelector('#fba-download').onclick = () => download(
      new Blob([JSON.stringify({parameters: data.parameters, model: data.model, models: data.models}, null, 1)], {type: 'application/json'}),
      record.id.replace(/^MODULE:/, '').replace(/[^\w.-]+/g, '_') + '-fba.json');
    render();
  }

  return {shell, mount};
})();
