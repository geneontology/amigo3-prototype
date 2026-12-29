/* Module dynamics: simulate a module's signed wiring as a Boolean network, perturb steps, compare long-run behaviour. */
const AmigoBoolean = (() => {
  const E = AmigoBooleanEngine;
  const {esc} = AmigoCommon;
  const HISTORY = 90;
  const BEHAVIOUR = {on: 'stays on', off: 'stays off', cycles: 'cycles (no steady state)', depends: 'depends on history'};
  const EFFECT = {up: '▲ up', down: '▼ down', changed: '◆ changed', same: '· same'};
  let S = null;

  const shell = () => `<p class="section-note">The module's connections read as a Boolean network: each step is on or off, activating edges are OR'd and inhibitors are AND-NOT'd (the CaSQ default) unless the curators declared the step's <code>activation_logic</code>; the translation is identical to <code>ai-gene-review module-to-bnet</code>. Curated scenarios, where the module has them, set inputs and perturbations and state what the wiring should do; each expectation is checked here as in the module validator. Steps with no incoming edge are inputs you set. <strong>Click a step</strong> to knock it out or force it on and watch the signal propagate; the table compares long-run behaviour with the unperturbed module. A cycling attractor means "no sustained steady state" (a pulse or adaptation), not that cells oscillate. This is a qualitative reading of the curated wiring, not a kinetic model.</p>
  <div id="bool-body"><p id="bool-status" role="status" aria-live="polite">Loading the network…</p></div>`;

  const layout = () => `
    <p id="bool-logic-problems" class="bool-warning" role="alert" hidden></p>
    <p id="bool-self-regulation" class="bool-warning" hidden></p>
    <div id="bool-scenario-box" class="bool-scenario" hidden><label>Scenario <select id="bool-scenario"></select></label><div id="bool-scenario-detail"></div></div>
    <div class="bool-toolbar" role="toolbar" aria-label="Simulation controls">
      <button type="button" id="bool-play" class="primary-button">▶ Play</button>
      <button type="button" id="bool-step">Step</button>
      <button type="button" id="bool-reset" title="Return to the resting state: every regulated step off">Reset</button>
      <label>Speed <input id="bool-speed" type="range" min="1" max="30" value="6" aria-label="Updates per second"></label>
      <label>Updates <select id="bool-mode"><option value="async">asynchronous (one step at a time)</option><option value="sync">synchronous (all at once)</option></select></label>
      <label>Colour by <select id="bool-view"><option value="state">live state</option><option value="effect">effect vs unperturbed</option></select></label>
      <span id="bool-clock" class="muted"></span>
    </div>
    <div class="bool-main">
      <div class="bool-canvas-wrap"><div id="bool-canvas" class="bool-canvas" role="img" aria-label="Boolean network of the module. Use the step list beside it for keyboard access."></div>
        <div class="bool-legend"><span><i class="lg-on"></i>on</span><span><i class="lg-off"></i>off</span><span><i class="lg-input"></i>input</span><span><i class="lg-ko"></i>knocked out</span><span><i class="lg-oe"></i>forced on</span><span>→ activates</span><span>⊣ inhibits</span><span><i class="lg-omitted"></i>left out of the rule</span><span><i class="lg-removed"></i>removed by scenario</span></div>
      </div>
      <aside class="bool-side">
        <section><h3>Inputs</h3><div id="bool-inputs"></div></section>
        <section><h3>Perturb a gene or step</h3><input id="bool-find" type="search" list="bool-find-list" placeholder="Gene symbol or step…" aria-label="Find a gene or step to perturb"><datalist id="bool-find-list"></datalist>
          <div id="bool-perturbations"></div></section>
        <section id="bool-inspector" aria-live="polite"><p class="muted">Select a step in the network.</p></section>
      </aside>
    </div>
    <h3 class="bool-h">Timeline</h3>
    <div id="bool-timeline" class="bool-timeline"></div>
    <h3 class="bool-h">Long-run behaviour</h3>
    <p id="bool-attractor-note" class="section-note"></p>
    <div class="table-scroll"><table class="bool-effects"><thead><tr><th>Step</th><th>Unperturbed</th><th>With perturbations</th><th>Effect</th></tr></thead><tbody id="bool-effects"></tbody></table></div>
    <details class="bool-bnet"><summary>Rules (BoolNet .bnet)</summary><pre id="bool-bnet-text"></pre><button type="button" id="bool-download">Download .bnet</button></details>`;

  // ---------- state ----------
  const variable = id => S.byId[id];
  // Steps a scenario disconnects entirely are held off, so they do not multiply the attractors.
  const fixed = (withPerturbations = true) => ({...S.inputs, ...(withPerturbations ? S.perturb : {}), ...S.orphans});
  const scenario = () => S.network.scenarios.find(x => x.id === S.scenario);

  // Inputs and perturbations a scenario (or free play) starts from.
  function starting(sc = scenario()) {
    const inputs = defaults(S.network), perturb = {};
    for (const [id, value] of Object.entries(sc?.settings || {})) {
      if (!(id in S.byId)) continue;
      if (variable(id).input) inputs[id] = value; else perturb[id] = value;
    }
    return {inputs, perturb};
  }

  function useScenario(id) {
    S.scenario = S.network.scenarios.some(x => x.id === id) ? id : '';
    const sc = scenario(), start = starting(sc);
    S.inputs = start.inputs; S.perturb = start.perturb;
    S.net = E.withRules(S.network, sc?.rules);
    S.removed = new Set((sc?.removed_edges || []).map(([a, b]) => a + '\u0000' + b));
    // A scenario that lumps a container into a new step cannot be drawn on the base graph.
    if (sc?.variables?.some(id => !(id in S.byId))) {
      S.net = S.network; S.removed = new Set(); S.orphans = {}; S.baselineKey = null;
      S.checks = [{ok: null, text: 'This scenario changes which steps exist, which the tab cannot show yet'}];
      return;
    }
    const kept = new Set(sc?.variables || S.network.variables.map(v => v.id));
    S.orphans = Object.fromEntries(S.network.variables.filter(v => !kept.has(v.id)).map(v => [v.id, 0]));
    S.baselineKey = null;
    S.checks = sc ? E.check(E.attractors(S.net, {...sc.settings, ...S.orphans}), S.network.variables.map(v => v.id), sc) : [];
  }
  const genesOf = v => v.members.flatMap(m => m.genes.length ? m.genes.map(g => g.symbol || g.gene_id) : [m.label]);

  function defaults(network) {
    // Inputs that only inhibit (a GAP, a phosphatase pool) start off, so the default scenario is "stimulated, brakes released".
    const inputs = {};
    for (const v of network.variables.filter(v => v.input)) {
      const out = network.edges.filter(e => e.source === v.id);
      inputs[v.id] = out.length && out.every(e => e.sign === '-') ? 0 : 1;
    }
    return inputs;
  }

  function readUrl() {
    const p = new URLSearchParams(location.search), list = k => (p.get(k) || '').split(',').filter(id => id in S.byId);
    const cyclic = S.network.scenarios.find(x => x.expected_attractor_kind === 'CYCLIC');
    useScenario(p.has('scenario') ? p.get('scenario') : ['on', 'off', 'ko', 'oe', 'normal'].some(k => p.has(k)) ? '' : cyclic?.id);
    for (const id of list('normal')) delete S.perturb[id];
    for (const id of list('on')) if (variable(id).input) S.inputs[id] = 1;
    for (const id of list('off')) if (variable(id).input) S.inputs[id] = 0;
    for (const id of list('ko')) S.perturb[id] = 0;
    for (const id of list('oe')) S.perturb[id] = 1;
  }

  function writeUrl() {
    const p = new URLSearchParams(location.search), start = starting(), base = start.inputs;
    const set = (k, ids) => ids.length ? p.set(k, ids.join(',')) : p.delete(k);
    if (S.network.scenarios.length) p.set('scenario', S.scenario); else p.delete('scenario');
    set('on', Object.keys(S.inputs).filter(id => S.inputs[id] && !base[id]));
    set('off', Object.keys(S.inputs).filter(id => !S.inputs[id] && base[id]));
    set('ko', Object.keys(S.perturb).filter(id => S.perturb[id] === 0 && start.perturb[id] !== 0));
    set('oe', Object.keys(S.perturb).filter(id => S.perturb[id] === 1 && start.perturb[id] !== 1));
    set('normal', Object.keys(start.perturb).filter(id => !(id in S.perturb)));
    const query = p.toString();
    history.replaceState(null, '', location.pathname + (query ? '?' + query : '') + location.hash);
  }

  // ---------- simulation ----------
  function rebuild({reset = false} = {}) {
    S.model = E.model(S.net, fixed());
    if (reset || !S.state) { S.state = E.initial(S.model); S.history = [S.state]; S.time = 0; S.changed = []; }
    else {
      // Apply clamps immediately, so a perturbation made mid-run takes effect now.
      const next = Uint8Array.from(S.state);
      S.model.clamp.forEach((c, k) => { if (c >= 0) next[k] = c; });
      S.state = next; S.history.push(next); if (S.history.length > HISTORY) S.history.shift();
    }
    S.changed = [];
    analyse(); paint(); writeUrl();
  }

  function tick() {
    const {state, changed} = E.step(S.model, S.state, S.mode, S.random);
    S.state = state; S.changed = changed; S.time++;
    S.history.push(state); if (S.history.length > HISTORY) S.history.shift();
    paint({live: true});
    if (!changed.length && S.timer) { pause(); status(`Reached a steady state after ${S.time} updates.`); }
  }

  function play() {
    if (S.timer) return pause();
    S.timer = setInterval(tick, 1000 / Number(S.el.querySelector('#bool-speed').value));
    S.el.querySelector('#bool-play').textContent = '❚❚ Pause';
  }
  function pause() { clearInterval(S.timer); S.timer = null; S.el.querySelector('#bool-play').textContent = '▶ Play'; }

  function analyse() {
    const ids = S.network.variables.map(v => v.id);
    const key = JSON.stringify(fixed(false));
    if (S.baselineKey !== key) { S.baseline = E.summarize(E.attractors(S.net, fixed(false)), ids); S.baselineKey = key; }
    S.result = E.attractors(S.net, fixed());
    S.summary = E.summarize(S.result, ids);
    S.effects = S.summary.map((s, k) => E.effect(S.baseline[k], s));
  }

  // ---------- rendering ----------
  function status(text) { const el = S.el.querySelector('#bool-status'); if (el) el.textContent = text; }

  // A live repaint (every tick while playing) touches only what the run changes: node and edge
  // classes, the clock, the timeline and the inspector's current values. Rebuilding the
  // controls 30 times a second would swallow clicks and drop keyboard focus.
  function paint({live = false} = {}) {
    const ids = S.network.variables.map(v => v.id), effectView = S.view === 'effect';
    S.cy.batch(() => {
      ids.forEach((id, k) => {
        const node = S.cy.getElementById(id), p = S.perturb[id];
        node.removeClass('on off ko oe fired up down changed same orphan');
        if (id in S.orphans) node.addClass('orphan');
        node.addClass(effectView ? S.effects[k] : (S.state[k] ? 'on' : 'off'));
        if (p === 0) node.addClass('ko'); if (p === 1) node.addClass('oe');
        if (!effectView && S.changed.includes(k)) node.addClass('fired');
      });
      S.cy.edges().forEach(e => {
        const removed = S.removed.has(e.data('source') + '\u0000' + e.data('target'));
        e.toggleClass('removed', removed);
        e.toggleClass('live', !removed && !e.hasClass('omitted') && !effectView && S.state[S.model.index[e.data('source')]] === 1);
      });
    });
    S.el.querySelector('#bool-clock').textContent = `t = ${S.time}` + (E.unstable(S.model, S.state).length ? '' : ' · steady');
    timeline();
    if (live) { inspectorLive(); return; }
    effects(); inspector(); sidebar(); scenarioPanel();
  }

  function nowHtml(k) { return `<strong class="${S.state[k] ? 'txt-on' : 'txt-off'}">${S.state[k] ? 'ON' : 'OFF'}</strong>`; }

  function inspectorLive() {
    const v = S.selected && variable(S.selected), box = S.el.querySelector('#bool-inspector');
    if (!v || !box.querySelector('#bool-now')) return;
    const k = S.model.index[v.id];
    box.querySelector('#bool-now').innerHTML = nowHtml(k);
    box.querySelector('#bool-rule').innerHTML = ruleHtml({...v, rule: S.net.variables[k].rule});
  }

  function timeline() {
    const vars = S.network.variables, rows = vars.length, cols = HISTORY, cw = 9, rh = 18, lw = 230;
    const cells = [];
    S.history.forEach((state, t) => vars.forEach((v, k) => { if (state[k]) cells.push(`<rect x="${lw + t * cw}" y="${k * rh + 2}" width="${cw}" height="${rh - 4}" class="tl-on"/>`); }));
    const labels = vars.map((v, k) => `<text x="${lw - 8}" y="${k * rh + rh / 2 + 4}" text-anchor="end" class="${S.perturb[v.id] !== undefined ? 'tl-pert' : ''}">${esc(short(v.label, 34))}</text>`).join('');
    const grid = vars.map((_, k) => `<rect x="${lw}" y="${k * rh + 2}" width="${cols * cw}" height="${rh - 4}" class="tl-off"/>`).join('');
    S.el.querySelector('#bool-timeline').innerHTML = `<svg width="${lw + cols * cw + 4}" viewBox="0 0 ${lw + cols * cw + 4} ${rows * rh + 18}" role="img" aria-label="On/off history of each step over the last ${cols} updates">${labels}${grid}${cells.join('')}<text x="${lw}" y="${rows * rh + 14}" class="tl-axis">← older · last ${S.history.length} updates · now →</text></svg>`;
  }

  function scenarioPanel() {
    const box = S.el.querySelector('#bool-scenario-box');
    if (!S.network.scenarios.length) return;
    box.hidden = false;
    const sc = scenario(), detail = S.el.querySelector('#bool-scenario-detail');
    if (!sc) { detail.innerHTML = '<p class="muted">Free play: inputs at their defaults, no perturbations, no curated expectations.</p>'; return; }
    // Compare what is clamped now with the curated clamps (held-off orphans included), whatever order they were set in.
    const clamps = o => JSON.stringify(Object.entries(o).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0));
    const start = starting(sc), current = clamps(fixed()), curated = clamps({...start.inputs, ...start.perturb, ...S.orphans});
    const label = id => esc(S.byId[id]?.label || id);
    const settings = Object.entries(sc.settings).map(([id, v]) => `<li>${label(id)} <strong>${v ? 'on' : 'off'}</strong>${S.byId[id] && !S.byId[id].input ? ` <span class="pert-tag pert-${v ? 'oe' : 'ko'}">${v ? 'forced on' : 'knocked out'}</span>` : ''}</li>`).join('');
    const removed = sc.removed_edges.map(([a, b]) => `<li>${label(a)} → ${label(b)}</li>`).join('');
    const checks = S.checks.map(c => `<li class="chk chk-${c.ok === true ? 'ok' : c.ok === false ? 'fail' : 'na'}">${c.ok === true ? '✓' : c.ok === false ? '✗' : '?'} ${c.element ? label(c.element) + ' ' + esc(c.text.slice(c.element.length + 1)) : esc(c.text)}</li>`).join('');
    detail.innerHTML = `${sc.description ? `<p>${esc(sc.description)}</p>` : ''}
      <div class="scn-cols"><div><h4>Settings</h4><ul>${settings || '<li class="muted">none</li>'}</ul>${removed ? `<h4>Connections removed</h4><ul>${removed}</ul>` : ''}${Object.keys(S.orphans).length ? `<p class="muted">Left with no connection, so held off: ${Object.keys(S.orphans).map(label).join(', ')}.</p>` : ''}</div>
      <div><h4>Curated expectations</h4><ul class="chk-list">${checks || '<li class="muted">none stated</li>'}</ul>${sc.problems.length ? `<p class="chk-fail">${sc.problems.map(esc).join('<br>')}</p>` : ''}</div></div>
      ${current !== curated ? '<p class="section-note">You have changed this scenario\'s settings; the expectations above are for the curated settings.</p>' : ''}`;
  }

  function cell(s) { return `<span class="bh bh-${s.behaviour}">${esc(BEHAVIOUR[s.behaviour])}</span>${s.behaviour === 'cycles' || s.behaviour === 'depends' ? ` <span class="muted">${Math.round(s.mean * 100)}% on</span>` : ''}`; }

  function effects() {
    const r = S.result, reached = r.attractors.filter(a => a.reachable);
    const kind = reached.map(a => a.states === 1 ? 'a steady state' : a.states ? `a ${a.states}-state cycle` : 'sampled behaviour').join(', ');
    S.el.querySelector('#bool-attractor-note').innerHTML = (r.method === 'exact'
      ? `Exact: every asynchronous trajectory from the resting state (${r.free} free steps, ${2 ** r.free} states) settles into ${esc(kind)}${r.attractors.length > reached.length ? `; ${r.attractors.length - reached.length} further attractor(s) exist but are not reachable from rest` : ''}.`
      : `Estimated from long asynchronous runs${reached.length > 1 ? `, which settled in ${reached.length} different ways` : ''}: this network has ${r.free} free steps, above the exact limit of ${E.EXACT_LIMIT}.`)
      + (Object.keys(S.perturb).length ? '' : ' Add a perturbation to see its effect.');
    S.el.querySelector('#bool-effects').innerHTML = S.network.variables.map((v, k) => `<tr class="eff-${S.effects[k]}"><td><button type="button" class="link-button" data-select="${esc(v.id)}">${esc(v.label)}</button>${S.perturb[v.id] !== undefined ? ` <span class="pert-tag pert-${S.perturb[v.id] ? 'oe' : 'ko'}">${S.perturb[v.id] ? 'forced on' : 'knocked out'}</span>` : ''}</td><td>${cell(S.baseline[k])}</td><td>${cell(S.summary[k])}</td><td class="eff">${EFFECT[S.effects[k]]}</td></tr>`).join('');
    S.el.querySelectorAll('[data-select]').forEach(b => b.onclick = () => select(b.dataset.select, true));
  }

  function ruleHtml(v) {
    if (!v.rule) return '<em>input: set by you</em>';
    return esc(v.rule).replace(/\w[\w.:-]*/g, id => {
      if (!(id in S.byId)) return id;
      const on = S.state[S.model.index[id]];
      return `<span class="rule-var ${on ? 'on' : 'off'}" title="${esc(S.byId[id].label)} is ${on ? 'on' : 'off'}">${esc(id)}</span>`;
    });
  }

  function inspector() {
    const box = S.el.querySelector('#bool-inspector'); let v = S.selected && variable(S.selected);
    if (!v) { box.innerHTML = '<p class="muted">Select a step in the network or the table.</p>'; return; }
    const k = S.model.index[v.id], p = S.perturb[v.id], rule = S.net.variables[k].rule;
    v = {...v, rule};
    const members = v.members.map(m => m.genes.length
      ? m.genes.map(g => `<a href="/genes/${encodeURIComponent(g.gene_id)}">${esc(g.symbol || g.gene_id)}</a> <span class="muted">${esc(AmigoSpecies?.label?.(g.species) || g.species)}</span>`).join(', ')
      : `<span title="${esc(m.id)}">${esc(m.label)}</span>`).join('; ');
    const many = v.members.length > 1;
    const button = (value, text) => `<button type="button" data-perturb="${value}" aria-pressed="${String(p) === value || (value === '' && p === undefined)}">${text}</button>`;
    box.innerHTML = `<h3>${esc(v.label)}</h3>
      ${v.group ? `<p class="muted">in ${esc(v.group)}</p>` : ''}
      <p>Now <span id="bool-now">${nowHtml(k)}</span> · long run: ${cell(S.summary[k])}</p>
      <p class="mono rule">${esc(v.id)} = <span id="bool-rule">${ruleHtml(v)}</span></p>
      ${v.declared_logic ? '<p class="muted">Rule declared by curators (<code>activation_logic</code>).</p>' : v.rule ? '<p class="muted">Default rule: any activator, and no inhibitor.</p>' : ''}
      ${v.omitted_regulators.length ? `<p class="muted">Leaves out ${v.omitted_regulators.map(id => esc(S.byId[id]?.label || id)).join(', ')}: a modulator the curators deliberately keep out of the rule (dotted edge).</p>` : ''}
      ${v.input ? `<div class="seg" role="group" aria-label="Input value"><button type="button" data-input="1" aria-pressed="${!!S.inputs[v.id]}">On</button><button type="button" data-input="0" aria-pressed="${!S.inputs[v.id]}">Off</button></div>` : ''}
      <div class="seg" role="group" aria-label="Perturbation">${button('', 'Normal')}${button('0', '✕ Knock out')}${button('1', '▲ Force on')}</div>
      ${members ? `<p><strong>Played by</strong> ${members}</p>` : '<p class="muted">No named genes for this step.</p>'}
      ${many ? '<p class="section-note">The model treats these as one role: perturbing the step removes (or forces) all of them together, which is a stronger perturbation than knocking out one redundant paralog.</p>' : ''}`;
    box.querySelectorAll('[data-perturb]').forEach(b => b.onclick = () => perturb(v.id, b.dataset.perturb === '' ? undefined : Number(b.dataset.perturb)));
    box.querySelectorAll('[data-input]').forEach(b => b.onclick = () => { S.inputs[v.id] = Number(b.dataset.input); rebuild(); });
  }

  function sidebar() {
    S.el.querySelector('#bool-inputs').innerHTML = S.network.variables.filter(v => v.input && !(v.id in S.orphans)).map(v => `<label class="switch"><input type="checkbox" data-in="${esc(v.id)}" ${S.inputs[v.id] ? 'checked' : ''}${S.perturb[v.id] !== undefined ? ' disabled' : ''}> ${esc(v.label)}</label>`).join('') || '<p class="muted">No inputs: every step is regulated inside the module.</p>';
    S.el.querySelectorAll('[data-in]').forEach(b => b.onchange = () => { S.inputs[b.dataset.in] = b.checked ? 1 : 0; rebuild(); });
    const list = Object.entries(S.perturb);
    S.el.querySelector('#bool-perturbations').innerHTML = list.length
      ? `<ul class="pert-list">${list.map(([id, value]) => `<li><span class="pert-tag pert-${value ? 'oe' : 'ko'}">${value ? 'forced on' : 'knocked out'}</span> ${esc(variable(id).label)} <button type="button" class="link-button" data-clear="${esc(id)}" aria-label="Remove perturbation of ${esc(variable(id).label)}">×</button></li>`).join('')}</ul><button type="button" class="link-button" id="bool-clear-all">Clear all</button>`
      : '<p class="muted">None. Click a step, or search for a gene.</p>';
    S.el.querySelectorAll('[data-clear]').forEach(b => b.onclick = () => perturb(b.dataset.clear, undefined));
    const all = S.el.querySelector('#bool-clear-all'); if (all) all.onclick = () => { S.perturb = {}; rebuild(); };
  }

  function perturb(id, value) {
    if (value === undefined) delete S.perturb[id]; else S.perturb[id] = value;
    rebuild();
  }

  function select(id, center = false) {
    S.selected = id; S.cy.elements().unselect(); const node = S.cy.getElementById(id); node.select();
    // Pan only when the node is out of view, so the rest of the network stays put.
    const box = node.renderedBoundingBox(), w = S.cy.width(), h = S.cy.height();
    if (center && (box.x1 < 0 || box.y1 < 0 || box.x2 > w || box.y2 > h)) S.cy.animate({center: {eles: node}}, {duration: 200});
    inspector();
  }

  const short = (text, n) => text.length > n ? text.slice(0, n - 1) + '…' : text;

  async function graph(container) {
    await AmigoGraph.load();
    const nodes = S.network.variables.map(v => ({data: {id: v.id, label: short(v.label, 60)}, classes: v.input ? 'input' : ''}));
    const edges = S.network.edges.map((e, i) => ({data: {id: 'e' + i, source: e.source, target: e.target}, classes: (e.sign === '-' ? 'neg' : 'pos') + (e.omitted ? ' omitted' : '')}));
    S.cy = cytoscape({container, elements: [...nodes, ...edges], minZoom: 0.2, maxZoom: 2.5, boxSelectionEnabled: false, selectionType: 'single',
      style: [
        {selector: 'node', style: {shape: 'round-rectangle', width: 150, height: 60, label: 'data(label)', 'text-wrap': 'wrap', 'text-max-width': 138, 'text-valign': 'center', 'font-size': 13, 'font-family': 'Lato, Arial, sans-serif', color: '#1d2a44', 'background-color': '#fff', 'border-width': 1.5, 'border-color': '#9fb0cf', 'overlay-opacity': 0, 'transition-property': 'background-color, border-color, color, underlay-opacity', 'transition-duration': '220ms'}},
        {selector: 'node.input', style: {shape: 'cut-rectangle', 'border-style': 'double', 'border-width': 4}},
        {selector: 'node.on', style: {'background-color': '#2f8f5b', 'border-color': '#1f6b42', color: '#fff'}},
        {selector: 'node.off', style: {'background-color': '#f3f5f9', color: '#4b5871'}},
        {selector: 'node.fired', style: {'underlay-color': '#f3c84b', 'underlay-opacity': 0.75, 'underlay-padding': 7}},
        {selector: 'node.ko', style: {'border-color': '#b3261e', 'border-width': 3.5, 'border-style': 'dashed', 'background-color': '#fbe9e7', color: '#8a1f1f'}},
        {selector: 'node.oe', style: {'border-color': '#a86a00', 'border-width': 4}},
        {selector: 'node.up', style: {'background-color': '#2f8f5b', color: '#fff'}},
        {selector: 'node.down', style: {'background-color': '#c0392b', color: '#fff'}},
        {selector: 'node.changed', style: {'background-color': '#7b5ea7', color: '#fff'}},
        {selector: 'node.same', style: {'background-color': '#eef1f6', color: '#4b5871'}},
        {selector: 'node.orphan', style: {opacity: 0.35}},
        {selector: 'node:selected', style: {'underlay-color': '#4252af', 'underlay-opacity': 0.35, 'underlay-padding': 8}},
        {selector: 'edge', style: {width: 2, 'curve-style': 'bezier', 'line-color': '#c7cfdd', 'target-arrow-color': '#c7cfdd', 'target-arrow-shape': 'triangle', 'arrow-scale': 1.1, 'overlay-opacity': 0, 'transition-property': 'line-color, target-arrow-color, width', 'transition-duration': '220ms'}},
        {selector: 'edge.neg', style: {'target-arrow-shape': 'tee', 'line-style': 'dashed'}},
        {selector: 'edge.pos.live', style: {width: 3.5, 'line-color': '#2f8f5b', 'target-arrow-color': '#2f8f5b'}},
        {selector: 'edge.neg.live', style: {width: 3.5, 'line-color': '#c0392b', 'target-arrow-color': '#c0392b'}},
        {selector: 'edge.omitted', style: {'line-style': 'dotted', opacity: 0.45, width: 1.5}},
        {selector: 'edge.removed', style: {'line-style': 'dotted', opacity: 0.15, width: 1.5}},
      ],
      layout: {name: 'dagre', rankDir: 'LR', nodeSep: 18, rankSep: 42, fit: true, padding: 16, animate: false}});
    S.cy.on('tap', 'node', e => select(e.target.id()));
    // Double-click cycles normal -> knocked out -> forced on.
    S.cy.on('dbltap', 'node', e => { const id = e.target.id(), p = S.perturb[id]; perturb(id, p === undefined ? 0 : p === 0 ? 1 : undefined); select(id); });
    new ResizeObserver(() => { if (container.clientWidth) { S.cy.resize(); if (!S.fitted) { S.cy.fit(undefined, 16); S.fitted = true; } } }).observe(container);
  }

  function finder() {
    const options = [];
    for (const v of S.network.variables) {
      options.push([v.label, v.id]);
      for (const symbol of new Set(genesOf(v))) options.push([`${symbol} — ${v.label}`, v.id]);
    }
    S.finder = new Map(options);
    S.el.querySelector('#bool-find-list').innerHTML = options.map(([label]) => `<option value="${esc(label)}">`).join('');
    const input = S.el.querySelector('#bool-find');
    const go = () => {
      const value = input.value.trim(), id = S.finder.get(value) || [...S.finder].find(([label]) => label.toLowerCase().startsWith(value.toLowerCase() + ' —'))?.[1];
      if (id) { select(id, true); input.value = ''; }
    };
    input.onchange = go; input.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); go(); } };
  }

  // Claimed before the request, so switching tabs while it is in flight cannot set the tab up twice.
  let mounting = null;
  function mount(args) {
    if (mounting?.el === args.el) { S?.cy?.resize(); return mounting.done; }
    const done = load(args).catch(e => { mounting = null; throw e; });
    mounting = {el: args.el, done};
    return done;
  }

  async function load({el, record, api}) {
    const network = await api('/api/boolean?' + new URLSearchParams({module: record.id}));
    const body = el.querySelector('#bool-body');
    if (!network.variables.length) { body.innerHTML = '<p class="section-note">This module has no signed connections, so there is nothing to simulate.</p>'; return; }
    if (network.too_large) { body.innerHTML = `<p class="section-note">This module translates to ${network.variables.length} steps, too many to simulate interactively here. Download the rules below.</p><pre>${esc(network.bnet)}</pre>`; return; }
    body.innerHTML = `<p id="bool-status" role="status" aria-live="polite"></p>` + layout();
    S = {el, record, network, net: network, removed: new Set(), orphans: {}, checks: [], scenario: '', byId: Object.fromEntries(network.variables.map(v => [v.id, v])), inputs: defaults(network), perturb: {},
      mode: 'async', view: 'state', random: E.rng(Date.now() & 0xffffffff), time: 0, history: [], changed: []};
    readUrl();
    el.querySelector('#bool-bnet-text').textContent = network.bnet;
    if (network.logic_problems?.length) {
      const warn = el.querySelector('#bool-logic-problems');
      warn.hidden = false;
      warn.innerHTML = `<strong>Some declared <code>activation_logic</code> does not match the module's connections</strong>; those steps use the default rule instead:<br>${network.logic_problems.map(esc).join('<br>')}`;
    }
    if (network.self_regulation?.length) {
      const note = el.querySelector('#bool-self-regulation');
      note.hidden = false;
      note.innerHTML = `<strong>A step's regulation of itself is not simulated</strong>, so these connections have no effect here:<br>${network.self_regulation.map(esc).join('<br>')}`;
    }
    el.querySelector('#bool-download').onclick = () => {
      const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([network.bnet], {type: 'text/plain'}));
      a.download = record.id.replace(/^MODULE:/, '').replace(/[^\w.-]+/g, '_') + '.bnet'; a.click(); URL.revokeObjectURL(a.href);
    };
    await graph(el.querySelector('#bool-canvas'));
    finder();
    el.querySelector('#bool-play').onclick = play;
    el.querySelector('#bool-step').onclick = () => { pause(); tick(); };
    el.querySelector('#bool-reset').onclick = () => { pause(); rebuild({reset: true}); status(''); };
    el.querySelector('#bool-speed').oninput = () => { if (S.timer) { pause(); play(); } };
    el.querySelector('#bool-mode').onchange = e => { S.mode = e.target.value; };
    el.querySelector('#bool-view').onchange = e => { S.view = e.target.value; paint(); };
    const picker = el.querySelector('#bool-scenario');
    picker.innerHTML = '<option value="">Free play</option>' + network.scenarios.map(x => `<option value="${esc(x.id)}">${esc(x.label)}</option>`).join('');
    picker.value = S.scenario;
    picker.onchange = () => { pause(); useScenario(picker.value); rebuild({reset: true}); status(''); };
    rebuild({reset: true});
  }

  return {shell, mount};
})();
