// Composable glyphs for GO term pattern classes (docs/patterns.md#glyphs).
// A glyph is frame × mark × badge × wrappers, as the schema's pattern classes declare it:
//   frame   function (circle) or process (rounded square), from the class's `glyph` annotation
//   mark    one per class, on a 48-unit grid
//   badge   the kind of entity the definition names: chemical, cell, protein, reaction, term
//   wrap    SBGN influence arrows for Regulation classes, innermost first; they nest
// Strokes use currentColor; badge and influence colours are CSS variables with fallbacks.
const AmigoGlyphs = (() => {
  const S = 'stroke="currentColor" fill="none" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"';
  const thin = 'stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round"';
  const head = (x, y, dir) => {
    const p = dir === 'l' ? [[x, y], [x + 6, y - 4], [x + 6, y + 4]] : [[x, y], [x - 6, y - 4], [x - 6, y + 4]];
    return `<path d="M${p.map(q => q.join(' ')).join(' L')} Z" fill="currentColor"/>`;
  };
  const cell = (cx, cy, r, nucleus = true) => `<circle cx="${cx}" cy="${cy}" r="${r}" ${S}/>${nucleus ? `<circle cx="${cx}" cy="${cy}" r="${Math.max(1.6, r / 3)}" fill="currentColor"/>` : ''}`;
  const membrane = `<path d="M21 10 V38 M27 10 V38" ${thin}/>`;
  const frames = {
    function: `<circle cx="24" cy="24" r="21" ${S}/>`,
    process: `<rect x="3.5" y="3.5" width="41" height="41" rx="11" ${S}/>`,
  };
  const marks = {
    reaction: `<path d="M13 20 H34 L29 16" ${S}/><path d="M35 28 H14 L19 32" ${S}/>`,
    metabolic: `<path d="M12 24 H34" ${S}/>${head(37, 24, 'r')}<circle cx="15" cy="16" r="2" fill="currentColor"/><circle cx="33" cy="32" r="2" fill="currentColor"/>`,
    biosynthesis: `<circle cx="11" cy="17" r="2.2" fill="currentColor"/><circle cx="11" cy="24" r="2.2" fill="currentColor"/><circle cx="11" cy="31" r="2.2" fill="currentColor"/><path d="M16 24 H24" ${S}/>${head(27, 24, 'r')}<rect x="29" y="18" width="10" height="12" rx="2.5" fill="currentColor"/>`,
    catabolism: `<rect x="9" y="18" width="10" height="12" rx="2.5" fill="currentColor"/><path d="M22 24 H29" ${S}/>${head(32, 24, 'r')}<circle cx="37" cy="17" r="2.2" fill="currentColor"/><circle cx="39" cy="25" r="2.2" fill="currentColor"/><circle cx="35" cy="31" r="2.2" fill="currentColor"/>`,
    transport: `<path d="M11 31 C16 15 30 15 35 26" ${S}/><path d="M37 30.5 L30.5 27.5 L36.3 23.6 Z" fill="currentColor"/><circle cx="11" cy="31" r="2.2" fill="currentColor"/>`,
    transmembrane: `${membrane}<path d="M10 24 H35" ${S}/>${head(38, 24, 'r')}`,
    symport: `${membrane}<path d="M10 18 H34" ${S}/>${head(37, 18, 'r')}<path d="M10 30 H34" ${S}/>${head(37, 30, 'r')}`,
    antiport: `${membrane}<path d="M10 18 H34" ${S}/>${head(37, 18, 'r')}<path d="M38 30 H14" ${S}/>${head(11, 30, 'l')}`,
    binding: `<path d="M10 14 H22 V19 A5 5 0 0 0 22 29 V34 H10 Z" ${S}/><circle cx="30" cy="24" r="6.5" ${S}/>`,
    response: `<path d="M9 15 L17 23 L12 26 L19 33" ${S}/>${head(22, 34, 'r')}<path d="M30 12 C40 18 40 30 30 36" ${S}/>`,
    cell: cell(24, 24, 9),
    differentiation: `${cell(12, 24, 4.2, false)}<path d="M18 24 H22" ${S}/>${head(25, 24, 'r')}${cell(34, 24, 7)}<path d="M34 15 V12 M41 24 H43 M29 17 L27 15 M29 31 L27 33" ${thin}/>`,
    commitment: `<path d="M9 24 H20 L33 14" ${S}/><path d="M20 24 L33 34" ${S} stroke-dasharray="2 4"/>${cell(36, 13, 3.6)}`,
    proliferation: `${cell(12, 24, 5.5)}<path d="M19 24 H22" ${S}/>${head(25, 24, 'r')}${cell(34, 16, 5)}${cell(34, 32, 5)}`,
    migration: `${cell(31, 24, 7.5)}<path d="M8 18 H17 M6 24 H18 M8 30 H17" ${thin}/>`,
    term: `<text x="24" y="29.5" text-anchor="middle" font-family="Raleway, Lato, sans-serif" font-weight="700" font-size="15" fill="currentColor">GO</text>`,
  };
  const colors = {
    chemical: 'var(--glyph-chemical, #a86a12)', cell: 'var(--glyph-cell, #1f6f66)', protein: 'var(--glyph-protein, #6d4a9e)',
    reaction: 'var(--glyph-reaction, #4252af)', term: 'var(--glyph-term, #00174f)',
    positive: 'var(--glyph-positive, #2c7a3f)', negative: 'var(--glyph-negative, #b3362d)', regulation: 'var(--glyph-regulation, #5a6680)',
  };
  const fill = 'var(--glyph-fill, #fff)';
  const badges = {
    chemical: c => `<path d="M38 30 L44.1 33.5 V40.5 L38 44 L31.9 40.5 V33.5 Z" fill="${fill}" stroke="${c}" stroke-width="2.2" stroke-linejoin="round"/><circle cx="38" cy="37" r="1.9" fill="${c}"/>`,
    cell: c => `<circle cx="38" cy="37" r="7" fill="${fill}" stroke="${c}" stroke-width="2.2"/><circle cx="38" cy="37" r="2.6" fill="${c}"/>`,
    protein: c => `<path d="M31.5 39 C31.5 33 36 31 38.5 33.5 C41 31 45 33.5 44.2 37 C45 41 40 44 37.5 41.5 C35 44 31.5 42 31.5 39 Z" fill="${fill}" stroke="${c}" stroke-width="2.2" stroke-linejoin="round"/>`,
    reaction: c => `<rect x="30.5" y="30" width="15" height="14" rx="3.5" fill="${fill}" stroke="${c}" stroke-width="2.2"/><path d="M34 35 H42 L40 33.4 M42 39 H34 L36 40.6" stroke="${c}" fill="none" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>`,
    term: c => `<rect x="31" y="31" width="14" height="12" rx="6" fill="${fill}" stroke="${c}" stroke-width="2.2"/><text x="38" y="40" text-anchor="middle" font-family="Raleway, Lato, sans-serif" font-weight="700" font-size="7" fill="${c}">GO</text>`,
  };
  // Influence arrows (SBGN Activity Flow): arrowhead, bar, open diamond.
  const ends = {
    positive: c => `<path d="M1.5 24 H10" stroke="${c}" stroke-width="2.8" stroke-linecap="round"/><path d="M10.5 21 L10.5 27 L16 24 Z" fill="${c}" stroke="${c}" stroke-width="1.5" stroke-linejoin="round"/>`,
    negative: c => `<path d="M1.5 24 H11.5" stroke="${c}" stroke-width="2.8" stroke-linecap="round"/><path d="M12 18.5 V29.5" stroke="${c}" stroke-width="3" stroke-linecap="round"/>`,
    regulation: c => `<path d="M1.5 24 H7" stroke="${c}" stroke-width="2.8" stroke-linecap="round"/><path d="M7.5 24 L11.5 20.5 L15.5 24 L11.5 27.5 Z" fill="${fill}" stroke="${c}" stroke-width="2"/>`,
  };
  function body(spec) {
    let out = `<g>${frames[spec.frame] || frames.process}${marks[spec.mark] || marks.term}</g>${badges[spec.badge] ? badges[spec.badge](colors[spec.badge]) : ''}`;
    for (const w of spec.wrap || []) {
      if (!ends[w]) continue;
      out = `${ends[w](colors[w])}<g transform="translate(13.4 6.7) scale(0.72)">${out}</g>`;
    }
    return out;
  }
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  // A glyph as an inline SVG string; empty for a missing spec. Decorative unless labelled.
  function svg(spec, {label = '', size = 24, className = ''} = {}) {
    if (!spec) return '';
    const a11y = label ? `role="img" aria-label="${esc(label)}"><title>${esc(label)}</title>` : 'aria-hidden="true">';
    return `<svg class="pattern-glyph ${className}" viewBox="0 0 48 48" width="${size}" height="${size}" focusable="false" ${a11y}${body(spec)}</svg>`;
  }
  return {svg, marks: Object.keys(marks), badges: Object.keys(badges), wrappers: Object.keys(ends)};
})();
