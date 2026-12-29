/* The GO landscape page: every term on a text-embedding map, colored by coverage. */
(() => {
  const $ = id => document.getElementById(id);
  const {esc, number, fetchJSON} = AmigoCommon;
  const ASPECTS = {F: 'Molecular function', P: 'Biological process', C: 'Cellular component'};
  const ASPECT_COLORS = {F: [66, 82, 175], P: [40, 128, 70], C: [196, 116, 28]};
  const RAMP = [[253, 231, 37], [122, 209, 81], [34, 168, 132], [42, 120, 142], [65, 68, 135], [68, 1, 84]];
  const GAP_RAMP = [[253, 174, 97], [244, 109, 67], [215, 48, 39], [165, 0, 38]];
  const PALETTE = [[78, 121, 167], [242, 142, 43], [225, 87, 89], [118, 183, 178], [89, 161, 79], [237, 201, 72], [176, 122, 161], [255, 157, 167], [156, 117, 95], [130, 130, 130], [31, 119, 180], [148, 103, 189], [140, 86, 75], [23, 190, 207], [188, 189, 34], [214, 39, 40]];
  const GREY = [196, 203, 214];
  const state = {projection: 'all', species: '', overlay: 'cluster', density: false, labels: true, obsolete: false, term: ''};
  let points, overlay, summary, plot, visible = new Int32Array(0), selected = new Set(), focus = -1, baseK = 1, build = '';
  let byId = new Map(), metricCache = new Map(), overlays = [];

  const ramp = (stops, t) => {
    t = Math.max(0, Math.min(1, t)) * (stops.length - 1);
    const i = Math.min(Math.floor(t), stops.length - 2), f = t - i;
    return stops[i].map((c, k) => Math.round(c + (stops[i + 1][k] - c) * f));
  };
  const css = ([r, g, b]) => `rgb(${r},${g},${b})`;
  const gradient = stops => `linear-gradient(90deg,${stops.map(css).join(',')})`;
  const termUrl = id => '/terms/' + encodeURIComponent(id);
  const aspectOf = i => points.aspect[i];

  function readURL() {
    const p = new URLSearchParams(location.search);
    if (['all', 'F', 'P', 'C'].includes(p.get('projection'))) state.projection = p.get('projection');
    state.species = p.get('species') || '';
    if (p.get('overlay')) state.overlay = p.get('overlay');
    state.density = p.get('density') === '1' || (p.get('density') == null && state.overlay === 'gaps');
    state.obsolete = p.get('obsolete') === '1';
    state.labels = p.get('labels') !== '0';
    state.term = p.get('term') || '';
  }
  function saveURL() {
    const p = new URLSearchParams();
    if (state.projection !== 'all') p.set('projection', state.projection);
    if (state.species) p.set('species', state.species);
    if (state.overlay !== 'cluster') p.set('overlay', state.overlay);
    if (state.density !== (state.overlay === 'gaps')) p.set('density', state.density ? '1' : '0');
    if (state.obsolete) p.set('obsolete', '1');
    if (!state.labels) p.set('labels', '0');
    if (state.term) p.set('term', state.term);
    const url = '/landscape' + (p.toString() ? '?' + p : '');
    if (location.pathname + location.search !== url) history.replaceState({}, '', url);
  }

  async function gzipJSON(url) {
    const response = await fetch(url);
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || response.statusText);
    return body;
  }
  async function loadOverlay(species) {
    if (!metricCache.has(species)) metricCache.set(species, gzipJSON('/api/landscape/overlay?' + new URLSearchParams({species})));
    return metricCache.get(species);
  }
  async function loadSummary() {
    const p = new URLSearchParams({projection: state.projection, species: state.species});
    summary = await fetchJSON('/api/landscape?' + p);
  }

  const coords = () => state.projection === 'all' ? [points.x, points.y, points.cluster] : [points.ax, points.ay, points.aspect_cluster];
  const clusterLabel = id => points.clusterById.get(id)?.label || '';

  // The value an overlay gives a point, and how it is colored.
  function value(i) {
    const o = state.overlay;
    if (o === 'cluster') return coords()[2][i];
    if (o === 'aspect') return aspectOf(i);
    if (o === 'gaps') return overlay.gocams_closure[i] === 0 ? overlay.exp[i] : -1;
    if (o === 'created') return points.created[i];
    if (o === 'obsolete') return points.obsoleteSet.has(i) ? 1 : 0;
    if (o === 'projects' || o === 'modules') return points[o][i];
    return overlay[o]?.[i] ?? 0;
  }
  function maxOf(values) { let m = 0; for (const i of visible) if (values(i) > m) m = values(i); return m; }

  function style() {
    const o = state.overlay, n = visible.length, colors = new Uint8Array(n * 4), sizes = new Float32Array(n);
    const dim = selected.size > 0;
    const max = ['cluster', 'aspect', 'obsolete'].includes(o) ? 0 : Math.max(1, maxOf(value));
    const weights = new Float32Array(points.ids.length);
    let years = [2010, 2026];
    if (o === 'created') { let lo = 9999; for (const i of visible) if (points.created[i] && points.created[i] < lo) lo = points.created[i]; years = [Math.min(lo, 2026), points.created.reduce((a, b) => Math.max(a, b), 0)]; }
    // Draw order: background first, the points the overlay is about on top.
    const order = Array.from(visible);
    const rank = i => { const v = value(i); return typeof v === 'number' ? v : 0; };
    if (!['cluster', 'aspect'].includes(o)) order.sort((a, b) => rank(a) - rank(b));
    visible = Int32Array.from(order);
    for (let n2 = 0; n2 < n; n2++) {
      const i = visible[n2], v = value(i);
      let color = GREY, alpha = 120, size = 3;
      if (o === 'cluster') { color = PALETTE[v % PALETTE.length]; alpha = 190; weights[i] = 1; }
      else if (o === 'aspect') { color = ASPECT_COLORS[v] || GREY; alpha = 190; weights[i] = 1; }
      else if (o === 'gaps') {
        if (v > 0) { const t = Math.log1p(v) / Math.log1p(max); color = ramp(GAP_RAMP, t); alpha = 235; size = 3.5 + 4 * t; weights[i] = Math.log1p(v); }
        else if (v === -1) { color = [33, 129, 107]; alpha = 150; size = 3; }
        else { alpha = 70; size = 2.5; }
      } else if (o === 'created') {
        if (v) { const t = (v - years[0]) / Math.max(1, years[1] - years[0]); color = ramp(RAMP, t); alpha = 220; size = 3.5; weights[i] = t; }
        else alpha = 60;
      } else if (o === 'obsolete') {
        if (v) { color = [200, 40, 40]; alpha = 220; size = 3.5; weights[i] = 1; } else alpha = 70;
      } else if (v > 0) {
        const t = Math.log1p(v) / Math.log1p(max);
        color = ramp(RAMP, 0.15 + 0.85 * t); alpha = 225; size = 3 + 4 * t; weights[i] = Math.log1p(v);
      } else { alpha = 70; size = 2.5; }
      if (points.obsoleteSet.has(i) && o !== 'obsolete') { alpha = Math.min(alpha, 110); }
      if (dim && !selected.has(i)) { alpha = Math.round(alpha * 0.2); }
      if (dim && selected.has(i)) { alpha = 255; size += 1; }
      colors.set([...color, alpha], n2 * 4); sizes[n2] = size;
    }
    const [x, y] = coords();
    plot.setPoints(x, y, visible);
    plot.setStyle(colors, sizes);
    plot.setDensity(state.density ? weights : null, o === 'gaps' ? [200, 40, 30] : o === 'cluster' || o === 'aspect' ? [0, 23, 79] : [42, 120, 142]);
    plot.setRings(selected.size && selected.size <= 300 ? [...selected] : []);
    legend(max, years);
    labels();
  }

  function legend(max, years) {
    const o = state.overlay, def = overlays.find(d => d.id === o);
    let html = `<strong>${esc(def?.label || o)}</strong>`;
    if (o === 'cluster') html += '<p class="fine">Regions of similar terms, named by their most general members.</p>';
    else if (o === 'aspect') html += '<ul>' + Object.entries(ASPECTS).map(([k, l]) => `<li><i style="background:${css(ASPECT_COLORS[k])}"></i>${esc(l)}</li>`).join('') + '</ul>';
    else if (o === 'gaps') html += `<div class="ramp" style="background:${gradient(GAP_RAMP)}"></div><div class="ramp-labels"><span>1 gene</span><span>${number(max)} genes</span></div><ul><li><i style="background:${css(GAP_RAMP[2])}"></i>Experimental annotations, no GO-CAM uses the term or a descendant</li><li><i style="background:rgb(33,129,107)"></i>Used by a GO-CAM (or a descendant is)</li><li><i style="background:${css(GREY)}"></i>Neither</li></ul>`;
    else if (o === 'created') html += `<div class="ramp" style="background:${gradient(RAMP)}"></div><div class="ramp-labels"><span>${years[0]}</span><span>${years[1]}</span></div><p class="fine">Grey: no creation date recorded (mostly terms from before 2010).</p>`;
    else if (o === 'obsolete') html += '<ul><li><i style="background:rgb(200,40,40)"></i>Obsolete, placed by its former text</li></ul>';
    else html += `<div class="ramp" style="background:${gradient(RAMP.slice(1))}"></div><div class="ramp-labels"><span>1</span><span>${number(max)}</span></div><p class="fine">Log scale. Grey: none.${state.species ? ' Species: ' + esc(state.species) + '.' : ''}</p>`;
    $('ls-legend').innerHTML = html;
  }

  function labels() {
    if (!state.labels) { plot.setLabels([]); return; }
    const out = points.meta.filter(c => c.projection === state.projection).sort((a, b) => b.size - a.size).map(c => ({x: c.x, y: c.y, text: c.label, size: 13, weight: 700}));
    const k = plot.view.k;
    if (k > baseK * 3) {
      const [x, y] = coords(), candidates = [];
      for (const i of visible) {
        const [sx, sy] = plot.toScreen(x[i], y[i]);
        if (sx > 0 && sy > 0 && sx < 4000 && sy < 4000) candidates.push(i);
      }
      const rank = i => { const v = value(i); return typeof v === 'number' && !['cluster', 'aspect'].includes(state.overlay) ? v : overlay.exp_closure[i]; };
      candidates.sort((a, b) => rank(b) - rank(a));
      for (const i of candidates.slice(0, 120)) out.push({x: x[i], y: y[i] - 9 / k, text: points.labels[i], size: 11, weight: 400, color: '#293a88'});
    }
    if (focus >= 0) { const [x, y] = coords(); out.unshift({x: x[focus], y: y[focus] + 16 / k, text: points.labels[focus], size: 13, weight: 700, color: '#000'}); }
    plot.setLabels(out);
  }

  function computeVisible() {
    const out = [];
    for (let i = 0; i < points.ids.length; i++) {
      if (state.projection !== 'all' && aspectOf(i) !== state.projection) continue;
      if (points.obsoleteSet.has(i) && !state.obsolete && state.overlay !== 'obsolete') continue;
      out.push(i);
    }
    visible = Int32Array.from(out);
  }

  function counts(i) {
    const row = (label, v) => `<dt>${esc(label)}</dt><dd>${number(v)}</dd>`;
    const hidden = id => !overlays.some(o => o.id === id);
    return `<dl>${row('GO-CAMs using it', overlay.gocams[i])}${row('…or a descendant', overlay.gocams_closure[i])}${row('Genes, experimental', overlay.exp[i])}${row('…with descendants', overlay.exp_closure[i])}${row('Genes, IEA', overlay.iea[i])}${row('…with descendants', overlay.iea_closure[i])}${row('Genes, other evidence', overlay.other[i])}${hidden('reviews') ? '' : row('Review assessments', overlay.reviews[i])}${hidden('projects') ? '' : row('AIGR projects', points.projects[i])}${row('Modules', points.modules[i])}${points.created[i] ? `<dt>Created</dt><dd>${points.created[i]}</dd>` : ''}</dl>`;
  }

  // The coverage of a set of points, as the API's summarize computes it.
  function coverage(members) {
    let exp = 0, uncovered = 0, gocamTerms = 0, expTerms = 0, gapTerms = 0;
    for (const i of members) {
      exp += overlay.exp[i];
      if (overlay.exp[i]) expTerms++;
      if (overlay.gocams[i]) gocamTerms++;
      if (!overlay.gocams_closure[i]) { uncovered += overlay.exp[i]; if (overlay.exp[i]) gapTerms++; }
    }
    return {exp, uncovered, gocamTerms, expTerms, gapTerms, share: exp ? 1 - uncovered / exp : null};
  }
  const bar = share => share == null ? '' : `<div class="ls-bar" title="${Math.round(share * 100)}% of experimental annotations are on terms a GO-CAM covers"><span style="width:${Math.round(share * 100)}%"></span></div>`;
  const coverageList = c => `<dl><dt>Terms with experimental annotations</dt><dd>${number(c.expTerms)}</dd><dt>…of them without GO-CAMs</dt><dd>${number(c.gapTerms)}</dd><dt>Terms used in GO-CAMs</dt><dd>${number(c.gocamTerms)}</dd><dt>Experimental gene annotations</dt><dd>${number(c.exp)}</dd><dt>…on terms without GO-CAMs</dt><dd>${number(c.uncovered)}</dd></dl>${c.share == null ? '' : `<p class="fine">${Math.round(c.share * 100)}% of experimental annotations fall on terms a GO-CAM covers.</p>` + bar(c.share)}`;
  const termItem = (i, extra = '') => `<li><button class="ls-link" data-focus="${i}">${esc(points.labels[i])}</button> <small>${esc(points.ids[i])}${extra}</small></li>`;

  function inspectSummary() {
    const s = summary;
    const scope = state.projection === 'all' ? 'all of GO' : ASPECTS[state.projection].toLowerCase();
    let html = `<h2>Coverage of ${esc(scope)}</h2><p class="fine">${state.species ? 'Annotations and GO-CAMs of ' + esc(state.species) : 'All species'}.</p>`;
    html += `<dl><dt>Live terms</dt><dd>${number(s.totals.terms)}</dd><dt>With experimental annotations</dt><dd>${number(s.totals.experimental_terms)}</dd><dt>…without any GO-CAM</dt><dd>${number(s.totals.experimental_terms_without_gocam)}</dd><dt>Used directly in GO-CAMs</dt><dd>${number(s.totals.gocam_terms)}</dd></dl>`;
    if (s.totals.gocam_coverage != null) html += `<p class="fine">${Math.round(s.totals.gocam_coverage * 100)}% of experimental gene annotations are to terms a GO-CAM covers (the term or a descendant).</p>` + bar(s.totals.gocam_coverage);
    html += '<h3>Largest GO-CAM gaps</h3><p class="fine">Regions ranked by experimental gene annotations on terms no GO-CAM covers.</p><ol>';
    html += s.gaps.slice(0, 10).map(g => `<li><button class="ls-link" data-cluster="${g.cluster}">${esc(g.label)}</button> <small>${number(g.experimental_annotations_without_gocam)} annotations${g.gocam_coverage != null ? ' · ' + Math.round(g.gocam_coverage * 100) + '% covered' : ''}</small><br><small>${g.terms.slice(0, 3).map(t => esc(t.label)).join(' · ')}</small></li>`).join('');
    html += '</ol><h3>Top uncovered terms</h3><ol>' + s.gap_terms.slice(0, 10).map(t => termItem(byId.get(t.id), ` · ${number(t.exp)} genes`)).join('') + '</ol>';
    html += `<p class="fine"><a href="${esc('/landscape?' + new URLSearchParams({...Object.fromEntries(new URLSearchParams(location.search)), format: 'json'}))}">This summary as JSON</a></p>`;
    $('ls-inspector').innerHTML = html;
  }

  async function inspectTerm(i) {
    const id = points.ids[i];
    let html = `<p class="eyebrow">${esc(ASPECTS[aspectOf(i)] || '')}${points.obsoleteSet.has(i) ? ' · obsolete' : ''}</p><h2><a href="${termUrl(id)}">${esc(points.labels[i])}</a></h2><p class="mono">${esc(id)}</p>`;
    html += `<p class="fine">Cluster: <button class="ls-link" data-cluster="${coords()[2][i]}">${esc(clusterLabel(coords()[2][i]))}</button></p>`;
    html += counts(i);
    html += `<div class="ls-actions"><a href="${termUrl(id)}">Term page →</a><a href="${esc('/?' + new URLSearchParams({collection: 'annotations', filters: JSON.stringify([{id: 'landscape-term', field: 'isa_partof_closure', op: 'in', values: [id]}])}))}">Annotations →</a></div>`;
    html += '<h3>Nearby terms</h3><p class="fine">Loading…</p>';
    $('ls-inspector').innerHTML = html;
    const p = new URLSearchParams({projection: state.projection, species: state.species, term: id, limit: 1});
    const detail = await fetchJSON('/api/landscape?' + p);
    if (focus !== i) return;
    const near = detail.focus.neighbors.map(n => termItem(byId.get(n.id), ` · ${number(n.gocams_closure)} GO-CAMs · ${number(n.exp)} exp`)).join('');
    $('ls-inspector').innerHTML = html.replace('<p class="fine">Loading…</p>', `<ol>${near}</ol>`);
  }

  function inspectSelection() {
    const members = [...selected];
    const c = coverage(members);
    const sorted = members.sort((a, b) => overlay.exp[b] - overlay.exp[a] || overlay.exp_closure[b] - overlay.exp_closure[a]);
    const gaps = sorted.filter(i => overlay.exp[i] && !overlay.gocams_closure[i]);
    const ids = sorted.map(i => points.ids[i]);
    let html = `<h2>${number(members.length)} selected ${members.length === 1 ? 'term' : 'terms'}</h2>`;
    html += coverageList(c);
    const search = '/?' + new URLSearchParams({collection: 'terms', filters: JSON.stringify([{id: 'landscape-selection', field: 'id', op: 'in', values: ids.slice(0, 200)}])});
    const annotations = '/?' + new URLSearchParams({collection: 'annotations', filters: JSON.stringify([{id: 'landscape-selection', field: 'ontology_class_id', op: 'in', values: ids.slice(0, 200)}])});
    html += `<div class="ls-actions"><a href="${esc(search)}">Search these terms →</a><a href="${esc(annotations)}">Their annotations →</a><button id="ls-copy" type="button">Copy IDs</button><button id="ls-tsv" type="button">TSV ↓</button></div>`;
    if (ids.length > 200) html += `<p class="fine">Search links carry the first 200 terms, by experimental annotations; Copy and TSV have all ${number(ids.length)}.</p>`;
    if (gaps.length) html += '<h3>Uncovered, most annotated</h3><ol>' + gaps.slice(0, 15).map(i => termItem(i, ` · ${number(overlay.exp[i])} genes`)).join('') + '</ol>';
    html += '<h3>Terms</h3><ol>' + sorted.slice(0, 100).map(i => termItem(i, ` · ${number(overlay.gocams_closure[i])} GO-CAMs`)).join('') + '</ol>';
    $('ls-inspector').innerHTML = html;
    $('ls-copy').onclick = () => navigator.clipboard.writeText(ids.join('\n'));
    $('ls-tsv').onclick = () => {
      const head = ['id', 'label', 'aspect', 'exp', 'exp_closure', 'iea', 'gocams', 'gocams_closure', 'reviews'];
      const rows = sorted.map(i => [points.ids[i], points.labels[i], aspectOf(i), overlay.exp[i], overlay.exp_closure[i], overlay.iea[i], overlay.gocams[i], overlay.gocams_closure[i], overlay.reviews[i]].join('\t'));
      AmigoCommon.download(new Blob([[head.join('\t'), ...rows].join('\n') + '\n'], {type: 'text/tab-separated-values'}), `go-landscape-selection-${build}.tsv`);
    };
  }

  function inspect() {
    if (focus >= 0) inspectTerm(focus);
    else if (selected.size) inspectSelection();
    else inspectSummary();
  }

  function setFocus(i, center = false) {
    focus = i; state.term = i >= 0 ? points.ids[i] : '';
    if (i >= 0 && points.obsoleteSet.has(i) && !state.obsolete) { state.obsolete = true; $('ls-obsolete').checked = true; computeVisible(); style(); }
    if (i >= 0 && state.projection !== 'all' && aspectOf(i) !== state.projection) { state.projection = aspectOf(i); $('ls-projection').value = state.projection; refresh(true); }
    plot.setFocus(i);
    if (center && i >= 0) plot.center(i, baseK * 8);
    labels(); saveURL(); inspect();
  }

  function select(members, additive) {
    if (!additive) selected = new Set();
    for (const i of members) selected.add(i);
    focus = -1; state.term = ''; plot.setFocus(-1);
    style(); saveURL(); inspect();
  }

  async function refresh(keepView = false) {
    $('ls-status').textContent = 'Loading…';
    [overlay] = await Promise.all([loadOverlay(state.species), loadSummary()]);
    computeVisible();
    selected = new Set([...selected].filter(i => state.projection === 'all' || aspectOf(i) === state.projection));
    style();
    if (!keepView) { plot.fit(visible); baseK = plot.view.k; }
    const shown = visible.length;
    $('ls-status').textContent = `${number(shown)} terms · ${summary.method.model}`;
    saveURL(); inspect();
  }

  function suggestions(text) {
    const q = text.trim().toLowerCase();
    if (q.length < 3) return [];
    const out = [];
    for (let i = 0; i < points.ids.length && out.length < 25; i++) if (points.labels[i].toLowerCase().includes(q) || points.ids[i].toLowerCase() === q) out.push(i);
    return out.sort((a, b) => points.labels[a].length - points.labels[b].length);
  }

  function tooltip(i, [sx, sy]) {
    const tip = $('ls-tooltip');
    if (i < 0) { tip.hidden = true; return; }
    const v = value(i), o = state.overlay;
    const shown = o === 'cluster' ? clusterLabel(v) : o === 'aspect' ? ASPECTS[v] : o === 'gaps' ? (v > 0 ? `${number(v)} experimentally annotated genes, no GO-CAM` : v === -1 ? 'Covered by a GO-CAM' : 'No experimental annotations') : o === 'created' ? (v || 'no date') : o === 'obsolete' ? (v ? 'obsolete' : 'live') : number(v);
    tip.innerHTML = `<strong>${esc(points.labels[i])}</strong><br><small>${esc(points.ids[i])} · ${esc(ASPECTS[aspectOf(i)] || '')}</small><br>${esc(shown)}<br><small>${number(overlay.gocams_closure[i])} GO-CAMs (with descendants) · ${number(overlay.exp_closure[i])} genes with experimental evidence</small>`;
    tip.hidden = false;
    const box = $('ls-canvas').getBoundingClientRect();
    tip.style.left = Math.min(sx + 14, box.width - 330) + 'px'; tip.style.top = Math.min(sy + 14, box.height - 90) + 'px';
  }

  async function init() {
    try {
      readURL();
      const [data, first] = await Promise.all([gzipJSON('/api/landscape/points'), fetchJSON('/api/landscape?' + new URLSearchParams({projection: state.projection, species: state.species}))]);
      summary = first; build = first.build_id; overlays = first.overlays;
      $('build').textContent = 'Pinned build ' + build;
      const obsolete = new Set(data.obsolete);
      points = {...data, x: Float32Array.from(data.x), y: Float32Array.from(data.y), ax: Float32Array.from(data.ax), ay: Float32Array.from(data.ay), obsoleteSet: obsolete, meta: data.clusters, clusterById: new Map(data.clusters.map(c => [c.id, c]))};
      points.ids.forEach((id, i) => byId.set(id, i));
      $('ls-projection').innerHTML = Object.entries(first.projections).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('');
      $('ls-species').innerHTML = '<option value="">All species</option>' + first.species_options.map(s => `<option>${esc(s)}</option>`).join('');
      $('ls-overlay').innerHTML = overlays.map(o => `<option value="${esc(o.id)}">${esc(o.label)}</option>`).join('');
      if (!overlays.some(o => o.id === state.overlay)) state.overlay = 'cluster';
      $('ls-projection').value = state.projection; $('ls-species').value = state.species; $('ls-overlay').value = state.overlay;
      $('ls-density').checked = state.density; $('ls-labels').checked = state.labels; $('ls-obsolete').checked = state.obsolete;
      plot = AmigoScatter.create({
        container: $('ls-canvas'), gl: $('ls-gl'), density: $('ls-density-layer'), overlay: $('ls-overlay-layer'),
        onHover: tooltip,
        onClick: i => { if (i >= 0) setFocus(i); else if (focus >= 0) setFocus(-1); },
        onOpen: i => { location.href = termUrl(points.ids[i]); },
        onSelect: select,
        onView: () => { clearTimeout(init.labelTimer); init.labelTimer = setTimeout(labels, 60); },
      });
      document.querySelectorAll('.ls-tools button').forEach(b => b.onclick = () => {
        document.querySelectorAll('.ls-tools button').forEach(o => o.setAttribute('aria-pressed', String(o === b)));
        plot.setTool(b.dataset.tool);
      });
      $('ls-fit').onclick = () => plot.fit(selected.size ? [...selected] : visible);
      $('ls-in').onclick = () => plot.zoom(1.5); $('ls-out').onclick = () => plot.zoom(1 / 1.5);
      $('ls-clear').onclick = () => { selected = new Set(); setFocus(-1); style(); };
      $('ls-png').onclick = async () => AmigoCommon.download(await plot.png(), `go-landscape-${state.projection}-${state.overlay}.png`);
      $('ls-projection').onchange = e => { state.projection = e.target.value; focus = -1; state.term = ''; plot.setFocus(-1); refresh(); };
      $('ls-species').onchange = e => { state.species = e.target.value; refresh(true); };
      $('ls-overlay').onchange = e => { state.overlay = e.target.value; computeVisible(); style(); saveURL(); };
      $('ls-gaps').onclick = () => { state.overlay = 'gaps'; state.density = true; $('ls-overlay').value = 'gaps'; $('ls-density').checked = true; computeVisible(); style(); saveURL(); };
      $('ls-density').onchange = e => { state.density = e.target.checked; style(); saveURL(); };
      $('ls-labels').onchange = e => { state.labels = e.target.checked; labels(); saveURL(); };
      $('ls-obsolete').onchange = e => { state.obsolete = e.target.checked; computeVisible(); style(); saveURL(); };
      $('ls-query').oninput = e => { $('ls-suggestions').innerHTML = suggestions(e.target.value).map(i => `<option value="${esc(points.labels[i])}">${esc(points.ids[i])}</option>`).join(''); };
      $('ls-find').onsubmit = e => {
        e.preventDefault();
        const q = $('ls-query').value.trim();
        const i = byId.get(q.toUpperCase()) ?? points.labels.findIndex(l => l.toLowerCase() === q.toLowerCase());
        const hit = i >= 0 ? i : suggestions(q)[0];
        if (hit != null && hit >= 0) setFocus(hit, true);
      };
      $('ls-inspector').onclick = e => {
        const target = e.target.closest('[data-focus],[data-cluster]');
        if (!target) return;
        if (target.dataset.focus) setFocus(Number(target.dataset.focus), true);
        else {
          const id = Number(target.dataset.cluster), [, , cluster] = coords();
          const members = Array.from(visible).filter(i => cluster[i] === id);
          select(members, false); plot.fit(members);
        }
      };
      await refresh();
      if (state.term) {
        const i = byId.get(state.term);
        if (i == null) $('ls-status').textContent = `${state.term} is not in this build's landscape`;
        else setFocus(i, true);
      }
    } catch (error) {
      $('ls-error').textContent = error.message; $('ls-error').hidden = false;
      $('ls-status').textContent = 'Landscape unavailable';
      $('ls-inspector').innerHTML = '<p>The landscape could not be loaded.</p>';
    }
  }
  document.addEventListener('DOMContentLoaded', init);
})();
