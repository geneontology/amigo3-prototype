// AmigoTree: an SVG viewer for PANTHER gene trees with GO annotation overlays.
// Written for AmiGO; no third-party runtime. Rendering, layout and interaction
// live here; data comes from /api/evolution/families/{id}.
const AmigoTree = (() => {
  const EVENTS = {
    speciation: {label: 'Speciation', glyph: 'circle'},
    duplication: {label: 'Duplication', glyph: 'square'},
    horizontal_transfer: {label: 'Horizontal transfer', glyph: 'diamond'},
  };
  const CELLS = {E: 'Experimental', B: 'IBA', C: 'Other curated', I: 'IEA', O: 'Other evidence', N: 'NOT'};
  const ASPECTS = {F: 'Molecular function', P: 'Biological process', C: 'Cellular component'};
  const ROW = 18, HEADER = 150, PAD = 12, CELL = 15, BAND = 6, GLYPH = 4.5;
  const {esc, download: saveBlob} = AmigoCommon;
  // species.js declares AmigoSpecies with const, so it is a global binding but not a window property.
  const speciesLabel = key => (typeof AmigoSpecies !== 'undefined' && key ? AmigoSpecies.label(key) : key) || '';
  const eventLabel = event => EVENTS[event]?.label || (event ? event.replaceAll('_', ' ') : 'Unspecified event');

  function palette(el) {
    const style = getComputedStyle(el);
    const read = (name, fallback) => style.getPropertyValue(name).trim() || fallback;
    return {
      text: read('--text', '#333'), muted: read('--text-muted', '#586475'), line: read('--tree-line', '#7b8698'),
      focus: read('--go-navy', '#00174f'), link: read('--go-blue', '#4252af'), surface: read('--surface', '#fff'),
      row: read('--surface-blue', '#e9effa'), border: read('--border', '#cdd6e5'),
      speciation: read('--tree-speciation', '#4252af'), duplication: read('--tree-duplication', '#b05a0e'),
      horizontal_transfer: read('--tree-transfer', '#7b3fa0'),
      E: read('--tree-experimental', '#28652e'), B: read('--tree-iba', '#4252af'), C: read('--tree-curated', '#2f7f86'),
      I: read('--tree-iea', '#9aa5b4'), O: read('--tree-other', '#cdd6e5'), N: read('--tree-not', '#b42318'),
      gain: read('--tree-gain', '#28652e'), loss: read('--tree-not', '#b42318'),
      gainShade: read('--tree-gain-shade', 'rgba(40,101,46,.10)'), lossShade: read('--tree-loss-shade', 'rgba(180,35,24,.10)'),
      band: [read('--tree-band-a', '#c9d6f0'), read('--tree-band-b', '#e4c9a8'), read('--tree-band-c', '#cfe3cf'), read('--tree-band-d', '#e6cfe6')],
    };
  }

  function build(data) {
    const byId = new Map(data.nodes.map(n => [n.id, {...n, children: []}]));
    let root = null;
    for (const node of byId.values()) {
      const parent = byId.get(node.parent);
      if (parent) parent.children.push(node); else root ||= node;
      node.parentNode = parent || null;
    }
    // Depth, cumulative branch length, and leaves under each node (post-order).
    (function walk(node, depth, distance) {
      node.depth = depth; node.distance = distance; node.leafCount = 0; node.genes = [];
      if (!node.children.length) { node.leafCount = 1; node.genes = [node]; }
      for (const child of node.children) {
        walk(child, depth + 1, distance + (Number(child.length) || 0));
        node.leafCount += child.leafCount; node.genes.push(...child.genes);
      }
    })(root, 0, 0);
    return {root, byId};
  }

  function mount(el, data, options = {}) {
    const {root, byId} = build(data);
    const markers = new Map(); // ptn → {gains:[column], losses:[column]}
    for (const column of data.columns) {
      for (const id of column.gain_nodes) { const m = markers.get(id) || {gains: [], losses: []}; m.gains.push(column); markers.set(id, m); }
      for (const id of column.loss_nodes) { const m = markers.get(id) || {gains: [], losses: []}; m.losses.push(column); markers.set(id, m); }
    }
    const focusLeaf = options.focusGene ? root.genes.find(n => n.gene_id === options.focusGene) : null;
    const focusNode = byId.get(options.focusNode) || focusLeaf;
    const focusPath = new Set();
    for (let n = focusNode; n; n = n.parentNode) focusPath.add(n.id);
    const state = {
      collapsed: new Set(), layout: 'cladogram', zoom: 1, selected: focusNode?.id || root.id,
      column: null, search: '', aspect: '', rows: [], visible: [],
    };
    const subfamilyRoots = [...byId.values()].filter(n => n.subfamily_root && n.children.length);
    const limit = options.compact ? 60 : 160;
    function collapseSubfamilies() {
      state.collapsed = new Set(subfamilyRoots.filter(n => !focusPath.has(n.id) && n.leafCount > 1).map(n => n.id));
    }
    if (root.leafCount > limit) collapseSubfamilies();

    el.classList.add('amigo-tree');
    el.innerHTML = `
      <div class="tree-toolbar" role="toolbar" aria-label="Tree controls">
        <input type="search" class="tree-search" aria-label="Find a gene, species or subfamily in the tree" placeholder="Find gene, species or subfamily…">
        <div class="view-mode-group" role="group" aria-label="Branch lengths">
          <button type="button" data-layout="cladogram" aria-pressed="true">Cladogram</button><button type="button" data-layout="phylogram" aria-pressed="false">Branch lengths</button>
        </div>
        <select class="tree-aspect" aria-label="Annotation columns"><option value="">All aspects</option>${Object.entries(ASPECTS).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select>
        <div class="tree-buttons">
          <button type="button" data-action="collapse" ${subfamilyRoots.length ? '' : 'hidden'}>Collapse subfamilies</button>
          <button type="button" data-action="expand">Expand all</button>
          <button type="button" data-action="zoom-out" aria-label="Zoom out">−</button><button type="button" data-action="zoom-in" aria-label="Zoom in">+</button><button type="button" data-action="fit">Fit</button>
          <button type="button" data-action="svg">SVG</button><button type="button" data-action="png">PNG</button>
        </div>
      </div>
      <p class="tree-status" role="status" aria-live="polite"></p>
      <div class="tree-layout">
        <div class="tree-scroll" tabindex="0" role="group" aria-label="${esc(options.label || 'Gene tree')}. Arrow keys move between nodes; Enter opens a gene or collapses a clade. Node details follow the tree."></div>
        <aside class="tree-details" aria-live="polite"></aside>
      </div>
      <div class="tree-legend" aria-label="Legend"></div>
      <details class="tree-table"><summary>Tree as a table</summary><div></div></details>`;
    const scroll = el.querySelector('.tree-scroll');
    const colors = palette(el);

    function columns() { return data.columns.filter(c => !state.aspect || c.aspect === state.aspect); }

    function layout() {
      state.rows = []; state.visible = [];
      // A clade expanded since the last layout must not keep the row it had while collapsed.
      for (const node of byId.values()) node.row = undefined;
      (function walk(node) {
        state.visible.push(node);
        if (!node.children.length || state.collapsed.has(node.id)) { node.row = state.rows.length; state.rows.push(node); node.y = node.row * ROW; return; }
        node.children.forEach(walk);
        node.y = (node.children[0].y + node.children.at(-1).y) / 2;
      })(root);
      const maxDepth = Math.max(...state.visible.map(n => n.depth), 1);
      const maxDistance = Math.max(...state.visible.map(n => n.distance), 1e-9);
      const treeWidth = options.compact ? 260 : Math.min(560, Math.max(260, maxDepth * 22));
      for (const node of state.visible) {
        node.x = PAD + (state.layout === 'phylogram' ? node.distance / maxDistance : node.depth / maxDepth) * treeWidth;
      }
      const labelChars = Math.max(10, ...state.rows.map(n => rowLabel(n).length + (n.children.length ? 0 : speciesLabel(n.species).length + 3)));
      return {treeWidth, labelX: PAD + treeWidth + 14 + BAND + 8, labelWidth: Math.min(330, labelChars * 6.6)};
    }

    function rowLabel(node) {
      if (node.children.length) {
        const name = node.subfamily_root ? `${node.subfamily_root.split(':').pop()} ${node.subfamily_name || ''}`.trim() : (node.taxon_range || eventLabel(node.event));
        return `${name} · ${node.leafCount} genes`;
      }
      return node.symbol || node.uniprot_id || node.id;
    }

    function matches(node) {
      const q = state.search.trim().toLowerCase();
      if (!q) return false;
      return [node.symbol, node.gene_id, node.uniprot_id, node.organism, node.species, speciesLabel(node.species), node.subfamily_id, node.subfamily_name, node.id, node.taxon_range]
        .some(v => String(v || '').toLowerCase().includes(q));
    }

    function inherited() {
      // Rows below gain (or loss) nodes of the selected column, nearest annotated ancestor winning.
      const result = new Map();
      if (!state.column) return result;
      const column = data.columns.find(c => c.id === state.column);
      if (!column) return result;
      const gains = new Set(column.gain_nodes), losses = new Set(column.loss_nodes);
      (function walk(node, mode) {
        if (gains.has(node.id)) mode = 'gain';
        if (losses.has(node.id)) mode = 'loss';
        if (node.row !== undefined && mode) result.set(node.row, mode);
        if (!state.collapsed.has(node.id)) node.children.forEach(child => walk(child, mode));
      })(root, null);
      return result;
    }

    function render() {
      const geometry = layout();
      const cols = columns();
      const gridX = geometry.labelX + geometry.labelWidth + 10;
      // Column labels run at 60°; each header's hit area is the slanted strip its label occupies.
      const slantY = HEADER - 8, slantX = slantY * Math.tan(Math.PI / 6);
      const width = gridX + cols.length * CELL + (cols.length ? slantX : 0) + PAD;
      const top = cols.length ? HEADER : 16;
      const height = top + state.rows.length * ROW + PAD;
      const shades = inherited();
      const parts = [];
      const y = node => top + node.y + ROW / 2;
      // Row backgrounds: inheritance shading, search hits and the focus gene.
      state.rows.forEach((node, i) => {
        const yy = top + i * ROW;
        const fill = node === focusLeaf ? colors.row : matches(node) ? 'rgba(243,200,75,.35)' : shades.get(i) === 'gain' ? colors.gainShade : shades.get(i) === 'loss' ? colors.lossShade : null;
        if (fill) parts.push(`<rect x="0" y="${yy}" width="${width}" height="${ROW}" fill="${fill}"/>`);
      });
      // Selected column highlight, beneath the cells so their tooltips stay reachable.
      cols.forEach((column, c) => {
        if (column.id === state.column) parts.push(`<rect x="${gridX + c * CELL}" y="${top}" width="${CELL}" height="${height - top}" fill="rgba(66,82,175,.12)" pointer-events="none"/>`);
      });
      // Subfamily bands.
      const bandX = PAD + geometry.treeWidth + 14;
      const subfamilies = [...new Set(state.rows.map(n => n.subfamily_id).filter(Boolean))];
      state.rows.forEach((node, i) => {
        if (!node.subfamily_id) return;
        const color = colors.band[subfamilies.indexOf(node.subfamily_id) % colors.band.length];
        parts.push(`<rect x="${bandX}" y="${top + i * ROW + 1}" width="${BAND}" height="${ROW - 2}" fill="${color}"><title>${esc(node.subfamily_id)} ${esc(node.subfamily_name)}</title></rect>`);
      });
      // Branches.
      for (const node of state.visible) {
        if (!node.children.length || state.collapsed.has(node.id)) continue;
        const ys = node.children.map(y);
        const onPath = focusPath.has(node.id);
        parts.push(`<line x1="${node.x}" y1="${Math.min(...ys)}" x2="${node.x}" y2="${Math.max(...ys)}" stroke="${colors.line}" stroke-width="1.2"/>`);
        for (const child of node.children) {
          const path = onPath && focusPath.has(child.id);
          parts.push(`<line x1="${node.x}" y1="${y(child)}" x2="${child.x}" y2="${y(child)}" stroke="${path ? colors.focus : colors.line}" stroke-width="${path ? 2.6 : 1.2}"/>`);
          if (path) parts.push(`<line x1="${node.x}" y1="${y(node)}" x2="${node.x}" y2="${y(child)}" stroke="${colors.focus}" stroke-width="2.6"/>`);
        }
      }
      // Leaf leaders, collapsed clades, labels and grid.
      state.rows.forEach((node, i) => {
        const yy = y(node);
        if (node.children.length) {
          parts.push(`<path d="M${node.x} ${yy} L${PAD + geometry.treeWidth} ${yy - 6} L${PAD + geometry.treeWidth} ${yy + 6} Z" fill="${colors.border}" stroke="${colors.line}" data-node="${esc(node.id)}" class="tree-hit"><title>Collapsed: ${esc(rowLabel(node))}</title></path>`);
        } else {
          parts.push(`<line x1="${node.x}" y1="${yy}" x2="${PAD + geometry.treeWidth + 10}" y2="${yy}" stroke="${colors.border}" stroke-dasharray="2 3"/>`);
        }
        const label = esc(rowLabel(node));
        const species = node.children.length ? '' : `<tspan fill="${colors.muted}" font-size="11"> ${esc(speciesLabel(node.species) || node.organism)}</tspan>`;
        const weight = node === focusLeaf ? ' font-weight="700"' : '';
        const text = `<text x="${geometry.labelX}" y="${yy + 4}" font-size="12"${weight} fill="${node.gene_id ? colors.link : colors.text}" data-node="${esc(node.id)}" class="tree-hit">${label}${species}<title>${esc(node.definition || node.uniprot_id || node.id)}</title></text>`;
        parts.push(node.gene_id && !node.children.length ? `<a href="/genes/${encodeURIComponent(node.gene_id)}">${text}</a>` : text);
        const cells = node.children.length ? null : data.cells[node.gene_id];
        cols.forEach((column, c) => {
          const code = cells?.[column.id];
          const x = gridX + c * CELL;
          if (!code) { parts.push(`<rect x="${x + 2}" y="${yy - 5}" width="${CELL - 4}" height="${CELL - 4}" fill="none" stroke="${colors.border}" stroke-width=".6"/>`); return; }
          const main = ['E', 'C', 'B', 'I', 'O'].find(letter => code.includes(letter));
          if (main) parts.push(`<rect x="${x + 1}" y="${yy - 6}" width="${CELL - 2}" height="${CELL - 2}" rx="2" fill="${colors[main]}"><title>${esc(column.label)}: ${[...code].map(k => CELLS[k]).join(', ')}</title></rect>`);
          if (code.includes('N')) parts.push(`<path d="M${x + 3} ${yy - 4} L${x + CELL - 3} ${yy + 6} M${x + CELL - 3} ${yy - 4} L${x + 3} ${yy + 6}" stroke="${colors.N}" stroke-width="2"><title>${esc(column.label)}: NOT</title></path>`);
        });
      });
      // IBA gain (▲ above) and loss (▼ below) markers; losses often sit on a single gene's branch.
      function markerGlyphs(node, xx, yy, gap) {
        const marker = markers.get(node.id);
        if (!marker) return;
        const gains = marker.gains.filter(c => !state.column || c.id === state.column);
        const losses = marker.losses.filter(c => !state.column || c.id === state.column);
        if (gains.length) parts.push(`<path d="M${xx - 5} ${yy - gap} L${xx + 5} ${yy - gap} L${xx} ${yy - gap - 7} Z" fill="${colors.gain}"><title>Function gained here (IBA): ${esc(gains.map(c => c.label).join('; '))}</title></path>`);
        if (losses.length) parts.push(`<path d="M${xx - 5} ${yy + gap} L${xx + 5} ${yy + gap} L${xx} ${yy + gap + 7} Z" fill="${colors.loss}"><title>Function lost here (NOT, IBA): ${esc(losses.map(c => c.label).join('; '))}</title></path>`);
      }
      // Internal node glyphs and IBA gain/loss markers.
      for (const node of state.visible) {
        if (!node.children.length) {
          parts.push(`<circle cx="${node.x}" cy="${y(node)}" r="2.2" fill="${node === focusLeaf ? colors.focus : colors.line}" data-node="${esc(node.id)}" class="tree-hit"/>`);
          markerGlyphs(node, node.x, y(node), 3);
          continue;
        }
        const color = colors[node.event] || colors.line;
        const xx = node.x, yy = y(node), g = GLYPH;
        const title = `<title>${esc(eventLabel(node.event))}${node.taxon_range ? ' · ' + esc(node.taxon_range) : ''} · ${esc(node.id)}</title>`;
        const attrs = `fill="${colors.surface}" stroke="${color}" stroke-width="2" data-node="${esc(node.id)}" class="tree-hit"`;
        const glyph = EVENTS[node.event]?.glyph;
        parts.push(glyph === 'square' ? `<rect x="${xx - g}" y="${yy - g}" width="${2 * g}" height="${2 * g}" ${attrs}>${title}</rect>`
          : glyph === 'diamond' ? `<path d="M${xx} ${yy - g - 1} L${xx + g + 1} ${yy} L${xx} ${yy + g + 1} L${xx - g - 1} ${yy} Z" ${attrs}>${title}</path>`
          : `<circle cx="${xx}" cy="${yy}" r="${glyph ? g : 3}" ${attrs}>${title}</circle>`);
        markerGlyphs(node, xx, yy, 8);
        if (node.id === state.selected) parts.push(`<circle cx="${xx}" cy="${yy}" r="${g + 4}" fill="none" stroke="${colors.focus}" stroke-width="1.5" stroke-dasharray="3 2"/>`);
      }
      const selectedRow = byId.get(state.selected);
      if (selectedRow?.row !== undefined && !selectedRow.children.length) parts.push(`<rect x="1" y="${top + selectedRow.row * ROW + 1}" width="${width - 2}" height="${ROW - 2}" fill="none" stroke="${colors.focus}" stroke-dasharray="3 2"/>`);
      // Column headers.
      cols.forEach((column, c) => {
        const x = gridX + c * CELL + CELL / 2;
        const active = column.id === state.column;
        const label = `${column.kind === 'iba' ? '● ' : ''}${column.label}`;
        const x0 = x - CELL / 2, base = HEADER;
        const strip = `${x0},${base} ${x0 + CELL},${base} ${x0 + CELL + slantX},${base - slantY} ${x0 + slantX},${base - slantY}`;
        parts.push(`<g class="tree-column" data-column="${esc(column.id)}" role="button" tabindex="0" aria-pressed="${active}" aria-label="${esc(column.label)} (${esc(column.id)})${column.kind === 'iba' ? ', modelled by IBA' : ''}"><title>${esc(column.label)} · ${esc(column.id)} · ${esc(ASPECTS[column.aspect] || '')}${column.kind === 'iba' ? ' · modelled at ancestral nodes (IBA)' : ' · experimental evidence among loaded genes'}. Click to show where it was gained or lost.</title><polygon points="${strip}" fill="${active ? 'rgba(66,82,175,.12)' : 'transparent'}"/><text transform="translate(${x + 3} ${HEADER - 6}) rotate(-60)" font-size="11" pointer-events="none" fill="${column.kind === 'iba' ? colors.link : colors.text}"${active ? ' font-weight="700"' : ''}>${esc(label.length > 34 ? label.slice(0, 33) + '…' : label)}</text></g>`);
      });
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width * state.zoom}" height="${height * state.zoom}" font-family="Lato, Helvetica Neue, Arial, sans-serif" role="img" aria-label="${esc(data.family.name || data.family.id)} gene tree">${parts.join('')}</svg>`;
      scroll.innerHTML = svg;
      el.querySelector('.tree-status').textContent = `${root.leafCount.toLocaleString()} genes in the tree (${state.rows.length.toLocaleString()} rows shown${state.collapsed.size ? `, ${state.collapsed.size} clades collapsed` : ''})${state.search ? ` · ${state.rows.filter(matches).length} matches` : ''}${state.column ? ` · showing where “${data.columns.find(c => c.id === state.column)?.label}” was gained or lost` : ''}`;
      details();
    }

    function details() {
      const node = byId.get(state.selected);
      const panel = el.querySelector('.tree-details');
      if (!node) { panel.innerHTML = ''; return; }
      const marker = markers.get(node.id);
      const terms = (items, label) => items?.length ? `<dt>${label}</dt><dd><ul>${items.map(c => `<li><a href="/terms/${encodeURIComponent(c.id)}">${esc(c.label)}</a></li>`).join('')}</ul></dd>` : '';
      const loaded = node.genes.filter(g => g.gene_id).length;
      panel.innerHTML = node.children.length
        ? `<h3>${esc(eventLabel(node.event))}</h3><dl class="tree-facts"><dt>Node</dt><dd class="mono">${esc(node.id)}</dd>${node.taxon_range ? `<dt>Taxonomic range</dt><dd>${esc(node.taxon_range)}</dd>` : ''}${node.subfamily_root ? `<dt>Subfamily</dt><dd>${esc(node.subfamily_root)} ${esc(node.subfamily_name)}</dd>` : ''}<dt>Genes below</dt><dd>${node.leafCount.toLocaleString()} (${loaded.toLocaleString()} with AmiGO pages)</dd>${terms(marker?.gains, 'Gained here (IBA)')}${terms(marker?.losses, 'Lost here (NOT, IBA)')}</dl><button type="button" class="text-button" data-action="toggle">${state.collapsed.has(node.id) ? 'Expand clade' : 'Collapse clade'}</button>`
        : `<h3>${node.gene_id ? `<a href="/genes/${encodeURIComponent(node.gene_id)}">${esc(node.symbol)}</a>` : esc(node.symbol || node.id)}</h3><dl class="tree-facts"><dt>Species</dt><dd>${esc(speciesLabel(node.species) || node.organism)}</dd>${node.definition ? `<dt>Protein</dt><dd>${esc(node.definition)}</dd>` : ''}<dt>Node</dt><dd class="mono">${esc(node.id)}</dd>${node.uniprot_id ? `<dt>UniProt</dt><dd><a href="https://www.uniprot.org/uniprotkb/${encodeURIComponent(node.uniprot_id.replace('UniProtKB:', ''))}/entry" target="_blank" rel="noopener">${esc(node.uniprot_id)} ↗</a></dd>` : ''}${node.subfamily_id ? `<dt>Subfamily</dt><dd>${esc(node.subfamily_id)} ${esc(node.subfamily_name)}</dd>` : ''}${node.gene_id ? '' : '<dt>AmiGO page</dt><dd>None: this protein did not map to one loaded gene.</dd>'}${terms(marker?.gains, 'Gained on this branch (IBA)')}${terms(marker?.losses, 'Lost on this branch (NOT, IBA)')}</dl>`;
      const toggle = panel.querySelector('[data-action="toggle"]');
      if (toggle) toggle.onclick = () => { toggleNode(node); };
    }

    function toggleNode(node) {
      if (!node.children.length || node === root) return;
      if (state.collapsed.has(node.id)) state.collapsed.delete(node.id); else state.collapsed.add(node.id);
      render();
    }

    function select(node, reveal = true) {
      if (!node) return;
      state.selected = node.id;
      render();
      if (reveal) scrollTo(node);
      options.onSelect?.(node);
    }

    function scrollTo(node) {
      const target = scroll.querySelector(`[data-node="${CSS.escape(node.id)}"]`);
      if (!target) return;
      const box = target.getBoundingClientRect(), frame = scroll.getBoundingClientRect();
      if (box.top < frame.top || box.bottom > frame.bottom) scroll.scrollTop += box.top - frame.top - frame.height / 2;
      if (box.left < frame.left || box.right > frame.right) scroll.scrollLeft += box.left - frame.left - 40;
    }

    // Visible node order for keyboard movement.
    function step(delta) {
      const order = state.visible.filter(n => !n.parentNode || !hiddenByCollapse(n));
      const index = order.findIndex(n => n.id === state.selected);
      select(order[Math.max(0, Math.min(order.length - 1, index + delta))]);
    }
    function hiddenByCollapse(node) {
      for (let p = node.parentNode; p; p = p.parentNode) if (state.collapsed.has(p.id)) return true;
      return false;
    }

    scroll.addEventListener('click', event => {
      const column = event.target.closest('[data-column]');
      if (column) { state.column = state.column === column.dataset.column ? null : column.dataset.column; render(); return; }
      const hit = event.target.closest('[data-node]');
      if (!hit || event.target.closest('a')) return;
      const node = byId.get(hit.dataset.node);
      if (node.id === state.selected && node.children.length) toggleNode(node); else select(node, false);
    });
    scroll.addEventListener('keydown', event => {
      // A focused gene link keeps its own keyboard behaviour, as it does for clicks.
      if (event.target.closest('a')) return;
      if (event.target.closest('[data-column]') && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault(); event.target.closest('[data-column]').dispatchEvent(new MouseEvent('click', {bubbles: true})); return;
      }
      const node = byId.get(state.selected);
      const keys = {
        ArrowDown: () => step(1), ArrowUp: () => step(-1), Home: () => select(root), End: () => select(state.rows.at(-1)),
        ArrowLeft: () => node.children.length && !state.collapsed.has(node.id) && node !== root ? toggleNode(node) : select(node.parentNode),
        ArrowRight: () => state.collapsed.has(node.id) ? toggleNode(node) : select(node.children[0]),
        Enter: () => node.children.length ? toggleNode(node) : node.gene_id && (location.href = '/genes/' + encodeURIComponent(node.gene_id)),
      };
      if (keys[event.key]) { event.preventDefault(); keys[event.key](); }
    });
    scroll.addEventListener('wheel', event => {
      if (!event.ctrlKey) return;
      event.preventDefault();
      zoom(event.deltaY < 0 ? 1.15 : 1 / 1.15);
    }, {passive: false});
    function zoom(factor) { state.zoom = Math.max(0.3, Math.min(3, state.zoom * factor)); render(); }
    function fit() {
      const svg = scroll.querySelector('svg');
      const natural = svg.viewBox.baseVal;
      state.zoom = Math.max(0.3, Math.min(1.5, (scroll.clientWidth - 4) / natural.width));
      render();
    }
    el.querySelector('.tree-search').addEventListener('input', event => {
      state.search = event.target.value;
      if (state.search.trim()) {
        // Reveal matches hidden inside collapsed clades.
        for (const leaf of root.genes.filter(matches)) for (let p = leaf.parentNode; p; p = p.parentNode) state.collapsed.delete(p.id);
      }
      render();
      const first = state.rows.find(matches);
      if (first) scrollTo(first);
    });
    el.querySelector('.tree-aspect').addEventListener('change', event => { state.aspect = event.target.value; render(); });
    el.querySelectorAll('[data-layout]').forEach(button => button.addEventListener('click', () => {
      state.layout = button.dataset.layout;
      el.querySelectorAll('[data-layout]').forEach(b => b.setAttribute('aria-pressed', String(b === button)));
      render();
    }));
    const actions = {
      collapse: () => { collapseSubfamilies(); render(); },
      expand: () => { state.collapsed.clear(); render(); },
      'zoom-in': () => zoom(1.25), 'zoom-out': () => zoom(1 / 1.25), fit,
      svg: () => download(new Blob([serialize()], {type: 'image/svg+xml'}), 'svg'),
      png: () => {
        const svg = scroll.querySelector('svg'), box = svg.viewBox.baseVal;
        const image = new Image();
        image.onload = () => {
          const canvas = document.createElement('canvas');
          canvas.width = box.width * 2; canvas.height = box.height * 2;
          const context = canvas.getContext('2d');
          context.fillStyle = colors.surface; context.fillRect(0, 0, canvas.width, canvas.height);
          context.scale(2, 2); context.drawImage(image, 0, 0, box.width, box.height);
          canvas.toBlob(blob => download(blob, 'png'));
        };
        image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(serialize());
      },
    };
    el.querySelector('.tree-toolbar').addEventListener('click', event => {
      const action = event.target.closest('[data-action]')?.dataset.action;
      if (actions[action]) actions[action]();
    });
    function serialize() {
      const svg = scroll.querySelector('svg').cloneNode(true);
      const box = svg.viewBox.baseVal;
      svg.setAttribute('width', box.width); svg.setAttribute('height', box.height);
      svg.querySelectorAll('a').forEach(a => a.replaceWith(...a.childNodes));
      return new XMLSerializer().serializeToString(svg);
    }
    function download(blob, extension) {
      saveBlob(blob, `${data.family.id.replace(':', '_')}-tree.${extension}`);
    }

    // Legend and the table alternative.
    el.querySelector('.tree-legend').innerHTML = `
      <span><svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="4.5" fill="none" stroke="${colors.speciation}" stroke-width="2"/></svg> Speciation</span>
      <span><svg width="14" height="14" aria-hidden="true"><rect x="2.5" y="2.5" width="9" height="9" fill="none" stroke="${colors.duplication}" stroke-width="2"/></svg> Duplication</span>
      <span><svg width="14" height="14" aria-hidden="true"><path d="M7 1.5 L12.5 7 L7 12.5 L1.5 7 Z" fill="none" stroke="${colors.horizontal_transfer}" stroke-width="2"/></svg> Horizontal transfer</span>
      <span><svg width="14" height="14" aria-hidden="true"><path d="M2 11 L12 11 L7 3 Z" fill="${colors.gain}"/></svg> Gained (IBA)</span>
      <span><svg width="14" height="14" aria-hidden="true"><path d="M2 3 L12 3 L7 11 Z" fill="${colors.loss}"/></svg> Lost (NOT)</span>
      ${['E', 'B', 'C', 'I'].map(k => `<span><svg width="14" height="14" aria-hidden="true"><rect x="1" y="1" width="12" height="12" rx="2" fill="${colors[k]}"/></svg> ${CELLS[k]}</span>`).join('')}
      <span><svg width="14" height="14" aria-hidden="true"><path d="M3 3 L11 11 M11 3 L3 11" stroke="${colors.N}" stroke-width="2"/></svg> NOT</span>
      <span>● Column modelled at ancestral nodes by IBA; click a column to show where it was gained or lost</span>`;
    const table = el.querySelector('.tree-table');
    table.addEventListener('toggle', () => {
      if (!table.open || table.dataset.ready) return;
      table.dataset.ready = 'true';
      const ordered = [];
      (function walk(node) { ordered.push(node); node.children.forEach(walk); })(root);
      table.querySelector('div').innerHTML = `<div class="table-scroll"><table class="record-table"><thead><tr><th scope="col">Node</th><th scope="col">Event or species</th><th scope="col">Subfamily</th><th scope="col">IBA gains / losses</th><th scope="col">PANTHER node</th></tr></thead><tbody>${ordered.map(node => {
        const marker = markers.get(node.id);
        const name = node.children.length ? `${'—'.repeat(Math.min(node.depth, 12))} ${esc(node.taxon_range || 'Internal node')}` : `${'—'.repeat(Math.min(node.depth, 12))} ${node.gene_id ? `<a href="/genes/${encodeURIComponent(node.gene_id)}">${esc(node.symbol)}</a>` : esc(node.symbol || node.uniprot_id)}`;
        return `<tr><td>${name}</td><td>${node.children.length ? esc(eventLabel(node.event)) : esc(speciesLabel(node.species) || node.organism)}</td><td>${esc(node.subfamily_root || (node.children.length ? '' : node.subfamily_id))}</td><td>${marker ? esc([...marker.gains.map(c => '+ ' + c.label), ...marker.losses.map(c => '− ' + c.label)].join('; ')) : ''}</td><td class="mono">${esc(node.id)}</td></tr>`;
      }).join('')}</tbody></table></div>`;
    });

    render();
    if (focusNode) { for (let p = focusNode.parentNode; p; p = p.parentNode) state.collapsed.delete(p.id); render(); requestAnimationFrame(() => scrollTo(focusNode)); }
    return {select: id => select(byId.get(id)), render, state};
  }

  return {mount};
})();
